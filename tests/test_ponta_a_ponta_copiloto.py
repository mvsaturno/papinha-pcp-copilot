"""
tests/test_ponta_a_ponta_copiloto.py — Validação de Ponta a Ponta (PASSO 7 do Bloco 3).
1. Fluxo completo com o pedido 107487:
   - Análise do pedido e detecção de pendência de lead times
   - Analista responde com faixas propositalmente diferentes em pelo menos duas etapas
   - Janela de produção [Semana W, Semana Z] sai coerente (Z >= W) e veredito reflete os dois cenários
2. Segunda conversa com o mesmo artigo:
   - Sugestão mostrada reflete o que foi confirmado na 1ª rodada (origem="ultimo_confirmado")
   - Analista informa valores diferentes na 2ª rodada e sua resposta prevalece soberana sem questionamento
"""

from datetime import date
from pathlib import Path
from unittest.mock import patch
import pytest

from engine.models import Pedido, LinhaPedido, CapacidadeSemanal, BlocoInsumo
from engine.carregador import limpar_cache
from llm.ferramentas import (
    buscar_pedido,
    obter_fluxo_do_artigo,
    sugerir_lead_time,
    confirmar_lead_time,
    montar_cronograma,
)


@pytest.fixture
def mock_ponta_a_ponta():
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
        periodos={2645: 50000, 2646: 50000, 2647: 50000, 2648: 50000},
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

    with patch("engine.carregador.PedidoAdapter", autospec=True) as p_cls, \
         patch("engine.carregador.CapacidadeAdapter", autospec=True) as c_cls, \
         patch("engine.carregador.MrpAdapter", autospec=True) as m_cls, \
         patch("engine.carregador.FluxoAdapter", autospec=True) as f_cls, \
         patch("llm.ferramentas.FluxoAdapter", autospec=True) as fa_cls:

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

        yield
    limpar_cache()


def test_fluxo_completo_ponta_a_ponta(mock_ponta_a_ponta, tmp_path):
    db_sqlite = tmp_path / "lead_times_ponta_a_ponta.sqlite"

    with patch("engine.persistencia_lead_time.DEFAULT_DB_PATH", db_sqlite):
        # ── 1ª RODADA: Conversa 1 sobre Pedido 107487 ───────────────────────
        # 1.1 Analista pede análise do pedido 107487
        res_ped = buscar_pedido("107487")
        assert res_ped["sucesso"] is True
        assert res_ped["numero"] == "107487"
        artigo = res_ped["linhas"][0]["codigo"]
        assert artigo == "01463009"

        # 1.2 Obtém fluxo real do artigo
        res_fluxo = obter_fluxo_do_artigo(artigo)
        assert res_fluxo["sucesso"] is True
        assert "CORTE" in res_fluxo["etapas"]
        assert "COSTURA" in res_fluxo["etapas"]

        # 1.2b Modo estrito no chat: nenhuma etapa informada => status "pendente" com todas as etapas
        res_pend_vazio = montar_cronograma("107487", {})
        assert res_pend_vazio["sucesso"] is True
        assert res_pend_vazio["status"] == "pendente"
        assert res_pend_vazio["faltantes"] == ["CORTE", "COSTURA", "EMBALAGEM"]
        assert set(res_pend_vazio["sugestoes"].keys()) == {"CORTE", "COSTURA", "EMBALAGEM"}

        # 1.2c Modo estrito no chat: só parte informada => status "pendente" com o restante
        res_pend_parcial = montar_cronograma("107487", {"CORTE": {"min": 3, "max": 7}})
        assert res_pend_parcial["sucesso"] is True
        assert res_pend_parcial["status"] == "pendente"
        assert res_pend_parcial["faltantes"] == ["COSTURA", "EMBALAGEM"]
        assert set(res_pend_parcial["sugestoes"].keys()) == {"COSTURA", "EMBALAGEM"}

        # 1.3 Analista responde com faixas propositalmente diferentes em 2 etapas:
        # CORTE: 3 a 7 dias, COSTURA: 8 a 15 dias, EMBALAGEM: 2 a 4 dias
        c1 = confirmar_lead_time(artigo, "CORTE", 3, 7, confirmado_por="alexandre")
        c2 = confirmar_lead_time(artigo, "COSTURA", 8, 15, confirmado_por="alexandre")
        c3 = confirmar_lead_time(artigo, "EMBALAGEM", 2, 4, confirmado_por="alexandre")
        assert c1["sucesso"] and c2["sucesso"] and c3["sucesso"]

        # 1.4 Monta cronograma com as faixas
        lts_rodada1 = {
            "CORTE": {"min": 3, "max": 7},
            "COSTURA": {"min": 8, "max": 15},
            "EMBALAGEM": {"min": 2, "max": 4},
        }
        res_crono1 = montar_cronograma("107487", lts_rodada1)
        assert res_crono1["sucesso"] is True
        assert res_crono1["status"] == "ok"
        semana_w = res_crono1["semana_w"]
        semana_z = res_crono1["semana_z"]
        # Confirma que a janela [W, Z] reflete a dispersão das faixas (Z >= W)
        assert semana_z >= semana_w
        assert res_crono1["veredito"] in ("VERDE", "AMARELO", "VERMELHO")

        # ── 2ª RODADA: Nova Conversa sobre o mesmo artigo ────────────────────
        # 2.1 Em nova conversa, consulta sugestão para CORTE
        sug_corte = sugerir_lead_time(artigo, "CORTE")
        assert sug_corte["sucesso"] is True
        # Reflete o que foi confirmado na primeira rodada!
        assert sug_corte["origem"] == "ultimo_confirmado"
        assert sug_corte["dias_min"] == 3
        assert sug_corte["dias_max"] == 7

        sug_costura = sugerir_lead_time(artigo, "COSTURA")
        assert sug_costura["sucesso"] is True
        assert sug_costura["origem"] == "ultimo_confirmado"
        assert sug_costura["dias_min"] == 8
        assert sug_costura["dias_max"] == 15

        # 2.2 O analista agora dá uma resposta DIFERENTE e sua resposta prevalece soberana:
        # CORTE: 2 a 2 dias (valor único), COSTURA: 6 a 6 dias
        c1_nova = confirmar_lead_time(artigo, "CORTE", 2, 2, confirmado_por="alexandre")
        c2_nova = confirmar_lead_time(artigo, "COSTURA", 6, 6, confirmado_por="alexandre")
        c3_nova = confirmar_lead_time(artigo, "EMBALAGEM", 1, 1, confirmado_por="alexandre")
        assert c1_nova["sucesso"] and c2_nova["sucesso"] and c3_nova["sucesso"]

        lts_rodada2 = {
            "CORTE": {"min": 2, "max": 2},
            "COSTURA": {"min": 6, "max": 6},
            "EMBALAGEM": {"min": 1, "max": 1},
        }
        res_crono2 = montar_cronograma("107487", lts_rodada2)
        assert res_crono2["sucesso"] is True
        assert res_crono2["status"] == "ok"
        # Com valores únicos min==max, W == Z (caso particular consistente)
        assert res_crono2["semana_w"] == res_crono2["semana_z"]

        # E agora o histórico foi atualizado para os novos valores soberanos
        sug_corte_atualizada = sugerir_lead_time(artigo, "CORTE")
        assert sug_corte_atualizada["dias_min"] == 2
        assert sug_corte_atualizada["dias_max"] == 2
