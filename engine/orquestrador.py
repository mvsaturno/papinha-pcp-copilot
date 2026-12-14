"""
engine/orquestrador.py — Orquestra a análise de um pedido via número.
Delega o carregamento à engine.carregador (única ponte com a API do Excia)
e a execução determinística à engine.simulacao.
"""

from datetime import date
from typing import Optional

from engine.models import ResultadoAnalise
from engine.carregador import (
    carregar_contexto,
    PedidoAdapter,
    CapacidadeAdapter,
    MrpAdapter,
)
from engine.simulacao import simular


def analisar_pedido_por_numero(numero_pedido: str, cfg: dict) -> ResultadoAnalise:
    """
    Orquestra a análise de um pedido por número.
    Carrega o contexto (com cache de 30 min) e roda a simulação base.
    """
    hoje = date.today()
    try:
        ctx = carregar_contexto(
            numero_pedido,
            cfg=cfg,
            pedido_adapter=PedidoAdapter(),
            capacidade_adapter=CapacidadeAdapter(),
            mrp_adapter=MrpAdapter(),
        )
    except ValueError as e:
        resultado = ResultadoAnalise(
            timestamp=hoje.isoformat(),
            data_analise=hoje,
        )
        resultado.erros_entrada.append({
            "campo": "numero_pedido",
            "mensagem": str(e),
        })
        return resultado
    except Exception as e:
        resultado = ResultadoAnalise(
            timestamp=hoje.isoformat(),
            data_analise=hoje,
        )
        resultado.erros_entrada.append({
            "campo": "numero_pedido",
            "mensagem": f"Erro inesperado ao carregar pedido {numero_pedido}: {str(e)}",
        })
        return resultado

    return simular(ctx, {})
