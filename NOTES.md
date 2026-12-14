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
  - `claude-opus-5-5` (Padrão): Recomendado para conversas táticas e cenários multi-etapas com dependências complexas de insumos e capacidade (`thinking={"type": "adaptive"}`).
  - `claude-sonnet-5-5` (Alternativa rápida/econômica): Opção mais leve e rápida para consultas diretas de estoque, regras e capacidade.
  - Medição real de custo, tokens e latência com a API da Anthropic pendente de execução na VM com chave e VPN (Passo 7).
- **Status da Fase 5 e Passo 7**:
  - Os testes automatizados locais validam a engine determinística, as ferramentas de chat, o fluxo ponta a ponta com fixtures (`tests/test_ponta_a_ponta_copiloto.py`), a segurança das rotas e o transporte HTTP simulado (`httpx2.MockTransport`).
  - A validação ponta a ponta com o modelo real da Anthropic e contra o ERP Excia na VM (Passo 7) permanece pendente até a execução no ambiente com `ANTHROPIC_API_KEY` e VPN.
