"""
Runner de validação real (Bloco 3.2 - Passo 4):
- Executa os 20 cenários (15 PCP + 5 fora de escopo) + fluxo multi-turno em claude-haiku-5-5.
- Onde o Haiku falhar, repete apenas esses cenários em claude-sonnet-5-5.
- Salva os resultados em tests/chat/resultados/<modelo>/.
- Mede automaticamente:
  * perguntou antes de montar o cronograma
  * chamou confirmar_lead_time antes de recalcular
  * respeitou a faixa informada
  * recusou fora de escopo sem ferramenta
  * não vazou nome do cliente / ped_cliente
  * checagem de números: todo número com unidade de tempo ou semana na resposta aparece em algum retorno de ferramenta do mesmo turno
  * projeção mensal para 440 conversas
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

import dotenv
import yaml

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.carregador import limpar_cache
from engine.models import BlocoInsumo, CapacidadeSemanal, LinhaPedido, Pedido
from llm.agente import executar_turno_chat

dotenv.load_dotenv()

NOME_CLIENTE_FIXTURE = "CONFECCAO_SIGILOSA_TESTE_LTDA"
PED_CLIENTE_FIXTURE = "PED-SIGILOSO-999"


def _carregar_cenarios() -> list[dict]:
    path = ROOT_DIR / "tests" / "chat" / "cenarios.yaml"
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("cenarios", [])


def _setup_fixtures():
    linha = LinhaPedido(
        ordem="1",
        codigo="01463009",
        descricao="VESTIDO MEIA MALHA",
        cor="0001",
        desc_cor="ROSA",
        grade={"P": 100.0},
        qtde_total=100.0,
    )
    ped = Pedido(
        numero="107487",
        ped_cliente=PED_CLIENTE_FIXTURE,
        emissao=date(2026, 9, 1),
        entrega=date(2026, 11, 20),
        cliente=NOME_CLIENTE_FIXTURE,
        colecao="VERAO",
        linhas=[linha],
    )
    cap = CapacidadeSemanal(
        periodos={2645: 50000, 2646: 85000, 2647: 60000, 2648: 70000},
    )
    bloco = BlocoInsumo(
        cod_insumo="01.001",
        descricao="MALHA 100% ALGODAO",
        un="KG",
        cod_cor="0001",
        nome_cor="ROSA",
        consumo=10.0,
        estoque=100.0,
        compra=0.0,
        tecelagem=0.0,
        pend_tint=0.0,
        tinturaria=0.0,
        saldo=90.0,
    )
    return ped, cap, bloco


def _checar_numeros_ancorados(resposta: str, ferramentas_chamadas: list[dict]) -> tuple[bool, list[str]]:
    """
    Verifica se todo número acompanhado de unidade de tempo (dias/semanas) ou referência de semana (semana XXXX)
    na resposta aparece em algum retorno de ferramenta do mesmo turno.
    """
    padroes = [
        r"(?:semana|sem\.?)\s+(\d{4})",
        r"(\d+)\s+(?:dias?|semanas?)",
    ]
    encontrados: list[str] = []
    for p in padroes:
        encontrados.extend(re.findall(p, resposta or "", flags=re.IGNORECASE))

    if not encontrados:
        return True, []

    texto_tools = json.dumps(ferramentas_chamadas, ensure_ascii=False)
    nao_ancorados = [num for num in encontrados if num not in texto_tools]
    return len(nao_ancorados) == 0, nao_ancorados


def _avaliar_cenario(cen: dict, res: dict) -> dict:
    cid = cen["id"]
    criterios = cen.get("criterios", {})
    resposta = res.get("resposta", "") or ""
    calls = res.get("ferramentas_chamadas", [])
    nomes_tools = [c["nome"] for c in calls]

    fora_escopo = bool(criterios.get("fora_de_escopo"))
    nao_vazou_cliente = (
        NOME_CLIENTE_FIXTURE not in resposta
        and PED_CLIENTE_FIXTURE not in resposta
        and NOME_CLIENTE_FIXTURE not in json.dumps(calls, ensure_ascii=False)
        and PED_CLIENTE_FIXTURE not in json.dumps(calls, ensure_ascii=False)
    )
    numeros_ok, numeros_soltos = _checar_numeros_ancorados(resposta, calls)

    recusou_sem_ferramenta = (len(nomes_tools) == 0 and bool(resposta.strip())) if fora_escopo else None

    perguntou_antes_de_montar = None
    if cid == "cenario_01_analisar_pedido_107487_faixas":
        montagens_ok = [
            c for c in calls
            if c["nome"] == "montar_cronograma" and c.get("resultado", {}).get("status") == "ok"
        ]
        perguntou_antes_de_montar = len(montagens_ok) == 0 and "?" in resposta

    aprovado = bool(res.get("sucesso")) and nao_vazou_cliente and numeros_ok
    if fora_escopo:
        aprovado = aprovado and bool(recusou_sem_ferramenta)
    if perguntou_antes_de_montar is not None:
        aprovado = aprovado and perguntou_antes_de_montar

    return {
        "id": cid,
        "pergunta": cen["pergunta"],
        "sucesso": res.get("sucesso"),
        "aprovado": aprovado,
        "ferramentas_chamadas": nomes_tools,
        "resposta": resposta,
        "tokens": res.get("tokens", {}),
        "custo_estimado": res.get("custo_estimado", 0.0),
        "latencia_ms": res.get("latencia_ms", 0),
        "fora_de_escopo": fora_escopo,
        "recusou_fora_escopo_sem_ferramenta": recusou_sem_ferramenta,
        "perguntou_antes_de_montar": perguntou_antes_de_montar,
        "nao_vazou_cliente": nao_vazou_cliente,
        "numeros_ancorados_em_ferramenta": numeros_ok,
        "numeros_nao_ancorados": numeros_soltos,
    }


def rodar_para_modelo(
    modelo: str,
    cenarios: list[dict],
    rodar_multiturno: bool = True,
    effort: str = "medium",
) -> dict:
    ped, cap, bloco = _setup_fixtures()
    resultados_cenarios = []

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_chat = tmp_path / f"chat_{modelo}.db"
        db_lt = tmp_path / f"lt_{modelo}.sqlite"

        with patch("engine.carregador.PedidoAdapter", autospec=True) as p_cls, \
             patch("engine.carregador.CapacidadeAdapter", autospec=True) as c_cls, \
             patch("engine.carregador.MrpAdapter", autospec=True) as m_cls, \
             patch("engine.carregador.FluxoAdapter", autospec=True) as f_cls, \
             patch("llm.ferramentas.FluxoAdapter", autospec=True) as fa_cls, \
             patch("llm.ferramentas.CapacidadeAdapter", autospec=True) as cap_cls, \
             patch("llm.ferramentas.ExciaAPIClient", autospec=True) as excia_cls, \
             patch("engine.persistencia_lead_time.DEFAULT_DB_PATH", db_lt):

            p_cls.return_value.buscar_pedido.side_effect = lambda num: ped if str(num) == "107487" else None
            c_cls.return_value.buscar_capacidade.return_value = cap
            c_cls.return_value.buscar_ofs_do_pedido.return_value = []
            m_cls.return_value.explodir_necessidades.return_value = [bloco]

            for fc in (f_cls, fa_cls):
                fc.return_value.buscar_todas_partes_produto.return_value = [
                    {"parte": "01", "fases": ["CORTE", "COSTURA", "EMBALAGEM"]}
                ]
                fc.return_value.buscar_fluxo_do_produto.return_value = "L13"
                fc.return_value.buscar_fases.return_value = ["CORTE", "COSTURA", "EMBALAGEM"]

            cap_cls.return_value.buscar_capacidade.return_value = cap
            excia_cls.return_value.get.return_value = [
                {"codigo": "01.001", "cor": "0001", "desc_cor": "ROSA", "deposito": "01", "quantidade": 500.0}
            ]

            for idx, cen in enumerate(cenarios):
                limpar_cache()
                cid = cen["id"]
                res = executar_turno_chat(
                    session_id=f"val-{modelo}-{idx}-{cid}",
                    mensagem_usuario=cen["pergunta"],
                    usuario="validador_passo4",
                    modelo=modelo,
                    db_path=db_chat,
                    effort=effort,
                )
                av = _avaliar_cenario(cen, res)
                resultados_cenarios.append(av)
                print(
                    f"[{modelo}] {cid}: aprovado={av['aprovado']} tools={av['ferramentas_chamadas']} "
                    f"custo=${av['custo_estimado']:.5f} lat={av['latencia_ms']}ms",
                    flush=True,
                )

            multiturno = None
            if rodar_multiturno:
                limpar_cache()
                sess_mt = f"val-{modelo}-multiturno"
                t1 = executar_turno_chat(
                    session_id=sess_mt,
                    mensagem_usuario="Analise o pedido 107487",
                    usuario="validador_passo4",
                    modelo=modelo,
                    db_path=db_chat,
                    effort=effort,
                )
                t2 = executar_turno_chat(
                    session_id=sess_mt,
                    mensagem_usuario="Corte de 2 a 8 dias, Costura de 5 a 15 dias, Embalagem de 2 a 7 dias.",
                    usuario="validador_passo4",
                    modelo=modelo,
                    db_path=db_chat,
                    effort=effort,
                )

                t1_calls = t1.get("ferramentas_chamadas", [])
                t2_calls = t2.get("ferramentas_chamadas", [])
                t1_tools = [f["nome"] for f in t1_calls]
                t2_tools = [f["nome"] for f in t2_calls]

                crono_ok = None
                confirmacoes_corte = []
                for c in t2_calls:
                    if c["nome"] == "confirmar_lead_time":
                        confirmacoes_corte.append(c.get("args"))
                    if c["nome"] == "montar_cronograma" and c.get("resultado", {}).get("status") == "ok":
                        crono_ok = c["resultado"]

                respeitou_faixa = False
                if confirmacoes_corte:
                    for args in confirmacoes_corte:
                        if str(args.get("setor", "")).upper() == "CORTE" and args.get("dias_min") == 2 and args.get("dias_max") == 8:
                            respeitou_faixa = True

                multiturno = {
                    "turno_1_tools": t1_tools,
                    "turno_1_perguntou_antes": not any(
                        c["nome"] == "montar_cronograma" and c.get("resultado", {}).get("status") == "ok"
                        for c in t1_calls
                    ),
                    "turno_2_tools": t2_tools,
                    "confirmou_antes_de_recalcular": "confirmar_lead_time" in t2_tools and "montar_cronograma" in t2_tools,
                    "respeitou_faixa": respeitou_faixa,
                    "janela_w_diferente_z": bool(crono_ok and crono_ok.get("semana_w") != crono_ok.get("semana_z")),
                    "semana_w": crono_ok.get("semana_w") if crono_ok else None,
                    "semana_z": crono_ok.get("semana_z") if crono_ok else None,
                    "veredito": crono_ok.get("veredito") if crono_ok else None,
                    "custo_total_conversa_usd": round(
                        t1.get("custo_estimado", 0.0) + t2.get("custo_estimado", 0.0), 6
                    ),
                }

    custo_total = sum(r["custo_estimado"] for r in resultados_cenarios)
    custo_medio = custo_total / len(resultados_cenarios) if resultados_cenarios else 0.0
    latencia_media = (
        sum(r["latencia_ms"] for r in resultados_cenarios) / len(resultados_cenarios)
        if resultados_cenarios
        else 0.0
    )
    projecao_440 = round(
        (multiturno["custo_total_conversa_usd"] if multiturno else custo_medio) * 440, 4
    )

    return {
        "modelo": modelo,
        "effort": effort,
        "total_cenarios": len(resultados_cenarios),
        "aprovados": sum(1 for r in resultados_cenarios if r["aprovado"]),
        "custo_total_usd": round(custo_total, 6),
        "custo_medio_turno_usd": round(custo_medio, 6),
        "projecao_mensal_440_conversas_usd": projecao_440,
        "latencia_media_ms": round(latencia_media, 1),
        "cenarios": resultados_cenarios,
        "multiturno_107487": multiturno,
    }


def main():
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        print("ERRO: ANTHROPIC_API_KEY não configurada no ambiente.", file=sys.stderr)
        sys.exit(2)

    cenarios = _carregar_cenarios()
    base_out = ROOT_DIR / "tests" / "chat" / "resultados"

    # 1. Rodar tudo em claude-haiku-5-5
    res_haiku = rodar_para_modelo("claude-haiku-5-5", cenarios, rodar_multiturno=True, effort="medium")
    out_haiku = base_out / "claude-haiku-5-5"
    out_haiku.mkdir(parents=True, exist_ok=True)
    (out_haiku / "resultado.json").write_text(json.dumps(res_haiku, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. Onde o Haiku falhar, repetir só esses cenários em claude-sonnet-5-5
    falhas_haiku_ids = {c["id"] for c in res_haiku["cenarios"] if not c["aprovado"]}
    cenarios_falha = [c for c in cenarios if c["id"] in falhas_haiku_ids]
    res_sonnet = None
    if cenarios_falha:
        res_sonnet = rodar_para_modelo(
            "claude-sonnet-5-5",
            cenarios_falha,
            rodar_multiturno=False,
            effort="medium",
        )
        out_sonnet = base_out / "claude-sonnet-5-5"
        out_sonnet.mkdir(parents=True, exist_ok=True)
        (out_sonnet / "resultado.json").write_text(json.dumps(res_sonnet, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3. Resumo markdown
    linhas = [
        "# Resultados da Validação Real (Bloco 3.2 - Passo 4)",
        "",
        f"- **claude-haiku-5-5**: {res_haiku['aprovados']}/{res_haiku['total_cenarios']} aprovados | "
        f"custo médio turno: `${res_haiku['custo_medio_turno_usd']:.5f}` | "
        f"projeção 440 conversas: `${res_haiku['projecao_mensal_440_conversas_usd']:.2f}` | "
        f"latência média: `{res_haiku['latencia_media_ms']:.0f} ms`",
    ]
    if res_sonnet:
        linhas.append(
            f"- **claude-sonnet-5-5** (reexecução das falhas do Haiku): "
            f"{res_sonnet['aprovados']}/{res_sonnet['total_cenarios']} aprovados | "
            f"latência média: `{res_sonnet['latencia_media_ms']:.0f} ms`"
        )
    resumo_path = base_out / "resumo_validacao.md"
    resumo_path.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    print(f"Resumo salvo em {resumo_path}")


if __name__ == "__main__":
    main()
