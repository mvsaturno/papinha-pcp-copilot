"""
engine/contexto.py — Estrutura de dados imutável do Contexto de um Pedido (Snapshot).
Armazena todos os dados necessários para simulações e cálculos determinísticos do PCP,
desacoplando a engine de chamadas repetidas à API externa.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, date
from typing import Any, Dict, List, Optional

from engine.models import Pedido, LinhaPedido, BlocoInsumo, CapacidadeSemanal


@dataclass
class ContextoPedido:
    """
    Snapshot completo do contexto de um pedido.
    Injetável na engine para simulações rápidas sem refazer chamadas ao Excia.
    """
    numero_pedido: str
    pedido: Pedido
    linhas: list[LinhaPedido] = field(default_factory=list)
    fichas_tecnicas: list[dict] = field(default_factory=list)
    estoques: dict[str, Any] = field(default_factory=dict)
    ordens_tinturaria: list[dict] = field(default_factory=list)
    ofs_vinculadas: list[dict] = field(default_factory=list)
    capacidade_semanal: CapacidadeSemanal = field(default_factory=lambda: CapacidadeSemanal())
    mrp: list[BlocoInsumo] = field(default_factory=list)
    lead_times: dict[str, tuple[int, int]] = field(default_factory=dict)
    calendario: Optional[Any] = None
    parametros: dict[str, Any] = field(default_factory=dict)
    carregado_em: datetime = field(default_factory=datetime.now)
