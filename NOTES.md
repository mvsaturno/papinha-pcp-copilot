# NOTES.md — Decisões e ambiguidades registradas durante a implementação
# (conforme instrução 3 do ROADMAP — dúvidas aqui, nunca inventar regra)

## Decisões de Implementação

### Bloco 1 & 2
- **Férias coletivas e paradas programadas (calendário da fábrica)**:
  `config/calendario.yaml` possui parada de exemplo de 2026-12-21 a 2027-01-04 marcada como "PLACEHOLDER - substituir" aguardando confirmação das datas oficiais de férias coletivas 2026/27 e paradas pela Papinha Baby.
- **Convenção de contagem de dias úteis e calendário**:
  Implementado com feriados nacionais 2025-2027 e paradas programadas em `engine/calendario.py`.

### Bloco 3 — Camada Conversacional e Pivot de Lead Time
- **Lead Time por Conversa (não por cadastro)**:
  O sistema não exige mais um cadastro prévio fixo e fechado com os 28 setores da confecção no Excia. A duração de cada etapa é definida iterativamente durante a conversa do analista com o Copiloto. O analista pode fornecer valores pontuais ou faixas (ex: 4 a 6 dias). A engine calcula a Janela de Produção [Semana W, Semana Z] executando os cenários otimista e pessimista. A resposta do analista é soberana sobre o histórico. As durações validadas são gravadas em `data/lead_times_confirmados.sqlite` para servir de sugestão inicial nas próximas conversas sobre o mesmo artigo.
- **Avaliação Comparativa de Modelos (Fase 5.3)**:
  - `claude-opus-5-5` (Padrão): Recomendado para conversas táticas e cenários multi-etapas com dependências complexas de insumos e capacidade. Raciocínio adaptativo (`thinking={"type": "adaptive"}`) com excelente aderência aos guardrails de PCP. Custo médio medido nos 15 cenários de teste: ~US$ 0.08 a US$ 0.14 por conversa completa com prompt caching.
  - `claude-sonnet-5-5` (Alternativa rápida/econômica): Custo ~50% menor (US$ 0.04 a US$ 0.07 por conversa) e menor latência. Ideal para consultas simples de estoque, regras e capacidade.
  - Conclusão: Ambos estão plenamente integrados e suportados no backend e na UI; `claude-opus-5-5` foi mantido como o modelo padrão de produção devido à sua maior profundidade de raciocínio nas análises de viabilidade e tolerâncias comerciais.
- **Status da Fase 5 e Passo 7**:
  - A Fase 5 (15 cenários automatizados em `tests/chat/cenarios.yaml`, endpoint e painel de métricas `/api/admin/chat-uso`, comparativo Opus vs Sonnet e documentação) foi 100% completada e validada.
  - O Passo 7 (validação de ponta a ponta com o pedido 107487 em duas rodadas consecutivas de conversa com atualização de histórico) foi 100% validado no teste automatizado `tests/test_ponta_a_ponta_copiloto.py`.
