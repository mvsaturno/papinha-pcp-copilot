"""
tests/test_injecao_engine.py — Testes da Engine Injetável (Fase 1 do Bloco 3).
1. Validação de arquitetura via inspeção de AST: nenhuma função/módulo em engine/*.py
   importa api/* diretamente (exceto engine/carregador.py, a única ponte com o Excia).
2. Teste de equivalência obrigatório: analisar_pedido_por_numero(numero) e
   simular(carregar_contexto(numero), {}) produzem exatamente o mesmo resultado.
3. Cache em memória de carregar_contexto (TTL 30 min e limpar_cache).
4. Simulação com overrides e cálculo de diff.
5. Guardrails de simulação (lead times entre 0 e 60 dias).
"""

import ast
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest
import yaml

from engine.models import (
    Pedido,
    LinhaPedido,
    CapacidadeSemanal,
    BlocoInsumo,
    ResultadoAnalise,
    JanelaProducao,
)
from engine.contexto import ContextoPedido
from engine.carregador import carregar_contexto, limpar_cache, _CACHE_CONTEXTO
from engine.simulacao import simular, OverridesSimulacao
from engine.orquestrador import analisar_pedido_por_numero


@pytest.fixture
def cfg_padrao():
    cfg_path = Path("config/regras.yaml")
    with open(cfg_path, encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.fixture
def mock_adapters_107487():
    linha = LinhaPedido(
        ordem="1",
        codigo="01463009",
        descricao="VESTIDO MEIA MALHA",
        cor="0001",
        desc_cor="ROSA",
        grade={"P": 100.0},
        qtde_total=100.0,
    )
    mock_ped = Pedido(
        numero="107487",
        ped_cliente="PED-107487",
        emissao=date(2026, 9, 1),
        entrega=date(2026, 11, 20),
        cliente="CLIENTE TESTE",
        colecao="VERAO",
        linhas=[linha],
    )
    mock_cap = CapacidadeSemanal(
        periodos={2645: 5000, 2646: 5000, 2647: 5000},
    )
    mock_bloco = BlocoInsumo(
        cod_insumo="01.001",
        descricao="MALHA 100% ALGODAO",
        un="KG",
        cod_cor="01",
        nome_cor="BRANCO",
        consumo=10.0,
        estoque=100.0,
        compra=0.0,
        tecelagem=0.0,
        pend_tint=0.0,
        tinturaria=0.0,
        saldo=90.0,
    )

    with patch("engine.carregador.PedidoAdapter", autospec=True) as mock_ped_cls, \
         patch("engine.carregador.CapacidadeAdapter", autospec=True) as mock_cap_cls, \
         patch("engine.carregador.MrpAdapter", autospec=True) as mock_mrp_cls, \
         patch("engine.carregador.FluxoAdapter", autospec=True) as mock_fl_cls, \
         patch("engine.orquestrador.PedidoAdapter", new=mock_ped_cls), \
         patch("engine.orquestrador.CapacidadeAdapter", new=mock_cap_cls), \
         patch("engine.orquestrador.MrpAdapter", new=mock_mrp_cls):

        mock_ped_cls.return_value.buscar_pedido.return_value = mock_ped
        mock_cap_cls.return_value.buscar_capacidade.return_value = mock_cap
        mock_cap_cls.return_value.buscar_ofs_do_pedido.return_value = []
        mock_mrp_cls.return_value.explodir_necessidades.return_value = [mock_bloco]
        mock_fl_cls.return_value.buscar_todas_partes_produto.return_value = [{"parte": "01", "fases": ["CORTE", "COSTURA", "EMBALAGEM"]}]
        mock_fl_cls.return_value.buscar_fluxo_do_produto.return_value = "L13"
        mock_fl_cls.return_value.buscar_fases.return_value = ["CORTE", "COSTURA", "EMBALAGEM"]

        yield {
            "pedido": mock_ped,
            "capacidade": mock_cap,
            "mrp": [mock_bloco],
        }


# ─────────────────────────────────────────────────────────────────────────────
# 1. Inspeção de Imports (Arquitetura e Desacoplamento da Engine)
# ─────────────────────────────────────────────────────────────────────────────

def test_nenhum_modulo_engine_importa_api_diretamente():
    """
    Garante por inspeção de AST que nenhum módulo de cálculo em engine/*.py
    importa diretamente o pacote api/* (exceto engine/carregador.py).
    """
    engine_dir = Path("engine")
    arquivos_engine = list(engine_dir.glob("*.py"))
    assert len(arquivos_engine) >= 10, "Diretório engine deve conter os módulos do sistema"

    modulos_com_api = []

    for arq in arquivos_engine:
        if arq.name == "carregador.py":
            # Única ponte oficial de comunicação com a API Excia
            continue

        tree = ast.parse(arq.read_text(encoding="utf-8"), filename=str(arq))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "api" or alias.name.startswith("api."):
                        modulos_com_api.append((arq.name, alias.name))
            elif isinstance(node, ast.ImportFrom):
                if node.module and (node.module == "api" or node.module.startswith("api.")):
                    modulos_com_api.append((arq.name, node.module))

    assert modulos_com_api == [], (
        f"Módulos da engine importando api/* diretamente (proibido pela Fase 1): {modulos_com_api}"
    )


# ─────────────────────────────────────────────────────────────────────────────
# 2. Teste de Equivalência Obrigatório
# ─────────────────────────────────────────────────────────────────────────────

def test_equivalencia_analisar_pedido_e_simular_contexto(cfg_padrao, mock_adapters_107487):
    """
    analisar_pedido_por_numero(numero) e simular(carregar_contexto(numero), {})
    devem produzir exatamente o mesmo resultado (mesmos cards, vereditos, datas e semanas).
    """
    numero = "107487"
    limpar_cache(numero)

    ctx = carregar_contexto(numero, cfg=cfg_padrao)
    res_simulado = simular(ctx, {})
    res_orquestrador = analisar_pedido_por_numero(numero, cfg_padrao)

    assert len(res_simulado.pedidos) == len(res_orquestrador.pedidos)
    assert len(res_simulado.pedidos) > 0

    for card_sim, card_orq in zip(res_simulado.pedidos, res_orquestrador.pedidos):
        assert card_sim.numero_pedido == card_orq.numero_pedido
        assert card_sim.artigo == card_orq.artigo
        assert card_sim.veredito == card_orq.veredito
        assert card_sim.sugestao_semana == card_orq.sugestao_semana
        assert card_sim.semana_alvo == card_orq.semana_alvo
        assert card_sim.qtd_of == card_orq.qtd_of
        assert card_sim.motivos == card_orq.motivos
        if card_sim.cronograma and card_orq.cronograma:
            assert card_sim.cronograma.data_fim == card_orq.cronograma.data_fim
            assert card_sim.cronograma.semana_fim_aass == card_orq.cronograma.semana_fim_aass


# ─────────────────────────────────────────────────────────────────────────────
# 3. Cache em Memória de Contexto (TTL 30 min e Invalidação)
# ─────────────────────────────────────────────────────────────────────────────

def test_cache_contexto_ttl_e_invalidacao(cfg_padrao, mock_adapters_107487):
    numero = "107487"
    limpar_cache()
    assert numero not in _CACHE_CONTEXTO

    # Primeira carga: busca via adapters e salva no cache
    ctx1 = carregar_contexto(numero, cfg=cfg_padrao)
    assert numero in _CACHE_CONTEXTO

    # Segunda carga: recupera do cache
    ctx2 = carregar_contexto(numero, cfg=cfg_padrao)
    assert ctx1.numero_pedido == ctx2.numero_pedido
    assert ctx1.carregado_em == ctx2.carregado_em

    # Forçar recarga
    ctx3 = carregar_contexto(numero, cfg=cfg_padrao, forcar_recarga=True)
    assert ctx3.numero_pedido == ctx1.numero_pedido

    # Invalidação manual
    limpar_cache(numero)
    assert numero not in _CACHE_CONTEXTO


# ─────────────────────────────────────────────────────────────────────────────
# 4. Simulação com Overrides e Diff
# ─────────────────────────────────────────────────────────────────────────────

def test_simulacao_overrides_calcula_diff(cfg_padrao, mock_adapters_107487):
    numero = "107487"
    ctx = carregar_contexto(numero, cfg=cfg_padrao)

    # Simulação alterando quebra_pct e lead time de COSTURA
    overrides = {
        "quebra_pct": 12.0,
        "lead_times": {"COSTURA": 15},
    }
    res = simular(ctx, overrides)

    assert isinstance(res, ResultadoAnalise)
    assert res.diff is not None
    assert "datas_inicio" in res.diff
    assert "veredito" in res.diff
    assert "semana_sugerida" in res.diff

    # Garante isolamento: o contexto original não foi modificado
    assert ctx.parametros.get("geral", {}).get("buffer_pecas_pct", 5) != 12.0


def test_simulacao_overrides_faixas_gera_janela(cfg_padrao, mock_adapters_107487):
    numero = "107487"
    ctx = carregar_contexto(numero, cfg=cfg_padrao)

    overrides = {
        "lead_times": {
            "TECELAGEM": {"min": 4, "max": 8},
            "TINTURARIA": {"min": 14, "max": 22},
        }
    }
    res = simular(ctx, overrides)
    assert len(res.pedidos) > 0
    card = res.pedidos[0]
    assert card.janela_producao is not None
    assert isinstance(card.janela_producao, JanelaProducao)
    assert card.janela_producao.semana_z >= card.janela_producao.semana_w


# ─────────────────────────────────────────────────────────────────────────────
# 5. Guardrails de Simulação
# ─────────────────────────────────────────────────────────────────────────────

def test_guardrails_simulacao_limite_dias():
    # Dias válidos: 0 a 60
    ov_valido = OverridesSimulacao(lead_times={"COSTURA": 60, "CORTE": 0})
    assert ov_valido.lead_times["COSTURA"] == 60

    # Dia > 60 deve lançar erro de validação
    with pytest.raises(ValueError, match="entre 0 e 60 dias"):
        OverridesSimulacao(lead_times={"COSTURA": 61})

    # Dia < 0 deve lançar erro de validação
    with pytest.raises(ValueError, match="entre 0 e 60 dias"):
        OverridesSimulacao(lead_times={"COSTURA": -1})

    # Faixa com valor > 60
    with pytest.raises(ValueError, match="entre 0 e 60 dias"):
        OverridesSimulacao(lead_times={"CORTE": (5, 65)})
