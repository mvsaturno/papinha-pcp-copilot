"""
tests/test_chat_endpoints.py — Testes dos endpoints HTTP do Copiloto Conversacional em app.py (Fase 4).
Valida:
- GET /chat
- POST /chat/mensagem e GET /chat/stream/{stream_id}
- GET /chat/historico
- POST /chat/limpar
- GET /api/admin/chat-uso
"""

import json
from unittest.mock import patch, MagicMock
import pytest
from fastapi.testclient import TestClient

from app import app


@pytest.fixture
def client():
    return TestClient(app)


def test_get_chat_page(client):
    res = client.get("/chat")
    assert res.status_code == 200
    assert "Copiloto Conversacional" in res.text


def test_post_chat_mensagem_sem_texto(client):
    res = client.post("/chat/mensagem", json={"session_id": "test-1", "mensagem": ""})
    assert res.status_code == 400
    assert "não informada" in res.json()["erro"]


def test_chat_fluxo_mensagem_e_stream(client):
    # Simula o gerador de streaming em transmitir_turno_chat
    mock_eventos = [
        {"tipo": "delta", "texto": "Olá analista! "},
        {"tipo": "delta", "texto": "Pedido verificado."},
        {
            "tipo": "fim",
            "resposta_completa": "Olá analista! Pedido verificado.",
            "ferramentas": [{"nome": "buscar_pedido", "args": {"numero": "107487"}, "resultado": {}, "tempo_ms": 50}],
            "tokens": {"entrada": 100, "saida": 20, "cache_leitura": 50},
            "custo_estimado": 0.001,
            "latencia_ms": 350,
            "pedido_ativo": "107487",
            "modelo": "claude-opus-5-5",
        },
    ]

    with patch("app.transmitir_turno_chat", return_value=iter(mock_eventos)):
        res = client.post(
            "/chat/mensagem",
            json={"session_id": "sessao-teste-stream", "mensagem": "Oi Copiloto"},
        )
        assert res.status_code == 200
        dados = res.json()
        assert dados["ok"] is True
        stream_id = dados["stream_id"]
        assert stream_id

        # Consome o stream SSE
        res_stream = client.get(f"/chat/stream/{stream_id}")
        assert res_stream.status_code == 200
        assert "text/event-stream" in res_stream.headers["content-type"]
        conteudo_stream = res_stream.text
        assert "event: delta" in conteudo_stream
        assert "Olá analista!" in conteudo_stream
        assert "event: fim" in conteudo_stream


def test_chat_historico_e_limpar(client, tmp_path):
    # Salva uma mensagem no historico via DB de teste
    db_test = tmp_path / "chat_endp.db"
    with patch("app.obter_historico") as mock_hist, \
         patch("app.limpar_historico") as mock_limp:

        mock_hist.return_value = [{"role": "user", "conteudo": "Msg teste"}]

        res_h = client.get("/chat/historico?session_id=sessao-h")
        assert res_h.status_code == 200
        assert res_h.json()["ok"] is True
        assert len(res_h.json()["mensagens"]) == 1

        res_l = client.post("/chat/limpar", json={"session_id": "sessao-h"})
        assert res_l.status_code == 200
        assert res_l.json()["ok"] is True
        mock_limp.assert_called_once_with("sessao-h")


def test_api_admin_chat_uso(client):
    with patch("app.obter_relatorio_uso") as mock_rel:
        mock_rel.return_value = [
            {"data": "2026-10-13", "usuario": "alexandre", "modelo": "claude-opus-5-5", "total_mensagens": 10, "custo_estimado": 0.05}
        ]
        res = client.get("/api/admin/chat-uso")
        assert res.status_code == 200
        assert res.json()["ok"] is True
        assert len(res.json()["uso"]) == 1
        assert res.json()["uso"][0]["usuario"] == "alexandre"
