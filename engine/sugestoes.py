"""
engine/sugestoes.py — Gerenciamento e resolução determinística de Lead Times dos Setores.
Normalização de nomes de setores e geração de sugestões com base no histórico
(data/lead_times_confirmados.sqlite) e em valores de referência (config/lead_times_sugeridos.yaml).
Módulo de domínio puro: não depende de nenhuma API externa.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional, Tuple
import yaml

from engine.models import SugestaoLeadTime
from engine.persistencia_lead_time import buscar_ultimo

BASE_DIR = Path(__file__).parent.parent
CONFIG_DIR = BASE_DIR / "config"
DEFAULT_SUGERIDOS_YAML = CONFIG_DIR / "lead_times_sugeridos.yaml"

_CACHE_SUGERIDOS: Optional[Dict[str, Tuple[int, int]]] = None


ALIASES_SETORES = {
    "ESTAMPA NUCA": "ESTAMPARIA_NUCA",
    "ESTAMPARIA NUCA": "ESTAMPARIA_NUCA",
    "QUAL. ESTAMPARIA": "QUAL_ESTAMPARIA",
    "QUAL. ESTAMPARIA NUCA": "QUAL_ESTAMPARIA_NUCA",
    "QUAL. COSTURA": "QUAL_COSTURA",
    "QUAL. LAVANDERIA": "QUAL_LAVANDERIA",
    "QUAL. APLIQUE": "QUAL_APLIQUE",
    "QUAL. ENTRETELA": "QUAL_ENTRETELA",
    "ACAB. COST.": "ACAB_COST",
    "ACAB. COSTURA": "ACAB_COST",
    "QUAL. ACABAMENTOS COSTURA": "QUAL_ACABAMENTOS_COSTURA",
    "QUAL.": "QUAL",
    "CASEADO/BOTAO": "CASEADO_BOTAO",
    "PRE PASSADORIA/REVISAO/EMBALAG": "PRE_PASSADORIA_REVISAO_EMBALAG",
}


def normalizar_nome_setor(nome: str) -> str:
    """Normaliza nome de setor para correspondência consistente."""
    if not nome:
        return ""
    n = (
        nome.strip()
        .upper()
        .replace("Ã", "A")
        .replace("Õ", "O")
        .replace("Á", "A")
        .replace("É", "E")
        .replace("Í", "I")
        .replace("Ó", "O")
        .replace("Ú", "U")
        .replace("Ç", "C")
    )
    if n in ALIASES_SETORES:
        return ALIASES_SETORES[n]
    n_sub = n.replace(".", "").replace("  ", " ").strip()
    if n_sub in ALIASES_SETORES:
        return ALIASES_SETORES[n_sub]
    return n


def _carregar_sugeridos_yaml(yaml_path: Optional[Path | str] = None) -> Dict[str, Tuple[int, int]]:
    global _CACHE_SUGERIDOS
    caminho = Path(yaml_path) if yaml_path else DEFAULT_SUGERIDOS_YAML

    if yaml_path is None and _CACHE_SUGERIDOS is not None:
        return _CACHE_SUGERIDOS

    if not caminho.exists():
        return {}

    with open(caminho, encoding="utf-8") as f:
        dados = yaml.safe_load(f) or {}

    setores_raw = dados.get("setores", {})
    normalizados: Dict[str, Tuple[int, int]] = {}
    for k, v in setores_raw.items():
        k_norm = normalizar_nome_setor(k)
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            normalizados[k_norm] = (int(v[0]), int(v[1]))
        elif isinstance(v, (int, float)):
            normalizados[k_norm] = (int(v), int(v))

    if yaml_path is None:
        _CACHE_SUGERIDOS = normalizados
    return normalizados


def gerar_sugestao(
    codigo_artigo: str,
    setor: str,
    db_path: Optional[Path | str] = None,
    yaml_path: Optional[Path | str] = None,
) -> SugestaoLeadTime:
    """
    Gera sugestão de lead time para um setor e artigo.
    1. Consulta histórico confirmado para este artigo em data/lead_times_confirmados.sqlite
    2. Fallback: config/lead_times_sugeridos.yaml
    3. Se não encontrar, retorna SugestaoLeadTime(0, 0, origem='sem_sugestao')
    """
    setor_norm = normalizar_nome_setor(setor)

    # 1. Histórico confirmado para este artigo
    if codigo_artigo:
        ultimo = buscar_ultimo(codigo_artigo, setor_norm, db_path=db_path)
        if ultimo:
            return ultimo

    # 2. Config yaml sugeridos
    sugeridos_yaml = _carregar_sugeridos_yaml(yaml_path)
    if setor_norm in sugeridos_yaml:
        d_min, d_max = sugeridos_yaml[setor_norm]
        return SugestaoLeadTime(
            dias_min=d_min,
            dias_max=d_max,
            origem="generico",
            confirmado_em=None,
        )

    # 3. Sem sugestão
    return SugestaoLeadTime(
        dias_min=0,
        dias_max=0,
        origem="sem_sugestao",
        confirmado_em=None,
    )
