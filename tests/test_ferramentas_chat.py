"""
tests/test_ferramentas_chat.py — Testes unitários para as ferramentas do Copiloto (Fase 2).
Valida cada uma das 10 ferramentas de llm/ferramentas.py:
- Entrada e saída estruturada (< 4k tokens, PT-BR)
- Guardrails de segurança (valores entre 0 e 60 dias)
- Somente leitura no Excia
- Comportamento de pendência vs. janela em montar_cronograma
- Persistência e confirmação de lead time
"""

from datetime import date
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
from engine.models import Pedido, LinhaPedido, CapacidadeSemanal, BlocoInsumo


from engine.carregador import limpar_cache


@pytest.fixture
def mock_pedido_107487():
    limpar_cache("107487")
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
        periodos={2645: 5000, 2646: 5000, 2647: 5000},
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
         patch("engine.carregador.FluxoAdapter") as f_cls:

        p_cls.return_value.buscar_pedido.return_value = ped
        c_cls.return_value.buscar_capacidade.return_value = cap
        c_cls.return_value.buscar_ofs_do_pedido.return_value = []
        m_cls.return_value.explodir_necessidades.return_value = [bloco]
        f_cls.return_value.buscar_todas_partes_produto.return_value = [
            {"parte": "01", "fases": ["CORTE", "COSTURA", "EMBALAGEM"]}
        ]
        f_cls.return_value.buscar_fluxo_do_produto.return_value = "L13"
        f_cls.return_value.buscar_fases.return_value = ["CORTE", "COSTURA", "EMBALAGEM"]

        yield {
            "pedido": ped,
            "capacidade": cap,
            "mrp": [bloco],
        }
    limpar_cache("107487")


def test_buscar_pedido(mock_pedido_107487):
    res = buscar_pedido("107487")
    assert res["sucesso"] is True
    assert res["numero"] == "107487"
    assert res["cliente"] == "CLIENTE TESTE"
    assert len(res["linhas"]) == 1
    assert res["linhas"][0]["codigo"] == "01463009"


def test_buscar_pedido_invalido():
    res = buscar_pedido("")
    assert res["sucesso"] is False
    assert "não informado" in res["erro"]


def test_obter_fluxo_do_artigo():
    with patch("llm.ferramentas.FluxoAdapter") as fa_cls:
        fa_cls.return_value.buscar_todas_partes_produto.return_value = [
            {"parte": "01", "descricao": "CORPO", "fases": ["CORTE", "COSTURA"]}
        ]
        fa_cls.return_value.buscar_fluxo_do_produto.return_value = "F123"
        fa_cls.return_value.buscar_fases.return_value = ["CORTE", "COSTURA"]

        res = obter_fluxo_do_artigo("01463009")
        assert res["sucesso"] is True
        assert res["codigo_artigo"] == "01463009"
        assert res["fluxo_id"] == "F123"
        assert res["etapas"] == ["CORTE", "COSTURA"]


def test_sugerir_lead_time():
    res = sugerir_lead_time("01463009", "CORTE")
    assert res["sucesso"] is True
    assert res["setor"] == "CORTE"
    assert "dias_min" in res
    assert "dias_max" in res
    assert "origem" in res


def test_montar_cronograma_status_ok(mock_pedido_107487):
    # Com sugestão automática ou informado, retorna status 'ok'
    lts = {
        "CORTE": {"min": 3, "max": 5},
        "COSTURA": {"min": 8, "max": 12},
        "EMBALAGEM": {"min": 2, "max": 3},
    }
    res = montar_cronograma("107487", lts)
    assert res["sucesso"] is True
    assert res["status"] == "ok"
    assert res["semana_w"] > 0
    assert res["semana_z"] >= res["semana_w"]
    assert "cronograma_otimista" in res
    assert "cronograma_pessimista" in res
    assert res["veredito"] in ("VERDE", "AMARELO", "VERMELHO")


def test_montar_cronograma_guardrail_limite_dias(mock_pedido_107487):
    # Valor > 60 dias é bloqueado no guardrail
    res = montar_cronograma("107487", {"CORTE": 75})
    assert res["sucesso"] is False
    assert "entre 0 e 60 dias" in res["erro"]


def test_confirmar_lead_time(tmp_path):
    # Confirmação válida
    db_path = tmp_path / "test_confirm.sqlite"
    with patch("engine.persistencia_lead_time.DEFAULT_DB_PATH", db_path):
        res = confirmar_lead_time("01463009", "CORTE", 4, 6, confirmado_por="alexandre")
        assert res["sucesso"] is True
        assert res["dias_min"] == 4
        assert res["dias_max"] == 6

        # Guardrail: valor > 60
        res_inv = confirmar_lead_time("01463009", "CORTE", 4, 70)
        assert res_inv["sucesso"] is False
        assert "entre 0 e 60 dias" in res_inv["erro"]


def test_consultar_estoque():
    with patch("llm.ferramentas.ExciaAPIClient") as cl_cls:
        cl_cls.return_value.get.return_value = [
            {"cor": "0001", "desc_cor": "PRETO", "deposito": "01", "saldo": 500.0, "reservado": 100.0, "disponivel": 400.0}
        ]
        res = consultar_estoque("03008234", "0001")
        assert res["sucesso"] is True
        assert res["saldo_total"] == 500.0
        assert res["disponivel_total"] == 400.0
        assert len(res["detalhes"]) == 1


def test_consultar_capacidade():
    with patch("llm.ferramentas.CapacidadeAdapter") as cap_cls:
        cap_cls.return_value.buscar_capacidade.return_value = CapacidadeSemanal(
            periodos={2645: 50000, 2646: 85000}
        )
        res = consultar_capacidade(2645, 2646)
        assert res["sucesso"] is True
        assert res["total_semanas_no_intervalo"] == 2
        assert res["total_semanas_com_folga"] == 1
        assert res["total_semanas_estouradas"] == 1


def test_consultar_calendario():
    res = consultar_calendario("2026-12-01", "2026-12-31")
    assert res["sucesso"] is True
    assert res["dias_uteis"] > 0
    assert res["total_feriados"] >= 1  # Natal


def test_listar_ofs():
    with patch("llm.ferramentas.ExciaAPIClient") as cl_cls:
        cl_cls.return_value.get.return_value = [
            {"numero": "270363", "pedido": "107487", "codigo": "01463009", "periodo": "2648", "situacao": "P", "itens": [{"qtde": 1200}]}
        ]
        res = listar_ofs(numero_pedido="107487")
        assert res["sucesso"] is True
        assert res["total_ofs_encontradas"] == 1
        assert res["ofs"][0]["numero"] == "270363"
        assert res["ofs"][0]["qtde_total"] == 1200


def test_explicar_regra():
    res1 = explicar_regra("nova_data_entrega")
    assert res1["sucesso"] is True
    assert "+1 até +2" in res1["titulo"]

    res2 = explicar_regra("capacidade")
    assert res2["sucesso"] is True
    assert "80.000" in res2["titulo"]

    res3 = explicar_regra("lead_times")
    assert res3["sucesso"] is True
    assert "Duração das Etapas" in res3["titulo"]
