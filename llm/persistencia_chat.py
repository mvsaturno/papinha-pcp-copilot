"""
llm/persistencia_chat.py — Persistência SQLite de sessões de chat, histórico e métricas de uso.
Armazenado em data/chat.db, seguindo o padrão de data/lead_times_confirmados.sqlite.
Sobrevive ao reinício do processo, suporta histórico de 40 turnos por sessão e agregação de custos.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
import yaml

BASE_DIR = Path(__file__).parent.parent
DATA_DIR = BASE_DIR / "data"
REGRAS_PATH = BASE_DIR / "config" / "regras.yaml"
DEFAULT_CHAT_DB_PATH = DATA_DIR / "chat.db"


def carregar_config_modelos(
    apenas_producao: bool = False,
    regras_path: Optional[Path] = None,
) -> Tuple[str, Dict[str, dict]]:
    """
    Carrega modelo_padrao e catálogo de modelos de config/regras.yaml (seção chat).
    Modelos com producao=false só são registrados se a env_key correspondente existir no ambiente.
    """
    caminho = regras_path or REGRAS_PATH
    if not caminho.exists():
        raise FileNotFoundError(f"Arquivo de configuração de modelos não encontrado: {caminho}")
    with open(caminho, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    chat_cfg = cfg.get("chat", {})
    modelo_padrao = str(chat_cfg.get("modelo_padrao") or "").strip()
    modelos: Dict[str, dict] = {}

    for item in chat_cfg.get("modelos", []):
        m_id = str(item.get("id") or "").strip()
        if not m_id:
            continue
        eh_prod = bool(item.get("producao", False))
        if apenas_producao and not eh_prod:
            continue
        if not eh_prod:
            env_key = str(item.get("env_key") or "").strip()
            if not env_key or not os.environ.get(env_key, "").strip():
                continue
        modelos[m_id] = dict(item)

    if not modelo_padrao and modelos:
        modelo_padrao = next(iter(modelos))

    return modelo_padrao, modelos


def obter_modelo_padrao(regras_path: Optional[Path] = None) -> str:
    """Retorna o ID do modelo padrão configurado em config/regras.yaml."""
    modelo_padrao, _ = carregar_config_modelos(apenas_producao=True, regras_path=regras_path)
    return modelo_padrao


def calcular_custo(
    modelo: str,
    tokens_entrada: int,
    tokens_saida: int,
    tokens_cache_leitura: int = 0,
    tokens_cache_criacao: int = 0,
    regras_path: Optional[Path] = None,
) -> float:
    """Calcula o custo estimado em dólares (USD) a partir da configuração em regras.yaml."""
    modelo_padrao, modelos = carregar_config_modelos(apenas_producao=False, regras_path=regras_path)
    cfg_modelo = modelos.get(modelo)
    if cfg_modelo is None:
        # Fallback por api_model ou substring caso seja um modelo de teste sem env ou legado
        with open(regras_path or REGRAS_PATH, encoding="utf-8") as f:
            todos = (yaml.safe_load(f) or {}).get("chat", {}).get("modelos", [])
        for item in todos:
            if item.get("id") == modelo or item.get("api_model") == modelo:
                cfg_modelo = item
                break
        if cfg_modelo is None:
            cfg_modelo = modelos.get(modelo_padrao, {})

    precos = dict(cfg_modelo.get("precos") or {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_write": 0.0})
    limite_prompt = cfg_modelo.get("limite_prompt_tokens")
    total_prompt = int(tokens_entrada) + int(tokens_cache_leitura) + int(tokens_cache_criacao)
    if limite_prompt and total_prompt > int(limite_prompt) and cfg_modelo.get("precos_acima_limite"):
        precos = dict(cfg_modelo["precos_acima_limite"])

    custo = (
        (tokens_entrada * precos.get("input", 0.0))
        + (tokens_saida * precos.get("output", 0.0))
        + (tokens_cache_leitura * precos.get("cache_read", 0.0))
        + (tokens_cache_criacao * precos.get("cache_write", 0.0))
    ) / 1_000_000.0
    return round(custo, 6)


def calcular_custo_chamadas(
    modelo: str,
    chamadas_usage: List[Dict[str, int]],
    regras_path: Optional[Path] = None,
) -> float:
    """
    Calcula o custo total de um turno somando o custo individual de cada chamada ao modelo
    (garantindo que a faixa de 100k tokens do Haiku seja avaliada por requisição, não na soma).
    """
    total = 0.0
    for u in chamadas_usage:
        total += calcular_custo(
            modelo=modelo,
            tokens_entrada=int(u.get("entrada", 0) or 0),
            tokens_saida=int(u.get("saida", 0) or 0),
            tokens_cache_leitura=int(u.get("cache_leitura", 0) or 0),
            tokens_cache_criacao=int(u.get("cache_criacao", 0) or 0),
            regras_path=regras_path,
        )
    return round(total, 6)


from contextlib import contextmanager


@contextmanager
def _get_connection(db_path: Optional[Union[Path, str]] = None):
    target_path = Path(db_path) if db_path else DEFAULT_CHAT_DB_PATH
    target_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target_path))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def inicializar_db_chat(db_path: Optional[Union[Path, str]] = None) -> None:
    """Cria as tabelas de sessão, mensagens e uso diário se não existirem."""
    with _get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS chat_sessoes (
                session_id TEXT PRIMARY KEY,
                usuario TEXT NOT NULL,
                pedido_ativo TEXT,
                criado_em TEXT NOT NULL,
                atualizado_em TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS chat_mensagens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                conteudo TEXT NOT NULL,
                ferramentas TEXT,
                tokens_entrada INTEGER DEFAULT 0,
                tokens_saida INTEGER DEFAULT 0,
                tokens_cache_leitura INTEGER DEFAULT 0,
                tokens_cache_criacao INTEGER DEFAULT 0,
                custo_estimado REAL DEFAULT 0.0,
                latencia_ms INTEGER DEFAULT 0,
                criado_em TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES chat_sessoes (session_id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS chat_uso_diario (
                data TEXT NOT NULL,
                usuario TEXT NOT NULL,
                modelo TEXT NOT NULL,
                total_mensagens INTEGER DEFAULT 0,
                tokens_entrada INTEGER DEFAULT 0,
                tokens_saida INTEGER DEFAULT 0,
                tokens_cache_leitura INTEGER DEFAULT 0,
                custo_estimado REAL DEFAULT 0.0,
                PRIMARY KEY (data, usuario, modelo)
            )
        """)
        conn.commit()


def obter_sessao(
    session_id: str,
    db_path: Optional[Union[Path, str]] = None,
) -> Optional[dict]:
    """Retorna dados da sessão se existir, ou None caso contrário."""
    inicializar_db_chat(db_path)
    s_id = str(session_id).strip()
    if not s_id:
        return None
    with _get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM chat_sessoes WHERE session_id = ?", (s_id,))
        row = cursor.fetchone()
        return dict(row) if row else None


def obter_ou_criar_sessao(
    session_id: str,
    usuario: str,
    db_path: Optional[Union[Path, str]] = None,
) -> dict:
    """Retorna dados da sessão ativa ou cria uma nova se inexistente."""
    inicializar_db_chat(db_path)
    s_id = str(session_id).strip()
    u = str(usuario).strip()
    if not u:
        raise ValueError("Usuário é obrigatório para criar ou acessar sessão.")
    agora_iso = datetime.now().isoformat()
    with _get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM chat_sessoes WHERE session_id = ?", (s_id,))
        row = cursor.fetchone()
        if row:
            return dict(row)
        cursor.execute(
            """
            INSERT INTO chat_sessoes (session_id, usuario, pedido_ativo, criado_em, atualizado_em)
            VALUES (?, ?, NULL, ?, ?)
            """,
            (s_id, u, agora_iso, agora_iso),
        )
        conn.commit()
        return {
            "session_id": s_id,
            "usuario": u,
            "pedido_ativo": None,
            "criado_em": agora_iso,
            "atualizado_em": agora_iso,
        }


def definir_pedido_ativo(
    session_id: str,
    numero_pedido: Optional[str],
    db_path: Optional[Union[Path, str]] = None,
) -> None:
    """Atualiza o número de pedido atualmente em foco na sessão."""
    inicializar_db_chat(db_path)
    s_id = str(session_id).strip()
    num = str(numero_pedido).strip() if numero_pedido else None
    agora_iso = datetime.now().isoformat()
    with _get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE chat_sessoes SET pedido_ativo = ?, atualizado_em = ? WHERE session_id = ?",
            (num, agora_iso, s_id),
        )
        conn.commit()


def obter_pedido_ativo(
    session_id: str,
    db_path: Optional[Union[Path, str]] = None,
) -> Optional[str]:
    """Retorna o número do pedido em foco para a sessão, se houver."""
    sessao = obter_sessao(session_id, db_path=db_path)
    return sessao.get("pedido_ativo") if sessao else None


def salvar_mensagem(
    session_id: str,
    role: str,
    conteudo: str,
    ferramentas: Optional[list] = None,
    tokens_entrada: int = 0,
    tokens_saida: int = 0,
    tokens_cache_leitura: int = 0,
    tokens_cache_criacao: int = 0,
    custo_estimado: float = 0.0,
    latencia_ms: int = 0,
    db_path: Optional[Union[Path, str]] = None,
) -> int:
    """Salva uma mensagem no histórico da sessão."""
    inicializar_db_chat(db_path)
    s_id = str(session_id).strip()
    agora_iso = datetime.now().isoformat()
    ferramentas_json = json.dumps(ferramentas, ensure_ascii=False) if ferramentas else None

    with _get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO chat_mensagens (
                session_id, role, conteudo, ferramentas,
                tokens_entrada, tokens_saida, tokens_cache_leitura, tokens_cache_criacao,
                custo_estimado, latencia_ms, criado_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s_id,
                role,
                conteudo,
                ferramentas_json,
                tokens_entrada,
                tokens_saida,
                tokens_cache_leitura,
                tokens_cache_criacao,
                custo_estimado,
                latencia_ms,
                agora_iso,
            ),
        )
        msg_id = cursor.lastrowid
        cursor.execute(
            "UPDATE chat_sessoes SET atualizado_em = ? WHERE session_id = ?",
            (agora_iso, s_id),
        )
        conn.commit()
        return msg_id


def obter_historico(
    session_id: str,
    limite: int = 40,
    db_path: Optional[Union[Path, str]] = None,
) -> List[dict]:
    """
    Retorna o histórico de mensagens ordenado cronologicamente, limitado a `limite` turnos.
    Mensagens mais antigas são descartadas/compactadas para manter o contexto leve.
    """
    inicializar_db_chat(db_path)
    s_id = str(session_id).strip()
    with _get_connection(db_path) as conn:
        cursor = conn.cursor()
        # Busca as últimas `limite` mensagens
        cursor.execute(
            """
            SELECT * FROM (
                SELECT * FROM chat_mensagens
                WHERE session_id = ?
                ORDER BY id DESC
                LIMIT ?
            ) ORDER BY id ASC
            """,
            (s_id, limite),
        )
        rows = cursor.fetchall()
        resultado = []
        for r in rows:
            d = dict(r)
            if d.get("ferramentas"):
                try:
                    d["ferramentas"] = json.loads(d["ferramentas"])
                except Exception:
                    pass
            resultado.append(d)
        return resultado


def limpar_historico(
    session_id: str,
    db_path: Optional[Union[Path, str]] = None,
) -> None:
    """Limpa todo o histórico de mensagens de uma sessão."""
    inicializar_db_chat(db_path)
    s_id = str(session_id).strip()
    with _get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM chat_mensagens WHERE session_id = ?", (s_id,))
        cursor.execute(
            "UPDATE chat_sessoes SET pedido_ativo = NULL, atualizado_em = ? WHERE session_id = ?",
            (datetime.now().isoformat(), s_id),
        )
        conn.commit()


def registrar_uso(
    usuario: str,
    modelo: str,
    tokens_entrada: int,
    tokens_saida: int,
    tokens_cache_leitura: int,
    custo_estimado: float,
    data_registro: Optional[date] = None,
    db_path: Optional[Union[Path, str]] = None,
) -> None:
    """Registra agregação diária de tokens e custo por usuário e modelo."""
    inicializar_db_chat(db_path)
    dt_str = (data_registro or date.today()).isoformat()
    u = str(usuario).strip()
    if not u:
        raise ValueError("Usuário é obrigatório para registrar uso.")
    m = str(modelo).strip()

    with _get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO chat_uso_diario (
                data, usuario, modelo, total_mensagens,
                tokens_entrada, tokens_saida, tokens_cache_leitura, custo_estimado
            ) VALUES (?, ?, ?, 1, ?, ?, ?, ?)
            ON CONFLICT(data, usuario, modelo) DO UPDATE SET
                total_mensagens = total_mensagens + 1,
                tokens_entrada = tokens_entrada + excluded.tokens_entrada,
                tokens_saida = tokens_saida + excluded.tokens_saida,
                tokens_cache_leitura = tokens_cache_leitura + excluded.tokens_cache_leitura,
                custo_estimado = custo_estimado + excluded.custo_estimado
            """,
            (dt_str, u, m, tokens_entrada, tokens_saida, tokens_cache_leitura, custo_estimado),
        )
        conn.commit()


def obter_relatorio_uso(
    data_ini: Optional[str] = None,
    data_fim: Optional[str] = None,
    db_path: Optional[Union[Path, str]] = None,
) -> List[dict]:
    """Retorna o histórico agregado de uso diário por data, usuário e modelo."""
    inicializar_db_chat(db_path)
    query = "SELECT * FROM chat_uso_diario"
    params: list[Any] = []
    clausulas = []

    if data_ini:
        clausulas.append("data >= ?")
        params.append(data_ini)
    if data_fim:
        clausulas.append("data <= ?")
        params.append(data_fim)

    if clausulas:
        query += " WHERE " + " AND ".join(clausulas)
    query += " ORDER BY data DESC, usuario ASC"

    with _get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(query, params)
        return [dict(r) for r in cursor.fetchall()]
