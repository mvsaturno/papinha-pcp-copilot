"""
app.py — FastAPI: serve UI estática + endpoints de análise.
Um único processo local: python app.py → abre http://localhost:8000
"""

from __future__ import annotations

import json
import os
import sys
import time
import webbrowser
from datetime import date
from pathlib import Path
from typing import Optional

import queue
import uuid
import uvicorn
import yaml
from fastapi import FastAPI, File, UploadFile, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from llm.agente import transmitir_turno_chat, executar_turno_chat
from llm.persistencia_chat import (
    obter_historico,
    limpar_historico,
    obter_relatorio_uso,
    obter_sessao,
    obter_ou_criar_sessao,
    carregar_config_modelos,
)

# ── Imports internos ────────────────────────────────────────────────────────
from parsers.validacao import identificar_tipo, Identificacao
from parsers.pedido_parser import parse_pedido
from parsers.mrp_parser import parse_mrp
from parsers.capacidade_parser import parse_capacidade
from engine.models import ResultadoAnalise, TipoPDF
from engine.analise import analisar
from engine.orquestrador import analisar_pedido_por_numero
from api.security import validar_google_recaptcha, verificar_rate_limit
from api.user_service import (
    autenticar_usuario,
    gerar_token_sessao,
    validar_token_sessao,
    listar_usuarios,
    criar_usuario,
    atualizar_usuario,
    resetar_senha,
    alternar_status_usuario,
    excluir_usuario,
)
from fastapi.responses import RedirectResponse

# ── Configuração ─────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
CONFIG_PATH = BASE_DIR / "config" / "regras.yaml"

with open(CONFIG_PATH, encoding="utf-8") as f:
    CONFIG = yaml.safe_load(f)

# ── App ──────────────────────────────────────────────────────────────────────
app = FastAPI(title="Copiloto PCP — Papinha Baby", version="1.0.0-mvp")

import threading
from api.capacidade_adapter import CapacidadeAdapter

@app.on_event("startup")
async def startup_event():
    """Pré-aquece o cache de capacidade em background para garantir resposta instantânea."""
    def _aquecer():
        try:
            print("[Startup] Pré-aquecendo cache de capacidade da Excia em background...")
            CapacidadeAdapter().buscar_capacidade(CONFIG)
            print("[Startup] Cache de capacidade pronto e aquecido!")
        except Exception as e:
            print(f"[Startup] Aviso no pré-aquecimento de capacidade: {e}")

    threading.Thread(target=_aquecer, daemon=True).start()


def _obter_ip_cliente(request: Request) -> str:
    """
    Retorna o IP real do cliente, aceitando X-Real-IP ou o último IP confiável do X-Forwarded-For
    apenas quando a conexão direta vem de um proxy confiável (nginx local ou gateway Docker).
    """
    trusted_env = os.getenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    trusted = {ip.strip() for ip in trusted_env.split(",") if ip.strip()}
    peer_ip = request.client.host if request.client else "127.0.0.1"
    if peer_ip in trusted:
        x_real = request.headers.get("x-real-ip", "").strip()
        if x_real:
            return x_real
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            partes = [p.strip() for p in xff.split(",") if p.strip()]
            for ip in reversed(partes):
                if ip not in trusted:
                    return ip
            if partes:
                return partes[-1]
    return peer_ip


# ── Helpers de Autenticação ──────────────────────────────────────────────────
def obter_usuario_logado(request: Request) -> Optional[dict]:
    """Retorna os dados do usuário autenticado a partir do cookie de sessão."""
    token = request.cookies.get("session_token")
    if not token:
        return None
    return validar_token_sessao(token)


# ── Rotas de Autenticação (Auth Wall) ─────────────────────────────────────────
@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    """Serve a tela de login. Redireciona para / se já estiver logado."""
    if obter_usuario_logado(request):
        return RedirectResponse(url="/", status_code=303)
    login_html = BASE_DIR / "ui" / "login.html"
    return HTMLResponse(content=login_html.read_text(encoding="utf-8"))


@app.post("/auth/login")
async def auth_login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    g_recaptcha_response: Optional[str] = Form(default=None, alias="g-recaptcha-response"),
):
    """Autentica o usuário, valida o reCAPTCHA e gera o cookie de sessão seguro."""
    ip_cliente = _obter_ip_cliente(request)

    # 1. Validar Google reCAPTCHA v2
    if g_recaptcha_response is not None:
        valido, msg_captcha = validar_google_recaptcha(g_recaptcha_response, ip_cliente)
        if not valido:
            return JSONResponse(status_code=400, content={"ok": False, "mensagem": msg_captcha})

    # 2. Autenticar credenciais
    user, msg_auth = autenticar_usuario(username, password)
    if not user:
        return JSONResponse(status_code=401, content={"ok": False, "mensagem": msg_auth})

    # 3. Gerar token de sessão assinado
    token_sessao = gerar_token_sessao(user["id"], user["username"], user["role"])

    response = JSONResponse(content={"ok": True, "user": user})
    response.set_cookie(
        key="session_token",
        value=token_sessao,
        max_age=7 * 24 * 3600,  # 7 dias
        httponly=True,
        samesite="lax",
        secure=False,  # Permite HTTP local e HTTPS reverso
    )
    return response


@app.get("/auth/logout")
async def auth_logout():
    """Encerra a sessão e redireciona para a tela de login."""
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("session_token")
    return response


@app.get("/auth/me")
async def auth_me(request: Request):
    """Retorna os dados do usuário autenticado."""
    user = obter_usuario_logado(request)
    if not user:
        return JSONResponse(status_code=401, content={"erro": "Não autenticado"})
    return JSONResponse(content=user)


# ── Rota Principal (Copiloto PCP Protegido) ──────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Serve a aplicação principal apenas para usuários autenticados."""
    user = obter_usuario_logado(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    html_path = BASE_DIR / "ui" / "index.html"
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))


# ── Endpoint de identificação rápida (UX instantânea no upload) ─────────────
@app.post("/identificar")
async def endpoint_identificar(
    arquivo: UploadFile = File(...),
    campo: str = "desconhecido",
):
    """
    Recebe 1 arquivo + nome do campo (pedido/mrp/capacidade).
    Retorna {tipo, ok, mensagem} para feedback instantâneo na UI.
    Nunca retorna stacktrace — sempre mensagem amigável em pt-BR.
    """
    try:
        conteudo = await arquivo.read()
        ident = identificar_tipo(conteudo)
        tipo_esperado_map = {
            "pedido": TipoPDF.PEDIDO,
            "mrp": TipoPDF.MRP,
            "capacidade": TipoPDF.CAPACIDADE,
        }
        tipo_esperado = tipo_esperado_map.get(campo.lower())

        if ident.tipo == tipo_esperado:
            # Contagem prévia para feedback
            extra = ""
            if ident.tipo == TipoPDF.PEDIDO and ident.n_pedidos:
                extra = f" — {ident.n_pedidos} pedido(s) encontrado(s)"
            elif ident.tipo == TipoPDF.CAPACIDADE and ident.n_periodos:
                extra = f" — {ident.n_periodos} período(s) encontrado(s)"
            nome = TipoPDF.NOMES_AMIGAVEIS.get(ident.tipo, ident.tipo)
            return {"ok": True, "tipo": ident.tipo, "mensagem": f"✓ {nome} reconhecido{extra}"}

        # Tipo errado ou desconhecido → mensagem orientativa
        return {"ok": False, "tipo": ident.tipo, "mensagem": _msg_erro_tipo(ident, campo)}

    except Exception as exc:
        return {"ok": False, "tipo": "ERRO", "mensagem": f"Erro inesperado ao ler arquivo: {exc}"}


# ── Endpoint principal de análise ────────────────────────────────────────────
@app.post("/analisar")
async def endpoint_analisar(
    pedido: UploadFile = File(...),
    mrp: UploadFile = File(...),
    capacidade: UploadFile = File(...),
    mapa: Optional[UploadFile] = File(default=None),
):
    """
    Recebe os 3 PDFs obrigatórios (+ Mapa opcional).
    Retorna JSON com ResultadoAnalise.
    HTTP 200 sempre — erros aparecem em erros_entrada[] ou avisos_leitura[].
    """
    resultado = ResultadoAnalise(
        timestamp=date.today().isoformat(),
        data_analise=date.today(),
    )

    try:
        # Ler conteúdos
        bytes_pedido = await pedido.read()
        bytes_mrp = await mrp.read()
        bytes_cap = await capacidade.read()
        bytes_mapa = (await mapa.read()) if mapa else None

        # Validar tipos
        erros = []
        ident_pedido = identificar_tipo(bytes_pedido)
        ident_mrp = identificar_tipo(bytes_mrp)
        ident_cap = identificar_tipo(bytes_cap)

        if ident_pedido.tipo != TipoPDF.PEDIDO:
            erros.append({"campo": "pedido", "mensagem": _msg_erro_tipo(ident_pedido, "pedido")})
        if ident_mrp.tipo != TipoPDF.MRP:
            erros.append({"campo": "mrp", "mensagem": _msg_erro_tipo(ident_mrp, "mrp")})
        if ident_cap.tipo != TipoPDF.CAPACIDADE:
            erros.append({"campo": "capacidade", "mensagem": _msg_erro_tipo(ident_cap, "capacidade")})

        if erros:
            resultado.erros_entrada = erros
            return JSONResponse(content=_serializar(resultado))

        # Parsear
        try:
            pedidos_parsed = parse_pedido(bytes_pedido)
        except Exception as e:
            resultado.erros_entrada.append({
                "campo": "pedido",
                "mensagem": f"O arquivo foi identificado como Pedido, mas o conteúdo não pôde ser lido no layout esperado. Detalhes: {e}"
            })
            return JSONResponse(content=_serializar(resultado))

        try:
            mrp_parsed = parse_mrp(bytes_mrp)
        except Exception as e:
            resultado.erros_entrada.append({
                "campo": "mrp",
                "mensagem": f"O arquivo foi identificado como MRP, mas o conteúdo não pôde ser lido no layout esperado. Detalhes: {e}"
            })
            return JSONResponse(content=_serializar(resultado))

        try:
            cap_parsed = parse_capacidade(bytes_cap)
        except Exception as e:
            resultado.erros_entrada.append({
                "campo": "capacidade",
                "mensagem": f"O arquivo foi identificado como Capacidade, mas o conteúdo não pôde ser lido no layout esperado. Detalhes: {e}"
            })
            return JSONResponse(content=_serializar(resultado))

        # Validações pós-parse (sanidade — seção 5.4 do ROADMAP)
        if not pedidos_parsed:
            resultado.erros_entrada.append({
                "campo": "pedido",
                "mensagem": "O arquivo foi identificado como 'Emissão de Pedido', mas nenhum pedido com linhas foi lido. O layout do relatório pode ter mudado no Excia — contate o suporte da ferramenta."
            })
            return JSONResponse(content=_serializar(resultado))

        if not mrp_parsed:
            resultado.erros_entrada.append({
                "campo": "mrp",
                "mensagem": "O arquivo foi identificado como 'MRP', mas nenhum bloco de insumo foi lido. O layout do relatório pode ter mudado no Excia — contate o suporte da ferramenta."
            })
            return JSONResponse(content=_serializar(resultado))

        if len(cap_parsed.periodos) < 3:
            resultado.erros_entrada.append({
                "campo": "capacidade",
                "mensagem": "O arquivo foi identificado como 'Capacidade', mas menos de 3 períodos foram lidos. O layout do relatório pode ter mudado no Excia — contate o suporte da ferramenta."
            })
            return JSONResponse(content=_serializar(resultado))

        # Avisos de leitura (blocos com parse_ok=False no MRP)
        for bloco in mrp_parsed:
            if not bloco.parse_ok:
                resultado.avisos_leitura.append(
                    f"⚠️ Bloco MRP {bloco.cod_insumo} ({bloco.descricao}): "
                    + "; ".join(bloco.avisos_reconciliacao)
                )

        # Executar análise
        resultado = analisar(pedidos_parsed, mrp_parsed, cap_parsed, date.today(), CONFIG, resultado)

    except Exception as exc:
        resultado.avisos_leitura.append(f"Erro inesperado no servidor: {exc}")

    return JSONResponse(content=_serializar(resultado))


# ── Endpoint principal da Sprint 4 (Análise por Número) ──────────────────────
@app.post("/analisar-pedido")
async def endpoint_analisar_pedido(
    request: Request,
    numero_pedido: str = Form(...),
):
    """
    Novo fluxo da Sprint 4: recebe o número do pedido e resolve tudo via API.
    Protegido por Autenticação do Usuário e Rate Limiting.
    """
    # 0. Verificação de Autenticação do Usuário
    user = obter_usuario_logado(request)
    if not user:
        return JSONResponse(status_code=401, content={"erros_entrada": [{"campo": "auth", "mensagem": "Sessão expirada ou não autenticada. Faça login novamente."}]})

    # 1. Rate Limiting por IP para proteger a integração do ERP
    ip_cliente = _obter_ip_cliente(request)
    permitido, msg_rate = verificar_rate_limit(ip_cliente, limite_por_minuto=30)
    if not permitido:
        return JSONResponse(
            status_code=429,
            content={"erros_entrada": [{"campo": "seguranca", "mensagem": msg_rate}]}
        )

    # 2. Sanitização do número do pedido
    numero_limpo = str(numero_pedido).strip()
    if not numero_limpo.isdigit():
        return JSONResponse(
            status_code=400,
            content={"erros_entrada": [{"campo": "numero_pedido", "mensagem": "Número do pedido inválido. Digite apenas dígitos numéricos."}]}
        )

    try:
        resultado = analisar_pedido_por_numero(numero_limpo, CONFIG)
    except Exception as exc:
        hoje = date.today()
        resultado = ResultadoAnalise(timestamp=hoje.isoformat(), data_analise=hoje)
        resultado.avisos_leitura.append(f"Erro inesperado no servidor: {exc}")

    return JSONResponse(content=_serializar(resultado))


# ── Rotas do Painel Administrativo de Gestão de Usuários ─────────────────────
@app.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    """Serve a página administrativa de gestão de usuários apenas para administradores."""
    user = obter_usuario_logado(request)
    if not user:
        return RedirectResponse(url="/login?next=/admin", status_code=303)
    if user.get("role") != "admin":
        return RedirectResponse(url="/", status_code=303)

    admin_html = BASE_DIR / "ui" / "admin.html"
    return HTMLResponse(content=admin_html.read_text(encoding="utf-8"))


@app.get("/api/admin/users")
async def api_admin_list_users(request: Request):
    """Lista todos os usuários cadastrados no banco de dados."""
    user = obter_usuario_logado(request)
    if not user or user.get("role") != "admin":
        return JSONResponse(status_code=403, content={"ok": False, "mensagem": "Acesso negado."})
    return JSONResponse(content={"ok": True, "usuarios": listar_usuarios()})


@app.post("/api/admin/users")
async def api_admin_create_user(
    request: Request,
    name: str = Form(...),
    username: str = Form(...),
    email: str = Form(default=""),
    password: str = Form(...),
    role: str = Form(default="operador"),
):
    """Cadastra um novo usuário."""
    user = obter_usuario_logado(request)
    if not user or user.get("role") != "admin":
        return JSONResponse(status_code=403, content={"ok": False, "mensagem": "Acesso negado."})

    ok, msg = criar_usuario(username, name, email, password, role)
    return JSONResponse(content={"ok": ok, "mensagem": msg})


@app.put("/api/admin/users/{user_id}")
async def api_admin_update_user(
    user_id: int,
    request: Request,
    name: str = Form(...),
    email: str = Form(default=""),
    role: str = Form(default="operador"),
):
    """Atualiza dados cadastrais de um usuário."""
    user = obter_usuario_logado(request)
    if not user or user.get("role") != "admin":
        return JSONResponse(status_code=403, content={"ok": False, "mensagem": "Acesso negado."})

    ok, msg = atualizar_usuario(user_id, name, email, role)
    return JSONResponse(content={"ok": ok, "mensagem": msg})


@app.post("/api/admin/users/{user_id}/reset-password")
async def api_admin_reset_password(
    user_id: int,
    request: Request,
    password: str = Form(...),
):
    """Redefine a senha de um usuário."""
    user = obter_usuario_logado(request)
    if not user or user.get("role") != "admin":
        return JSONResponse(status_code=403, content={"ok": False, "mensagem": "Acesso negado."})

    ok, msg = resetar_senha(user_id, password)
    return JSONResponse(content={"ok": ok, "mensagem": msg})


@app.post("/api/admin/users/{user_id}/toggle-status")
async def api_admin_toggle_status(user_id: int, request: Request):
    """Ativa ou desativa um usuário."""
    user = obter_usuario_logado(request)
    if not user or user.get("role") != "admin":
        return JSONResponse(status_code=403, content={"ok": False, "mensagem": "Acesso negado."})

    ok, msg = alternar_status_usuario(user_id)
    return JSONResponse(content={"ok": ok, "mensagem": msg})


@app.delete("/api/admin/users/{user_id}")
async def api_admin_delete_user(user_id: int, request: Request):
    """Exclui permanentemente um usuário."""
    user = obter_usuario_logado(request)
    if not user or user.get("role") != "admin":
        return JSONResponse(status_code=403, content={"ok": False, "mensagem": "Acesso negado."})

    ok, msg = excluir_usuario(user_id)
    return JSONResponse(content={"ok": ok, "mensagem": msg})


@app.get("/api/admin/calendario")
async def api_admin_get_calendario(request: Request):
    """Retorna feriados e paradas programadas."""
    user = obter_usuario_logado(request)
    if not user or user.get("role") != "admin":
        return JSONResponse(status_code=403, content={"ok": False, "mensagem": "Acesso negado."})
    from engine.calendario import carregar_calendario
    cal = carregar_calendario(force_reload=True)
    feriados = [{"data": d.isoformat(), "descricao": desc} for d, desc in sorted(cal.feriados.items())]
    paradas = [
        {
            "inicio": p.inicio.isoformat(),
            "fim": p.fim.isoformat(),
            "descricao": p.descricao,
            "setores": p.setores,
        }
        for p in cal.paradas
    ]
    return JSONResponse(content={"ok": True, "feriados": feriados, "paradas": paradas})


@app.put("/api/admin/calendario")
async def api_admin_save_calendario(request: Request):
    """Atualiza feriados e paradas programadas no YAML."""
    user = obter_usuario_logado(request)
    if not user or user.get("role") != "admin":
        return JSONResponse(status_code=403, content={"ok": False, "mensagem": "Acesso negado."})
    try:
        dados = await request.json()
        from engine.calendario import salvar_calendario
        salvar_calendario(dados)
        return JSONResponse(content={"ok": True, "mensagem": "Calendário atualizado com sucesso."})
    except Exception as exc:
        return JSONResponse(status_code=400, content={"ok": False, "mensagem": f"Erro ao salvar calendário: {exc}"})


# ── Rotas do Copiloto Conversacional (Chat com IA) ──────────────────────────
CHAT_STREAM_TTL_SEGUNDOS = 120.0
_CHAT_STREAM_QUEUES: dict[str, dict] = {}
_CHAT_SESSOES_ATIVAS: set[str] = set()
_CHAT_LOCK = threading.Lock()


@app.get("/chat/modelos")
async def chat_listar_modelos(request: Request):
    """Retorna os modelos de produção configurados em config/regras.yaml para a UI."""
    user = obter_usuario_logado(request)
    if not user:
        return JSONResponse(
            status_code=401,
            content={"ok": False, "erro": "Sessão expirada ou não autenticada. Faça login novamente."},
        )
    modelo_padrao, modelos_prod = carregar_config_modelos(apenas_producao=True)
    lista = [
        {
            "id": m_id,
            "rotulo": m_cfg.get("rotulo", m_id),
            "aceita_effort": bool(m_cfg.get("aceita_effort", True)),
        }
        for m_id, m_cfg in modelos_prod.items()
    ]
    return JSONResponse(content={"ok": True, "modelo_padrao": modelo_padrao, "modelos": lista})


def _limpar_streams_expirados(agora: Optional[float] = None) -> int:
    """Remove filas de stream não abertas cujo TTL expirou."""
    t_agora = time.monotonic() if agora is None else agora
    expirados = []
    with _CHAT_LOCK:
        for sid, entry in _CHAT_STREAM_QUEUES.items():
            if not entry.get("aberto") and (t_agora - entry.get("criado_em", 0.0)) > CHAT_STREAM_TTL_SEGUNDOS:
                expirados.append(sid)
        for sid in expirados:
            _CHAT_STREAM_QUEUES.pop(sid, None)
    return len(expirados)


@app.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request):
    """Serve a interface do copiloto conversacional apenas para usuários autenticados."""
    user = obter_usuario_logado(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    chat_html = BASE_DIR / "ui" / "chat.html"
    if chat_html.exists():
        return HTMLResponse(content=chat_html.read_text(encoding="utf-8"))
    index_html = BASE_DIR / "ui" / "index.html"
    return HTMLResponse(content=index_html.read_text(encoding="utf-8"))


@app.post("/chat/mensagem")
async def chat_enviar_mensagem(request: Request):
    """
    Inicia o processamento de um turno de mensagem com o Copiloto via streaming SSE.
    Retorna o stream_id para ser consumido via GET /chat/stream/{stream_id}.
    """
    user = obter_usuario_logado(request)
    if not user:
        return JSONResponse(
            status_code=401,
            content={"ok": False, "erro": "Sessão expirada ou não autenticada. Faça login novamente."},
        )

    username = user["username"]
    ip_cliente = _obter_ip_cliente(request)

    permitido_ip, msg_rate_ip = verificar_rate_limit(f"chat:ip:{ip_cliente}", limite_por_minuto=30)
    if not permitido_ip:
        return JSONResponse(status_code=429, content={"ok": False, "erro": msg_rate_ip})

    permitido_user, msg_rate_user = verificar_rate_limit(f"chat:user:{username}", limite_por_minuto=20)
    if not permitido_user:
        return JSONResponse(status_code=429, content={"ok": False, "erro": msg_rate_user})

    try:
        dados = await request.json()
    except Exception:
        dados = {}

    mensagem = str(dados.get("mensagem", "")).strip()
    if not mensagem:
        return JSONResponse(status_code=400, content={"ok": False, "erro": "Mensagem não informada."})

    modelo_padrao, modelos_prod = carregar_config_modelos(apenas_producao=True)
    modelo = dados.get("modelo") or modelo_padrao
    if modelo not in modelos_prod:
        return JSONResponse(status_code=400, content={"ok": False, "erro": f"Modelo não permitido: {modelo}"})

    session_id_req = str(dados.get("session_id") or "").strip()
    if session_id_req:
        sessao = obter_sessao(session_id_req)
        if sessao is None or sessao.get("usuario") != username:
            return JSONResponse(status_code=404, content={"ok": False, "erro": "Sessão não encontrada."})
        session_id = session_id_req
    else:
        session_id = str(uuid.uuid4())
        obter_ou_criar_sessao(session_id, usuario=username)

    _limpar_streams_expirados()
    with _CHAT_LOCK:
        if session_id in _CHAT_SESSOES_ATIVAS:
            return JSONResponse(
                status_code=409,
                content={"ok": False, "erro": "Já existe um turno em andamento para esta sessão."},
            )
        _CHAT_SESSOES_ATIVAS.add(session_id)
        stream_id = str(uuid.uuid4())
        q = queue.Queue()
        _CHAT_STREAM_QUEUES[stream_id] = {
            "queue": q,
            "usuario": username,
            "criado_em": time.monotonic(),
            "aberto": False,
        }

    def _trabalhador():
        try:
            for evento in transmitir_turno_chat(
                session_id=session_id,
                mensagem_usuario=mensagem,
                usuario=username,
                modelo=modelo,
            ):
                q.put(evento)
        except Exception as exc:
            q.put({"tipo": "erro", "erro": str(exc)})
        finally:
            q.put({"tipo": "done"})
            with _CHAT_LOCK:
                _CHAT_SESSOES_ATIVAS.discard(session_id)

    threading.Thread(target=_trabalhador, daemon=True).start()
    return JSONResponse(content={"ok": True, "stream_id": stream_id, "session_id": session_id})


@app.get("/chat/stream/{stream_id}")
async def chat_stream_endpoint(request: Request, stream_id: str):
    """Endpoint de Server-Sent Events (SSE) que transmite a resposta do Copiloto em tempo real."""
    user = obter_usuario_logado(request)
    if not user:
        return JSONResponse(
            status_code=401,
            content={"ok": False, "erro": "Sessão expirada ou não autenticada. Faça login novamente."},
        )

    _limpar_streams_expirados()
    with _CHAT_LOCK:
        entry = _CHAT_STREAM_QUEUES.get(stream_id)
        if not entry or entry.get("usuario") != user["username"]:
            return JSONResponse(status_code=404, content={"ok": False, "erro": "Stream não encontrado ou já finalizado."})
        entry["aberto"] = True
        q = entry["queue"]

    def _event_generator():
        try:
            while True:
                try:
                    evento = q.get(timeout=95.0)
                except queue.Empty:
                    yield "event: erro\ndata: {\"tipo\":\"erro\",\"erro\":\"Tempo limite excedido aguardando resposta do modelo.\"}\n\n"
                    break

                if evento.get("tipo") == "done":
                    break

                tipo = evento.get("tipo", "message")
                payload = json.dumps(evento, ensure_ascii=False)
                yield f"event: {tipo}\ndata: {payload}\n\n"
        finally:
            with _CHAT_LOCK:
                _CHAT_STREAM_QUEUES.pop(stream_id, None)

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/chat/historico")
async def chat_obter_historico(request: Request, session_id: Optional[str] = None):
    """Retorna o histórico das últimas 40 mensagens de uma sessão."""
    user = obter_usuario_logado(request)
    if not user:
        return JSONResponse(
            status_code=401,
            content={"ok": False, "erro": "Sessão expirada ou não autenticada. Faça login novamente."},
        )
    s_id = str(session_id or "").strip()
    if not s_id:
        return JSONResponse(status_code=400, content={"ok": False, "erro": "session_id não informado."})
    sessao = obter_sessao(s_id)
    if sessao is None or sessao.get("usuario") != user["username"]:
        return JSONResponse(status_code=404, content={"ok": False, "erro": "Sessão não encontrada."})
    historico = obter_historico(s_id)
    return JSONResponse(content={"ok": True, "session_id": s_id, "mensagens": historico})


@app.post("/chat/limpar")
async def chat_limpar_historico(request: Request):
    """Limpa o histórico de uma sessão."""
    user = obter_usuario_logado(request)
    if not user:
        return JSONResponse(
            status_code=401,
            content={"ok": False, "erro": "Sessão expirada ou não autenticada. Faça login novamente."},
        )
    try:
        dados = await request.json()
    except Exception:
        dados = {}
    s_id = str(dados.get("session_id") or "").strip()
    if not s_id:
        return JSONResponse(status_code=400, content={"ok": False, "erro": "session_id não informado."})
    sessao = obter_sessao(s_id)
    if sessao is None or sessao.get("usuario") != user["username"]:
        return JSONResponse(status_code=404, content={"ok": False, "erro": "Sessão não encontrada."})
    limpar_historico(s_id)
    return JSONResponse(content={"ok": True, "mensagem": "Histórico limpo com sucesso."})


@app.get("/api/admin/chat-uso")
async def api_admin_chat_uso(request: Request):
    """Retorna os dados consolidados de consumo de tokens e custos diários do Copiloto."""
    user = obter_usuario_logado(request)
    if not user:
        return JSONResponse(status_code=401, content={"ok": False, "mensagem": "Não autenticado."})
    if user.get("role") != "admin":
        return JSONResponse(status_code=403, content={"ok": False, "mensagem": "Acesso negado."})
    uso = obter_relatorio_uso()
    return JSONResponse(content={"ok": True, "uso": uso})


# ── Endpoint de demonstração com fixtures locais ─────────────────────────────
@app.get("/analisar-demo")
async def endpoint_analisar_demo():
    """
    Roda a análise usando as fixtures PDF locais da pasta tests/fixtures/.
    Evita a necessidade de fazer upload manual durante testes e demos rápidas.
    """
    resultado = ResultadoAnalise(
        timestamp=date.today().isoformat(),
        data_analise=date.today(),
    )

    path_ped = BASE_DIR / "tests" / "fixtures" / "pedidos.pdf"
    path_mrp = BASE_DIR / "tests" / "fixtures" / "mrp.pdf"
    path_cap = BASE_DIR / "tests" / "fixtures" / "capacidade.pdf"

    if not (path_ped.exists() and path_mrp.exists() and path_cap.exists()):
        resultado.erros_entrada.append({
            "campo": "sistema",
            "mensagem": "Arquivos de teste (fixtures) não localizados na pasta tests/fixtures/ do servidor."
        })
        return JSONResponse(content=_serializar(resultado))

    try:
        bytes_pedido = path_ped.read_bytes()
        bytes_mrp = path_mrp.read_bytes()
        bytes_cap = path_cap.read_bytes()

        pedidos_parsed = parse_pedido(bytes_pedido)
        mrp_parsed = parse_mrp(bytes_mrp)
        cap_parsed = parse_capacidade(bytes_cap)

        # Sanidade
        if not pedidos_parsed:
            resultado.erros_entrada.append({"campo": "pedido", "mensagem": "Nenhum pedido extraído do PDF de teste."})
            return JSONResponse(content=_serializar(resultado))
        if not mrp_parsed:
            resultado.erros_entrada.append({"campo": "mrp", "mensagem": "Nenhum insumo extraído do PDF de teste."})
            return JSONResponse(content=_serializar(resultado))
        if not cap_parsed.periodos:
            resultado.erros_entrada.append({"campo": "capacidade", "mensagem": "Nenhuma semana extraída do PDF de teste."})
            return JSONResponse(content=_serializar(resultado))

        # Avisos de leitura do MRP
        for bloco in mrp_parsed:
            if not bloco.parse_ok:
                resultado.avisos_leitura.append(
                    f"⚠️ Bloco MRP {bloco.cod_insumo} ({bloco.descricao}): "
                    + "; ".join(bloco.avisos_reconciliacao)
                )

        # Analisar
        resultado = analisar(pedidos_parsed, mrp_parsed, cap_parsed, date.today(), CONFIG, resultado)

    except Exception as exc:
        resultado.avisos_leitura.append(f"Erro inesperado na análise de demonstração: {exc}")

    return JSONResponse(content=_serializar(resultado))


# ── Helpers ──────────────────────────────────────────────────────────────────

def _msg_erro_tipo(ident: Identificacao, campo: str) -> str:
    """Gera mensagem amigável de erro de tipo de PDF."""
    tipo_esperado_map = {
        "pedido": TipoPDF.PEDIDO,
        "mrp": TipoPDF.MRP,
        "capacidade": TipoPDF.CAPACIDADE,
    }
    nome_esperado_map = {
        "pedido": "Emissão de Pedido - Vendas",
        "mrp": "Relatório de Consumos - Detalhado",
        "capacidade": "Resumo por Período (Capacidade)",
    }
    tipo_esperado = tipo_esperado_map.get(campo.lower(), "")
    nome_esperado = nome_esperado_map.get(campo.lower(), tipo_esperado)

    if ident.tipo == TipoPDF.NAO_PDF or ident.tipo == TipoPDF.PDF_VAZIO:
        if ident.mensagem and "exporte" in ident.mensagem.lower():
            return ident.mensagem
        return (
            "Este arquivo não é um PDF válido ou está vazio. "
            "Exporte novamente do Excia em formato PDF."
        )

    if ident.tipo in (TipoPDF.PEDIDO, TipoPDF.MRP, TipoPDF.CAPACIDADE):
        nome_detectado = TipoPDF.NOMES_AMIGAVEIS.get(ident.tipo, ident.tipo)
        campo_correto = TipoPDF.CAMPOS_CORRETOS.get(ident.tipo, ident.tipo)
        return (
            f"O arquivo enviado no campo '{campo}' parece ser o relatório "
            f"'{nome_detectado}' do Excia. "
            f"Coloque-o no campo '{campo_correto}' e envie aqui o relatório '{nome_esperado}'."
        )

    return (
        f"Não reconhecemos este arquivo como o relatório '{nome_esperado}' esperado. "
        f"Confira se você exportou o relatório correto do Excia."
    )


def _serializar(obj) -> dict:
    """Serializa ResultadoAnalise (dataclasses com dates) para dict JSON-compatível."""
    import dataclasses

    def _conv(o):
        if dataclasses.is_dataclass(o) and not isinstance(o, type):
            return {k: _conv(v) for k, v in dataclasses.asdict(o).items()}
        if isinstance(o, date):
            return o.isoformat()
        if isinstance(o, list):
            return [_conv(i) for i in o]
        if isinstance(o, dict):
            return {k: _conv(v) for k, v in o.items()}
        return o

    return _conv(obj)


# ── Entrypoint ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 60)
    print("  Copiloto PCP — Papinha Baby")
    print("  Acesse: http://localhost:8000")
    print("  Ctrl+C para encerrar")
    print("=" * 60)
    uvicorn.run(
        "app:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        proxy_headers=True,
        forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
