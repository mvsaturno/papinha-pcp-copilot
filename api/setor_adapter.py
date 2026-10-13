"""
api/setor_adapter.py — Gerenciamento e resolução dinâmica de Lead Times dos Setores.
Expõe gerar_sugestao() para o Copiloto e mantém SetorAdapter para consulta à API Excia.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional, List, Tuple
import yaml

from engine.models import SugestaoLeadTime
from engine.persistencia_lead_time import buscar_ultimo
from .excia_client import ExciaAPIClient

from engine.sugestoes import (
    ALIASES_SETORES,
    normalizar_nome_setor,
    gerar_sugestao,
    _carregar_sugeridos_yaml,
    DEFAULT_SUGERIDOS_YAML,
)




class SetorAdapter:
    """
    Adapter para obter setores da API Excia e gerar sugestões de lead time.
    """
    def __init__(self, client: ExciaAPIClient = None):
        self.client = client or ExciaAPIClient()
        self._cache_setores: Optional[List[dict]] = None

    def obter_setores(self) -> List[dict]:
        """Consulta SetorLista na API Excia."""
        if self._cache_setores is not None:
            return self._cache_setores

        try:
            res = self.client.get("SetorLista")
            if isinstance(res, list):
                self._cache_setores = res
                return res
        except Exception:
            pass

        self._cache_setores = []
        return self._cache_setores

    def gerar_sugestao(self, codigo_artigo: str, setor: str) -> SugestaoLeadTime:
        return gerar_sugestao(codigo_artigo, setor)

    def obter_lead_time_fase(self, nome_fase: str, pcp_override: Optional[int] = None) -> int:
        """
        Método de compatibilidade para obter lead time em dias úteis.
        """
        if not nome_fase:
            return 1

        n = normalizar_nome_setor(nome_fase)
        if "PCP" in n and pcp_override is not None:
            return pcp_override

        sug = gerar_sugestao("", nome_fase)
        if sug.origem != "sem_sugestao" and sug.dias_min > 0:
            return sug.dias_min

        return 1
