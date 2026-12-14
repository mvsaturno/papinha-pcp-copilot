"""
engine/simulacao.py — Simulação de cenários PCP sobre snapshot injetável (ContextoPedido).
Valida overrides com Pydantic, aplica em cópia isolada do contexto,
chama engine.analise.analisar() e computa o diff comparativo.
"""

from __future__ import annotations

import copy
from datetime import date
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from engine.models import ResultadoAnalise, CapacidadeSemanal
from engine.contexto import ContextoPedido
from engine.analise import analisar
from engine.sugestoes import normalizar_nome_setor


class OverridesSimulacao(BaseModel):
    """
    Schema de validação para parâmetros de simulação de cenário.
    Guardrail: overrides de dias aceitam apenas valores entre 0 e 60.
    """
    model_config = ConfigDict(extra="forbid")

    lead_times: Optional[Dict[str, Any]] = None
    quebra_pct: Optional[float] = None
    qtde_por_cor: Optional[Dict[str, float]] = None
    ignorar_capacidade: bool = False

    @model_validator(mode="before")
    @classmethod
    def rejeitar_campos_nao_suportados(cls, data: Any) -> Any:
        if isinstance(data, dict):
            nao_suportados = [
                k for k in ("calendario_extra", "semana_alvo", "semana_fim_producao")
                if k in data and data[k] is not None
            ]
            if nao_suportados:
                raise ValueError(
                    f"Parâmetro(s) de simulação não suportado(s): {', '.join(nao_suportados)}."
                )
            # Remove chaves com valor None para não falhar em extra="forbid"
            return {
                k: v for k, v in data.items()
                if k not in ("calendario_extra", "semana_alvo", "semana_fim_producao")
            }
        return data

    @field_validator("lead_times")
    @classmethod
    def validar_lead_times(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not v:
            return v
        for setor, val in v.items():
            if isinstance(val, (int, float)):
                iv = int(val)
                if not (0 <= iv <= 60):
                    raise ValueError(f"Duração do setor '{setor}' deve estar entre 0 e 60 dias (recebido: {val}).")
            elif isinstance(val, (list, tuple)):
                for item in val:
                    iv = int(item)
                    if not (0 <= iv <= 60):
                        raise ValueError(f"Duração do setor '{setor}' deve estar entre 0 e 60 dias (recebido: {item}).")
            elif isinstance(val, dict):
                for k in ("min", "max"):
                    if k in val:
                        iv = int(val[k])
                        if not (0 <= iv <= 60):
                            raise ValueError(f"Duração do setor '{setor}.{k}' deve estar entre 0 e 60 dias (recebido: {val[k]}).")
            else:
                raise ValueError(f"Formato inválido para lead time do setor '{setor}': {val}")
        return v


def simular(
    ctx: ContextoPedido,
    overrides: Optional[Union[Dict[str, Any], OverridesSimulacao]] = None,
    estrito: bool = False,
) -> ResultadoAnalise:
    """
    Executa a simulação determinística sobre um ContextoPedido.
    Aplica os overrides sobre uma CÓPIA do contexto e roda a mesma engine analítica.
    Calcula o diff contra a execução base se houver overrides.
    """
    hoje = date.today()

    if not ctx or not ctx.pedido:
        res_vazio = ResultadoAnalise(timestamp=hoje.isoformat(), data_analise=hoje)
        res_vazio.erros_entrada.append({
            "campo": "contexto",
            "mensagem": "Contexto do pedido vazio ou inválido para simulação."
        })
        return res_vazio

    # Validação de overrides
    if overrides is None:
        ov = OverridesSimulacao()
    elif isinstance(overrides, OverridesSimulacao):
        ov = overrides
    else:
        ov = OverridesSimulacao(**overrides)

    tem_overrides = bool(
        ov.lead_times
        or (ov.quebra_pct is not None)
        or ov.qtde_por_cor
        or ov.ignorar_capacidade
    )

    # Cópia isolada do contexto
    ctx_work = copy.deepcopy(ctx)
    cfg = copy.deepcopy(ctx_work.parametros or {})

    # Aplicação de overrides
    if ov.quebra_pct is not None:
        cfg.setdefault("geral", {})["buffer_producao_pct"] = float(ov.quebra_pct)

    if ov.qtde_por_cor:
        for linha in ctx_work.pedido.linhas:
            if linha.cor in ov.qtde_por_cor:
                linha.qtde_total = float(ov.qtde_por_cor[linha.cor])

    cap_work = ctx_work.capacidade_semanal
    if ov.ignorar_capacidade:
        cap_work = CapacidadeSemanal()

    lts_work = copy.deepcopy(ov.lead_times) if ov.lead_times else copy.deepcopy(ctx_work.lead_times)

    # Execução analítica
    res_sim = analisar(
        [ctx_work.pedido],
        ctx_work.mrp,
        cap_work,
        hoje,
        cfg,
        lead_times_informados=lts_work or None,
        estrito=estrito,
    )

    # Cálculo do diff se houver overrides
    if tem_overrides:
        res_base = analisar(
            [ctx.pedido],
            ctx.mrp,
            ctx.capacidade_semanal,
            hoje,
            ctx.parametros,
            lead_times_informados=ctx.lead_times or None,
            estrito=estrito,
        )
        diff = {
            "datas_inicio": {},
            "semana_sugerida": {},
            "veredito": {},
            "insumos_bloqueantes": {},
        }
        for c_base, c_sim in zip(res_base.pedidos, res_sim.pedidos):
            art = c_sim.artigo
            ini_b = c_base.cronograma.inicio_mais_tarde if c_base.cronograma else None
            if not ini_b and c_base.cronograma and c_base.cronograma.fases:
                ini_b = c_base.cronograma.fases[0].inicio
            ini_s = c_sim.cronograma.inicio_mais_tarde if c_sim.cronograma else None
            if not ini_s and c_sim.cronograma and c_sim.cronograma.fases:
                ini_s = c_sim.cronograma.fases[0].inicio

            dt_b = ini_b.isoformat() if ini_b else None
            dt_s = ini_s.isoformat() if ini_s else None
            if dt_b != dt_s:
                diff["datas_inicio"][art] = {"base": dt_b, "simulada": dt_s}
            if c_base.sugestao_semana != c_sim.sugestao_semana:
                diff["semana_sugerida"][art] = {"base": c_base.sugestao_semana, "simulada": c_sim.sugestao_semana}
            if c_base.veredito != c_sim.veredito:
                diff["veredito"][art] = {"base": c_base.veredito, "simulada": c_sim.veredito}
            bloq_b = [i.cod_insumo for i in c_base.insumos if i.status == "FALTA"]
            bloq_s = [i.cod_insumo for i in c_sim.insumos if i.status == "FALTA"]
            if bloq_b != bloq_s:
                diff["insumos_bloqueantes"][art] = {"base": bloq_b, "simulada": bloq_s}

        res_sim.diff = diff

    return res_sim
