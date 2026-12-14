"""
tests/test_janela_analise.py — Testes da janela [W, Z] e veredito pelo caminho analisar().
"""

from datetime import date

import yaml

from engine.analise import analisar
from engine.models import BlocoInsumo, CapacidadeSemanal, LinhaPedido, Pedido, ProdutoMRP


def _cfg_padrao() -> dict:
    with open("config/regras.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _pedido_e_mrp(entrega: date, qtde: float = 100.0):
    linha = LinhaPedido(
        ordem="1",
        codigo="ART001",
        descricao="VESTIDO MEIA MALHA",
        cor="0001",
        desc_cor="ROSA",
        grade={"P": qtde},
        qtde_total=qtde,
    )
    linha.fases_dinamicas = ["CORTE", "COSTURA", "EMBALAGEM"]
    pedido = Pedido(
        numero="90001",
        ped_cliente="CLI-1",
        emissao=date(2026, 9, 1),
        entrega=entrega,
        cliente="CLIENTE TESTE",
        colecao="VERAO",
        linhas=[linha],
    )
    mrp = [
        BlocoInsumo(
            cod_insumo="01.001",
            descricao="MEIA MALHA",
            un="KG",
            cod_cor="0001",
            nome_cor="ROSA",
            consumo=qtde * 1.05,
            estoque=qtde * 2,
            compra=0.0,
            tecelagem=0.0,
            pend_tint=0.0,
            tinturaria=0.0,
            saldo=qtde * 0.95,
            produtos=[
                ProdutoMRP(
                    of="000001",
                    cod_artigo="ART001",
                    descricao="VESTIDO MEIA MALHA",
                    setor_atual="CORTE",
                    consumo=qtde * 1.05,
                    aloc_estoque=qtde * 1.05,
                    aloc_compra=0.0,
                    aloc_tecelagem=0.0,
                    aloc_pend_tint=0.0,
                    aloc_tinturaria=0.0,
                    saldo=0.0,
                )
            ],
        )
    ]
    return pedido, mrp


def test_analisar_faixas_largas_w_menor_z_e_amarelo_preservando_a4():
    hoje = date(2026, 10, 5)  # Semana 2641
    # Entrega 13/11/2026 (2646) -> alvo = 2644
    pedido, mrp = _pedido_e_mrp(entrega=date(2026, 11, 13))
    cap = CapacidadeSemanal(periodos={2642: 0, 2643: 0, 2644: 0, 2645: 0, 2646: 0, 2647: 0})
    cfg = _cfg_padrao()

    # Mínimo: 2+5+2 = 9 dias úteis (~2 semanas -> ~2643 <= alvo 2644)
    # Máximo: 8+15+7 = 30 dias úteis (~6 semanas -> ~2647 > alvo 2644)
    lts = {
        "CORTE": (2, 8),
        "COSTURA": (5, 15),
        "EMBALAGEM": (2, 7),
    }

    res = analisar([pedido], mrp, cap, hoje, cfg, lead_times_informados=lts, estrito=True)
    card = res.pedidos[0]

    assert card.janela_producao is not None
    assert card.janela_producao.semana_w < card.janela_producao.semana_z
    assert card.janela_producao.semana_w <= card.semana_alvo < card.janela_producao.semana_z
    assert card.veredito == "AMARELO"
    assert card.sugestao_semana is not None
    # Sugestão A4 não deve ser sobrescrita pela mensagem genérica de acompanhamento
    assert f"semana {card.sugestao_semana}" in card.sugestao


def test_analisar_faixas_pontuais_w_igual_z():
    hoje = date(2026, 10, 5)
    pedido, mrp = _pedido_e_mrp(entrega=date(2026, 11, 20))
    cap = CapacidadeSemanal(periodos={})
    cfg = _cfg_padrao()

    lts = {
        "CORTE": (3, 3),
        "COSTURA": (6, 6),
        "EMBALAGEM": (2, 2),
    }

    res = analisar([pedido], mrp, cap, hoje, cfg, lead_times_informados=lts, estrito=True)
    card = res.pedidos[0]

    assert card.janela_producao is not None
    assert card.janela_producao.semana_w == card.janela_producao.semana_z
    assert card.veredito == "VERDE"


def test_analisar_capacidade_lotada_nunca_devolve_amarelo():
    hoje = date(2026, 10, 5)
    pedido, mrp = _pedido_e_mrp(entrega=date(2026, 11, 13), qtde=1000.0)
    # Todas as semanas próximas da entrega completamente lotadas (>= 80.000)
    cap = CapacidadeSemanal(
        periodos={s: 80000 for s in range(2640, 2653)}
    )
    cfg = _cfg_padrao()

    lts = {
        "CORTE": (2, 8),
        "COSTURA": (5, 15),
        "EMBALAGEM": (2, 7),
    }

    res = analisar([pedido], mrp, cap, hoje, cfg, lead_times_informados=lts, estrito=True)
    card = res.pedidos[0]

    assert card.janela_producao is not None
    assert card.janela_producao.semana_w < card.janela_producao.semana_z
    assert card.veredito == "VERMELHO"


def test_analisar_nem_w_cabe_vermelho_com_entrega_sobre_z():
    hoje = date(2026, 10, 5)  # Semana 2641
    # Entrega muito próxima: 23/10/2026 (2643) -> alvo = 2641
    pedido, mrp = _pedido_e_mrp(entrega=date(2026, 10, 23))
    cap = CapacidadeSemanal(periodos={})
    cfg = _cfg_padrao()

    # Mesmo no mínimo (10 dias úteis), W > 2641; no máximo (20 dias úteis), Z > W
    lts = {
        "CORTE": (3, 5),
        "COSTURA": (5, 10),
        "EMBALAGEM": (2, 5),
    }

    res = analisar([pedido], mrp, cap, hoje, cfg, lead_times_informados=lts, estrito=True)
    card = res.pedidos[0]

    assert card.janela_producao is not None
    assert card.janela_producao.semana_w > card.semana_alvo
    assert card.janela_producao.semana_z > card.janela_producao.semana_w
    assert card.veredito == "VERMELHO"
    assert card.sugestao_semana is not None
    assert card.sugestao_semana >= card.janela_producao.semana_z
