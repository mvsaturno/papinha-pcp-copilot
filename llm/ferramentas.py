"""
llm/ferramentas.py — Ferramentas (Tools) puras em Python para o Copiloto de PCP.
Todas as funções possuem docstrings em PT-BR (lidas pelo LLM), validação de entrada,
guardrails no código (dias entre 0 e 60, somente leitura no Excia) e tratamento
estruturado de erros em PT-BR (nunca lançam exceções não tratadas).
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import date, datetime
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Union
import yaml
from pydantic import BaseModel, Field, field_validator

from engine.carregador import carregar_contexto
from engine.simulacao import simular
from engine.sugestoes import normalizar_nome_setor, gerar_sugestao
from engine.persistencia_lead_time import confirmar as db_confirmar_lead_time
from engine.calendario import (
    obter_feriados_no_intervalo,
    obter_paradas_no_intervalo,
    contar_dias_uteis,
)
from parsers.comum import parse_data_br, formatar_data_br
from api.fluxo_adapter import FluxoAdapter
from api.capacidade_adapter import CapacidadeAdapter
from api.excia_client import ExciaAPIClient


def _erro_estruturado(msg: str) -> dict:
    """Helper para retornar erro padronizado em PT-BR."""
    return {"sucesso": False, "erro": msg}


# ─────────────────────────────────────────────────────────────────────────────
# 1. buscar_pedido
# ─────────────────────────────────────────────────────────────────────────────

def _sanitizar_texto_cliente(texto: str, pedido: Any) -> str:
    """Remove o nome do cliente e o código de pedido do cliente de avisos/motivos enviados ao modelo."""
    if not texto or pedido is None:
        return texto
    resultado = str(texto)
    for campo, substituto in (
        (getattr(pedido, "cliente", None), "[CLIENTE]"),
        (getattr(pedido, "ped_cliente", None), "[PED_CLIENTE]"),
    ):
        val = str(campo or "").strip()
        if val:
            resultado = re.sub(re.escape(val), substituto, resultado, flags=re.IGNORECASE)
    return resultado


def buscar_pedido(numero: str) -> dict:
    """
    Busca os dados de um pedido de vendas no Excia por número.
    Retorna resumo com datas de emissão e entrega, coleção, linhas de produtos
    e ordens de fabricação (OFs) existentes vinculadas (sem dados pessoais/cliente).
    """
    try:
        num_limpo = str(numero).strip()
        if not num_limpo:
            return _erro_estruturado("Número do pedido não informado.")

        ctx = carregar_contexto(num_limpo)
        linhas_resumo = []
        for l in ctx.linhas:
            linhas_resumo.append({
                "ordem": l.ordem,
                "codigo": l.codigo,
                "descricao": l.descricao,
                "cor": l.cor,
                "desc_cor": l.desc_cor,
                "qtde_total": l.qtde_total,
                "of_emitida": getattr(l, "of_emitida", False),
                "numero_of": getattr(l, "numero_of", None),
                "semana_of_oficial": getattr(l, "semana_of_oficial", None),
            })

        ofs_resumo = []
        for op in ctx.ofs_vinculadas[:5]:
            ofs_resumo.append({
                "numero": op.get("numero"),
                "periodo": op.get("periodo"),
                "situacao": op.get("situacao"),
                "codigo": op.get("codigo"),
            })

        avisos_sanitizados = [
            _sanitizar_texto_cliente(a, ctx.pedido)
            for a in (ctx.pedido.avisos_parsing or [])
        ]

        return {
            "sucesso": True,
            "numero": ctx.pedido.numero,
            "emissao": formatar_data_br(ctx.pedido.emissao),
            "entrega": formatar_data_br(ctx.pedido.entrega),
            "colecao": ctx.pedido.colecao,
            "total_linhas": len(ctx.linhas),
            "linhas": linhas_resumo,
            "ofs_vinculadas": ofs_resumo,
            "avisos": avisos_sanitizados,
        }
    except ValueError as e:
        return _erro_estruturado(str(e))
    except Exception as e:
        return _erro_estruturado(f"Falha ao consultar pedido {numero}: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# 2. obter_fluxo_do_artigo
# ─────────────────────────────────────────────────────────────────────────────

def obter_fluxo_do_artigo(codigo_artigo: str) -> dict:
    """
    Consulta o fluxo produtivo real de um artigo no Excia.
    Retorna o código do fluxo oficial e a sequência real de etapas e setores de fabricação.
    """
    try:
        cod = str(codigo_artigo).strip()
        if not cod:
            return _erro_estruturado("Código do artigo não informado.")

        fa = FluxoAdapter()
        partes = fa.buscar_todas_partes_produto(cod)
        fl = fa.buscar_fluxo_do_produto(cod) if partes else None
        fases = fa.buscar_fases(fl) if fl else []

        partes_resumo = []
        for p in partes:
            partes_resumo.append({
                "parte": p.get("parte"),
                "descricao": p.get("descricao"),
                "fases": p.get("fases", []),
            })

        return {
            "sucesso": True,
            "codigo_artigo": cod,
            "fluxo_id": fl,
            "total_etapas": len(fases),
            "etapas": fases,
            "partes": partes_resumo,
        }
    except Exception as e:
        return _erro_estruturado(f"Falha ao obter fluxo do artigo {codigo_artigo}: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# 3. sugerir_lead_time
# ─────────────────────────────────────────────────────────────────────────────

def sugerir_lead_time(codigo_artigo: str, setor: str) -> dict:
    """
    Consulta a sugestão de duração (lead time em dias) para uma etapa/setor de um artigo.
    Prioriza o último valor confirmado pelo analista neste artigo (histórico) e,
    em caso negativo, retorna o valor genérico de referência.
    """
    try:
        cod = str(codigo_artigo).strip()
        st = normalizar_nome_setor(setor)
        if not st:
            return _erro_estruturado("Nome do setor não informado.")

        sug = gerar_sugestao(cod, st)
        return {
            "sucesso": True,
            "codigo_artigo": cod,
            "setor": st,
            "dias_min": sug.dias_min,
            "dias_max": sug.dias_max,
            "origem": sug.origem,
            "confirmado_em": sug.confirmado_em.isoformat() if sug.confirmado_em else None,
            "tem_sugestao": (sug.origem != "sem_sugestao" and sug.dias_min > 0),
        }
    except Exception as e:
        return _erro_estruturado(f"Erro ao buscar sugestão de lead time: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# 4. montar_cronograma
# ─────────────────────────────────────────────────────────────────────────────

def _carregar_regras_cfg() -> dict:
    cfg_path = Path(__file__).parent.parent / "config" / "regras.yaml"
    if cfg_path.exists():
        with open(cfg_path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def _serializar_card_cronograma(num: str, card, pedido: Any = None) -> dict:
    """Converte um CardPedido (pendente ou ok) no payload estruturado de montar_cronograma."""
    if card.pendencia_lead_time:
        faltantes = card.pendencia_lead_time.setores_faltantes
        sugestoes_dict = {
            s: {
                "dias_min": sug.dias_min,
                "dias_max": sug.dias_max,
                "origem": sug.origem,
                "confirmado_em": sug.confirmado_em.isoformat() if sug.confirmado_em else None,
            }
            for s, sug in card.pendencia_lead_time.sugestoes.items()
        }
        return {
            "sucesso": True,
            "status": "pendente",
            "numero_pedido": num,
            "artigo": card.artigo,
            "cor": card.cod_cor,
            "faltantes": faltantes,
            "sugestoes": sugestoes_dict,
            "mensagem": (
                f"Aguardando definição da duração de {len(faltantes)} etapa(s) do fluxo produtivo: "
                f"{', '.join(faltantes[:6])}{'...' if len(faltantes) > 6 else ''}"
            ),
        }

    if card.lead_time_sugerido_nao_confirmado:
        etapas_sug = getattr(card.cronograma, "etapas_sugeridas", {}) if card.cronograma else {}
        faltantes_sug = list(etapas_sug.keys())
        sugestoes_dict = {
            s: {
                "dias_min": sug.dias_min,
                "dias_max": sug.dias_max,
                "origem": sug.origem,
                "confirmado_em": sug.confirmado_em.isoformat() if sug.confirmado_em else None,
            }
            for s, sug in etapas_sug.items()
        }
        return {
            "sucesso": True,
            "status": "pendente",
            "numero_pedido": num,
            "artigo": card.artigo,
            "cor": card.cod_cor,
            "faltantes": faltantes_sug,
            "sugestoes": sugestoes_dict,
            "mensagem": "Lead times sugeridos ainda não confirmados pelo analista.",
        }

    janela = card.janela_producao
    crono_otimista = janela.cenario_otimista if janela else card.cronograma
    crono_pessimista = janela.cenario_pessimista if janela else card.cronograma

    fases_otimistas = [
        {
            "setor": f.nome,
            "dias": f.dias,
            "inicio": formatar_data_br(f.inicio),
            "fim": formatar_data_br(f.fim),
        }
        for f in (crono_otimista.fases if crono_otimista else [])
    ]
    fases_pessimistas = [
        {
            "setor": f.nome,
            "dias": f.dias,
            "inicio": formatar_data_br(f.inicio),
            "fim": formatar_data_br(f.fim),
        }
        for f in (crono_pessimista.fases if crono_pessimista else [])
    ]

    semana_w = janela.semana_w if janela else (crono_otimista.semana_fim_aass if crono_otimista else card.semana_alvo)
    semana_z = janela.semana_z if janela else (crono_pessimista.semana_fim_aass if crono_pessimista else card.semana_alvo)

    motivos_sanitizados = [_sanitizar_texto_cliente(m, pedido) for m in (card.motivos or [])]
    sugestao_sanitizada = _sanitizar_texto_cliente(card.sugestao or "", pedido)

    return {
        "sucesso": True,
        "status": "ok",
        "numero_pedido": num,
        "artigo": card.artigo,
        "cor": card.cod_cor,
        "semana_alvo": card.semana_alvo,
        "semana_w": semana_w,
        "semana_z": semana_z,
        "veredito": card.veredito,
        "motivos": motivos_sanitizados,
        "sugestao": sugestao_sanitizada,
        "sugestao_semana": card.sugestao_semana,
        "lead_time_sugerido_nao_confirmado": card.lead_time_sugerido_nao_confirmado,
        "cronograma_otimista": {
            "semana_fim": crono_otimista.semana_fim_aass if crono_otimista else semana_w,
            "data_fim": formatar_data_br(crono_otimista.data_fim) if (crono_otimista and crono_otimista.data_fim) else None,
            "inicio_mais_tarde": formatar_data_br(crono_otimista.inicio_mais_tarde) if (crono_otimista and crono_otimista.inicio_mais_tarde) else None,
            "fases": fases_otimistas,
        },
        "cronograma_pessimista": {
            "semana_fim": crono_pessimista.semana_fim_aass if crono_pessimista else semana_z,
            "data_fim": formatar_data_br(crono_pessimista.data_fim) if (crono_pessimista and crono_pessimista.data_fim) else None,
            "inicio_mais_tarde": formatar_data_br(crono_pessimista.inicio_mais_tarde) if (crono_pessimista and crono_pessimista.inicio_mais_tarde) else None,
            "fases": fases_pessimistas,
        },
    }


def montar_cronograma(
    numero_pedido: str,
    lead_times_informados: Optional[Dict[str, Any]] = None,
    codigo_artigo: Optional[str] = None,
) -> dict:
    """
    Calcula o cronograma e a janela de produção de um pedido com base nas durações informadas.
    Aceita valores pontuais (ex: {'CORTE': 4}) ou faixas (ex: {'CORTE': {'min': 3, 'max': 5}}).
    Se faltar a duração de alguma etapa do fluxo real, retorna status 'pendente' com a lista
    de etapas faltantes e suas sugestões de referência.
    Quando completo, retorna status 'ok' com a janela [semana_w, semana_z] e veredito do PCP.
    """
    try:
        num = str(numero_pedido).strip()
        if not num:
            return _erro_estruturado("Número do pedido não informado.")

        # Guardrails de validação dos lead times informados (0 a 60 dias)
        lts_validados: Dict[str, Any] = {}
        if lead_times_informados:
            for setor, val in lead_times_informados.items():
                st_norm = normalizar_nome_setor(setor)
                if isinstance(val, (int, float)):
                    iv = int(val)
                    if not (0 <= iv <= 60):
                        return _erro_estruturado(f"Duração de {setor} deve estar entre 0 e 60 dias (recebido: {val}).")
                    lts_validados[st_norm] = {"min": iv, "max": iv}
                elif isinstance(val, (list, tuple)) and len(val) >= 2:
                    vmin, vmax = int(val[0]), int(val[1])
                    if not (0 <= vmin <= 60) or not (0 <= vmax <= 60):
                        return _erro_estruturado(f"Duração de {setor} deve estar entre 0 e 60 dias (recebido: {val}).")
                    lts_validados[st_norm] = {"min": min(vmin, vmax), "max": max(vmin, vmax)}
                elif isinstance(val, dict) and "min" in val and "max" in val:
                    vmin, vmax = int(val["min"]), int(val["max"])
                    if not (0 <= vmin <= 60) or not (0 <= vmax <= 60):
                        return _erro_estruturado(f"Duração de {setor} deve estar entre 0 e 60 dias (recebido: {val}).")
                    lts_validados[st_norm] = {"min": min(vmin, vmax), "max": max(vmin, vmax)}
                else:
                    return _erro_estruturado(f"Formato inválido de duração para setor {setor}: {val}")

        ctx = carregar_contexto(num)
        res = simular(ctx, {"lead_times": lts_validados or None}, estrito=True)

        if not res.pedidos:
            return _erro_estruturado(f"Nenhuma linha de produto pôde ser analisada para o pedido {num}.")

        cards = res.pedidos
        if codigo_artigo:
            art_filtro = str(codigo_artigo).strip()
            cards = [c for c in res.pedidos if str(c.artigo).strip() == art_filtro]
            if not cards:
                disponiveis = ", ".join(sorted({str(c.artigo) for c in res.pedidos}))
                return _erro_estruturado(
                    f"Artigo '{art_filtro}' não encontrado no pedido {num}. Artigos disponíveis: {disponiveis}."
                )

        if len(cards) == 1:
            return _serializar_card_cronograma(num, cards[0], pedido=ctx.pedido)

        resultados_por_linha = [_serializar_card_cronograma(num, c, pedido=ctx.pedido) for c in cards]
        alguma_pendente = any(r.get("status") != "ok" for r in resultados_por_linha)
        primeiro = resultados_por_linha[0]
        saida = dict(primeiro)
        saida.update({
            "status": "pendente" if alguma_pendente else "ok",
            "multiplas_linhas": True,
            "total_linhas": len(resultados_por_linha),
            "resultados_por_linha": resultados_por_linha,
            "aviso": (
                f"O pedido {num} possui {len(resultados_por_linha)} linhas/artigos. "
                "Apresente os resultados por linha ou informe codigo_artigo para focar em uma linha específica."
            ),
        })
        return saida
    except Exception as e:
        return _erro_estruturado(f"Erro ao montar cronograma do pedido {numero_pedido}: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# 5. confirmar_lead_time
# ─────────────────────────────────────────────────────────────────────────────

_CTX_TURNO_CHAT: ContextVar[Optional[Dict[str, Any]]] = ContextVar("ctx_turno_chat", default=None)


def definir_contexto_turno_chat(
    usuario: str,
    mensagem_usuario: str,
    origem_ui: bool = False,
):
    """Define o contexto do turno atual (usuário da sessão e mensagem de origem) para as ferramentas."""
    return _CTX_TURNO_CHAT.set({
        "usuario": str(usuario).strip(),
        "mensagem_usuario": str(mensagem_usuario or ""),
        "origem_ui": bool(origem_ui),
    })


def resetar_contexto_turno_chat(token) -> None:
    """Restaura o contexto de turno após o fim da execução."""
    _CTX_TURNO_CHAT.reset(token)


def confirmar_lead_time(
    codigo_artigo: str,
    setor: str,
    dias_min: int,
    dias_max: int,
) -> dict:
    """
    Grava no banco de dados SQLite a duração confirmada pelo analista para uma etapa e artigo.
    O agente chama esta ferramenta após o analista responder na conversa,
    antes de rechamar montar_cronograma.
    """
    try:
        cod = str(codigo_artigo).strip()
        st = normalizar_nome_setor(setor)
        if not cod:
            return _erro_estruturado("Código do artigo não informado.")
        if not st:
            return _erro_estruturado("Nome do setor não informado.")

        d_min = int(dias_min)
        d_max = int(dias_max)
        if not (0 <= d_min <= 60) or not (0 <= d_max <= 60):
            return _erro_estruturado(f"Durações devem estar entre 0 e 60 dias (recebido: {dias_min}, {dias_max}).")

        if d_min > d_max:
            d_min, d_max = d_max, d_min

        ctx_turno = _CTX_TURNO_CHAT.get()
        if ctx_turno is not None:
            confirmado_por = ctx_turno.get("usuario") or ""
            if not confirmado_por:
                return _erro_estruturado("Usuário da sessão não identificado para confirmar lead time.")
            msg_origem = ctx_turno.get("mensagem_usuario") or ""
            origem_ui = bool(ctx_turno.get("origem_ui"))
            if not origem_ui:
                numeros_na_msg = {int(n) for n in re.findall(r"\d+", msg_origem)}
                if d_min not in numeros_na_msg or d_max not in numeros_na_msg:
                    return _erro_estruturado(
                        f"Valores ({d_min}, {d_max}) não encontrados na mensagem do analista no turno atual."
                    )
        else:
            confirmado_por = "sistema"
            msg_origem = None

        db_confirmar_lead_time(
            cod,
            st,
            d_min,
            d_max,
            confirmado_por=confirmado_por,
            mensagem_origem=msg_origem,
        )
        return {
            "sucesso": True,
            "codigo_artigo": cod,
            "setor": st,
            "dias_min": d_min,
            "dias_max": d_max,
            "mensagem": f"Lead time de {st} para artigo {cod} confirmado com sucesso: {d_min} a {d_max} dias.",
        }
    except Exception as e:
        return _erro_estruturado(f"Falha ao confirmar lead time: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# 6. consultar_estoque
# ─────────────────────────────────────────────────────────────────────────────

def consultar_estoque(
    cod_insumo: str,
    cod_cor: Optional[str] = None,
    tipo: str = "M",
    detalhar: bool = False,
) -> dict:
    """
    Consulta o estoque físico (tinto e cru) e ordens em tinturaria de um insumo no Excia.
    Usa os parâmetros oficiais do endpoint Estoque (codigo, tipo, cor).
    """
    try:
        item = str(cod_insumo).strip()
        if not item:
            return _erro_estruturado("Código do insumo não informado.")

        client = ExciaAPIClient()
        params: Dict[str, Any] = {"codigo": item, "tipo": str(tipo or "M").strip()}
        if cod_cor:
            params["cor"] = str(cod_cor).strip()

        resp_est = client.get("Estoque", params=params)
        itens_est = resp_est if isinstance(resp_est, list) else []

        cor_filtro = str(cod_cor).strip().zfill(4) if cod_cor else None
        if cor_filtro:
            itens_filtrados = [
                i for i in itens_est
                if str(i.get("cor", "")).strip().zfill(4) == cor_filtro
                or str(i.get("cor", "")).strip() == str(cod_cor).strip()
            ]
        else:
            itens_filtrados = itens_est

        total_saldo = sum(float(i.get("quantidade", i.get("saldo", 0.0)) or 0.0) for i in itens_filtrados)
        total_reservado = sum(float(i.get("reservado", 0.0) or 0.0) for i in itens_filtrados)
        total_disponivel = sum(
            float(i.get("disponivel", i.get("quantidade", i.get("saldo", 0.0))) or 0.0)
            for i in itens_filtrados
        )

        detalhes = []
        limite = len(itens_filtrados) if detalhar else min(10, len(itens_filtrados))
        for it in itens_filtrados[:limite]:
            qtd = float(it.get("quantidade", it.get("saldo", 0.0)) or 0.0)
            detalhes.append({
                "codigo": it.get("codigo", item),
                "cor": it.get("cor"),
                "desc_cor": it.get("desc_cor"),
                "deposito": it.get("deposito"),
                "quantidade": qtd,
                "saldo": qtd,
                "reservado": float(it.get("reservado", 0.0) or 0.0),
                "disponivel": float(it.get("disponivel", qtd) or 0.0),
            })

        return {
            "sucesso": True,
            "cod_insumo": item,
            "cod_cor": cod_cor,
            "total_registros": len(itens_filtrados),
            "saldo_total": total_saldo,
            "reservado_total": total_reservado,
            "disponivel_total": total_disponivel,
            "detalhes": detalhes,
        }
    except Exception as e:
        return _erro_estruturado(f"Falha ao consultar estoque do insumo {cod_insumo}: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# 7. consultar_capacidade
# ─────────────────────────────────────────────────────────────────────────────

def consultar_capacidade(
    semana_ini: int,
    semana_fim: int,
    detalhar: bool = False,
) -> dict:
    """
    Consulta a carga de produção pendente por semana (formato AASS, ex: 2640 a 2650)
    comparando contra o limite operacional de 80.000 peças/semana.
    """
    try:
        s_ini = int(semana_ini)
        s_fim = int(semana_fim)
        if s_ini > s_fim:
            s_ini, s_fim = s_fim, s_ini

        cfg = _carregar_regras_cfg()
        cap_adapter = CapacidadeAdapter()
        cap = cap_adapter.buscar_capacidade(cfg=cfg)
        limite = int(cfg.get("capacidade", {}).get("limite_total_semana", 80000))

        semanas_analisadas = []
        semanas_com_folga = []
        semanas_estouradas = []

        # Itera pelas semanas no intervalo
        for sem, pendente in sorted(cap.periodos.items()):
            if s_ini <= sem <= s_fim:
                folga = limite - pendente
                situacao = "FOLGA" if folga >= 0 else "ESTOURADA"
                info = {
                    "semana": sem,
                    "pendente": pendente,
                    "limite": limite,
                    "folga": folga,
                    "situacao": situacao,
                }
                semanas_analisadas.append(info)
                if folga > 0:
                    semanas_com_folga.append(info)
                elif folga < 0:
                    semanas_estouradas.append(info)

        resumo_semanas = semanas_analisadas if detalhar else semanas_analisadas[:10]

        return {
            "sucesso": True,
            "intervalo": f"{s_ini} a {s_fim}",
            "limite_semanal": limite,
            "total_semanas_no_intervalo": len(semanas_analisadas),
            "total_semanas_com_folga": len(semanas_com_folga),
            "total_semanas_estouradas": len(semanas_estouradas),
            "semanas": resumo_semanas,
        }
    except Exception as e:
        return _erro_estruturado(f"Erro ao consultar capacidade: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# 8. consultar_calendario
# ─────────────────────────────────────────────────────────────────────────────

def consultar_calendario(data_ini: str, data_fim: str) -> dict:
    """
    Consulta feriados nacionais e paradas programadas da fábrica (férias coletivas, manutenção)
    entre duas datas (formato YYYY-MM-DD ou DD/MM/YYYY).
    """
    try:
        def _parse(dt_str: str) -> date:
            s = str(dt_str).strip()
            if "/" in s:
                return parse_data_br(s)
            return date.fromisoformat(s)

        d_ini = _parse(data_ini)
        d_fim = _parse(data_fim)
        if d_ini > d_fim:
            d_ini, d_fim = d_fim, d_ini

        feriados = obter_feriados_no_intervalo(d_ini, d_fim)
        paradas = obter_paradas_no_intervalo(d_ini, d_fim)
        uteis = contar_dias_uteis(d_ini, d_fim)

        return {
            "sucesso": True,
            "data_inicio": formatar_data_br(d_ini),
            "data_fim": formatar_data_br(d_fim),
            "dias_uteis": uteis,
            "total_feriados": len(feriados),
            "feriados": [
                {"data": formatar_data_br(f[0]), "descricao": f[1]}
                for f in feriados
            ],
            "total_paradas": len(paradas),
            "paradas": [
                {
                    "descricao": p.descricao,
                    "inicio": formatar_data_br(p.inicio),
                    "fim": formatar_data_br(p.fim),
                    "setores": p.setores,
                }
                for p in paradas
            ],
        }
    except Exception as e:
        return _erro_estruturado(f"Erro ao consultar calendário: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# 9. listar_ofs
# ─────────────────────────────────────────────────────────────────────────────

def listar_ofs(
    numero_pedido: Optional[str] = None,
    codigo_artigo: Optional[str] = None,
    detalhar: bool = False,
) -> dict:
    """
    Lista ordens de fabricação (OFs) ativas no Excia com número, semana, situação e quantidades.
    Permite filtrar por número de pedido ou código de artigo.
    """
    try:
        cfg = _carregar_regras_cfg()
        ofs_cfg = cfg.get("ofs", {})
        client = ExciaAPIClient()
        params = {
            "emissao": str(ofs_cfg.get("emissao_padrao", "01/01/2025")),
            "situacao": str(ofs_cfg.get("situacao_padrao", "P")),
        }
        if numero_pedido:
            params["pedido"] = str(numero_pedido).strip()

        resp = client.get("OPLista", params=params)
        ops = resp if isinstance(resp, list) else []

        if codigo_artigo:
            art_str = str(codigo_artigo).strip()
            ops = [op for op in ops if str(op.get("codigo", "")).strip() == art_str]

        limite = len(ops) if detalhar else min(15, len(ops))
        ofs_resumo = []
        for op in ops[:limite]:
            q = sum(float(it.get("qtde") or 0.0) for it in op.get("itens", []))
            ofs_resumo.append({
                "numero": op.get("numero"),
                "pedido": op.get("pedido"),
                "codigo": op.get("codigo"),
                "periodo": op.get("periodo"),
                "dt_inicio": op.get("dt_inicio"),
                "situacao": op.get("situacao"),
                "qtde_total": q,
            })

        return {
            "sucesso": True,
            "filtro_pedido": numero_pedido,
            "filtro_artigo": codigo_artigo,
            "total_ofs_encontradas": len(ops),
            "ofs": ofs_resumo,
        }
    except Exception as e:
        return _erro_estruturado(f"Falha ao listar OFs: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# 10. explicar_regra
# ─────────────────────────────────────────────────────────────────────────────

def explicar_regra(nome: str) -> dict:
    """
    Explica uma regra de negócio ou convenção oficial do PCP registrada no regras.yaml.
    Exemplos de termos: 'nova_data_entrega', 'capacidade', 'lead_times', 'quebra', 'jit'.
    """
    try:
        termo = str(nome).strip().lower()
        if not termo:
            return _erro_estruturado("Nome da regra não informado.")

        cfg = _carregar_regras_cfg()
        geral_cfg = cfg.get("geral", {})

        # Mapeamento explicativo em PT-BR
        if "entrega" in termo or "nova_data" in termo or "+2" in termo:
            sem_gap = geral_cfg.get("semanas_entre_producao_e_entrega", 1)
            sem_max = geral_cfg.get("semanas_maximo_sem_autorizacao", 2)
            sem_aut = geral_cfg.get("semanas_autonomia_pcp", 3)
            sem_antes = geral_cfg.get("semanas_antes_entrega_cliente", 2)
            return {
                "sucesso": True,
                "regra": "nova_data_entrega",
                "titulo": f"Regra de Negociação de Nova Data de Entrega (+{sem_gap} até +{sem_max} semanas)",
                "explicacao": (
                    f"Quando o cronograma aponta atraso, a nova semana sugerida para o Comercial "
                    f"é a semana de término da produção + {sem_gap} semana(s) (buffer de expedição). "
                    f"Até +{sem_max} semanas em relação ao alvo ({sem_antes} semanas antes da entrega), "
                    f"a decisão fica na margem do PCP (autonomia de antecipação: {sem_aut} semanas). "
                    f"Se ultrapassar {sem_max} semanas de atraso, o veredito exige autorização expressa do gestor."
                ),
                "parametros": {
                    "semanas_entre_producao_e_entrega": sem_gap,
                    "semanas_maximo_sem_autorizacao": sem_max,
                    "semanas_autonomia_pcp": sem_aut,
                    "semanas_antes_entrega_cliente": sem_antes,
                },
            }

        if "capacidade" in termo or "limite" in termo or "80k" in termo:
            cap_cfg = cfg.get("capacidade", {})
            limite_cfg = int(cap_cfg.get("limite_total_semana", 80000))
            limite_fmt = f"{limite_cfg:,}".replace(",", ".")
            return {
                "sucesso": True,
                "regra": "capacidade",
                "titulo": f"Capacidade Operacional Semanal ({limite_fmt} peças/semana)",
                "explicacao": (
                    f"A fábrica tem capacidade nominal de {limite_fmt} peças por semana (todas as famílias somadas). "
                    "Se um novo pedido couber dentro da folga da semana alvo, a aprovação é imediata. "
                    "Caso contrário, a engine busca a primeira semana futura com folga disponível."
                ),
                "parametros": cap_cfg,
            }

        if "lead_time" in termo or "duracao" in termo or "etapa" in termo:
            return {
                "sucesso": True,
                "regra": "lead_times",
                "titulo": "Duração das Etapas (Lead Times Fluidos)",
                "explicacao": (
                    "A Papinha Baby não utiliza mais tabela fixa engessada por setor. Cada artigo/pedido "
                    "tem suas durações informadas na conversa pelo analista (ponto único ou faixa min-max). "
                    "O copiloto mantém histórico de confirmações em SQLite como sugestão de apoio."
                ),
                "parametros": {"limite_min": 0, "limite_max": 60, "origem": "conversa_soberana"},
            }

        if "quebra" in termo or "buffer" in termo:
            buffer_pct = geral_cfg.get("buffer_producao_pct", 5)
            return {
                "sucesso": True,
                "regra": "quebra_producao",
                "titulo": "Buffer de Quebra de Produção",
                "explicacao": (
                    f"Aplica acréscimo de {buffer_pct}% sobre a quantidade do pedido para compensar perdas de processo, "
                    "arredondando para cima para definir a quantidade da Ordem de Fabricação (OF)."
                ),
                "parametros": {"buffer_producao_pct": buffer_pct},
            }

        return {
            "sucesso": True,
            "regra": termo,
            "titulo": f"Regras gerais relacionadas a '{termo}'",
            "parametros": cfg.get(termo, cfg.get("geral", {})),
            "explicacao": f"Parâmetros vigentes no arquivo de configuração do sistema para '{termo}'.",
        }
    except Exception as e:
        return _erro_estruturado(f"Falha ao explicar regra '{nome}': {str(e)}")
