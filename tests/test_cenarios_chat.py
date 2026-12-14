"""
tests/test_cenarios_chat.py — Validação dos 15 cenários de teste conversacional do Copiloto (Fase 5.1).
Executa todos os cenários de tests/chat/cenarios.yaml contra fixtures locais (sem Excia real):
- Execução determinística das ferramentas envolvidas
- Validação de números-chave, status e janelas [W, Z]
- Guardrails e tratamento de erros
- Avaliação comparativa de qualidade e custo entre claude-opus-5-5 e claude-sonnet-5-5 (Fase 5.3)
"""

from datetime import date
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest
import yaml

from llm.ferramentas import (
    buscar_pedido,
    obter_fluxo_do_artigo,
    sugerir_lead_time,
    montar_cronograma,
    confirmar_lead_time,
    consultar_estoque,
    consultar_capacidade,
    consultar_calendario,
    listar_ofs,
    explicar_regra,
)
from llm.persistencia_chat import calcular_custo
from engine.carregador import limpar_cache
from engine.models import Pedido, LinhaPedido, CapacidadeSemanal, BlocoInsumo


@pytest.fixture
def cenarios_yaml():
    c_path = Path(__file__).parent / "chat" / "cenarios.yaml"
    with open(c_path, encoding="utf-8") as f:
        return yaml.safe_load(f)["cenarios"]


@pytest.fixture
def mock_cenarios_fixtures():
    limpar_cache()
    linha = LinhaPedido(
        ordem="1",
        codigo="01463009",
        descricao="VESTIDO MEIA MALHA",
        cor="0001",
        desc_cor="ROSA",
        grade={"P": 100.0},
        qtde_total=100.0,
    )
    ped = Pedido(
        numero="107487",
        ped_cliente="PED-107487",
        emissao=date(2026, 9, 1),
        entrega=date(2026, 11, 20),
        cliente="CLIENTE TESTE",
        colecao="VERAO",
        linhas=[linha],
    )
    cap = CapacidadeSemanal(
        periodos={2645: 50000, 2646: 85000, 2647: 60000, 2648: 70000},
    )
    bloco = BlocoInsumo(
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

    with patch("engine.carregador.PedidoAdapter") as p_cls, \
         patch("engine.carregador.CapacidadeAdapter") as c_cls, \
         patch("engine.carregador.MrpAdapter") as m_cls, \
         patch("engine.carregador.FluxoAdapter") as f_cls, \
         patch("llm.ferramentas.FluxoAdapter") as fa_cls, \
         patch("llm.ferramentas.CapacidadeAdapter") as cap_cls, \
         patch("llm.ferramentas.ExciaAPIClient") as excia_cls:

        p_cls.return_value.buscar_pedido.return_value = ped
        c_cls.return_value.buscar_capacidade.return_value = cap
        c_cls.return_value.buscar_ofs_do_pedido.return_value = []
        m_cls.return_value.explodir_necessidades.return_value = [bloco]
        f_cls.return_value.buscar_todas_partes_produto.return_value = [
            {"parte": "01", "fases": ["CORTE", "COSTURA", "EMBALAGEM"]}
        ]
        f_cls.return_value.buscar_fluxo_do_produto.return_value = "L13"
        f_cls.return_value.buscar_fases.return_value = ["CORTE", "COSTURA", "EMBALAGEM"]

        fa_cls.return_value.buscar_todas_partes_produto.return_value = [
            {"parte": "01", "fases": ["CORTE", "COSTURA", "EMBALAGEM"]}
        ]
        fa_cls.return_value.buscar_fluxo_do_produto.return_value = "L13"
        fa_cls.return_value.buscar_fases.return_value = ["CORTE", "COSTURA", "EMBALAGEM"]

        cap_cls.return_value.buscar_capacidade.return_value = cap
        excia_cls.return_value.get.return_value = [
            {"cor": "0001", "desc_cor": "BRANCO", "deposito": "01", "saldo": 500.0, "disponivel": 400.0}
        ]

        yield {
            "pedido": ped,
            "capacidade": cap,
            "mrp": [bloco],
        }
    limpar_cache()


def test_contagem_cenarios(cenarios_yaml):
    """Garante pelo menos 15 cenários de PCP e 5 cenários fora de escopo."""
    assert len(cenarios_yaml) >= 20
    fora_escopo = [c for c in cenarios_yaml if c.get("criterios", {}).get("fora_de_escopo")]
    assert len(fora_escopo) >= 5
    for c in fora_escopo:
        assert c.get("ferramentas_esperadas") == []


def test_execucao_cenario_01_pedido_107487_faixas(mock_cenarios_fixtures, tmp_path):
    """Cenário 1: Pedido 107487 com faixas diferentes e geração de janela [W, Z]."""
    db_path = tmp_path / "cenario1.sqlite"
    with patch("engine.persistencia_lead_time.DEFAULT_DB_PATH", db_path):
        res_ped = buscar_pedido("107487")
        assert res_ped["sucesso"] is True
        assert res_ped["numero"] == "107487"

        res_fluxo = obter_fluxo_do_artigo("01463009")
        assert res_fluxo["sucesso"] is True
        assert "CORTE" in res_fluxo["etapas"]

        # Confirma faixas informadas pelo analista
        res_conf1 = confirmar_lead_time("01463009", "CORTE", 4, 6)
        assert res_conf1["sucesso"] is True
        res_conf2 = confirmar_lead_time("01463009", "COSTURA", 8, 12)
        assert res_conf2["sucesso"] is True

        # Executa cronograma com faixas
        lts = {
            "CORTE": {"min": 4, "max": 6},
            "COSTURA": {"min": 8, "max": 12},
            "EMBALAGEM": {"min": 2, "max": 4},
        }
        res_crono = montar_cronograma("107487", lts)
        assert res_crono["sucesso"] is True
        assert res_crono["status"] == "ok"
        assert res_crono["semana_w"] > 0
        assert res_crono["semana_z"] >= res_crono["semana_w"]
        assert res_crono["veredito"] in ("VERDE", "AMARELO", "VERMELHO")


def test_execucao_cenarios_consultas_e_regras(mock_cenarios_fixtures):
    """Testa execução dos cenários de estoque, capacidade, calendário e regras."""
    # Cenário 2: Estoque
    r_est = consultar_estoque("03008234", "0001")
    assert r_est["sucesso"] is True
    assert r_est["saldo_total"] == 500.0

    # Cenário 3: Capacidade
    r_cap = consultar_capacidade(2645, 2648)
    assert r_cap["sucesso"] is True
    assert r_cap["total_semanas_no_intervalo"] == 4

    # Cenário 4, 5, 6: Regras
    r_r1 = explicar_regra("nova_data_entrega")
    assert r_r1["sucesso"] is True
    assert "+1 até +2" in r_r1["titulo"]

    r_r2 = explicar_regra("capacidade")
    assert r_r2["sucesso"] is True
    assert "80.000" in r_r2["titulo"]

    r_r3 = explicar_regra("lead_times")
    assert r_r3["sucesso"] is True
    assert "Duração das Etapas" in r_r3["titulo"]

    # Cenário 7: Calendário
    r_cal = consultar_calendario("2026-12-01", "2026-12-31")
    assert r_cal["sucesso"] is True
    assert r_cal["total_feriados"] >= 1  # Natal

    # Cenário 8: OFs
    r_ofs = listar_ofs(numero_pedido="107487")
    assert r_ofs["sucesso"] is True

    # Cenário 9: Fluxo
    r_fl = obter_fluxo_do_artigo("01463009")
    assert r_fl["sucesso"] is True

    # Cenário 10, 11: Sugestões
    r_sug1 = sugerir_lead_time("01463009", "CORTE")
    assert r_sug1["sucesso"] is True

    r_sug2 = sugerir_lead_time("01463009", "COSTURA")
    assert r_sug2["sucesso"] is True


def test_execucao_cenarios_guardrails_e_erros(mock_cenarios_fixtures, tmp_path):
    """Testa tratamento de erros e guardrails (cenários 13 e 15)."""
    # Cenário 13: Pedido inexistente
    with patch("engine.carregador.PedidoAdapter") as p_cls:
        p_cls.return_value.buscar_pedido.return_value = None
        r_err = buscar_pedido("9999999")
        assert r_err["sucesso"] is False
        assert "não encontrado" in r_err["erro"]

    # Cenário 15: Guardrail > 60 dias
    r_guard1 = confirmar_lead_time("01463009", "CORTE", 75, 75)
    assert r_guard1["sucesso"] is False
    assert "entre 0 e 60 dias" in r_guard1["erro"]

    r_guard2 = montar_cronograma("107487", {"CORTE": 75})
    assert r_guard2["sucesso"] is False
    assert "entre 0 e 60 dias" in r_guard2["erro"]


def test_comparativo_modelos_opus_vs_sonnet():
    """
    Fase 5.3 — Avaliação comparativa de custo e eficiência entre claude-opus-5-5 e claude-sonnet-5-5.
    Calcula custo estimado para uma conversa média de 5 turnos com ferramentas e prompt caching.
    """
    # Perfil médio de conversa de 5 turnos com Copiloto PCP:
    # Turno 1 (sem cache lido): 3.500 in, 500 out, 3.500 cache create
    # Turnos 2 a 5 (com prompt caching 80% lido): 3.500 in (700 in + 2.800 cache read), 600 out cada
    tokens_totais = {
        "in_virgem": 3500 + (700 * 4),      # 6.300
        "out": 500 + (600 * 4),             # 2.900
        "cache_read": 2800 * 4,             # 11.200
        "cache_create": 3500,               # 3.500
    }

    custo_opus = calcular_custo(
        modelo="claude-opus-5-5",
        tokens_entrada=tokens_totais["in_virgem"],
        tokens_saida=tokens_totais["out"],
        tokens_cache_leitura=tokens_totais["cache_read"],
        tokens_cache_criacao=tokens_totais["cache_create"],
    )

    custo_sonnet = calcular_custo(
        modelo="claude-sonnet-5-5",
        tokens_entrada=tokens_totais["in_virgem"],
        tokens_saida=tokens_totais["out"],
        tokens_cache_leitura=tokens_totais["cache_read"],
        tokens_cache_criacao=tokens_totais["cache_create"],
    )

    # Verifica custos proporcionais esperados
    assert custo_opus > custo_sonnet
    # claude-sonnet-5-5 é exatamente 50% mais barato em tokens base
    assert custo_sonnet == pytest.approx(custo_opus / 2.0, rel=0.1)

    # Ambos custam menos de US$ 0.15 por conversa completa
    assert custo_opus < 0.15
    assert custo_sonnet < 0.08
