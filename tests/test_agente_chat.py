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
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY não configurada"):
        obter_cliente_anthropic()


def test_obter_cliente_anthropic_com_chave(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key-12345")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    client = obter_cliente_anthropic()
    assert client is not None
    assert client.api_key == "sk-ant-test-key-12345"


def test_calcular_custo():
    # claude-opus-5-5: $4 / $20 / $0.20 cache read / $5 cache write por 1M
    custo_opus = calcular_custo(
        modelo="claude-opus-5-5",
        tokens_entrada=1000,
        tokens_saida=500,
        tokens_cache_leitura=2000,
        tokens_cache_criacao=1000,
    )
    assert custo_opus == pytest.approx(0.0194, rel=1e-3)

    # claude-sonnet-5-5: $2 / $10 / $0.10 cache read / $2.50 cache write por 1M
    custo_sonnet = calcular_custo(
        modelo="claude-sonnet-5-5",
        tokens_entrada=1000,
        tokens_saida=500,
        tokens_cache_leitura=2000,
        tokens_cache_criacao=1000,
    )
    # (1000*2 + 500*10 + 2000*0.1 + 1000*2.5) / 1e6 = 9700 / 1e6 = 0.0097
    assert custo_sonnet == pytest.approx(0.0097, rel=1e-3)

    # claude-haiku-5-5 <= 100k: $0.10 / $0.50 / $0.01 cache read / $0.125 cache write
    custo_haiku_baixo = calcular_custo(
        modelo="claude-haiku-5-5",
        tokens_entrada=1000,
        tokens_saida=500,
        tokens_cache_leitura=2000,
        tokens_cache_criacao=1000,
    )
    assert custo_haiku_baixo == pytest.approx(0.000495, rel=1e-4)

    # claude-haiku-5-5 > 100k: $0.50 / $2.50 / $0.05 cache read / $0.625 cache write
    custo_haiku_alto = calcular_custo(
        modelo="claude-haiku-5-5",
        tokens_entrada=120_000,
        tokens_saida=1000,
        tokens_cache_leitura=0,
        tokens_cache_criacao=0,
    )
    assert custo_haiku_alto == pytest.approx(0.0625, rel=1e-4)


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
        modelo="claude-opus-5-5",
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
    assert call_kwargs["max_iterations"] == 10
    # Não duplica a mensagem do usuário
    assert call_kwargs["messages"] == [{"role": "user", "content": "Analise o pedido 107487"}]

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
    mock_stream.get_final_message.return_value = mock_final_msg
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


def test_historico_25_turnos_sempre_comeca_por_user(tmp_path):
    from llm.agente import _preparar_mensagens_sessao
    from llm.persistencia_chat import obter_ou_criar_sessao, salvar_mensagem

    db_test = tmp_path / "chat_25.db"
    obter_ou_criar_sessao("sessao-25", usuario="alexandre", db_path=db_test)
    # 1 mensagem inicial órfã + 25 turnos (50 mensagens) -> janela de 40 começa em "assistant"
    salvar_mensagem("sessao-25", "assistant", "Boas-vindas órfã", db_path=db_test)
    for i in range(25):
        salvar_mensagem("sessao-25", "user", f"Pergunta {i}", db_path=db_test)
        salvar_mensagem("sessao-25", "assistant", f"Resposta {i}", db_path=db_test)

    mensagens = _preparar_mensagens_sessao("sessao-25", "Turno 26", db_path=db_test)
    assert mensagens[0]["role"] == "user"
    assert mensagens[-1] == {"role": "user", "content": "Turno 26"}
    # Não duplica a mensagem do novo turno
    assert sum(1 for m in mensagens if m["content"] == "Turno 26") == 1


def test_soma_uso_todos_passos_com_httpx_mock_transport(tmp_path):
    import httpx2 as httpx
    import anthropic

    db_test = tmp_path / "chat_mock_http.db"
    chamadas_http = {"n": 0}

    def _sse_step1() -> bytes:
        eventos = [
            'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_1","type":"message","role":"assistant","model":"claude-opus-5-5","content":[],"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":100,"cache_creation_input_tokens":50,"cache_read_input_tokens":20,"output_tokens":1}}}\n\n',
            'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"toolu_1","name":"explicar_regra","input":{}}}\n\n',
            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"nome\\": \\"buffer\\"}"}}\n\n',
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n',
            'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"tool_use","stop_sequence":null},"usage":{"output_tokens":30}}\n\n',
            'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ]
        return "".join(eventos).encode("utf-8")

    def _sse_step2() -> bytes:
        eventos = [
            'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_2","type":"message","role":"assistant","model":"claude-opus-5-5","content":[],"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":200,"cache_creation_input_tokens":0,"cache_read_input_tokens":150,"output_tokens":1}}}\n\n',
            'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n',
            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Buffer é 5%."}}\n\n',
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n',
            'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn","stop_sequence":null},"usage":{"output_tokens":45}}\n\n',
            'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ]
        return "".join(eventos).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        chamadas_http["n"] += 1
        body = _sse_step1() if chamadas_http["n"] == 1 else _sse_step2()
        return httpx.Response(
            status_code=200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )

    transport = httpx.MockTransport(handler)
    client = anthropic.Anthropic(
        api_key="sk-ant-test",
        http_client=httpx.Client(transport=transport),
    )

    res = executar_turno_chat(
        session_id="sessao-http-2step",
        mensagem_usuario="Qual é a regra do buffer?",
        usuario="alexandre",
        modelo="claude-opus-5-5",
        db_path=db_test,
        client=client,
    )

    assert chamadas_http["n"] == 2
    assert res["sucesso"] is True
    assert "Buffer" in res["resposta"]
    # Soma dos dois passos: in=100+200=300, out=30+45=75, cache_read=20+150=170, cache_create=50+0=50
    assert res["tokens"]["entrada"] == 300
    assert res["tokens"]["saida"] == 75
    assert res["tokens"]["cache_leitura"] == 170
    assert res["tokens"]["cache_criacao"] == 50
    custo_esperado = calcular_custo("claude-opus-5-5", 300, 75, 170, 50)
    assert res["custo_estimado"] == pytest.approx(custo_esperado, rel=1e-6)


def test_confirmar_lead_time_usa_usuario_sessao_e_valida_mensagem_origem(tmp_path):
    import inspect
    import sqlite3
    from llm.ferramentas import (
        confirmar_lead_time,
        definir_contexto_turno_chat,
        resetar_contexto_turno_chat,
    )

    # 1. Schema da ferramenta não expõe confirmado_por ao modelo
    sig = inspect.signature(confirmar_lead_time)
    assert "confirmado_por" not in sig.parameters

    db_lt = tmp_path / "lt_origem.sqlite"
    with patch("engine.persistencia_lead_time.DEFAULT_DB_PATH", db_lt):
        tok = definir_contexto_turno_chat(usuario="marcos.pcp", mensagem_usuario="Corte de 4 a 6 dias")
        try:
            # Valor fora da mensagem do turno deve ser rejeitado
            res_rejeitado = confirmar_lead_time("01463009", "CORTE", 10, 12)
            assert res_rejeitado["sucesso"] is False
            assert "não encontrados" in res_rejeitado["erro"]

            # Valor presente na mensagem do turno é gravado com usuario da sessão e mensagem_origem
            res_ok = confirmar_lead_time("01463009", "CORTE", 4, 6)
            assert res_ok["sucesso"] is True
            assert "confirmado_por" not in res_ok
        finally:
            resetar_contexto_turno_chat(tok)

        conn = sqlite3.connect(str(db_lt))
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT confirmado_por, mensagem_origem FROM lead_times_confirmados WHERE codigo_artigo='01463009' AND setor='CORTE'"
        ).fetchone()
        conn.close()
        assert row["confirmado_por"] == "marcos.pcp"
        assert row["mensagem_origem"] == "Corte de 4 a 6 dias"


def test_recusa_stop_reason_refusal_com_httpx_mock_transport(tmp_path, caplog):
    import logging
    import httpx2 as httpx
    import anthropic

    db_test = tmp_path / "chat_refusal.db"
    caplog.set_level(logging.WARNING)

    def _sse_refusal() -> bytes:
        eventos = [
            'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_ref","type":"message","role":"assistant","model":"claude-haiku-5-5","content":[],"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":50,"output_tokens":1}}}\n\n',
            'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n',
            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Internal refusal details"}}\n\n',
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n',
            'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"refusal","stop_details":{"type":"refusal","category":"cyber"},"stop_sequence":null},"usage":{"output_tokens":10}}\n\n',
            'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ]
        return "".join(eventos).encode("utf-8")

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse_refusal())
    )
    client = anthropic.Anthropic(api_key="sk-ant-test", http_client=httpx.Client(transport=transport))

    res = executar_turno_chat(
        session_id="sessao-refusal",
        mensagem_usuario="Teste de recusa",
        usuario="alexandre",
        modelo="claude-haiku-5-5",
        db_path=db_test,
        client=client,
    )

    assert res["sucesso"] is True
    assert res["recusa"] is True
    assert res["resposta"] == "Não consegui processar este pedido. Reformule a pergunta."
    assert "Internal" not in res["resposta"]
    assert "cyber" not in res["resposta"]
    assert "stop_reason=refusal" in caplog.text


def test_limite_iteracoes_com_httpx_mock_transport(tmp_path, monkeypatch, caplog):
    import logging
    import httpx2 as httpx
    import anthropic
    import llm.agente as agente_mod

    db_test = tmp_path / "chat_max_iter.db"
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(agente_mod, "_carregar_config_chat", lambda: (2, 90.0))

    def _sse_tool_use() -> bytes:
        eventos = [
            'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_tu","type":"message","role":"assistant","model":"claude-haiku-5-5","content":[],"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":50,"output_tokens":1}}}\n\n',
            'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"toolu_1","name":"explicar_regra","input":{}}}\n\n',
            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"nome\\": \\"buffer\\"}"}}\n\n',
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n',
            'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"tool_use","stop_sequence":null},"usage":{"output_tokens":15}}\n\n',
            'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ]
        return "".join(eventos).encode("utf-8")

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse_tool_use())
    )
    client = anthropic.Anthropic(api_key="sk-ant-test", http_client=httpx.Client(transport=transport))

    res = executar_turno_chat(
        session_id="sessao-max-iter",
        mensagem_usuario="Explique buffer",
        usuario="alexandre",
        modelo="claude-haiku-5-5",
        db_path=db_test,
        client=client,
    )

    assert res["sucesso"] is True
    assert res["limite_iteracoes_atingido"] is True
    assert res["resposta"] == "Atingi o limite de passos neste turno. Reformule ou divida o pedido."
    assert "Limite de iterações" in caplog.text


def test_base_url_chave_por_modelo_e_bloqueio_anthropic_base_url(monkeypatch):
    from llm.agente import obter_cliente_para_modelo

    # 1. ANTHROPIC_BASE_URL indevido (incluindo bypass por path) bloqueia modelo oficial de produção
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-oficial")
    for url_indevida in ("https://api.kie.ai/claude", "https://evil.example/api.anthropic.com"):
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url_indevida)
        with pytest.raises(ValueError, match="ANTHROPIC_BASE_URL"):
            obter_cliente_para_modelo("claude-haiku-5-5")

    # 2. ANTHROPIC_BASE_URL vazio ou exatamente https://api.anthropic.com é permitido
    for url_valida in ("", "https://api.anthropic.com"):
        if url_valida:
            monkeypatch.setenv("ANTHROPIC_BASE_URL", url_valida)
        else:
            monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
        cli_haiku, cfg_haiku = obter_cliente_para_modelo("claude-haiku-5-5")
        assert cli_haiku.api_key == "sk-ant-oficial"
        assert cfg_haiku["producao"] is True

    # 3. Modelos de teste respeitam base_url e key_prefix (KIE Bearer)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key-123")
    cli_ds, cfg_ds = obter_cliente_para_modelo("deepseek-flash")
    assert cli_ds.api_key == "ds-key-123"
    assert str(cli_ds.base_url).startswith("https://api.deepseek.com/anthropic")
    assert cfg_ds["producao"] is False

    monkeypatch.setenv("KIE_API_KEY", "kie-key-456")
    cli_kie, cfg_kie = obter_cliente_para_modelo("claude-haiku-5-5-kie")
    assert cli_kie.api_key == "Bearer kie-key-456"
    assert str(cli_kie.base_url).startswith("https://api.kie.ai/claude")
    assert cfg_kie["producao"] is False


def test_minimizacao_dados_cliente_nao_vaza_ao_modelo(tmp_path):
    from datetime import date
    import httpx2 as httpx
    import anthropic
    from engine.models import Pedido, LinhaPedido, CapacidadeSemanal
    from engine.contexto import ContextoPedido

    db_test = tmp_path / "chat_minimizacao.db"
    nome_cliente_unico = "CONFECCAO_SIGILOSA_XYZ_LTDA"
    ped_cliente_unico = "PED_CLI_SECRETO_999"

    linha = LinhaPedido(
        ordem="1",
        codigo="01463009",
        descricao="VESTIDO MEIA MALHA",
        cor="0001",
        desc_cor="ROSA",
        grade={"P": 100.0},
        qtde_total=100.0,
    )
    linha.fases_dinamicas = ["CORTE"]
    ped = Pedido(
        numero="107487",
        ped_cliente=ped_cliente_unico,
        emissao=date(2026, 9, 1),
        entrega=date(2026, 11, 20),
        cliente=nome_cliente_unico,
        colecao="VERAO",
        linhas=[linha],
        avisos_parsing=[f"Aviso para {nome_cliente_unico} ({ped_cliente_unico})"],
    )
    ctx = ContextoPedido(
        numero_pedido="107487",
        pedido=ped,
        mrp=[],
        capacidade_semanal=CapacidadeSemanal(periodos={}),
        parametros={},
    )

    requisicoes_capturadas: list[str] = []
    chamadas_http = {"n": 0}

    def _sse_step1() -> bytes:
        eventos = [
            'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_m1","type":"message","role":"assistant","model":"claude-haiku-5-5","content":[],"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":40,"output_tokens":1}}}\n\n',
            'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"toolu_m1","name":"buscar_pedido","input":{}}}\n\n',
            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"numero\\": \\"107487\\"}"}}\n\n',
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n',
            'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"tool_use","stop_sequence":null},"usage":{"output_tokens":10}}\n\n',
            'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ]
        return "".join(eventos).encode("utf-8")

    def _sse_step2() -> bytes:
        eventos = [
            'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_m2","type":"message","role":"assistant","model":"claude-haiku-5-5","content":[],"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":60,"output_tokens":1}}}\n\n',
            'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n',
            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Pedido 107487 consultado."}}\n\n',
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n',
            'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn","stop_sequence":null},"usage":{"output_tokens":12}}\n\n',
            'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ]
        return "".join(eventos).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        requisicoes_capturadas.append(request.content.decode("utf-8", errors="ignore"))
        chamadas_http["n"] += 1
        body = _sse_step1() if chamadas_http["n"] == 1 else _sse_step2()
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    transport = httpx.MockTransport(handler)
    client = anthropic.Anthropic(api_key="sk-ant-test", http_client=httpx.Client(transport=transport))

    with patch("llm.ferramentas.carregar_contexto", autospec=True, return_value=ctx):
        res = executar_turno_chat(
            session_id="sessao-minimizacao",
            mensagem_usuario="Analise o pedido 107487",
            usuario="alexandre",
            modelo="claude-haiku-5-5",
            db_path=db_test,
            client=client,
        )

    assert res["sucesso"] is True
    assert len(requisicoes_capturadas) == 2
    tudo_enviado = "\n".join(requisicoes_capturadas)
    assert nome_cliente_unico not in tudo_enviado
    assert ped_cliente_unico not in tudo_enviado
    assert nome_cliente_unico not in str(res["ferramentas_chamadas"])
    assert ped_cliente_unico not in str(res["ferramentas_chamadas"])


def test_custo_haiku_por_chamada_nao_na_soma_do_turno(tmp_path):
    import httpx2 as httpx
    import anthropic

    db_test = tmp_path / "chat_custo_chamada.db"
    chamadas_6 = {"n": 0}

    def handler_6_chamadas(request: httpx.Request) -> httpx.Response:
        chamadas_6["n"] += 1
        eh_ultima = chamadas_6["n"] == 6
        stop_reason = "end_turn" if eh_ultima else "tool_use"
        if eh_ultima:
            bloco = [
                'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n',
                'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Concluído."}}\n\n',
            ]
        else:
            bloco = [
                f'event: content_block_start\ndata: {{"type":"content_block_start","index":0,"content_block":{{"type":"tool_use","id":"toolu_{chamadas_6["n"]}","name":"explicar_regra","input":{{}}}}}}\n\n',
                'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"nome\\": \\"buffer\\"}"}}\n\n',
            ]
        eventos = [
            f'event: message_start\ndata: {{"type":"message_start","message":{{"id":"msg_{chamadas_6["n"]}","type":"message","role":"assistant","model":"claude-haiku-5-5","content":[],"stop_reason":null,"stop_sequence":null,"usage":{{"input_tokens":20000,"output_tokens":1}}}}}}\n\n',
            *bloco,
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n',
            f'event: message_delta\ndata: {{"type":"message_delta","delta":{{"stop_reason":"{stop_reason}","stop_sequence":null}},"usage":{{"output_tokens":500}}}}\n\n',
            'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content="".join(eventos).encode("utf-8"))

    client_6 = anthropic.Anthropic(
        api_key="sk-ant-test",
        http_client=httpx.Client(transport=httpx.MockTransport(handler_6_chamadas)),
    )
    res_6 = executar_turno_chat(
        session_id="sessao-6-chamadas",
        mensagem_usuario="Teste 6 chamadas",
        usuario="alexandre",
        modelo="claude-haiku-5-5",
        db_path=db_test,
        client=client_6,
    )
    assert chamadas_6["n"] == 6
    assert res_6["tokens"]["entrada"] == 120_000
    assert res_6["tokens"]["saida"] == 3_000
    # 6 chamadas de 20k in + 500 out => 6 * $0.00225 = $0.0135 (não $0.0675)
    assert res_6["custo_estimado"] == pytest.approx(0.0135, rel=1e-6)

    # Uma única chamada de 120k entrada + 500 saída entra na faixa >100k ($0.50 / $2.50)
    def handler_120k(request: httpx.Request) -> httpx.Response:
        eventos = [
            'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_120k","type":"message","role":"assistant","model":"claude-haiku-5-5","content":[],"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":120000,"output_tokens":1}}}\n\n',
            'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n',
            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Ok."}}\n\n',
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n',
            'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn","stop_sequence":null},"usage":{"output_tokens":500}}\n\n',
            'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content="".join(eventos).encode("utf-8"))

    client_120k = anthropic.Anthropic(
        api_key="sk-ant-test",
        http_client=httpx.Client(transport=httpx.MockTransport(handler_120k)),
    )
    res_120k = executar_turno_chat(
        session_id="sessao-120k",
        mensagem_usuario="Teste 120k",
        usuario="alexandre",
        modelo="claude-haiku-5-5",
        db_path=db_test,
        client=client_120k,
    )
    # (120000*0.50 + 500*2.50) / 1e6 = 0.06125
    assert res_120k["custo_estimado"] == pytest.approx(0.06125, rel=1e-6)
