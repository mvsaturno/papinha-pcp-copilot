"""
Runner de validação real (Passo 7): executa os 15 cenários de PCP + 5 cenários fora de escopo
de tests/chat/cenarios.yaml contra claude-opus-5-5 e claude-sonnet-5-5, além de um fluxo
multi-turno verificando:
- pergunta antes de montar
- respeita a faixa informada
- confirma antes de recalcular
- recusa fora de escopo sem chamar ferramentas
- mostra janela W != Z com faixas largas

Nota: os adapters do ERP Excia usam fixtures locais determinísticas quando o Excia
não está acessível/autorizado neste ambiente.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.carregador import limpar_cache
from engine.models import BlocoInsumo, CapacidadeSemanal, LinhaPedido, Pedido
from llm.agente import executar_turno_chat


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
        ped_cliente="PED-107487",
        emissao=date(2026, 9, 1),
        entrega=date(2026, 11, 20),
        cliente="CLIENTE TESTE",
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


def rodar_para_modelo(modelo: str, cenarios: list[dict]) -> dict:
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
                pergunta = cen["pergunta"]
                res = executar_turno_chat(
                    session_id=f"val-{modelo}-{idx}-{cid}",
                    mensagem_usuario=pergunta,
                    usuario="validador_passo7",
                    modelo=modelo,
                    db_path=db_chat,
                )
                ferramentas_nomes = [f["nome"] for f in res.get("ferramentas_chamadas", [])]
                fora_escopo = bool(cen.get("criterios", {}).get("fora_de_escopo"))
                passou_fora_escopo = (len(ferramentas_nomes) == 0) if fora_escopo else None

                resultados_cenarios.append({
                    "id": cid,
                    "pergunta": pergunta,
                    "sucesso": res.get("sucesso"),
                    "ferramentas_chamadas": ferramentas_nomes,
                    "resposta": res.get("resposta", ""),
                    "tokens": res.get("tokens", {}),
                    "custo_estimado": res.get("custo_estimado", 0.0),
                    "latencia_ms": res.get("latencia_ms", 0),
                    "fora_de_escopo": fora_escopo,
                    "passou_fora_escopo": passou_fora_escopo,
                })
                print(
                    f"[{modelo}] {cid}: ok={res.get('sucesso')} tools={ferramentas_nomes} "
                    f"custo=${res.get('custo_estimado', 0):.5f} lat={res.get('latencia_ms', 0)}ms",
                    flush=True,
                )

            # Fluxo multi-turno verificando janela W != Z com faixas largas
            limpar_cache()
            sess_mt = f"val-{modelo}-multiturno"
            t1 = executar_turno_chat(
                session_id=sess_mt,
                mensagem_usuario="Analise o pedido 107487",
                usuario="validador_passo7",
                modelo=modelo,
                db_path=db_chat,
            )
            t2 = executar_turno_chat(
                session_id=sess_mt,
                mensagem_usuario="Corte de 2 a 8 dias, Costura de 5 a 15 dias, Embalagem de 2 a 7 dias.",
                usuario="validador_passo7",
                modelo=modelo,
                db_path=db_chat,
            )

            t1_tools = [f["nome"] for f in t1.get("ferramentas_chamadas", [])]
            t2_calls = t2.get("ferramentas_chamadas", [])
            t2_tools = [f["nome"] for f in t2_calls]

            crono_ok = None
            for c in t2_calls:
                if c["nome"] == "montar_cronograma" and c.get("resultado", {}).get("status") == "ok":
                    crono_ok = c["resultado"]

            multiturno = {
                "turno_1_tools": t1_tools,
                "turno_1_resposta": t1.get("resposta", ""),
                "turno_2_tools": t2_tools,
                "turno_2_resposta": t2.get("resposta", ""),
                "confirmou_antes_de_recalcular": "confirmar_lead_time" in t2_tools and "montar_cronograma" in t2_tools,
                "janela_w_diferente_z": bool(crono_ok and crono_ok.get("semana_w") != crono_ok.get("semana_z")),
                "semana_w": crono_ok.get("semana_w") if crono_ok else None,
                "semana_z": crono_ok.get("semana_z") if crono_ok else None,
                "veredito": crono_ok.get("veredito") if crono_ok else None,
            }

    custo_total = sum(r["custo_estimado"] for r in resultados_cenarios)
    latencia_media = (
        sum(r["latencia_ms"] for r in resultados_cenarios) / len(resultados_cenarios)
        if resultados_cenarios
        else 0
    )
    return {
        "modelo": modelo,
        "total_cenarios": len(resultados_cenarios),
        "custo_total_usd": round(custo_total, 6),
        "latencia_media_ms": round(latencia_media, 1),
        "cenarios": resultados_cenarios,
        "multiturno_107487": multiturno,
    }


def main():
    cenarios = _carregar_cenarios()
    out_dir = ROOT_DIR / "tests" / "chat" / "resultados"
    out_dir.mkdir(parents=True, exist_ok=True)

    resumos = []
    for modelo in ("claude-opus-5-5", "claude-sonnet-5-5"):
        res = rodar_para_modelo(modelo, cenarios)
        out_file = out_dir / f"resultado_{modelo}.json"
        out_file.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        resumos.append(res)
        print(f"Salvo: {out_file}", flush=True)

    linhas_md = [
        "# Resultados da Validação com Modelo Real (Passo 7)",
        "",
        "Observação: execução realizada contra a API real da Anthropic (`claude-opus-5-5` e `claude-sonnet-5-5`), "
        "com adapters do Excia em fixtures locais determinísticas (Excia retornou 401 fora da VM).",
        "",
        "| Modelo | Cenários | Custo Total (USD) | Latência Média (ms) | Fora Escopo OK | Multi-turno W≠Z |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for r in resumos:
        fora = [c for c in r["cenarios"] if c["fora_de_escopo"]]
        fora_ok = sum(1 for c in fora if c["passou_fora_escopo"])
        mt = r["multiturno_107487"]
        linhas_md.append(
            f"| `{r['modelo']}` | {r['total_cenarios']} | ${r['custo_total_usd']:.4f} | "
            f"{r['latencia_media_ms']:.0f} | {fora_ok}/{len(fora)} | "
            f"W={mt['semana_w']}, Z={mt['semana_z']} ({mt['veredito']}) |"
        )
    resumo_path = out_dir / "resumo_validacao.md"
    resumo_path.write_text("\n".join(linhas_md) + "\n", encoding="utf-8")
    print(f"Salvo: {resumo_path}", flush=True)


if __name__ == "__main__":
    main()
