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
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple, Union
from urllib.parse import urlparse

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
    definir_contexto_turno_chat,
    resetar_contexto_turno_chat,
)
from llm.persistencia_chat import (
    obter_ou_criar_sessao,
    definir_pedido_ativo,
    obter_pedido_ativo,
    salvar_mensagem,
    obter_historico,
    registrar_uso,
    calcular_custo,
    calcular_custo_chamadas,
    carregar_config_modelos,
    obter_modelo_padrao,
    DEFAULT_CHAT_DB_PATH,
)

# Carrega variáveis de ambiente do .env
dotenv.load_dotenv()

BASE_DIR = Path(__file__).parent.parent
PROMPT_SISTEMA_PATH = Path(__file__).parent / "prompt_sistema.md"
REGRAS_PATH = BASE_DIR / "config" / "regras.yaml"

MAX_TOKENS_STREAMING = 64000
TIMEOUT_TURNO_SEGUNDOS = 90.0
MAX_HISTORICO_TURNOS = 40
MAX_ITERATIONS_PADRAO = 10
MSG_LIMITE_ITERACOES = "Atingi o limite de passos neste turno. Reformule ou divida o pedido."
MSG_RECUSA_MODELO = "Não consegui processar este pedido. Reformule a pergunta."

logger = logging.getLogger(__name__)


def _tratar_pos_runner(
    final_msg: Any,
    texto_atual: str,
    passos: int,
    max_iterations: int,
    session_id: str,
    modelo_ativo: str,
) -> Tuple[str, bool, bool]:
    """
    Trata stop_reason='refusal' (registrando categoria de stop_details sem expor detalhes internos)
    e limite de iterações quando o turno termina sem texto final.
    Retorna (texto_final, limite_iteracoes_atingido, recusa).
    """
    stop_reason = getattr(final_msg, "stop_reason", None)
    if stop_reason == "refusal":
        stop_details = getattr(final_msg, "stop_details", None)
        if isinstance(stop_details, dict):
            categoria = stop_details.get("category") or "desconhecida"
        else:
            categoria = getattr(stop_details, "category", None) or "desconhecida"
        logger.warning(
            "Recusa do modelo (stop_reason=refusal, categoria=%s, sessao=%s, modelo=%s)",
            categoria,
            session_id,
            modelo_ativo,
        )
        return MSG_RECUSA_MODELO, False, True

    if not texto_atual.strip() and (passos >= max_iterations or stop_reason == "tool_use"):
        logger.warning(
            "Limite de iterações (%s) atingido na sessão %s (modelo=%s)",
            max_iterations,
            session_id,
            modelo_ativo,
        )
        return MSG_LIMITE_ITERACOES, True, False

    return texto_atual, False, False


def _carregar_config_chat() -> Tuple[int, float]:
    """Lê max_iterations e timeout_turno_segundos de config/regras.yaml."""
    if REGRAS_PATH.exists():
        try:
            with open(REGRAS_PATH, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            chat_cfg = cfg.get("chat", {})
            max_iter = int(chat_cfg.get("max_iterations", MAX_ITERATIONS_PADRAO))
            timeout_turno = float(chat_cfg.get("timeout_turno_segundos", TIMEOUT_TURNO_SEGUNDOS))
            return max_iter, timeout_turno
        except Exception:
            pass
    return MAX_ITERATIONS_PADRAO, TIMEOUT_TURNO_SEGUNDOS


def _somar_usage(
    acumulado: Dict[str, int],
    msg: Any,
    chamadas_usage: Optional[List[Dict[str, int]]] = None,
) -> None:
    """Acumula os tokens de usage de uma mensagem retornada pelo runner e registra o uso por chamada."""
    usage = getattr(msg, "usage", None)
    if not usage:
        return
    uso_chamada = {"entrada": 0, "saida": 0, "cache_leitura": 0, "cache_criacao": 0}
    for dest, attr in (
        ("entrada", "input_tokens"),
        ("saida", "output_tokens"),
        ("cache_leitura", "cache_read_input_tokens"),
        ("cache_criacao", "cache_creation_input_tokens"),
    ):
        val = getattr(usage, attr, 0)
        if isinstance(val, (int, float)):
            iv = int(val)
            uso_chamada[dest] = iv
            acumulado[dest] += iv
    if chamadas_usage is not None:
        chamadas_usage.append(uso_chamada)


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


def obter_cliente_para_modelo(modelo_id: Optional[str] = None) -> Tuple[anthropic.Anthropic, dict]:
    """
    Instancia o cliente Anthropic para o modelo configurado em config/regras.yaml,
    respeitando env_key, base_url e bloqueando ANTHROPIC_BASE_URL indevido em produção.
    """
    modelo_padrao, modelos = carregar_config_modelos(apenas_producao=False)
    m_id = modelo_id or modelo_padrao
    cfg_modelo = modelos.get(m_id)
    if not cfg_modelo:
        raise ValueError(f"Modelo não permitido ou não configurado: {m_id}")

    base_url = cfg_modelo.get("base_url")
    if cfg_modelo.get("producao", False) and not base_url:
        env_base = os.environ.get("ANTHROPIC_BASE_URL", "").strip()
        if env_base:
            hostname = (urlparse(env_base).hostname or "").lower()
            if hostname != "api.anthropic.com":
                raise ValueError(
                    "ANTHROPIC_BASE_URL está definido no ambiente para fora de api.anthropic.com; "
                    "recuso iniciar modelo oficial de produção para evitar envio de dados a intermediário."
                )

    env_key = str(cfg_modelo.get("env_key") or "ANTHROPIC_API_KEY").strip()
    raw_key = os.environ.get(env_key, "").strip()
    if not raw_key:
        raise ValueError(
            f"Chave {env_key} não configurada no ambiente. "
            "Por favor, configure sua chave no arquivo .env para utilizar o Copiloto."
        )

    prefix = str(cfg_modelo.get("key_prefix") or "")
    api_key = f"{prefix}{raw_key}" if (prefix and not raw_key.startswith(prefix)) else raw_key

    kwargs: Dict[str, Any] = {"api_key": api_key}
    if base_url:
        kwargs["base_url"] = str(base_url).strip()

    return anthropic.Anthropic(**kwargs), cfg_modelo


def obter_cliente_anthropic() -> anthropic.Anthropic:
    """Instancia o cliente padrão da Anthropic para o modelo padrão configurado."""
    client, _ = obter_cliente_para_modelo()
    return client


def _preparar_mensagens_sessao(
    session_id: str,
    mensagem_usuario: str,
    db_path: Optional[Union[Path, str]] = None,
) -> List[Dict[str, Any]]:
    """Carrega o histórico recente do SQLite (sem duplicar a nova mensagem) e garante início em 'user'."""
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

    while mensagens and mensagens[0]["role"] != "user":
        mensagens.pop(0)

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
    usuario: str,
    modelo: Optional[str] = None,
    timeout: float = TIMEOUT_TURNO_SEGUNDOS,
    db_path: Optional[Union[Path, str]] = None,
    client: Optional[anthropic.Anthropic] = None,
    effort: str = "medium",
) -> dict:
    """
    Executa um turno completo de conversa com o Copiloto de forma síncrona.
    Salva pergunta e resposta no histórico SQLite em data/chat.db e registra métricas de uso.
    """
    modelo_padrao, modelos_cfg = carregar_config_modelos(apenas_producao=False)
    modelo_ativo = modelo or modelo_padrao
    cfg_modelo = modelos_cfg.get(modelo_ativo, {})
    api_model = str(cfg_modelo.get("api_model") or modelo_ativo)
    t0 = time.time()
    chamadas_ferramentas: list = []

    # 1. Obter ou criar sessão, montar histórico sem duplicar e persistir pergunta do usuário
    obter_ou_criar_sessao(session_id, usuario=usuario, db_path=db_path)
    mensagens = _preparar_mensagens_sessao(session_id, mensagem_usuario, db_path=db_path)
    salvar_mensagem(
        session_id=session_id,
        role="user",
        conteudo=mensagem_usuario,
        db_path=db_path,
    )

    tools = criar_ferramentas_instrumentadas(chamadas_ferramentas)
    system_prompt = obter_prompt_sistema_completo()
    max_iterations, timeout_cfg = _carregar_config_chat()
    timeout_efetivo = timeout if timeout is not None else timeout_cfg
    t_deadline = time.monotonic() + timeout_efetivo

    if client is None:
        try:
            client, cfg_modelo_cli = obter_cliente_para_modelo(modelo_ativo)
            api_model = str(cfg_modelo_cli.get("api_model") or modelo_ativo)
            cfg_modelo = cfg_modelo_cli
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

    token_ctx = definir_contexto_turno_chat(usuario=usuario, mensagem_usuario=mensagem_usuario)
    try:
        # Inicia o tool_runner oficial da Anthropic com streaming, max_iterations e prompt caching
        runner_kwargs: Dict[str, Any] = {
            "model": api_model,
            "max_tokens": MAX_TOKENS_STREAMING,
            "max_iterations": max_iterations,
            "system": [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": mensagens,
            "tools": tools,
            "thinking": {"type": "adaptive"},
            "stream": True,
            "timeout": timeout_efetivo,
        }
        if cfg_modelo.get("aceita_effort", True):
            runner_kwargs["output_config"] = {"effort": effort}

        runner = client.beta.messages.tool_runner(**runner_kwargs)

        tokens_acumulados = {"entrada": 0, "saida": 0, "cache_leitura": 0, "cache_criacao": 0}
        chamadas_usage: List[Dict[str, int]] = []
        final_msg = None
        passos = 0

        for step in runner:
            passos += 1
            if time.monotonic() > t_deadline:
                raise TimeoutError(f"Tempo limite do turno ({timeout_efetivo}s) excedido.")
            if hasattr(step, "get_final_message"):
                for _event in step:
                    if time.monotonic() > t_deadline:
                        raise TimeoutError(f"Tempo limite do turno ({timeout_efetivo}s) excedido.")
                final_msg = step.get_final_message()
            else:
                final_msg = step
            _somar_usage(tokens_acumulados, final_msg, chamadas_usage)

        if passos == 0:
            final_msg = runner.until_done()
            _somar_usage(tokens_acumulados, final_msg, chamadas_usage)

        latencia_ms = int((time.time() - t0) * 1000)

        # Extrai o texto final da resposta
        texto_resposta = ""
        if final_msg:
            for block in final_msg.content:
                if getattr(block, "type", None) == "text":
                    texto_resposta += getattr(block, "text", "")

        texto_resposta, limite_iteracoes_atingido, recusa = _tratar_pos_runner(
            final_msg=final_msg,
            texto_atual=texto_resposta,
            passos=passos,
            max_iterations=max_iterations,
            session_id=session_id,
            modelo_ativo=modelo_ativo,
        )

        tokens_in = tokens_acumulados["entrada"]
        tokens_out = tokens_acumulados["saida"]
        tokens_cache_read = tokens_acumulados["cache_leitura"]
        tokens_cache_create = tokens_acumulados["cache_criacao"]

        custo = calcular_custo_chamadas(modelo_ativo, chamadas_usage)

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
            "limite_iteracoes_atingido": limite_iteracoes_atingido,
            "recusa": recusa,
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
    finally:
        resetar_contexto_turno_chat(token_ctx)


def transmitir_turno_chat(
    session_id: str,
    mensagem_usuario: str,
    usuario: str,
    modelo: Optional[str] = None,
    timeout: float = TIMEOUT_TURNO_SEGUNDOS,
    db_path: Optional[Union[Path, str]] = None,
    client: Optional[anthropic.Anthropic] = None,
    effort: str = "medium",
) -> Generator[Dict[str, Any], None, None]:
    """
    Gerador em streaming (SSE) para emissão de eventos em tempo real para a interface:
    - delta: pedaços de texto incrementais à medida que a IA gera
    - ferramenta_inicio / ferramenta_fim: notificações de chamadas e resultados
    - fim: fechamento do turno com estatísticas de custo, tokens e fontes
    - erro: notificação amigável de falha
    """
    modelo_padrao, modelos_cfg = carregar_config_modelos(apenas_producao=False)
    modelo_ativo = modelo or modelo_padrao
    cfg_modelo = modelos_cfg.get(modelo_ativo, {})
    api_model = str(cfg_modelo.get("api_model") or modelo_ativo)
    t0 = time.time()
    chamadas_ferramentas: list = []

    obter_ou_criar_sessao(session_id, usuario=usuario, db_path=db_path)
    mensagens = _preparar_mensagens_sessao(session_id, mensagem_usuario, db_path=db_path)
    salvar_mensagem(session_id, "user", mensagem_usuario, db_path=db_path)

    tools = criar_ferramentas_instrumentadas(chamadas_ferramentas)
    system_prompt = obter_prompt_sistema_completo()
    max_iterations, timeout_cfg = _carregar_config_chat()
    timeout_efetivo = timeout if timeout is not None else timeout_cfg
    t_deadline = time.monotonic() + timeout_efetivo

    if client is None:
        try:
            client, cfg_modelo_cli = obter_cliente_para_modelo(modelo_ativo)
            api_model = str(cfg_modelo_cli.get("api_model") or modelo_ativo)
            cfg_modelo = cfg_modelo_cli
        except Exception as e:
            yield {"tipo": "erro", "erro": str(e)}
            return

    token_ctx = definir_contexto_turno_chat(usuario=usuario, mensagem_usuario=mensagem_usuario)
    try:
        runner_kwargs: Dict[str, Any] = {
            "model": api_model,
            "max_tokens": MAX_TOKENS_STREAMING,
            "max_iterations": max_iterations,
            "system": [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": mensagens,
            "tools": tools,
            "thinking": {"type": "adaptive"},
            "stream": True,
            "timeout": timeout_efetivo,
        }
        if cfg_modelo.get("aceita_effort", True):
            runner_kwargs["output_config"] = {"effort": effort}

        runner = client.beta.messages.tool_runner(**runner_kwargs)

        ferramentas_emitidas_idx = 0
        texto_acumulado = ""
        tokens_acumulados = {"entrada": 0, "saida": 0, "cache_leitura": 0, "cache_criacao": 0}
        chamadas_usage_stream: List[Dict[str, int]] = []
        passos = 0
        final_msg = None

        # O runner em modo stream itera sobre cada stream de resposta
        for stream in runner:
            passos += 1
            if time.monotonic() > t_deadline:
                raise TimeoutError(f"Tempo limite do turno ({timeout_efetivo}s) excedido.")
            for event in stream:
                if time.monotonic() > t_deadline:
                    raise TimeoutError(f"Tempo limite do turno ({timeout_efetivo}s) excedido.")
                # 1. Emite deltas de texto para a UI
                if getattr(event, "type", None) == "content_block_delta":
                    delta = getattr(event, "delta", None)
                    if getattr(delta, "type", None) == "text_delta":
                        t_delta = getattr(delta, "text", "")
                        texto_acumulado += t_delta
                        yield {"tipo": "delta", "texto": t_delta}

            if hasattr(stream, "get_final_message"):
                final_msg = stream.get_final_message()
                _somar_usage(tokens_acumulados, final_msg, chamadas_usage_stream)
            else:
                final_msg = stream
                _somar_usage(tokens_acumulados, stream, chamadas_usage_stream)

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

        if passos == 0:
            final_msg = runner.until_done()
            _somar_usage(tokens_acumulados, final_msg, chamadas_usage_stream)
        latencia_ms = int((time.time() - t0) * 1000)

        texto_antes = texto_acumulado
        texto_acumulado, limite_iteracoes_atingido, recusa = _tratar_pos_runner(
            final_msg=final_msg,
            texto_atual=texto_acumulado,
            passos=passos,
            max_iterations=max_iterations,
            session_id=session_id,
            modelo_ativo=modelo_ativo,
        )
        if texto_acumulado != texto_antes and (limite_iteracoes_atingido or recusa):
            yield {"tipo": "delta", "texto": texto_acumulado}

        tokens_in = tokens_acumulados["entrada"]
        tokens_out = tokens_acumulados["saida"]
        tokens_cache_read = tokens_acumulados["cache_leitura"]
        tokens_cache_create = tokens_acumulados["cache_criacao"]

        custo = calcular_custo_chamadas(modelo_ativo, chamadas_usage_stream)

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
            "limite_iteracoes_atingido": limite_iteracoes_atingido,
            "recusa": recusa,
        }

    except Exception as exc:
        latencia_ms = int((time.time() - t0) * 1000)
        erro_msg = f"Erro no stream do Copiloto: {str(exc)}"
        yield {"tipo": "erro", "erro": erro_msg}
    finally:
        resetar_contexto_turno_chat(token_ctx)
