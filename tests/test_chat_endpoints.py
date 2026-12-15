"""
tests/test_chat_endpoints.py — Testes dos endpoints HTTP do Copiloto Conversacional em app.py.
Valida autenticação, autorização, isolamento de sessões, allowlist de modelos,
rate limit, concorrência por sessão e expiração de streams.
"""

import queue
import threading
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import app as app_module
from api import user_service
from api.security import _RATE_LIMIT_BUCKET
from api.user_service import criar_usuario, gerar_token_sessao, init_db, listar_usuarios
from llm import persistencia_chat


@pytest.fixture
def env_chat(tmp_path, monkeypatch):
    db_chat = tmp_path / "chat_test.db"
    db_users = tmp_path / "users_test.db"
    monkeypatch.setattr(persistencia_chat, "DEFAULT_CHAT_DB_PATH", db_chat)
    monkeypatch.setattr(user_service, "DB_PATH", db_users)
    init_db()

    criar_usuario("alexandre", "Alexandre", "alexandre@papinha.com", "Senha123!", role="admin")
    criar_usuario("joao", "Joao", "joao@papinha.com", "Senha123!", role="operador")
    criar_usuario("usuario_a", "Usuario A", "a@papinha.com", "Senha123!", role="operador")
    criar_usuario("usuario_b", "Usuario B", "b@papinha.com", "Senha123!", role="operador")

    usuarios = {u["username"]: u for u in listar_usuarios()}

    _RATE_LIMIT_BUCKET.clear()
    with app_module._CHAT_LOCK:
        app_module._CHAT_STREAM_QUEUES.clear()
        app_module._CHAT_SESSOES_ATIVAS.clear()

    return TestClient(app_module.app), usuarios


def _auth_headers(usuarios: dict, username: str) -> dict:
    u = usuarios[username]
    token = gerar_token_sessao(u["id"], u["username"], u["role"])
    return {"Cookie": f"session_token={token}"}


def test_rotas_sem_cookie_negadas(env_chat):
    client, _ = env_chat
    res_page = client.get("/chat", follow_redirects=False)
    assert res_page.status_code == 303
    assert "/login" in res_page.headers["location"]

    res_msg = client.post("/chat/mensagem", json={"mensagem": "oi"})
    assert res_msg.status_code == 401

    res_stream = client.get("/chat/stream/stream-inexistente")
    assert res_stream.status_code == 401

    res_hist = client.get("/chat/historico?session_id=abc")
    assert res_hist.status_code == 401

    res_limp = client.post("/chat/limpar", json={"session_id": "abc"})
    assert res_limp.status_code == 401

    res_uso = client.get("/api/admin/chat-uso")
    assert res_uso.status_code == 401


def test_api_admin_chat_uso_exige_admin(env_chat):
    client, usuarios = env_chat
    res_user = client.get("/api/admin/chat-uso", headers=_auth_headers(usuarios, "joao"))
    assert res_user.status_code == 403

    with patch("app.obter_relatorio_uso", autospec=True) as mock_rel:
        mock_rel.return_value = [
            {
                "data": "2026-10-13",
                "usuario": "alexandre",
                "modelo": "claude-opus-5-5",
                "total_mensagens": 10,
                "custo_estimado": 0.05,
            }
        ]
        res_admin = client.get("/api/admin/chat-uso", headers=_auth_headers(usuarios, "alexandre"))
        assert res_admin.status_code == 200
        assert res_admin.json()["ok"] is True
        assert len(res_admin.json()["uso"]) == 1
        assert res_admin.json()["uso"][0]["usuario"] == "alexandre"


def test_get_chat_page_autenticado(env_chat):
    client, usuarios = env_chat
    res = client.get("/chat", headers=_auth_headers(usuarios, "alexandre"))
    assert res.status_code == 200
    assert "Copiloto Conversacional" in res.text


def test_post_chat_mensagem_sem_texto(env_chat):
    client, usuarios = env_chat
    res = client.post(
        "/chat/mensagem",
        json={"mensagem": ""},
        headers=_auth_headers(usuarios, "alexandre"),
    )
    assert res.status_code == 400
    assert "não informada" in res.json()["erro"]


def test_modelo_fora_da_lista_retorna_400(env_chat):
    client, usuarios = env_chat
    res = client.post(
        "/chat/mensagem",
        json={"mensagem": "Oi", "modelo": "gpt-4o"},
        headers=_auth_headers(usuarios, "alexandre"),
    )
    assert res.status_code == 400
    assert "Modelo não permitido" in res.json()["erro"]


def test_modelos_endpoint_e_modelo_nao_producao_recusado(env_chat, monkeypatch):
    client, usuarios = env_chat
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test")
    monkeypatch.setenv("KIE_API_KEY", "kie-test")

    # Sem login -> 401
    assert client.get("/chat/modelos").status_code == 401

    # Com login -> só modelos producao: true
    headers = _auth_headers(usuarios, "alexandre")
    res_m = client.get("/chat/modelos", headers=headers)
    assert res_m.status_code == 200
    dados = res_m.json()
    assert dados["modelo_padrao"] == "claude-haiku-5-5"
    ids = [m["id"] for m in dados["modelos"]]
    assert "claude-haiku-5-5" in ids
    assert "deepseek-flash" not in ids
    assert "claude-haiku-5-5-kie" not in ids

    # Modelo producao: false recusado nas rotas /chat (400)
    res_ds = client.post(
        "/chat/mensagem",
        json={"mensagem": "Oi", "modelo": "deepseek-flash"},
        headers=headers,
    )
    assert res_ds.status_code == 400
    res_kie = client.post(
        "/chat/mensagem",
        json={"mensagem": "Oi", "modelo": "claude-haiku-5-5-kie"},
        headers=headers,
    )
    assert res_kie.status_code == 400


def test_chat_fluxo_mensagem_e_stream_gera_session_id_no_servidor(env_chat):
    client, usuarios = env_chat
    headers = _auth_headers(usuarios, "alexandre")
    mock_eventos = [
        {"tipo": "delta", "texto": "Olá analista! "},
        {"tipo": "delta", "texto": "Pedido verificado."},
        {
            "tipo": "fim",
            "resposta_completa": "Olá analista! Pedido verificado.",
            "ferramentas": [
                {"nome": "buscar_pedido", "args": {"numero": "107487"}, "resultado": {}, "tempo_ms": 50}
            ],
            "tokens": {"entrada": 100, "saida": 20, "cache_leitura": 50},
            "custo_estimado": 0.001,
            "latencia_ms": 350,
            "pedido_ativo": "107487",
            "modelo": "claude-sonnet-5-5",
        },
    ]

    with patch("app.transmitir_turno_chat", autospec=True, return_value=iter(mock_eventos)):
        res = client.post(
            "/chat/mensagem",
            json={"mensagem": "Oi Copiloto", "modelo": "claude-sonnet-5-5"},
            headers=headers,
        )
        assert res.status_code == 200
        dados = res.json()
        assert dados["ok"] is True
        assert dados["session_id"]
        assert dados["stream_id"]

        res_stream = client.get(f"/chat/stream/{dados['stream_id']}", headers=headers)
        assert res_stream.status_code == 200
        assert "text/event-stream" in res_stream.headers["content-type"]
        conteudo_stream = res_stream.text
        assert "event: delta" in conteudo_stream
        assert "Olá analista!" in conteudo_stream
        assert "event: fim" in conteudo_stream


def test_isolamento_sessao_entre_usuarios(env_chat):
    client, usuarios = env_chat
    headers_a = _auth_headers(usuarios, "usuario_a")
    headers_b = _auth_headers(usuarios, "usuario_b")

    with patch("app.transmitir_turno_chat", autospec=True, return_value=iter([{"tipo": "fim"}])):
        res_a = client.post("/chat/mensagem", json={"mensagem": "Oi"}, headers=headers_a)
        assert res_a.status_code == 200
        session_a = res_a.json()["session_id"]
        stream_a = res_a.json()["stream_id"]

    # Usuário B não pode abrir stream, ler histórico, enviar mensagem nem limpar sessão de A
    assert client.get(f"/chat/stream/{stream_a}", headers=headers_b).status_code == 404
    assert client.get(f"/chat/historico?session_id={session_a}", headers=headers_b).status_code == 404
    assert (
        client.post(
            "/chat/mensagem",
            json={"session_id": session_a, "mensagem": "Invadir"},
            headers=headers_b,
        ).status_code
        == 404
    )
    assert (
        client.post("/chat/limpar", json={"session_id": session_a}, headers=headers_b).status_code
        == 404
    )

    # Usuário A lê e limpa sua própria sessão normalmente
    with patch("app.obter_historico", autospec=True, return_value=[{"role": "user", "conteudo": "Oi"}]):
        res_h = client.get(f"/chat/historico?session_id={session_a}", headers=headers_a)
        assert res_h.status_code == 200
        assert len(res_h.json()["mensagens"]) == 1

    res_l = client.post("/chat/limpar", json={"session_id": session_a}, headers=headers_a)
    assert res_l.status_code == 200
    assert res_l.json()["ok"] is True


def test_rate_limit_por_usuario_e_concorrencia_sessao(env_chat):
    client, usuarios = env_chat
    headers = _auth_headers(usuarios, "alexandre")
    sessao = persistencia_chat.obter_ou_criar_sessao("sessao-conc", usuario="alexandre")

    # Simula turno em andamento para a sessão
    evento_libera = threading.Event()

    def _gerador_lento(**kwargs):
        evento_libera.wait(timeout=2.0)
        yield {"tipo": "fim"}

    with patch("app.transmitir_turno_chat", autospec=True, side_effect=_gerador_lento):
        res1 = client.post(
            "/chat/mensagem",
            json={"session_id": sessao["session_id"], "mensagem": "Turno 1"},
            headers=headers,
        )
        assert res1.status_code == 200

        res2 = client.post(
            "/chat/mensagem",
            json={"session_id": sessao["session_id"], "mensagem": "Turno 2 simultâneo"},
            headers=headers,
        )
        assert res2.status_code == 409
        evento_libera.set()
        client.get(f"/chat/stream/{res1.json()['stream_id']}", headers=headers)

    # Rate limit por usuário (20/min)
    with patch("app.transmitir_turno_chat", autospec=True, side_effect=lambda **kw: iter([{"tipo": "fim"}])):
        for i in range(19):
            r = client.post(
                "/chat/mensagem",
                json={"session_id": sessao["session_id"], "mensagem": f"Msg {i}"},
                headers=headers,
            )
            if r.status_code == 429:
                break
        else:
            r_over = client.post(
                "/chat/mensagem",
                json={"session_id": sessao["session_id"], "mensagem": "Excedeu"},
                headers=headers,
            )
            assert r_over.status_code == 429


def test_limpeza_streams_expirados(env_chat):
    with app_module._CHAT_LOCK:
        app_module._CHAT_STREAM_QUEUES["stream-antigo"] = {
            "queue": queue.Queue(),
            "usuario": "alexandre",
            "criado_em": time.monotonic() - 300.0,
            "aberto": False,
        }
        app_module._CHAT_STREAM_QUEUES["stream-novo"] = {
            "queue": queue.Queue(),
            "usuario": "alexandre",
            "criado_em": time.monotonic(),
            "aberto": False,
        }

    removidos = app_module._limpar_streams_expirados()
    assert removidos == 1
    assert "stream-antigo" not in app_module._CHAT_STREAM_QUEUES
    assert "stream-novo" in app_module._CHAT_STREAM_QUEUES


def test_obter_ip_cliente_respeita_proxy_confiavel():
    class _Client:
        def __init__(self, host):
            self.host = host

    class _Req:
        def __init__(self, host, headers):
            self.client = _Client(host)
            self.headers = headers

    # Proxy confiável (127.0.0.1) -> ignora ponta esquerda forjada e usa o último IP adicionado pelo proxy
    req_nginx = _Req("127.0.0.1", {"x-forwarded-for": "9.9.9.9, 203.0.113.7"})
    assert app_module._obter_ip_cliente(req_nginx) == "203.0.113.7"

    # Proxy confiável com X-Real-IP definido pelo nginx ($remote_addr)
    req_real = _Req("127.0.0.1", {"x-real-ip": "203.0.113.8", "x-forwarded-for": "9.9.9.9, 203.0.113.7"})
    assert app_module._obter_ip_cliente(req_real) == "203.0.113.8"

    # Cliente direto não confiável -> ignora X-Forwarded-For
    req_direto = _Req("198.51.100.10", {"x-forwarded-for": "1.2.3.4"})
    assert app_module._obter_ip_cliente(req_direto) == "198.51.100.10"
