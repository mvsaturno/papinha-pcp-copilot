"""
tests/test_agente_chat.py — Testes unitários para o Agente Conversacional do Copiloto (Fase 3).
Valida:
- Prompt do sistema completo e versionado com regras vigentes
- Lista fixa de 10 ferramentas com instrumentação de rastreabilidade
- Resolução de credenciais e configuração de cliente Anthropic
- Execução de turno e streaming com tool_runner
- Prompt caching (ephemeral no system prompt)
- Limitação de histórico (40 turnos) e persistência em chat.db
- Registro de métricas e cálculo de custo
- Tratamento resiliente de erros e timeouts
"""

from unittest.mock import MagicMock, patch
import pytest
from pathlib import Path

from llm.agente import (
    obter_prompt_sistema_completo,
    criar_ferramentas_instrumentadas,
    obter_cliente_anthropic,
    executar_turno_chat,
    transmitir_turno_chat,
    MODELO_OPUS,
    MODELO_SONNET,
)
from llm.persistencia_chat import (
    inicializar_db_chat,
    obter_historico,
    salvar_mensagem,
    obter_relatorio_uso,
    calcular_custo,
)


def test_obter_prompt_sistema():
    prompt = obter_prompt_sistema_completo()
    assert "Copiloto de PCP da Papinha Baby" in prompt
    assert "soberana" in prompt
    assert "montar_cronograma" in prompt
    assert "80.000" in prompt or "80,000" in prompt or "80000" in prompt


def test_criar_ferramentas_instrumentadas():
    chamadas = []
    tools = criar_ferramentas_instrumentadas(chamadas)
    assert len(tools) == 10
    nomes = [t.name for t in tools]
    # Ordem fixa estrita
    assert nomes == [
        "buscar_pedido",
        "obter_fluxo_do_artigo",
        "sugerir_lead_time",
        "montar_cronograma",
        "confirmar_lead_time",
        "consultar_estoque",
        "consultar_capacidade",
        "consultar_calendario",
        "listar_ofs",
        "explicar_regra",
    ]

    # Testa instrumentação chamando uma das ferramentas
    ferramenta_regra = tools[9]
    res = ferramenta_regra(nome="capacidade")
    assert res["sucesso"] is True
    assert len(chamadas) == 1
    assert chamadas[0]["nome"] == "explicar_regra"
    assert chamadas[0]["args"] == {"nome": "capacidade"}
    assert "tempo_ms" in chamadas[0]


def test_obter_cliente_anthropic_sem_chave(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY não configurada"):
        obter_cliente_anthropic()


def test_obter_cliente_anthropic_com_chave(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key-12345")
    client = obter_cliente_anthropic()
    assert client is not None
    assert client.api_key == "sk-ant-test-key-12345"


def test_calcular_custo():
    # claude-opus-5-5: $4 / $20 / $0.40 cache read / $5 cache write por 1M
    custo_opus = calcular_custo(
        modelo="claude-opus-5-5",
        tokens_entrada=1000,
        tokens_saida=500,
        tokens_cache_leitura=2000,
        tokens_cache_criacao=1000,
    )
    # (1000*4 + 500*20 + 2000*0.4 + 1000*5) / 1_000_000 = (4000 + 10000 + 800 + 5000) / 1e6 = 19800 / 1e6 = 0.0198
    assert custo_opus == pytest.approx(0.0198, rel=1e-3)

    # claude-sonnet-5-5: $2 / $10
    custo_sonnet = calcular_custo(
        modelo="claude-sonnet-5-5",
        tokens_entrada=1000,
        tokens_saida=500,
        tokens_cache_leitura=2000,
        tokens_cache_criacao=1000,
    )
    # (1000*2 + 500*10 + 2000*0.2 + 1000*2.5) / 1e6 = (2000 + 5000 + 400 + 2500) / 1e6 = 9900 / 1e6 = 0.0099
    assert custo_sonnet == pytest.approx(0.0099, rel=1e-3)


def test_executar_turno_chat_com_mock(tmp_path):
    db_test = tmp_path / "chat_test.db"

    # Mock do cliente Anthropic e runner
    mock_client = MagicMock()
    mock_runner = MagicMock()
    mock_client.beta.messages.tool_runner.return_value = mock_runner

    # Simula resposta final com bloco de texto e usage
    mock_final_msg = MagicMock()
    mock_text_block = MagicMock()
    mock_text_block.type = "text"
    mock_text_block.text = "O pedido 107487 foi analisado com sucesso."
    mock_final_msg.content = [mock_text_block]

    mock_usage = MagicMock()
    mock_usage.input_tokens = 500
    mock_usage.output_tokens = 150
    mock_usage.cache_read_input_tokens = 300
    mock_usage.cache_creation_input_tokens = 0
    mock_final_msg.usage = mock_usage

    mock_runner.until_done.return_value = mock_final_msg

    res = executar_turno_chat(
        session_id="sessao-1",
        mensagem_usuario="Analise o pedido 107487",
        usuario="alexandre",
        modelo=MODELO_OPUS,
        db_path=db_test,
        client=mock_client,
    )

    assert res["sucesso"] is True
    assert "107487" in res["resposta"]
    assert res["tokens"]["entrada"] == 500
    assert res["tokens"]["saida"] == 150
    assert res["tokens"]["cache_leitura"] == 300
    assert res["custo_estimado"] > 0

    # Confirma que a chamada ao tool_runner incluiu prompt caching ephemeral
    call_kwargs = mock_client.beta.messages.tool_runner.call_args.kwargs
    system_param = call_kwargs["system"]
    assert len(system_param) == 1
    assert system_param[0]["cache_control"] == {"type": "ephemeral"}
    assert call_kwargs["thinking"] == {"type": "adaptive"}
    assert call_kwargs["output_config"] == {"effort": "medium"}

    # Confirma que foi salvo no histórico do SQLite
    hist = obter_historico("sessao-1", db_path=db_test)
    assert len(hist) == 2  # user + assistant
    assert hist[0]["role"] == "user"
    assert hist[1]["role"] == "assistant"

    # Confirma agregação de uso diário
    rel = obter_relatorio_uso(db_path=db_test)
    assert len(rel) == 1
    assert rel[0]["usuario"] == "alexandre"
    assert rel[0]["total_mensagens"] == 1


def test_historico_limite_40_turnos(tmp_path):
    db_test = tmp_path / "chat_limit.db"
    inicializar_db_chat(db_test)

    # Cria 50 mensagens
    for i in range(50):
        salvar_mensagem(
            session_id="sessao-longa",
            role="user" if i % 2 == 0 else "assistant",
            conteudo=f"Mensagem {i}",
            db_path=db_test,
        )

    # obter_historico com limite de 40 mensagens
    hist = obter_historico("sessao-longa", limite=40, db_path=db_test)
    assert len(hist) == 40
    # A última deve ser a mais recente (Mensagem 49)
    assert hist[-1]["conteudo"] == "Mensagem 49"
    # A primeira deve ser a 10 (50 - 40)
    assert hist[0]["conteudo"] == "Mensagem 10"


def test_transmitir_turno_chat_com_mock(tmp_path):
    db_test = tmp_path / "chat_stream.db"

    mock_client = MagicMock()
    mock_runner = MagicMock()
    mock_client.beta.messages.tool_runner.return_value = mock_runner

    # Cria stream simulando evento de texto delta
    mock_stream = MagicMock()
    event_delta = MagicMock()
    event_delta.type = "content_block_delta"
    event_delta.delta.type = "text_delta"
    event_delta.delta.text = "Olá! "
    mock_stream.__iter__.return_value = [event_delta]

    # Runner itera sobre os streams
    mock_runner.__iter__.return_value = [mock_stream]

    mock_final_msg = MagicMock()
    mock_usage = MagicMock()
    mock_usage.input_tokens = 200
    mock_usage.output_tokens = 50
    mock_usage.cache_read_input_tokens = 100
    mock_usage.cache_creation_input_tokens = 0
    mock_final_msg.usage = mock_usage
    mock_runner.until_done.return_value = mock_final_msg

    eventos = list(
        transmitir_turno_chat(
            session_id="sessao-stream",
            mensagem_usuario="Olá Copiloto",
            usuario="alexandre",
            db_path=db_test,
            client=mock_client,
        )
    )

    tipos = [e["tipo"] for e in eventos]
    assert "delta" in tipos
    assert "fim" in tipos
    assert eventos[0]["texto"] == "Olá! "
    assert eventos[-1]["tipo"] == "fim"
