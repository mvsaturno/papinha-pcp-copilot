"""
llm/agente.py — Agente Conversacional do Copiloto de PCP (Papinha Baby).
Utiliza a API oficial da Anthropic (claude-opus-5-5 / claude-sonnet-5-5) com:
- client.beta.messages.tool_runner(...)
- Ferramentas da Fase 2 decoradas com @anthropic.beta_tool
- thinking={"type": "adaptive"} e output_config={"effort": "medium"}
- Prompt caching (cache_control={"type": "ephemeral"} no system prompt)
- Ferramentas em ordem fixa
- Streaming completo (max_tokens=64000)
- Timeout de 90s por turno
- Persistência em data/chat.db (limite de 40 turnos de histórico)
"""

from __future__ import annotations

import functools
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple, Union

import dotenv
import yaml
import anthropic
from anthropic.types.beta import BetaTextBlockParam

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
from llm.persistencia_chat import (
    obter_ou_criar_sessao,
    definir_pedido_ativo,
    obter_pedido_ativo,
    salvar_mensagem,
    obter_historico,
    registrar_uso,
    calcular_custo,
    DEFAULT_CHAT_DB_PATH,
)

# Carrega variáveis de ambiente do .env
dotenv.load_dotenv()

BASE_DIR = Path(__file__).parent.parent
PROMPT_SISTEMA_PATH = Path(__file__).parent / "prompt_sistema.md"
REGRAS_PATH = BASE_DIR / "config" / "regras.yaml"

MODELO_OPUS = "claude-opus-5-5"
MODELO_SONNET = "claude-sonnet-5-5"
MODELO_PADRAO = MODELO_OPUS

MAX_TOKENS_STREAMING = 64000
TIMEOUT_TURNO_SEGUNDOS = 90.0
MAX_HISTORICO_TURNOS = 40


def obter_prompt_sistema_completo() -> str:
    """Carrega o system prompt versionado e embute regras de negócio em tempo de carga."""
    if not PROMPT_SISTEMA_PATH.exists():
        return (
            "Você é o Copiloto de PCP da Papinha Baby. "
            "Auxilie o analista a planejar pedidos e cronogramas usando exclusivamente as ferramentas determinísticas."
        )

    prompt = PROMPT_SISTEMA_PATH.read_text(encoding="utf-8")

    # Injeta resumo das regras vigentes de regras.yaml se disponível
    if REGRAS_PATH.exists():
        try:
            with open(REGRAS_PATH, encoding="utf-8") as f:
                regras_cfg = yaml.safe_load(f) or {}
            geral = regras_cfg.get("geral", {})
            cap = regras_cfg.get("capacidade", {})
            resumo_regras = (
                f"\n\n### Parâmetros Vigentes de Produção (config/regras.yaml):\n"
                f"- Limite de capacidade padrão da fábrica: {cap.get('limite_total_semana', 80000):,} peças/semana\n"
                f"- Buffer de produção: {geral.get('buffer_producao_pct', 5)}%\n"
                f"- Autonomia máxima do PCP sem autorização comercial: {geral.get('semanas_maximo_sem_autorizacao', 2)} semanas\n"
                f"- Semanas entre produção e entrega ao cliente: {geral.get('semanas_entre_producao_e_entrega', 1)} semana\n"
            )
            prompt += resumo_regras
        except Exception:
            pass

    return prompt


def criar_ferramentas_instrumentadas(lista_chamadas: list) -> list:
    """
    Retorna a lista das 10 ferramentas do Copiloto em ordem ESTRITAMENTE FIXA,
    decoradas com @anthropic.beta_tool e instrumentadas para registrar chamadas,
    argumentos, retornos e tempo de execução em milissegundos.
    """
    def _instrumentar(fn):
        @functools.wraps(fn)
        def wrapper(**kwargs):
            t0 = time.time()
            try:
                res = fn(**kwargs)
            except Exception as exc:
                res = {"sucesso": False, "erro": f"Exceção interna na ferramenta {fn.__name__}: {str(exc)}"}
            duracao_ms = int((time.time() - t0) * 1000)
            lista_chamadas.append({
                "nome": fn.__name__,
                "args": kwargs,
                "resultado": res,
                "tempo_ms": duracao_ms,
            })
            return res
        return anthropic.beta_tool(wrapper)

    # ORDEM FIXA NÃO PODE MUDAR (fundamental para consistência de prompt caching)
    return [
        _instrumentar(buscar_pedido),
        _instrumentar(obter_fluxo_do_artigo),
        _instrumentar(sugerir_lead_time),
        _instrumentar(montar_cronograma),
        _instrumentar(confirmar_lead_time),
        _instrumentar(consultar_estoque),
        _instrumentar(consultar_capacidade),
        _instrumentar(consultar_calendario),
        _instrumentar(listar_ofs),
        _instrumentar(explicar_regra),
    ]


def obter_cliente_anthropic() -> anthropic.Anthropic:
    """Instancia o cliente padrão da Anthropic usando ANTHROPIC_API_KEY do ambiente."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise ValueError(
            "Chave ANTHROPIC_API_KEY não configurada no ambiente. "
            "Por favor, configure sua chave no arquivo .env para utilizar o Copiloto."
        )
    return anthropic.Anthropic(api_key=api_key)


def _preparar_mensagens_sessao(
    session_id: str,
    mensagem_usuario: str,
    db_path: Optional[Union[Path, str]] = None,
) -> List[Dict[str, Any]]:
    """Carrega o histórico recente do SQLite e adiciona a nova mensagem do usuário."""
    historico_db = obter_historico(session_id, limite=MAX_HISTORICO_TURNOS, db_path=db_path)
    mensagens: List[Dict[str, Any]] = []

    for msg in historico_db:
        role = msg.get("role")
        conteudo = msg.get("conteudo", "")
        if role in ("user", "assistant") and conteudo:
            mensagens.append({
                "role": role,
                "content": conteudo,
            })

    mensagens.append({
        "role": "user",
        "content": mensagem_usuario,
    })
    return mensagens


def _detectar_e_atualizar_pedido_ativo(session_id: str, chamadas: list, db_path=None) -> Optional[str]:
    """Detecta se alguma ferramenta manipulou um pedido e fixa no contexto ativo da sessão."""
    num_detectado = None
    for call in chamadas:
        args = call.get("args") or {}
        if "numero" in args and str(args["numero"]).isdigit():
            num_detectado = str(args["numero"]).strip()
        elif "numero_pedido" in args and str(args["numero_pedido"]).isdigit():
            num_detectado = str(args["numero_pedido"]).strip()

    if num_detectado:
        definir_pedido_ativo(session_id, num_detectado, db_path=db_path)
    return num_detectado or obter_pedido_ativo(session_id, db_path=db_path)


def executar_turno_chat(
    session_id: str,
    mensagem_usuario: str,
    usuario: str = "analista",
    modelo: Optional[str] = None,
    timeout: float = TIMEOUT_TURNO_SEGUNDOS,
    db_path: Optional[Union[Path, str]] = None,
    client: Optional[anthropic.Anthropic] = None,
) -> dict:
    """
    Executa um turno completo de conversa com o Copiloto de forma síncrona.
    Salva pergunta e resposta no histórico SQLite em data/chat.db e registra métricas de uso.
    """
    modelo_ativo = modelo or MODELO_PADRAO
    t0 = time.time()
    chamadas_ferramentas: list = []

    # 1. Obter ou criar sessão e persistir pergunta do usuário
    obter_ou_criar_sessao(session_id, usuario=usuario, db_path=db_path)
    salvar_mensagem(
        session_id=session_id,
        role="user",
        conteudo=mensagem_usuario,
        db_path=db_path,
    )

    mensagens = _preparar_mensagens_sessao(session_id, mensagem_usuario, db_path=db_path)
    tools = criar_ferramentas_instrumentadas(chamadas_ferramentas)
    system_prompt = obter_prompt_sistema_completo()

    if client is None:
        try:
            client = obter_cliente_anthropic()
        except Exception as e:
            msg_erro = str(e)
            salvar_mensagem(session_id, "assistant", msg_erro, db_path=db_path)
            return {
                "sucesso": False,
                "erro": msg_erro,
                "resposta": msg_erro,
                "ferramentas_chamadas": [],
                "tokens": {},
                "custo_estimado": 0.0,
                "latencia_ms": int((time.time() - t0) * 1000),
            }

    try:
        # Inicia o tool_runner oficial da Anthropic com streaming e prompt caching
        runner = client.beta.messages.tool_runner(
            model=modelo_ativo,
            max_tokens=MAX_TOKENS_STREAMING,
            system=[
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=mensagens,
            tools=tools,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            stream=True,
            timeout=timeout,
        )

        final_msg = runner.until_done()
        latencia_ms = int((time.time() - t0) * 1000)

        # Extrai o texto final da resposta
        texto_resposta = ""
        for block in final_msg.content:
            if getattr(block, "type", None) == "text":
                texto_resposta += getattr(block, "text", "")

        usage = final_msg.usage
        tokens_in = getattr(usage, "input_tokens", 0) or 0
        tokens_out = getattr(usage, "output_tokens", 0) or 0
        tokens_cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        tokens_cache_create = getattr(usage, "cache_creation_input_tokens", 0) or 0

        custo = calcular_custo(
            modelo=modelo_ativo,
            tokens_entrada=tokens_in,
            tokens_saida=tokens_out,
            tokens_cache_leitura=tokens_cache_read,
            tokens_cache_criacao=tokens_cache_create,
        )

        # Detecta e atualiza pedido ativo
        pedido_ativo = _detectar_e_atualizar_pedido_ativo(session_id, chamadas_ferramentas, db_path=db_path)

        # Salva resposta do assistente no chat.db
        salvar_mensagem(
            session_id=session_id,
            role="assistant",
            conteudo=texto_resposta,
            ferramentas=chamadas_ferramentas,
            tokens_entrada=tokens_in,
            tokens_saida=tokens_out,
            tokens_cache_leitura=tokens_cache_read,
            tokens_cache_criacao=tokens_cache_create,
            custo_estimado=custo,
            latencia_ms=latencia_ms,
            db_path=db_path,
        )

        # Registra agregação de uso diário
        registrar_uso(
            usuario=usuario,
            modelo=modelo_ativo,
            tokens_entrada=tokens_in,
            tokens_saida=tokens_out,
            tokens_cache_leitura=tokens_cache_read,
            custo_estimado=custo,
            db_path=db_path,
        )

        return {
            "sucesso": True,
            "resposta": texto_resposta,
            "ferramentas_chamadas": chamadas_ferramentas,
            "tokens": {
                "entrada": tokens_in,
                "saida": tokens_out,
                "cache_leitura": tokens_cache_read,
                "cache_criacao": tokens_cache_create,
            },
            "custo_estimado": custo,
            "latencia_ms": latencia_ms,
            "pedido_ativo": pedido_ativo,
            "modelo": modelo_ativo,
        }

    except Exception as exc:
        latencia_ms = int((time.time() - t0) * 1000)
        erro_msg = f"Erro no processamento do turno do Copiloto: {str(exc)}"
        salvar_mensagem(
            session_id=session_id,
            role="assistant",
            conteudo=erro_msg,
            latencia_ms=latencia_ms,
            db_path=db_path,
        )
        return {
            "sucesso": False,
            "erro": erro_msg,
            "resposta": erro_msg,
            "ferramentas_chamadas": chamadas_ferramentas,
            "tokens": {},
            "custo_estimado": 0.0,
            "latencia_ms": latencia_ms,
        }


def transmitir_turno_chat(
    session_id: str,
    mensagem_usuario: str,
    usuario: str = "analista",
    modelo: Optional[str] = None,
    timeout: float = TIMEOUT_TURNO_SEGUNDOS,
    db_path: Optional[Union[Path, str]] = None,
    client: Optional[anthropic.Anthropic] = None,
) -> Generator[Dict[str, Any], None, None]:
    """
    Gerador em streaming (SSE) para emissão de eventos em tempo real para a interface:
    - delta: pedaços de texto incrementais à medida que a IA gera
    - ferramenta_inicio / ferramenta_fim: notificações de chamadas e resultados
    - fim: fechamento do turno com estatísticas de custo, tokens e fontes
    - erro: notificação amigável de falha
    """
    modelo_ativo = modelo or MODELO_PADRAO
    t0 = time.time()
    chamadas_ferramentas: list = []

    obter_ou_criar_sessao(session_id, usuario=usuario, db_path=db_path)
    salvar_mensagem(session_id, "user", mensagem_usuario, db_path=db_path)

    mensagens = _preparar_mensagens_sessao(session_id, mensagem_usuario, db_path=db_path)
    tools = criar_ferramentas_instrumentadas(chamadas_ferramentas)
    system_prompt = obter_prompt_sistema_completo()

    if client is None:
        try:
            client = obter_cliente_anthropic()
        except Exception as e:
            yield {"tipo": "erro", "erro": str(e)}
            return

    try:
        runner = client.beta.messages.tool_runner(
            model=modelo_ativo,
            max_tokens=MAX_TOKENS_STREAMING,
            system=[
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=mensagens,
            tools=tools,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            stream=True,
            timeout=timeout,
        )

        ferramentas_emitidas_idx = 0
        texto_acumulado = ""

        # O runner em modo stream itera sobre cada stream de resposta
        for stream in runner:
            for event in stream:
                # 1. Emite deltas de texto para a UI
                if getattr(event, "type", None) == "content_block_delta":
                    delta = getattr(event, "delta", None)
                    if getattr(delta, "type", None) == "text_delta":
                        t_delta = getattr(delta, "text", "")
                        texto_acumulado += t_delta
                        yield {"tipo": "delta", "texto": t_delta}

            # Após cada iteração de stream, emite novas ferramentas concluídas
            while ferramentas_emitidas_idx < len(chamadas_ferramentas):
                f_call = chamadas_ferramentas[ferramentas_emitidas_idx]
                yield {
                    "tipo": "ferramenta",
                    "nome": f_call["nome"],
                    "args": f_call["args"],
                    "resultado": f_call["resultado"],
                    "tempo_ms": f_call["tempo_ms"],
                }
                ferramentas_emitidas_idx += 1

        final_msg = runner.until_done()
        latencia_ms = int((time.time() - t0) * 1000)

        usage = final_msg.usage
        tokens_in = getattr(usage, "input_tokens", 0) or 0
        tokens_out = getattr(usage, "output_tokens", 0) or 0
        tokens_cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        tokens_cache_create = getattr(usage, "cache_creation_input_tokens", 0) or 0

        custo = calcular_custo(
            modelo=modelo_ativo,
            tokens_entrada=tokens_in,
            tokens_saida=tokens_out,
            tokens_cache_leitura=tokens_cache_read,
            tokens_cache_criacao=tokens_cache_create,
        )

        pedido_ativo = _detectar_e_atualizar_pedido_ativo(session_id, chamadas_ferramentas, db_path=db_path)

        salvar_mensagem(
            session_id=session_id,
            role="assistant",
            conteudo=texto_acumulado,
            ferramentas=chamadas_ferramentas,
            tokens_entrada=tokens_in,
            tokens_saida=tokens_out,
            tokens_cache_leitura=tokens_cache_read,
            tokens_cache_criacao=tokens_cache_create,
            custo_estimado=custo,
            latencia_ms=latencia_ms,
            db_path=db_path,
        )

        registrar_uso(
            usuario=usuario,
            modelo=modelo_ativo,
            tokens_entrada=tokens_in,
            tokens_saida=tokens_out,
            tokens_cache_leitura=tokens_cache_read,
            custo_estimado=custo,
            db_path=db_path,
        )

        yield {
            "tipo": "fim",
            "resposta_completa": texto_acumulado,
            "ferramentas": chamadas_ferramentas,
            "tokens": {
                "entrada": tokens_in,
                "saida": tokens_out,
                "cache_leitura": tokens_cache_read,
                "cache_criacao": tokens_cache_create,
            },
            "custo_estimado": custo,
            "latencia_ms": latencia_ms,
            "pedido_ativo": pedido_ativo,
            "modelo": modelo_ativo,
        }

    except Exception as exc:
        latencia_ms = int((time.time() - t0) * 1000)
        erro_msg = f"Erro no stream do Copiloto: {str(exc)}"
        yield {"tipo": "erro", "erro": erro_msg}
