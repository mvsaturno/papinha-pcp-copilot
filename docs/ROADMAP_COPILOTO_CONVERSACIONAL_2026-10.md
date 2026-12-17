# Roadmap — Copiloto Conversacional de PCP (pivot de produto)

Data: 13/10/2026
Origem: sugestão do gerente de PCP da Papinha Baby, repassada por Marcos no mesmo dia.
Este documento **substitui** a parte de lead times da Sprint 5 e **promove** a Sprint 6
(`docs/REVISAO_FEEDBACK_GESTOR_2026-09.md`, Parte C) de "fase 2, depois que a 5 terminar" para
entregável principal. As correções de bugs da Sprint 5 (seções A3–A8 do documento anterior) continuam
de pé e valem como estão — não foram afetadas por este pivot.

---

## 0. O que o gerente disse, e o que isso muda

> "O mercado está mudando muito rapidamente. Agora recebemos pedidos com prazos bem menos elásticos e
> precisamos dar conta de demandas mais imprevisíveis. Os lead times de cada etapa estão cada vez mais
> fluidos — não faz mais tanto sentido ter um valor fixo cadastrado por setor. O próprio agente de IA
> pode perguntar ao analista o lead time de cada etapa do fluxo (puxando os fluxos corretos) e montar o
> cronograma em potencial daquele pedido. Cada artigo pode ter um lead time diferente, dependendo do
> pedido — isso a gente trata internamente."

Duas implicações diretas, nessa ordem de importância:

1. **Lead time deixa de ser dado de cadastro e passa a ser dado de conversa.** Em vez de uma tabela
   fixa `setor → dias`, o copiloto pergunta ao analista, pedido a pedido (ou artigo a artigo), qual a
   duração de cada etapa. Isso **elimina a dependência** da tabela completa de 28 setores que eu ia
   pedir ao gestor na Sprint 5 original — boa notícia, menos trabalho de cadastro, e o dado fica sempre
   atualizado porque vem de quem está decidindo naquele momento.
2. **O escopo do produto cresce.** De "analisar um pedido pelo número" para "copiloto que conversa sobre
   o PCP em geral, sempre consultando a API do Excia". A análise de pedido vira **uma das** coisas que o
   copiloto sabe fazer, não a única.

**O que NÃO muda:**
- A engine determinística (cronograma backward, capacidade, insumos/MRP) continua sendo a única fonte
  de cálculo. O copiloto nunca calcula data de cabeça — ele monta os parâmetros (lead times informados,
  overrides) e chama a mesma engine de sempre.
- As correções de bugs da Sprint 5 original (contagem de dias, sugestão explícita com semana de
  produção, aritmética de semanas na virada de ano, insumo em falta sem data inventada, malha duplicada
  em três linhas, "Cor Divergente" falso positivo) continuam necessárias e independentes deste pivot.
- O calendário (feriados, férias coletivas) **continua cadastro estático**, não vira pergunta de
  conversa — é dado da empresa como um todo, não varia por pedido/artigo. Mantém o plano original:
  `config/calendario.yaml`, cadastrado uma vez, revisado quando mudar.
- Os adapters da API do Excia (`api/pedido_adapter.py`, `mrp_adapter.py`, `capacidade_adapter.py`,
  `fluxo_adapter.py`, `setor_adapter.py`) continuam sendo a única porta de entrada aos dados reais —
  somente leitura, sem mudança de permissão necessária além do que já temos.
- A resposta de 08/10 sobre MCP vs tool use continua valendo: isto é tool use direto na API da
  Anthropic, não MCP (ver `REVISAO_FEEDBACK_GESTOR_2026-09.md`, seção C0).

---

## 1. Antes vs. depois

| | Antes (Sprint 4 em produção + Sprint 5 original) | Depois (este roadmap) |
|---|---|---|
| Interface | Formulário: campo de número de pedido → card de resultado | Chat: qualquer pergunta sobre PCP, com cards embutidos nas respostas |
| Lead time por etapa | Cadastro fixo (`lead_times.yaml`), um valor por setor, igual para todo artigo | Perguntado na conversa, por pedido/artigo, com sugestão de referência |
| Fonte da sequência de etapas | API (`Fluxo/:codigo` via `ParteProdutoLista`) — **sem mudança** | Igual |
| Calendário (feriados/férias) | Cadastro fixo (`calendario.yaml`) | Igual — continua cadastro fixo |
| Casos de uso | 1: analisar pedido por número | N: analisar pedido, simular cenário, consultar estoque, consultar capacidade, explicar uma regra, comparar dois artigos, etc. |
| Quem decide o lead time de cada etapa | Ninguém — vinha hardcoded | O analista, na hora, pelo chat — "isso a Papinha trata internamente" |
| Resultado do cronograma | Uma data única | Uma data única (se o analista der valores pontuais) **ou** uma janela [semana W, semana Z] (se der faixas) |

---

## 2. Princípios de design (mantidos + um novo)

Os quatro princípios da Parte C do documento anterior continuam valendo:

- A IA nunca calcula data, quantidade ou veredito — isso é sempre a engine Python.
- Somente leitura na API do Excia.
- Todo número exibido é rastreável a uma chamada de ferramenta.
- Overrides sempre visíveis ("Simulação: Lavanderia 6d — informado pelo analista nesta conversa").

**Princípio novo, decorrente do pivot:** *lead time é sempre perguntado antes de calcular, nunca
assumido em silêncio.* A engine se recusa a montar um cronograma completo se faltar a duração de
alguma etapa do fluxo real do artigo — ela devolve a lista do que falta, e é job do agente perguntar
isso ao analista em português antes de tentar de novo. Isso é o mesmo princípio de "não inventar
número" de antes, levado ao grão de cada etapa em vez de um cadastro inteiro.

---

## 3. O mecanismo central: montar cronograma perguntando o que falta

Este é o núcleo técnico do pivot — tudo o resto do roadmap depende de como isso funciona.

```
Analista: "Analisa o pedido 107487"
   │
   ▼
Agente chama ferramenta buscar_pedido(107487)
   → pedido, artigo, cor, entrega: 25/01/2027
   │
   ▼
Agente chama ferramenta obter_fluxo_do_artigo(codigo_artigo)
   → via API real (ParteProdutoLista → Fluxo/:codigo, já funciona hoje)
   → sequência real de 28 etapas: PCP, TECELAGEM, TINTURARIA, ..., EMBALAGEM
   │
   ▼
Agente chama ferramenta montar_cronograma(pedido, fluxo, lead_times_informados={})
   → a engine tenta montar com o que tem: nada informado ainda
   → devolve PendenciaLeadTime(faltantes=[
        {"setor": "TECELAGEM", "sugestao_dias": 5, "origem_sugestao": "último usado neste artigo, em 12/09"},
        {"setor": "TINTURARIA", "sugestao_dias": 18, "origem_sugestao": "genérico, nunca confirmado p/ este artigo"},
        ... (uma entrada por etapa do fluxo real)
     ])
   │
   ▼
Agente pergunta ao analista, em português, mostrando as sugestões:
   "Para este pedido, preciso da duração de cada etapa. Tenho sugestões de uso anterior/genéricas —
    pode confirmar ou ajustar:
    • Tecelagem: 5 dias (última vez usada neste artigo) — confirma?
    • Tinturaria: 18 dias (sugestão genérica, nunca confirmada para este artigo) — qual valor usar?
    • Lavanderia: 9 dias (última vez usada) — confirma?
    ... "
   │
   ▼
Analista responde (pode confirmar tudo de uma vez, ajustar só uma, ou dar todas de uma vez
na primeira pergunta — o agente aceita qualquer forma de resposta em linguagem natural)
   │
   ▼
Agente chama montar_cronograma(pedido, fluxo, lead_times_informados={TECELAGEM: 5, TINTURARIA: 20, ...})
   → agora completo → engine calcula o cronograma real (backward scheduling, igual a hoje)
   → cada etapa no card final é marcada: "informado pelo analista" ou "sugestão aceita sem alteração"
   │
   ▼
Agente mostra o card de resultado (igual ao de hoje: cronograma, capacidade, insumos, veredito),
com o rodapé "Lead times desta simulação: 6 informados, 2 sugestões aceitas — nenhum hardcoded."
```

**Sobre as sugestões (`sugestao_dias`):** elas não são "o cadastro disfarçado de pergunta". São só um
ponto de partida pra agilizar a conversa — o analista nunca é obrigado a aceitar. Duas fontes possíveis,
em ordem de prioridade:
1. **Último valor confirmado para este artigo específico**, se existir (ver seção 4 — persistência leve).
2. **Um valor genérico de referência**, vindo de um `lead_times_sugeridos.yaml` pequeno (os mesmos
   números que já temos hoje no código, recicláveis como ponto de partida — não precisam da tabela
   completa de 28 setores do gestor, só o que já está no `setor_adapter.py` atual serve de semente).

Isso resolve de forma elegante um problema que a Sprint 5 original ia enfrentar: não sabíamos os 28
valores reais do Excia, e agora nem precisamos saber — quem sabe é o analista, a cada pedido.

---

## 3.1. Faixas (min–max) por etapa → janela de produção

Extensão pedida por Marcos em 13/10: em vez de um valor único por etapa, o analista pode informar uma
**faixa** — "Tecelagem: de 4 a 6 dias". Faz sentido dado o motivo do pivot (lead times fluidos e
incertos): forçar um número único quando a realidade é "depende" é precisão falsa. A engine aceita as
duas formas na mesma pergunta: "5 dias" vira `min=max=5` (igual a hoje, caso particular); "de 4 a 6"
vira `min=4, max=6`.

**O que a engine faz com a faixa:** roda o mesmo cálculo de cronograma (forward, a partir de hoje ou da
emissão da OF) **duas vezes** — uma com o mínimo de cada etapa, outra com o máximo:

- **Cenário otimista** (todos os mínimos): termina mais cedo → semana **W**.
- **Cenário pessimista** (todos os máximos): termina mais tarde → semana **Z**.
- **Janela de produção**: de W até Z. Se toda etapa tiver faixa de largura zero (valor único), `W = Z`
  e o resultado é idêntico ao de hoje — a faixa é uma generalização do mecanismo, não um modo à parte.

Exemplo ilustrativo (fluxo real do 107487, números fictícios):

| Etapa | Faixa informada | Usado no cenário otimista | Usado no cenário pessimista |
|---|---|---|---|
| Tecelagem | 4–6 dias | 4 | 6 |
| Tinturaria | 16–20 dias | 16 | 20 |
| Lavanderia | 9 dias (valor único) | 9 | 9 |

→ "Produção pode terminar entre a semana **2702** (cenário otimista) e a semana **2705** (pessimista)."

**Como isso entra na checagem de capacidade e no veredito** — comparado nos dois extremos, não só num
ponto:
- **Mesmo no cenário pessimista (Z) cabe na semana alvo** → verde, sem ressalva.
- **Cabe no cenário otimista (W) mas não no pessimista (Z)** → amarelo, com o motivo explícito: "Viável
  se os lead times reais ficarem perto do mínimo informado; no pior cenário estoura a semana alvo em N
  semanas — acompanhar de perto."
- **Nem o cenário otimista (W) cabe** → vermelho, como hoje; a nova data proposta ao comercial usa o
  cenário pessimista (Z) como base — mais conservador é mais seguro para prometer ao cliente.

Uma janela [W, Z] é uma resposta mais honesta do que uma data única: reflete a incerteza real que o
gerente descreveu, em vez de fingir uma precisão que a própria empresa diz não ter mais.

---

## 4. Decisão de design — resolvida em 13/10/2026

Confirmado por Marcos em 13/10: **persistir o que o analista responde, sempre como sugestão — nunca
aplicado automaticamente.** Dois ajustes fechados junto com a confirmação:

- **"Guardar e informar o usuário":** toda vez que o copiloto for perguntar o lead time de uma etapa
  para um artigo que já teve resposta antes, ele **mostra explicitamente** a última definição ("da
  última vez, em 28/09, você informou 4–6 dias para Tecelagem neste artigo") — nunca aplica em
  silêncio. `data/lead_times_confirmados` guarda `(codigo_artigo, setor, dias_min, dias_max,
  confirmado_por, confirmado_em)` — um valor único fica `dias_min = dias_max`; a sugestão da próxima
  vez já sai no mesmo formato que o analista deu (ponto ou faixa).
- **"A decisão dele no chat é soberana":** a resposta do analista nesta conversa **sempre** prevalece
  sobre sugestão, histórico ou valor genérico — sem exceção, sem segunda confirmação pedida pelo
  agente. Isso vira regra explícita no system prompt (seção 8, PASSO 5): o agente nunca questiona nem
  tenta "corrigir" uma resposta comparando com o histórico. No máximo, se o valor for muito diferente
  do último usado, pode mencionar isso uma vez — mas segue com o que o analista confirmar.

Outras duas perguntas menores, que assumo com uma resposta padrão abaixo (sem bloquear o início):

- **Quem usa o chat:** assumo que é uso interno do PCP (os mesmos usuários que hoje têm login no
  admin), não comercial nem cliente final. Se isso mudar, a trilha de auditoria e as permissões mudam.
- **Uma conversa, um pedido, ou vários:** assumo que o copiloto deve aguentar trocar de assunto na mesma
  conversa ("agora olha o pedido 94736") sem precisar abrir um chat novo — já é o desenho natural de um
  agente com tool use (cada chamada de ferramenta leva o número do pedido), só estou deixando explícito
  porque muda um pouco a lógica de cache por sessão da Parte C original (que assumia "1 pedido por
  conversa" como contexto único).

---

## 5. Sprints revisadas

### Sprint 5 (revisada e reduzida) — Fundação: engine parametrizável + correções de bugs

Objetivo: a engine para de ler lead time de qualquer cadastro fixo e passa a recebê-lo como parâmetro
explícito, sempre. Isso é pré-requisito técnico para a Sprint 6 — sem isso, não tem como o chat
"perguntar e usar a resposta".

1. **Refatorar `engine/cronograma.py`:** `montar_cronograma()` passa a receber um dict
   `lead_times_informados: dict[str, tuple[int, int]]` (chave = nome normalizado do setor, valor =
   `(dias_min, dias_max)` — um valor único é `(N, N)`) em vez de instanciar `SetorAdapter()`
   internamente para resolver duração. Se uma etapa do fluxo real não está no dict, a função devolve um
   objeto `PendenciaLeadTime` (ver seção 3) em vez de calcular com um valor inventado. **Nenhum
   fallback silencioso.**
2. **Nova função `engine/cronograma.py:montar_janela_producao()`:** recebe o mesmo
   `lead_times_informados` (com faixas) e chama `montar_cronograma()` duas vezes internamente — uma
   com `dias_min` de cada etapa, outra com `dias_max` — devolvendo
   `JanelaProducao(cenario_otimista: Cronograma, cenario_pessimista: Cronograma, semana_w: int,
   semana_z: int)`. Quando todas as faixas são degeneradas (`min == max`), `semana_w == semana_z` e o
   comportamento é idêntico ao `montar_cronograma()` único de hoje — ver seção 3.1.
3. **`api/setor_adapter.py` muda de papel:** deixa de ser "a fonte do lead time" e vira
   `gerador_de_sugestao(codigo_artigo, setor) -> SugestaoLeadTime(dias_min, dias_max, origem)`,
   consultando primeiro `data/lead_times_confirmados` e caindo para `config/lead_times_sugeridos.yaml`
   (os valores atuais do código, reaproveitados como semente de `(N, N)`) se não houver histórico. Esse
   arquivo eu já posso criar com os valores que já existem no `setor_adapter.py` de hoje — não preciso
   esperar nenhuma tabela do gestor.
4. **Calendário (sem mudança de plano):** `config/calendario.yaml` + `engine/calendario.py`, exatamente
   como descrito no `PROMPT 1` original (Parte B, PASSO 2) — ainda preciso das datas de férias coletivas
   com você/gestor, mas isso é independente do pivot de lead time.
5. **Bugs do feedback original (A3–A8), sem mudança:** contagem de dias coerente com as datas exibidas,
   sugestão com semana de produção explícita, correção da aritmética de semanas na virada de ano,
   insumo em falta sem data inventada, malha duplicada em três linhas no relatório, "Cor Divergente"
   falso positivo via API. Ver `PROMPT 1` original, PASSOs 3–6 — continuam valendo como estão.
6. Testes: `montar_cronograma`/`montar_janela_producao` com `lead_times_informados` completo (calcula
   normal, inclusive faixas não degeneradas) e incompleto (devolve `PendenciaLeadTime` com a lista certa
   de setores faltantes).

Esforço: 3–4 dias (menor que a Sprint 5 original, porque elimina o trabalho de cadastro manual de 28
setores — agora é só refatorar a engine para receber parâmetro em vez de ler de um arquivo).

### Sprint 6 (entregável principal) — Copiloto Conversacional

Reaproveita quase integralmente o `PROMPT 2` da Parte C do documento anterior (Fases 1–5), com dois
ajustes:

- **Fase 1 (Contexto/Simulação):** `engine/simulacao.py` passa a expor `montar_janela_producao()` (com
  `PendenciaLeadTime` quando faltar etapa) como a interação padrão, não como um "modo avançado de
  override". É o caminho principal, não uma exceção.
- **Fase 2 (Ferramentas):** a ferramenta principal é `montar_cronograma(pedido, lead_times_informados)`,
  aceitando ponto ou faixa por etapa (ver seção 3.1) e devolvendo cronograma único **ou** janela
  [W, Z] conforme o que foi informado; mais `sugerir_lead_time(codigo_artigo, setor)` para o agente
  mostrar a sugestão (com histórico, se houver) antes de perguntar. As demais ferramentas da lista
  original (`buscar_pedido`, `consultar_estoque`, `consultar_capacidade`, `consultar_calendario`,
  `listar_ofs`, `explicar_regra`) continuam exatamente como estavam.
- **System prompt (Fase 3):** instrução central do pivot: "Antes de montar qualquer cronograma, você
  precisa da duração de CADA etapa do fluxo real do artigo — um valor único ou uma faixa (min–max). Se
  a ferramenta devolver `PendenciaLeadTime`, pergunte ao analista as etapas faltantes, mostrando a
  sugestão/histórico quando houver e deixando claro que é só sugestão. A resposta do analista nesta
  conversa é sempre soberana — nunca questione ou substitua por conta própria. Se o resultado vier como
  janela (W a Z), apresente os dois extremos, nunca só um número escondendo a incerteza."
- Fases 4 (interface) e 5 (qualidade/custo) seguem como estavam.

Esforço: 2–3 semanas para o MVP (igual à estimativa original — o mecanismo de pergunta de lead time
é só mais um fluxo de ferramenta dentro do que já estava desenhado, não um módulo à parte).

---

## 6. Pendências, atualizadas pelo pivot

**Caiu da lista** (não precisa mais, boa notícia): a tabela completa de dias por setor que eu ia pedir
ao gestor para os 28 setores do fluxo L13. Isso agora é dado de conversa, não de cadastro.

**Continua de pé:**
1. Datas das férias coletivas 2026/27 e demais paradas/pontes — ainda necessário para
   `config/calendario.yaml` (Sprint 5, item 3 acima). Isso não mudou com o pivot.
2. E-mail ao suporte oficial da Excia sobre endpoint de calendário (a pergunta sobre lead time por setor
   pode ser retirada do e-mail — não faz mais sentido perguntar, já que decidimos não depender da API
   pra isso).
3. Cronograma impresso da OF 270363 no Excia — ainda ajuda a fechar a convenção de contagem de dias
   (Sprint 5, item 4), independente do pivot.
4. **Nova, decorrente deste documento:** sua confirmação sobre a seção 4 (persistir sugestão por artigo
   ou sempre perguntar do zero) antes de eu travar o desenho da Fase 1 da Sprint 6.

---

## 7. Próximo passo

Decisões fechadas (seção 4) e mecanismo de faixas especificado (seção 3.1) — nada mais bloqueia o
início. O `PROMPT` consolidado está na seção 8, pronto para colar num agente de código.

---

## 8. PROMPT consolidado — Sprint 5 revisada + Sprint 6, pronto para colar num agente de código

```text
Você vai trabalhar no projeto "papinha-pcp-copilot" (FastAPI + engine Python, UI em ui/index.html,
integração com o ERP Excia via api/*_adapter.py). ANTES de editar qualquer arquivo, leia nesta ordem:
  1. docs/ROADMAP_COPILOTO_CONVERSACIONAL_2026-10.md (este documento) — inteiro, é o plano vigente.
  2. docs/REVISAO_FEEDBACK_GESTOR_2026-09.md — Parte A (causa raiz dos bugs A3-A8) e Parte B, PASSOs
     3-6 (correções que continuam valendo sem mudança) e Parte C, seção C0 (por que isto é tool use,
     não MCP).

PRINCÍPIOS (não negociáveis, do documento acima)
- A IA nunca calcula data, quantidade ou veredito — sempre a engine Python.
- Lead time nunca é assumido em silêncio: se faltar a duração de alguma etapa do fluxo real do
  artigo, a engine devolve PendenciaLeadTime e é o agente quem pergunta ao analista — nunca um
  fallback automático vira resposta final sem o analista ter visto e aceitado.
- A resposta do analista na conversa é SEMPRE soberana sobre sugestão, histórico ou valor genérico.
- Lead time pode ser ponto (N dias) ou faixa (min-max dias) — ponto é o caso particular min=max.
- Somente leitura na API do Excia. Nenhuma ferramenta chama POST/PATCH/DELETE.
- Todo número exibido é rastreável a uma chamada de ferramenta, com a trilha visível na UI.
- Sem números mágicos fora de config/. Dúvida de regra de negócio -> NOTES.md, nunca inventar.
- Commits pequenos, um por passo, em português, prefixo fix:/feat:/refactor:. Rodar
  `python -m pytest tests/ -q` antes e depois de cada passo.

PASSO 0 — Sincronizar e confirmar estado
1. `git status`, `git pull` — confirmar que está em cima do commit mais recente da branch de trabalho.
2. Rodar a suíte de testes; deve estar 100% verde antes de começar (era o estado em 13/10/2026).

PASSO 1 — Modelos novos (engine/models.py)
Adicionar, sem remover nada existente:
  @dataclass
  class SugestaoLeadTime:
      dias_min: int
      dias_max: int
      origem: str          # "ultimo_confirmado" | "generico" | "sem_sugestao"
      confirmado_em: Optional[date] = None   # quando origem == ultimo_confirmado

  @dataclass
  class PendenciaLeadTime:
      setores_faltantes: list[str]           # nomes normalizados, na ordem do fluxo real
      sugestoes: dict[str, SugestaoLeadTime]  # chave = mesmo nome; pode estar vazio p/ um setor

  @dataclass
  class JanelaProducao:
      cenario_otimista: Cronograma
      cenario_pessimista: Cronograma
      semana_w: int   # AASS, fim do cenário otimista
      semana_z: int   # AASS, fim do cenário pessimista (semana_w == semana_z se não há faixa real)

PASSO 2 — engine/cronograma.py parametrizável (substitui a leitura de SetorAdapter)
1. `montar_cronograma(linha, match, hoje, cfg, lead_times_informados: dict[str, tuple[int,int]])`:
   para cada etapa do fluxo real (via FluxoAdapter, sem mudança), resolver a duração a partir de
   `lead_times_informados[nome_normalizado]`. Se a chave não existir, NÃO usar fallback (remover a
   leitura de SetorAdapter.obter_lead_time_fase daqui) — em vez disso, acumular o nome do setor que
   falta e, ao final, se houver algum faltante, retornar PendenciaLeadTime em vez de Cronograma
   (mudar o tipo de retorno para `Cronograma | PendenciaLeadTime`, ajustar os chamadores).
   Quando o valor informado for uma faixa não degenerada (min != max), usar `min` para este cálculo
   (ele é sempre chamado uma vez internamente por `montar_janela_producao`, nunca direto com faixa).
2. Nova função `montar_janela_producao(linha, match, hoje, cfg, lead_times_informados) ->
   JanelaProducao | PendenciaLeadTime`: monta dois dicts auxiliares (`{k: v[0] for k,v in ...}` e
   `{k: v[1] for k,v in ...}`), chama `montar_cronograma` com cada um (reaproveitando
   `ajustar_cronograma_backward` como hoje, se aplicável a cada cenário), e devolve `JanelaProducao`
   com `semana_w = cenario_otimista.semana_fim_aass`, `semana_z = cenario_pessimista.semana_fim_aass`.
   Testar explicitamente o caso degenerado (todas as faixas min=max) -> semana_w == semana_z e os dois
   cronogramas idênticos.
3. `api/setor_adapter.py`: renomear/reescrever para expor
   `gerar_sugestao(codigo_artigo: str, setor: str) -> SugestaoLeadTime`, consultando primeiro
   `data/lead_times_confirmados` (PASSO 3) e caindo para `config/lead_times_sugeridos.yaml` (semear
   com os valores hoje hardcoded em `_LEAD_TIMES_PADRAO_SETORES`, como `(N, N)` cada) se não houver
   histórico; se nem isso existir, `origem="sem_sugestao"` com `dias_min=dias_max=0` e a UI/agente
   tratam isso como "sem sugestão, preciso do valor do zero".

PASSO 3 — Persistência leve de confirmações (nova)
1. `data/lead_times_confirmados.sqlite` (schema mínimo: codigo_artigo, setor, dias_min, dias_max,
   confirmado_por, confirmado_em — chave única em codigo_artigo+setor, UPSERT a cada confirmação).
   Adicionar ao .gitignore (mesmo padrão de data/*.db já existente).
2. `engine/persistencia_lead_time.py`: `buscar_ultimo(codigo_artigo, setor) -> Optional[SugestaoLeadTime]`
   e `confirmar(codigo_artigo, setor, dias_min, dias_max, confirmado_por)`.
3. Testes com um sqlite temporário (tmp_path do pytest) — não usar o arquivo real nos testes.

PASSO 4 — Calendário (sem mudança de desenho; ver PROMPT 1 original, Parte B PASSO 2)
Implementar config/calendario.yaml + engine/calendario.py exatamente como especificado lá. Datas de
férias coletivas: usar o que o Marcos já tiver fornecido; se ainda não tiver, deixar uma parada de
exemplo claramente marcada "PLACEHOLDER - substituir" e registrar em NOTES.md.

PASSO 5 — Bugs do feedback (A3-A8), sem mudança de desenho
Implementar PROMPT 1 original (docs/REVISAO_FEEDBACK_GESTOR_2026-09.md, Parte B), PASSOs 3, 4, 5, 6 —
contagem de dias coerente, sugestão com semana de produção explícita, aritmética de semanas na virada
de ano, insumo em falta sem data inventada, malha duplicada em três linhas, "Cor Divergente" falso
positivo via API. Esses passos não dependem do pivot de lead time e podem ser feitos em paralelo ao
PASSO 1-3 acima se o agente trabalhar em arquivos diferentes.

PASSO 6 — Camada conversacional (reaproveita Parte C do PROMPT 2 original, Fases 1-5, com os ajustes
abaixo — ler a Parte C inteira primeiro, este passo só lista o que MUDA em relação a ela)
1. Fase 1 (contexto/simulação): engine/contexto.py e engine/simulacao.py como já especificados lá,
   mas `simular()` usa `montar_janela_producao` (PASSO 2) em vez de `montar_cronograma` direto.
2. Fase 2 (ferramentas) — lista revisada:
     buscar_pedido(numero)
     obter_fluxo_do_artigo(codigo_artigo)          # NOVA: expõe FluxoAdapter como ferramenta de 1a classe
     sugerir_lead_time(codigo_artigo, setor)       # NOVA: chama gerar_sugestao (PASSO 2.3)
     montar_cronograma(numero_pedido, lead_times_informados)
       # NOVA assinatura: lead_times_informados: dict[str, {"min": int, "max": int}]
       # devolve: {"status": "pendente", "faltantes": [...], "sugestoes": {...}}
       #       ou {"status": "ok", "semana_w": int, "semana_z": int, "cronograma_otimista": {...},
       #           "cronograma_pessimista": {...}, "veredito": "...", "motivos": [...]}
     consultar_estoque(cod_insumo, cod_cor=None)
     consultar_capacidade(semana_ini, semana_fim)
     consultar_calendario(data_ini, data_fim)
     listar_ofs(numero_pedido=None, codigo_artigo=None)
     explicar_regra(nome)
   Confirmar_lead_time(codigo_artigo, setor, dias_min, dias_max)  # NOVA: grava via PASSO 3.2, chamada
     pelo agente depois que o analista responde, ANTES de rechamar montar_cronograma
3. Fase 3 (system prompt): usar o texto da seção 5 (Sprint 6) deste roadmap como base da instrução
   central, mais o glossário/regras já especificados na Parte C original.
4. Fases 4 (interface) e 5 (qualidade/custo): como na Parte C original, com um ajuste na Fase 4.2 — a
   UI do card de resultado precisa saber renderizar tanto um cronograma único (semana_w == semana_z)
   quanto uma janela (duas datas de término, duas timelines ou uma timeline com faixa visual).

PASSO 7 — Validação de ponta a ponta
1. Rodar o fluxo completo com o pedido 107487: pedir ao chat para analisá-lo, responder com faixas
   propositalmente diferentes em pelo menos duas etapas, confirmar que a janela [W, Z] sai coerente e
   que o veredito reflete os dois cenários (ver seção 3.1 para os três casos: verde/amarelo/vermelho).
2. Repetir a mesma pergunta para o mesmo artigo em uma nova conversa e confirmar que a sugestão mostrada
   agora reflete o que foi confirmado na primeira rodada (PASSO 3), e que uma resposta diferente do
   analista nesta segunda rodada prevalece sem o agente questionar.
3. Atualizar README.md e NOTES.md com o novo fluxo (lead time por conversa, não por cadastro).
```

---

## 9. Revisão do Bloco 1 (commit `3e5d815`, 13/10/2026) — correções obrigatórias antes do Bloco 2

Revisão feita puxando o diff real (`git diff a2f0469 3e5d815`), não o resumo reportado pelo agente.
`engine/models.py` está correto, igual ao especificado no PASSO 1. Mas `engine/cronograma.py` e
`engine/analise.py` têm três problemas — um deles quebra a aplicação em produção hoje. **Bloco 2
(PASSO 4 calendário / PASSO 5 bugs A3-A8) só deve começar depois desses três pontos corrigidos e
testados.**

### PROMPT — colar no Antigravity

```text
Revisão do Bloco 1 (commit 3e5d815) encontrou 3 problemas em engine/cronograma.py e
engine/analise.py. Corrigir os três, nesta ordem, antes de iniciar qualquer tarefa do Bloco 2.

PROBLEMA 1 (CRÍTICO — quebra a produção agora) — app.py e engine/orquestrador.py NÃO foram
alterados neste commit: a chamada em produção continua sendo
analisar(pedidos, mrp, cap, hoje, CONFIG, resultado), sem passar lead_times_informados. Como esse
parâmetro é opcional e hoje ninguém o preenche (o chat ainda não existe), montar_cronograma()
recebe lts_norm vazio, todo setor de todo fluxo cai em setores_faltantes, e TODO pedido analisado
hoje — incluindo o 107487 que o Alexandre está testando — devolve PendenciaLeadTime. Resultado:
veredito fixo "AMARELO", sem semana sugerida, sem cronograma algum, para 100% dos pedidos. Isso é
uma regressão total do caso de uso que está em uso real agora, não um caso de borda.

Correção exigida: enquanto o chat (PASSO 6) não existir, montar_cronograma() precisa continuar
produzindo um cronograma utilizável mesmo sem lead_times_informados completo, usando
automaticamente o valor de gerar_sugestao() (api/setor_adapter.py, já implementado no PASSO 2)
como valor efetivo para qualquer etapa que não veio no dict informado — min e max da sugestão,
nunca um fallback diferente. Ajustar também engine/analise.py: quando QUALQUER etapa foi resolvida
via sugestão automática (não por um valor vindo de lead_times_informados), marcar o card
resultante com um aviso explícito e visível (ex.: flag "lead_time_sugerido_nao_confirmado": true,
e incluir nos motivos/avisos do veredito algo como "Lead time de N etapa(s) ainda não confirmado
pelo analista — usando sugestão: <origem>"). O veredito não precisa virar AMARELO automaticamente
por isso (mantém a lógica normal de _decidir_veredito), mas o aviso tem que aparecer no card e na
UI atual, para o gestor sempre saber que aquele cronograma usa valor sugerido, não confirmado — é
isso que cumpre o princípio "lead time nunca é assumido em silêncio" sem derrubar o uso diário da
aplicação. PendenciaLeadTime só deve ser devolvida quando gerar_sugestao() também não tiver
nenhuma sugestão (origem="sem_sugestao", dias_min=dias_max=0) para aquela etapa — nesse caso sim,
não há nenhum número para usar, e cai no fluxo de pendência real.

PROBLEMA 2 — a função _calcular_pcp_dias() (cálculo da duração da etapa PCP a partir do status do
insumo: OK_ESTOQUE→2d, via tinturaria→14d, via tecelagem→21d, via compra/FALTA→28d) foi apagada
inteiramente, e o parâmetro match de montar_cronograma() ficou sem uso (pcp_dias virou um valor
fixo "= 2"). Essa lógica é independente do pivot de lead-time-por-conversa — ela decide a duração
de UMA etapa (PCP) a partir da disponibilidade real do insumo no MRP, não de um cadastro estático,
e segue necessária. Restaurar _calcular_pcp_dias() (pode ter outro nome) e voltar a usá-la para
resolver a duração da etapa PCP a partir de match/match.insumos, exatamente como antes do commit
3e5d815 — a única mudança deve ser que as OUTRAS etapas (não-PCP) agora vêm de
lead_times_informados/sugestão em vez do cadastro YAML antigo. Se o analista informar
explicitamente um valor para "PCP" no chat (lead_times_informados), esse valor informado prevalece
sobre o cálculo automático — a sovereignty da resposta do analista (seção 4 do ROADMAP) vale também
para PCP.

PROBLEMA 3 — em montar_cronograma(), o bloco de matching por substring:
    for k in lts_norm:
        if k == f_norm or k in f_norm or f_norm in k:
            matched_key = k
é perigoso porque normalizar_nome_setor() (api/setor_adapter.py) só remove acento/caixa, sem
tabela de aliases. Isso pode copiar o lead time confirmado de uma etapa (ex. "COSTURA") para outra
etapa totalmente diferente cujo nome normalizado contém ou é contido pelo primeiro (ex.
"QUAL_COSTURA", "SUB_COSTURA") — sem nunca sinalizar pendência nem perguntar nada ao analista.
Isso viola diretamente o princípio "nunca assumir lead time em silêncio" do projeto.
Correção exigida: remover o matching por substring. Cada etapa do fluxo real (todos_setores) só é
considerada resolvida se normalizar_nome_setor(etapa) tiver uma correspondência EXATA em lts_norm
(ou, com a correção do Problema 1, em gerar_sugestao()). Qualquer etapa sem correspondência exata
usa a sugestão (Problema 1) ou cai em setores_faltantes/pendência real, nunca herda o valor de uma
etapa de nome parecido. Se no futuro houver necessidade real de tratar sinônimos de nome de setor
(ex.: a API da Excia usar grafias diferentes para a mesma etapa), isso deve ser uma tabela explícita
de aliases, revisada por nós, nunca um match heurístico por substring.

VALIDAÇÃO OBRIGATÓRIA antes de reportar o Bloco 1 como concluído:
1. Teste de regressão cobrindo exatamente o cenário de produção atual: chamar
   analisar_pedido_por_numero(numero, CONFIG) SEM nenhum lead_times_informados (como app.py faz
   hoje) para um pedido real (ex. equivalente ao 107487) e assertar que o resultado tem um
   cronograma válido (não None) e o aviso de "sugestão não confirmada" presente — nunca
   PendenciaLeadTime nesse caminho, a menos que genuinamente não haja nenhuma sugestão disponível.
2. Teste cobrindo o Problema 2: um match com insumo em status "FALTA" (ou outro status não-estoque)
   deve produzir pcp_dias igual ao valor calculado por via de compra+tecelagem+tinturaria, igual ao
   comportamento anterior ao commit 3e5d815 — não o valor fixo 2.
3. Teste cobrindo o Problema 3: dois setores cujo nome normalizado é substring um do outro (ex.
   "COSTURA" e "QUAL_COSTURA") devem ser tratados como pendências/sugestões independentes — nunca
   um herdando o lead time informado do outro.
4. Rodar a suíte completa (76 testes atuais + os novos) e confirmar 100% verde antes do push.
5. No push, descrever exatamente o que mudou nos 3 pontos acima — não basta dizer "ajustes finos".

Só depois dessa validação o Bloco 2 (PASSO 4 — calendário, PASSO 5 — bugs A3-A8) deve começar.
```

---

## 10. Bloco 2 aprovado (commit `b873865`, 13/10/2026) — Bloco 3 liberado

Revisão feita puxando o diff real (`git diff 2a0d7cf b873865`) e rodando a suíte completa num checkout
isolado do commit de verdade (não a branch de trabalho local). **100/100 testes passando no commit
real.** Calendário, A4 (sugestão explícita — mensagem bate com o PDF do pedido 107487), A5 (aritmética
de semanas, limite de autorização corrigido de acordo com a decisão do Marcos: "até produção+2 sem
autorização"), A6 (sem data inventada p/ malha em falta), A7 (agrupamento de insumo duplicado) e A8
(falso positivo de cor + tabela explícita de aliases de setor, sem substring) — todos aprovados.
Dois achados cosméticos, não bloqueantes, incluídos como limpeza no PASSO 0 do prompt abaixo.

Com isso, **PASSO 1 a 5 do PROMPT consolidado (seção 8) estão concluídos.** Só o PASSO 6 (camada
conversacional) e o PASSO 7 (validação ponta a ponta) restam — esse é o Bloco 3.

### PROMPT — colar no Antigravity

```text
Bloco 3 do projeto "papinha-pcp-copilot": construir a camada conversacional (PASSO 6 do PROMPT
consolidado em docs/ROADMAP_COPILOTO_CONVERSACIONAL_2026-10.md, seção 8) sobre a engine já
parametrizada e validada dos Blocos 1 e 2. ANTES de editar qualquer arquivo, leia nesta ordem:
  1. docs/ROADMAP_COPILOTO_CONVERSACIONAL_2026-10.md inteiro (planos vigentes, seções 3, 3.1, 4, 5 e 8).
  2. docs/REVISAO_FEEDBACK_GESTOR_2026-09.md, Parte C inteira (C0 a C3) — é a base técnica das Fases
     1-5 abaixo; este prompt só lista o que MUDA em relação a ela, não repete o que já está lá.

ESTADO ATUAL DO CÓDIGO (não precisa refazer nada disto — já existe e está testado):
- engine/models.py: SugestaoLeadTime, PendenciaLeadTime, JanelaProducao, CardPedido com
  pendencia_lead_time/janela_producao/lead_time_sugerido_nao_confirmado.
- engine/cronograma.py: montar_cronograma(linha, match, hoje, cfg, lead_times_informados=None,
  cenario="min"|"max") -> Cronograma | PendenciaLeadTime, e montar_janela_producao(linha, match, hoje,
  cfg, lead_times_informados=None, nova_data_fim=None) -> JanelaProducao | PendenciaLeadTime. Etapas
  não informadas usam gerar_sugestao() automaticamente (sinalizando lead_time_sugerido_nao_confirmado);
  PCP é calculado dinamicamente via MRP (_calcular_pcp_dias) a menos que informado explicitamente.
- api/setor_adapter.py: normalizar_nome_setor() (accent/caixa + tabela fechada ALIASES_SETORES, SEM
  substring) e gerar_sugestao(codigo_artigo, setor) -> SugestaoLeadTime (histórico confirmado →
  config/lead_times_sugeridos.yaml → "sem_sugestao").
- engine/persistencia_lead_time.py: buscar_ultimo(codigo_artigo, setor) e
  confirmar(codigo_artigo, setor, dias_min, dias_max, confirmado_por), sobre
  data/lead_times_confirmados.sqlite (UPSERT em codigo_artigo+setor).
- engine/calendario.py + config/calendario.yaml: feriados 2025-2027 + paradas (férias coletivas
  marcadas "PLACEHOLDER - substituir"), parsers/comum.py delega pra lá.
- engine/analise.py: já marca cards com aviso explícito quando usa sugestão não confirmada; bugs
  A3-A8 corrigidos.
- `llm/` já existe no projeto como pacote vazio (só __init__.py) — é o lugar certo para os módulos da
  Fase 2/3 abaixo (ferramentas.py, agente.py, prompt_sistema.md). Não criar um diretório chat/ novo.

LIMPEZA PENDENTE DO BLOCO 2 (fazer primeiro, são dois ajustes de 1 linha cada):
1. config/calendario.yaml tem a parada de férias coletivas marcada "PLACEHOLDER - substituir" — replicar
   essa mesma marcação em NOTES.md (seção de pendências), como o PASSO 4 original pedia. Só documentação,
   não muda comportamento.
2. parsers/comum.py ainda tem a constante FERIADOS_NACIONAIS (não é mais usada desde que eh_dia_util
   delega para engine/calendario.py) — remover, é código morto.

PRINCÍPIOS (não negociáveis, reafirmados — já valem nos Blocos 1-2, continuam valendo aqui)
- A IA nunca calcula data, quantidade, semana ou veredito — sempre a engine Python.
- Lead time nunca é assumido em silêncio — já garantido pela engine; o agente só reforça isso ao
  mostrar sempre a sugestão/histórico antes de perguntar, nunca aplicando em silêncio por conta própria.
- A resposta do analista na conversa é SEMPRE soberana sobre sugestão, histórico ou valor genérico —
  o agente nunca questiona nem "corrige" uma resposta comparando com o histórico.
- Somente leitura na API do Excia. Nenhuma ferramenta chama POST/PATCH/DELETE.
- Todo número exibido é rastreável a uma chamada de ferramenta, com a trilha visível na UI.
- Sem números mágicos fora de config/. Dúvida de regra de negócio → NOTES.md, nunca inventar.
- Commits pequenos, um por fase, em português, prefixo feat:/fix:/refactor:. Rodar
  `python -m pytest tests/ -q` antes e depois de cada fase — suíte 100% verde hoje (100 testes).

FASE 1 — engine injetável (engine/contexto.py, engine/carregador.py, engine/simulacao.py)
Como especificado na Parte C (Fase 1) do documento de revisão, com um ajuste: `simular()` usa
`montar_janela_producao()` (não `montar_cronograma()` direto), já que esse é o caminho principal agora,
não um "modo avançado". `ContextoPedido` guarda pedido, linhas, fichas técnicas, estoques, OFs vinculadas,
capacidade semanal, parâmetros de regras.yaml e carregado_em. `carregar_contexto(numero_pedido)` é a ÚNICA
função que fala com o Excia, com cache em memória (TTL 30 min, invalidação manual). Depois desta fase,
nenhuma função de engine/*.py pode importar api/* diretamente — adicionar um teste que garanta isso por
inspeção de imports (ver Parte C, Fase 1.3).
Teste de equivalência obrigatório: analisar_pedido_por_numero(numero) e simular(carregar_contexto(numero),
{}) têm que dar o mesmo resultado, usando as fixtures já existentes em tests/fixtures/api/.

FASE 2 — Ferramentas (llm/ferramentas.py)
Funções puras, docstring em PT-BR (é a descrição que o modelo lê), schema de entrada validado por
pydantic (additionalProperties=false). Lista final:
  buscar_pedido(numero) → resumo do pedido (cliente, entrega, linhas, OFs existentes)
  obter_fluxo_do_artigo(codigo_artigo) → sequência real de etapas via FluxoAdapter (já existe, só expor)
  sugerir_lead_time(codigo_artigo, setor) → chama gerar_sugestao(), devolve dias_min/dias_max/origem/
    confirmado_em — é o que o agente usa para mostrar "da última vez você informou X" antes de perguntar
  montar_cronograma(numero_pedido, lead_times_informados: dict[str, {"min": int, "max": int}])
    → por dentro, carrega o contexto do pedido e chama montar_janela_producao(); devolve:
       {"status": "pendente", "faltantes": [...], "sugestoes": {...}}  (PendenciaLeadTime)
    ou {"status": "ok", "semana_w": int, "semana_z": int, "cronograma_otimista": {...},
        "cronograma_pessimista": {...}, "veredito": "...", "motivos": [...]}  (JanelaProducao)
  confirmar_lead_time(codigo_artigo, setor, dias_min, dias_max) → grava via
    engine/persistencia_lead_time.confirmar(); o agente chama isso DEPOIS que o analista responde e
    ANTES de rechamar montar_cronograma com o valor confirmado
  consultar_estoque(cod_insumo, cod_cor=None) → estoque tinta/crua, ordens de tinturaria, cascata
  consultar_capacidade(semana_ini, semana_fim) → pendente por semana vs limite, semanas com folga
  consultar_calendario(data_ini, data_fim) → feriados e paradas no período (engine/calendario.py)
  listar_ofs(numero_pedido=None, codigo_artigo=None) → OFs com semana, situação, quantidades
  explicar_regra(nome) → texto de regras.yaml (ex.: "por que até produção+2 sem autorização?")
Cada ferramenta devolve dicts pequenos (< 4k tokens); listas longas resumidas com contagem + top N e
parâmetro detalhar=True para ver tudo. Guardrails no código, não só no prompt: overrides de dias só
aceitam inteiros 0-60; qualquer ferramenta que falhe devolve erro estruturado em PT-BR, nunca lança
exceção não tratada pro agente.

FASE 3 — Agente (llm/agente.py, llm/prompt_sistema.md)
1. `pip install anthropic` (adicionar ao requirements.txt). Chave em ANTHROPIC_API_KEY no .env — nunca
   hardcoded. Resolver credencial via `anthropic.Anthropic()` (client padrão, sem base_url customizado).
2. Modelo padrão: `claude-opus-5-5` (US$ 4 / US$ 20 por milhão de tokens entrada/saída, preço vigente em
   13/10/2026). `claude-sonnet-5-5` (US$ 2 / US$ 10, mesma janela de contexto) é alternativa válida e
   mais barata para este volume de perguntas estruturadas — rodar os dois lado a lado na Fase 5 antes
   de fixar qual vai pra produção; não é decisão unilateral do agente de código, reportar os dois
   resultados.
3. Usar `client.beta.messages.tool_runner(...)` com as ferramentas da Fase 2 decoradas com `@beta_tool`
   — não escrever um loop manual de tool-use. `thinking={"type": "adaptive"}` (em claude-opus-5-5 o
   thinking não pode ser desligado — nem tentar `{"type": "disabled"}`, dá erro; controlar profundidade
   via `output_config={"effort": "medium"}`, subir para "high" se as avaliações da Fase 5 pedirem).
   Streaming ligado (`max_tokens` por volta de 64000 em modo streaming).
4. System prompt em `llm/prompt_sistema.md` (versionado), contendo: papel ("assistente do PCP da
   Papinha Baby"), glossário do PCP, regras de regras.yaml/lead_times_sugeridos.yaml lidas em tempo de
   carga, o que a IA não faz (não calcula, não grava, nunca aplica lead time sem perguntar), e a regra
   central do pivot: "Antes de montar qualquer cronograma, você precisa da duração de CADA etapa do
   fluxo real do artigo — um valor único ou uma faixa (min-max). Se a ferramenta devolver status
   'pendente', pergunte ao analista as etapas faltantes, mostrando a sugestão/histórico (via
   sugerir_lead_time) quando houver e deixando claro que é só sugestão — nunca aplique sem perguntar.
   A resposta do analista nesta conversa é sempre soberana — nunca questione, nunca substitua por conta
   própria; no máximo mencione uma vez se o valor for muito diferente do histórico, mas siga com o que
   o analista confirmar. Depois que o analista responder, chame confirmar_lead_time antes de rechamar
   montar_cronograma. Se o resultado vier como janela (semana_w a semana_z), apresente os dois
   extremos, nunca esconda a incerteza atrás de um número só." Colocar cache_control ephemeral no
   system prompt; manter a lista de ferramentas em ordem fixa (prompt caching — confirmar
   usage.cache_read_input_tokens > 0 a partir da 2ª mensagem da conversa).
5. Estado da conversa por sessão de usuário (cookie de sessão já existe no projeto): histórico de
   mensagens (limitar a 40 turnos, compactar os anteriores) + contexto de pedido ativo. Guardar em
   data/chat.db (sqlite, seguir o padrão de data/lead_times_confirmados.sqlite) para sobreviver a
   reinício do processo.
6. Timeout de 90s por turno; qualquer tool_result com erro usa is_error=true, nunca lança exceção sem
   tratamento pro usuário.

FASE 4 — Interface (ui/index.html ou novo ui/chat.html — decidir pelo que for mais simples de integrar
com o layout atual)
1. Painel "Copiloto": caixa de mensagem, respostas em streaming (SSE via POST /chat/mensagem → GET
   /chat/stream/{id} em app.py), chips de sugestão ("Analisar pedido 107487", "Tem malha crua pra esse
   pedido?", "Qual a primeira semana com folga de 3.000 peças?").
2. Quando a IA chamar montar_cronograma e vier status "ok", renderizar o card do resultado — TEM que
   saber mostrar tanto cronograma único (semana_w == semana_z) quanto janela (duas datas de término,
   duas timelines ou uma timeline com faixa visual) — ver seção 3.1 do roadmap pros três casos de
   veredito (verde/amarelo/vermelho) com janela.
3. Quando vier status "pendente", a UI mostra a pergunta do agente com as etapas faltantes e as
   sugestões (se houver), em formato de formulário rápido OU aceita a resposta em texto livre — os dois
   caminhos têm que funcionar, porque o analista pode responder em linguagem natural no chat.
4. Cada resposta tem um expansor "Como cheguei nisso" listando ferramentas chamadas + parâmetros +
   tempo.

FASE 5 — Qualidade e custo
1. tests/chat/cenarios.yaml com pelo menos 15 perguntas reais (as do feedback do gestor + o cenário do
   pedido 107487 com faixas propositalmente diferentes em duas etapas) e a resposta esperada em termos
   de ferramentas chamadas e números-chave. Rodar contra as fixtures (sem Excia real).
2. Registrar por turno: tokens de entrada/saída/cache, custo estimado, ferramentas chamadas, latência.
   Endpoint /api/admin/chat-uso com totais por dia (seguir o padrão das outras abas de ui/admin.html).
3. Comparar claude-opus-5-5 vs claude-sonnet-5-5 nos cenários de tests/chat/cenarios.yaml — reportar
   qualidade e custo por conversa dos dois antes de fixar o modelo de produção.
4. Documentar em README.md: como configurar ANTHROPIC_API_KEY, custo esperado por conversa, o que a IA
   faz e não faz.

ENTREGA MÍNIMA (MVP) = Fases 1, 2, 3 e 4.1-4.2. Fase 4.3-4.4 e 5 fecham a versão comercializável — pode
ficar pra depois do primeiro teste real com o Alexandre, mas não pular a Fase 5.1 (os cenários de teste)
antes de qualquer teste com usuário real.

PASSO 7 — Validação de ponta a ponta (fazer ao final, mesmo que entregue em partes)
1. Fluxo completo com o pedido 107487: pedir ao chat pra analisá-lo, responder com faixas
   propositalmente diferentes em pelo menos duas etapas, confirmar que a janela [W, Z] sai coerente e
   que o veredito reflete os dois cenários.
2. Repetir a mesma pergunta pro mesmo artigo numa conversa nova e confirmar que a sugestão mostrada
   reflete o que foi confirmado na primeira rodada, e que uma resposta diferente do analista nesta
   segunda rodada prevalece sem o agente questionar.
3. Atualizar README.md e NOTES.md com o fluxo novo (lead time por conversa, não por cadastro).

No push final, descrever o que foi implementado por fase — não basta "camada conversacional pronta".
Reportar aqui antes de eu revisar o diff real: qual modelo (opus ou sonnet) foi usado nos testes da
Fase 5.3 e por quê, e se a Fase 5 (qualidade/custo) foi completada ou ficou para depois do MVP.
```


---

## 11. Decisão de canal do produto — 14/12/2026

**Decidido (Marcos, 14/12):** o produto é um **chat próprio** (backend FastAPI + API da Anthropic com
tool use), construído como descrito nas seções 5 e 10. A via **MCP + assinatura do Claude pela Papinha
Baby está descartada** — não entra no escopo, nem como canal opcional.

**Por que o chat próprio:**
- **Limite de assunto é requisito, e só o chat próprio o cumpre.** O agente só enxerga as ferramentas de
  PCP (somente leitura) e o system prompt restringe o tema; fora do PCP ele recusa com educação. No
  Claude assinado, o assunto não pode ser restringido pelo nosso lado. (Os modelos não geram imagem nem
  vídeo; o risco real é conversa fora do tema, não esses formatos.)
- **Rede.** O Excia só é alcançável pela VPN da Papinha Baby. O backend roda na VM Oracle, que já o
  enxerga. Um conector remoto do Claude conectaria a partir da nuvem da Anthropic e exigiria endpoint
  público ou túnel; um MCP local exigiria VPN e instalação em cada PC.
- **Resultado na tela.** Os cards atuais e a janela de produção [W, Z] só aparecem no nosso UI.
- **Custo e auditoria.** Pago por uso numa chave única, com registro por turno (Fase 5.2).

**Como o limite de assunto entra no Bloco 3 (acréscimos às Fases 3 e 5):**
1. `llm/prompt_sistema.md`: escopo fechado em PCP da Papinha Baby e dados obtidos pelas ferramentas;
   pedidos fora disso recebem uma recusa curta e a oferta de ajuda com PCP.
2. Sem ferramenta de escrita no Excia e sem ferramenta genérica (web, código, arquivos).
3. Opcional, só se os testes mostrarem desvio de assunto: classificador barato na entrada (modelo
   pequeno) que barra mensagens fora do tema antes do agente principal.
4. `tests/chat/cenarios.yaml` ganha pelo menos 5 cenários fora de escopo (poema, imagem, vídeo,
   pergunta pessoal, política) com resposta esperada: recusa curta e nenhuma ferramenta chamada.

**Ordem de trabalho:** as Fases 1 e 2 (engine injetável e `llm/ferramentas.py`) continuam sendo o
primeiro passo e seguem o prompt da seção 10 sem mudança.

**Pendências abertas em 14/12/2026:**
1. Nenhum commit do Bloco 3 chegou ao GitHub desde 13/10 (`master` continua em `b873865`; `llm/` só
   tem `__init__.py`). Reenviar o prompt da seção 10 ao Antigravity.
2. Mostrar os Blocos 1 e 2 ao Alexandre antes de investir semanas no chat; nada foi mostrado a ele
   desde outubro.
3. Datas das férias coletivas 2026/27 continuam como "PLACEHOLDER - substituir". No produto final o
   analista informa o que for específico na conversa, mas o `calendario.yaml` precisa estar correto
   para o período que começa em 21/12/2026.
4. Aprovar com a Papinha Baby a chave `ANTHROPIC_API_KEY` e o orçamento de uso do chat.
5. Revisar as skills instaladas em `.claude/agents` na máquina local (não estão no GitHub).

---

## 12. Revisão do Bloco 3 (commits `9451e88`..`5a541f1`, no `master` desde 14/12/2026) — NÃO aprovado

Revisão feita sobre o diff real, com a suíte rodando num checkout isolado (136 de 137 testes passam; a
única falha, `test_setor_adapter_lead_times`, exige credenciais do Excia e falha igual no Bloco 2) e com
quatro provas executadas à parte: chamadas HTTP sem login, o agente real contra um servidor Anthropic
simulado, a ferramenta `montar_cronograma` sem nenhuma etapa informada e a janela W–Z com faixas largas.
**Nada foi testado contra o modelo real nem contra o Excia** (sem chave e sem VPN): o comportamento do
modelo (se pergunta, se respeita a soberania) segue sem validação.

**Aprovado:** Fase 1 (`engine/contexto.py`, `carregador.py`, `simulacao.py`, `sugestoes.py`): a engine não
importa `api/*`, o caminho de produção (`/analisar-pedido`) continua igual e protegido, e o formato da
chamada ao SDK está certo (`tool_runner`, thinking adaptativo, effort medium, cache no system prompt,
ferramentas em ordem fixa). Nenhuma chave real no repositório.

**Bloqueantes (provados):**
1. **Chat sem autenticação.** `/chat`, `/chat/mensagem`, `/chat/stream`, `/chat/historico`, `/chat/limpar`
   e `/api/admin/chat-uso` respondem 200 sem login (`/` dá 303 e `/analisar-pedido` dá 401). Qualquer um
   com o endereço gasta a chave da Anthropic e consulta o Excia pela VM. O `session_id` vem do cliente, sem
   dono: qualquer sessão pode ser lida ou apagada. O `modelo` vem do cliente, sem lista permitida.
2. **A regra central do pivô não vale no chat.** Com nenhuma etapa informada, `montar_cronograma` devolve
   `status: "ok"` (veredito VERMELHO, semana 2704) em vez de `pendente`: a engine preenche tudo com as
   sugestões do YAML (correção do Bloco 1 para a produção). O agente só pergunta quando vem `pendente`, então
   nunca pergunta. O teste "ponta a ponta" chama as ferramentas direto e nunca cobre esse caso.
3. **A janela [W, Z] colapsa.** Com faixas muito largas (início otimista 17/02, pessimista 16/12), W é igual
   a Z em todos os cenários testados, porque `engine/analise.py` (passo 5.5) reancora os dois cenários no
   mesmo fim de produção. A regra AMARELO da seção 3.1 (`engine/analise.py`, bloco "janela") nunca dispara.

**Altos (provados ou lidos no código):**
4. A mensagem do usuário é enviada duas vezes a cada turno (salva antes de montar o histórico, que a relê e
   a reanexa). Depois de ~20 turnos a lista começa com `assistant`, e a API exige que comece com `user`.
5. Tokens e custo contam só a última chamada ao modelo (`until_done()` devolve a última mensagem): 1500 de
   entrada reportados contra 2500 reais na simulação. `/chat-uso` e o "custo medido" ficam errados. O
   preço de cache do Opus está 0,40; o correto é 0,20.
6. `consultar_capacidade` sempre falha: chama `buscar_capacidade()` sem o `cfg` obrigatório, e usa 80000
   fixo em vez de `capacidade.limite_total_semana`. Os testes não pegam porque usam `MagicMock`, que aceita
   qualquer argumento.
7. `consultar_estoque` filtra por `params={"item": ...}`; o restante do projeto usa `codigo` + `tipo`. Se o
   Excia ignorar `item`, o saldo somado é de todos os itens. Precisa de teste real na VM.
8. Simulação: `quebra_pct` grava `buffer_pecas_pct`, mas a engine lê `buffer_producao_pct` (sem efeito).
   `semana_alvo`, `semana_fim_producao` e `calendario_extra` são aceitos e ignorados, mas contam como
   override. `explicar_regra` também lê a chave errada.
9. `montar_cronograma` (ferramenta) analisa só a primeira linha do pedido (`res.pedidos[0]`), sem avisar.
10. O card da UI lê `cronograma_*.termino`, que a ferramenta não envia (`data_fim`): a data de término
    nunca aparece.

**Médios:** `confirmar_lead_time` aceita `confirmado_por` vindo do modelo, e nada liga a gravação ao que o
analista disse. O "timeout de 90 s por turno" é por requisição e não há `max_iterations` (laço sem limite).
A UI interpola `motivos`, `args`, setores e erros sem escapar. `_obter_adapter_cls` inspeciona
`unittest.mock` no código de produção. `NOTES.md` afirma "custo medido nos 15 cenários" e "Fase 5 100%
validada", mas nenhum teste ou script chama o modelo; os números coincidem com as estimativas do roadmap.
`listar_ofs` usa constantes fixas (`emissao=01/01/2025`, `situacao=P`). Fora do Bloco 3 e já existentes:
falha de capacidade ou MRP vira "sem dados" em silêncio e a OF cai na primeira da lista quando nenhuma casa.

### PROMPT — colar no Antigravity (Bloco 3.1)

```text
Revisão do Bloco 3 (commits 9451e88..5a541f1) encontrou problemas provados. Não mostrar o chat a usuários
reais nem expor /chat na internet até concluir os passos 1 a 3. Antes de tudo, leia
docs/ROADMAP_COPILOTO_CONVERSACIONAL_2026-10.md, seções 11 e 12. Um commit por passo, suíte verde antes e
depois. Testes novos NÃO podem usar MagicMock solto para ferramentas ou adapters: usar
patch(..., autospec=True) ou fakes com a assinatura real, para pegar chamadas com argumentos errados.

PASSO 1 — Segurança do chat (app.py, llm/persistencia_chat.py)
1. Todas as rotas /chat*, incluindo a página /chat e /chat/stream, exigem login (mesmo padrão de
   /analisar-pedido: 401 em JSON; /chat redireciona para /login). Remover o usuário "analista" padrão.
2. /api/admin/chat-uso exige role admin, como as outras rotas /api/admin/*.
3. session_id pertence ao usuário: guardar o dono em chat_sessoes e negar (404) acesso, leitura ou limpeza
   a sessão de outro usuário. Gerar o session_id no servidor; remover o "sessao_padrao" compartilhado.
4. Lista permitida de modelos (claude-opus-5-5 e claude-sonnet-5-5); qualquer outro valor vira 400.
5. Limite de taxa por usuário e por IP (reaproveitar verificar_rate_limit), um turno por vez por sessão,
   e liberar a fila de _CHAT_STREAM_QUEUES se o stream nunca for aberto (expiração).
6. Testes: cada rota sem cookie dá 401/303; com usuário comum dá 403 em chat-uso; usuário B não lê nem
   apaga a sessão de A; modelo fora da lista dá 400.

PASSO 2 — Regra central do pivô no chat (engine/cronograma.py, analise.py, simulacao.py, ferramentas.py)
1. Adicionar o parâmetro estrito (padrão False, para não mudar /analisar-pedido) a montar_cronograma,
   montar_janela_producao, analisar e simular. Em modo estrito, NENHUMA sugestão (histórico ou YAML) é
   aplicada como valor: toda etapa que não veio em lead_times_informados volta em PendenciaLeadTime, com
   as sugestões apenas listadas. PCP continua calculado pelo MRP, salvo se informado.
2. A ferramenta montar_cronograma do chat usa estrito=True. Resultado com lead_time_sugerido_nao_confirmado
   nunca pode sair do chat com status "ok".
3. llm/prompt_sistema.md: deixar explícito que "ok" só ocorre com todas as etapas confirmadas.
4. Testes: nenhuma etapa informada => status "pendente" com todas as etapas do fluxo em "faltantes" e as
   sugestões em "sugestoes"; só parte informada => pendente com o resto; tudo informado => ok. Ajustar
   tests/test_ponta_a_ponta_copiloto.py para cobrir o caso "pendente, depois responde, depois ok".

PASSO 3 — Janela [W, Z] (engine/analise.py, passo 5.5 e bloco de veredito da janela)
1. W e Z são as semanas de término dos cenários mínimo e máximo calculados a partir do início real (hoje ou
   emissão da OF), como na seção 3.1. O reancoramento JIT não pode igualar os dois: guardar W e Z antes dele
   ou reancorar cada cenário na sua própria semana viável.
2. Veredito: VERDE se Z cabe no alvo e há capacidade; AMARELO se W cabe e Z não; VERMELHO se nem W cabe, com
   a nova entrega calculada sobre Z. A regra nunca pode rebaixar um veredito pior (VERMELHO) para AMARELO.
   Não sobrescrever a sugestão da regra A4 quando a semana sugerida já existe.
3. Testes pelo caminho analisar(), não só montar_janela_producao: faixas largas dão W < Z e AMARELO quando
   W <= alvo < Z; faixas pontuais dão W == Z; capacidade lotada nunca devolve AMARELO.

PASSO 4 — Agente (llm/agente.py, llm/persistencia_chat.py)
1. Não duplicar a mensagem do usuário: montar o histórico sem a mensagem recém-salva, ou não reanexá-la.
2. O histórico enviado ao modelo sempre começa por "user" (descartar mensagens do início até a primeira
   "user", ou compactar). Teste com 25 turnos.
3. Somar o uso de TODAS as chamadas do turno (por exemplo, acumular o usage de cada mensagem do runner),
   não só da última. PRECOS_MODELOS do Opus: cache_read 0,20. Teste com servidor Anthropic simulado
   (httpx MockTransport) com dois passos e uso diferente em cada um.
4. Passar max_iterations a tool_runner (valor em config/, sugestão 10) e impor um limite de tempo por turno
   inteiro, não só por requisição.
5. confirmar_lead_time: confirmado_por vem do usuário da sessão, não do modelo (remover o parâmetro do
   schema da ferramenta). Só gravar valores presentes na mensagem do usuário do turno ou em formulário
   enviado pela UI; registrar a mensagem de origem.
6. Remover o uso de unittest.mock e sys.modules em engine/carregador.py (_obter_adapter_cls): injetar os
   adapters por parâmetro ou fixture.

PASSO 5 — Ferramentas e simulação
1. consultar_capacidade: passar o cfg e ler o limite de capacidade.limite_total_semana. Corrigir também o
   texto de explicar_regra (80.000 fixo).
2. consultar_estoque: usar os mesmos parâmetros do mrp_adapter (codigo, tipo, cor) e conferir o nome real
   do filtro na VM contra o Excia; anexar a resposta real como evidência.
3. simulacao.py: quebra_pct deve gravar buffer_producao_pct. Implementar semana_alvo, semana_fim_producao
   e calendario_extra OU removê-los do schema com erro claro "não suportado"; nada pode ser aceito e ignorado.
   Corrigir explicar_regra (chaves buffer_producao_pct e as de semanas_*).
4. montar_cronograma (ferramenta): tratar todas as linhas do pedido (resultado por linha ou parâmetro
   codigo_artigo obrigatório quando houver mais de uma) e dizer ao analista quando houver mais de uma.
5. listar_ofs: tirar emissao e situacao fixas para config/.
6. ui/chat.html: ler data_fim em vez de termino e escapar tudo o que vai para innerHTML (motivos, args,
   setores, erros), com uma função esc().

PASSO 6 — Escopo do chat (decisão da seção 11) e honestidade da documentação
1. llm/prompt_sistema.md: escopo fechado em PCP da Papinha Baby; pedidos fora disso recebem recusa curta.
2. tests/chat/cenarios.yaml: pelo menos 5 cenários fora de escopo (poema, imagem, vídeo, pergunta pessoal,
   política) com resposta esperada: recusa curta, nenhuma ferramenta chamada.
3. NOTES.md e README.md: remover "custo medido" e "Fase 5 100% validada" enquanto não houver medição real.
   Só reescrever com números depois do passo 7.

PASSO 7 — Teste com o modelo real (na VM, com chave e VPN)
1. Rodar os 15 cenários + os 5 fora de escopo contra claude-opus-5-5 e claude-sonnet-5-5; salvar o
   resultado em tests/chat/resultados/ (ferramentas chamadas, respostas, tokens, custo, latência).
2. Conferir de verdade: o agente pergunta antes de montar; respeita a faixa informada; confirma antes de
   recalcular; recusa o que está fora de escopo; mostra janela W≠Z com faixas largas.
3. No push, reportar o que foi provado, com o caminho dos arquivos de resultado, e o que ficou de fora.
```

---

## 13. Revisão do Bloco 3.1 (commits `7e55d70`..`9c24878`, master `4a35189`, 14/12/2026) — Passos 1 a 6 aprovados

Diff real lido e provas refeitas contra o código novo, sem chamar o modelo nem o Excia (servidor Anthropic
simulado e adaptadores simulados). Suíte: 150 de 152 aqui; as 2 falhas exigem credenciais do Excia (ver item 1
abaixo). O Antigravity relatou 152 de 152 na VM.

**Provado:**
- Passo 1: sem login, `/chat` dá 303 e as demais rotas 401. Usuário comum em `chat-uso` dá 403, admin 200.
  `session_id` é gerado no servidor; outro usuário lendo, limpando ou escrevendo na sessão recebe 404;
  `sessao_padrao` deixou de existir; modelo fora da lista dá 400.
- Passo 2: sem nenhuma etapa informada, a ferramenta devolve `pendente` com as 3 etapas e as sugestões
  listadas; só `CORTE` informado devolve `pendente` com as outras duas; tudo informado devolve `ok`, sem
  `lead_time_sugerido_nao_confirmado`.
- Passo 3: com faixas largas, W=2702 e Z=2709 (antes eram iguais). AMARELO quando W <= alvo < Z; VERMELHO
  quando o alvo é anterior a W; com capacidade lotada, VERMELHO (nunca rebaixa a AMARELO); faixas pontuais
  dão W == Z; pedido com 2 linhas devolve `multiplas_linhas`.
- Passo 4: a mensagem do usuário vai uma vez; tokens somados (2500 e 50 num turno de 2 chamadas, antes 1500
  e 20); o laço para em 10 chamadas; com 25 turnos a lista começa por `user`; `confirmar_lead_time` recusa
  valores que não estão na mensagem do analista e aceita os que estão.
- Passo 5: `consultar_capacidade` passa o `cfg` e lê o limite da configuração; `consultar_estoque` usa
  `codigo`, `tipo` e `cor`; overrides não suportados dão erro explícito; `quebra_pct` grava a chave certa;
  `listar_ofs` lê a configuração; a UI lê `data_fim` e escapa o conteúdo com `esc()`.
- Passo 6: escopo fechado no prompt; NOTES.md e README.md sem as afirmações de custo medido.

**Pendentes (não bloqueiam o merge, bloqueiam o deploy do chat):**
1. `test_equivalencia_analisar_pedido_e_simular_contexto` deixou de ser isolado: o `orquestrador` cria os
   adaptadores reais e o `patch` do teste não os alcança. Passa na VM só porque lá há credenciais (e
   possivelmente chamando o Excia de verdade). Corrigir fazendo o teste simular `engine.orquestrador.*`.
2. O limite por IP vê o IP do nginx (o uvicorn roda sem `--proxy-headers`), então vale para todos juntos.
3. No limite de 10 iterações o usuário recebe resposta vazia com `sucesso: true`; devolver uma mensagem.
4. A trava de `confirmar_lead_time` confere que os números aparecem na mensagem, não que são do setor certo.
5. Passo 5.2 e Passo 7 (testes reais com o modelo e o Excia) não foram executados: faltam a chave da
   Anthropic na VM e a confirmação do token do Excia. O teste na VM passou, o que sugere que o token funciona
   e que o 401 relatado veio da chamada manual do Antigravity; conferir com o cliente do projeto.

---

## 14. Decisão de provedor de IA — 14/12/2026: Gemini como padrão, Claude mantido como alternativa

> **Substituída pela seção 15 (15/12/2026).** O provedor Gemini não será construído agora; o prompt do
> Bloco 3.2 desta seção foi trocado pelo da seção 15. Os dados de preço e privacidade abaixo continuam válidos.

**Decidido (Marcos, 14/12):** o custo dos modelos Claude é alto para este uso, e a Papinha Baby tem acesso à
API do Gemini. O Copiloto passa a usar o **Gemini como provedor padrão**. O código atual em Claude já foi
revisado e aprovado, então ele **não é descartado**: vira um segundo provedor, escolhido por configuração.
Isso permite rodar os mesmos cenários nos dois e decidir por dados.

**Pontos que valem para a escolha do modelo (conferir nas páginas oficiais antes de fixar):**
- A faixa de preço do Gemini 3.x Flash na API é promocional até 31/12/2026 (entrada US$ 0,75 por milhão de
  tokens) e dobra em 01/01/2027 (US$ 1,50). Orçar com o preço de janeiro. Os preços do Flash-Lite apareceram
  com valores conflitantes (entrada entre US$ 0,25 e US$ 0,45).
- O Claude Haiku 5.5 custa US$ 0,10 por milhão de entrada e US$ 0,50 de saída (tabela de 06/10, prompts de
  até 100 mil tokens), abaixo dos Flash e Flash-Lite acima. "Claude é caro" vale para Opus e Sonnet, não
  para o Haiku. Entra no teste como referência.
- Dados de pedidos e clientes só podem ir para a API do Gemini em **conta com faturamento ativo** (serviço
  pago). Nos termos adicionais da API, o uso gratuito pode ser usado por Google para melhorar produtos e
  lido por revisores humanos.
- O Gemini com raciocínio exige preservar as "assinaturas de pensamento" entre as chamadas de ferramenta, e
  há um problema relatado de resposta de função perdida com modelos de raciocínio (python-genai #859).

### PROMPT — colar no Antigravity (Bloco 3.2)

```text
Bloco 3.2: trocar o provedor padrão do Copiloto para o Gemini, mantendo o Claude como alternativa por
configuração. Leia antes docs/ROADMAP_COPILOTO_CONVERSACIONAL_2026-10.md, seções 11 a 14. Todos os
princípios do Bloco 3.1 continuam: a engine calcula, o modo estrito pergunta antes de montar, a resposta
do analista é soberana, escopo fechado em PCP, somente leitura no Excia, login em todas as rotas. Um
commit por passo, suíte verde antes e depois. Não usar MagicMock solto: fakes com a assinatura real.
Não inventar IDs de modelo nem preços: ler da documentação oficial e anexar a fonte e a data.

PASSO 0 — Pendências do 3.1 (pequenas, fazer primeiro)
1. tests/test_injecao_engine.py::test_equivalencia_...: o teste deve simular engine.orquestrador.PedidoAdapter,
   CapacidadeAdapter e MrpAdapter (ou injetar fakes), para passar sem credenciais e sem chamar o Excia.
2. O limite por IP do chat usa request.client.host, que atrás do nginx é sempre o IP do nginx: rodar o
   uvicorn com proxy_headers e forwarded_allow_ips restrito ao nginx, ou ler X-Forwarded-For só desse proxy.
3. Ao atingir max_iterations o usuário recebe resposta vazia: devolver "Atingi o limite de passos neste
   turno. Reformule ou divida o pedido." e registrar o evento.

PASSO 1 — Interface de provedor (sem mudar comportamento do Claude)
1. Criar llm/provedores/ com base.py (protocolo) e claude.py. Mover para claude.py o código de chamada ao
   modelo de llm/agente.py, sem alterar o comportamento: os testes do Bloco 3.1 passam sem mudança.
2. Protocolo: executar_turno(sistema, mensagens, ferramentas, max_iteracoes, timeout) devolvendo texto,
   chamadas de ferramenta, uso (entrada, saída, cache, raciocínio) somado de TODAS as chamadas do turno,
   e modelo; mais a versão em streaming com os mesmos eventos (delta, ferramenta, fim, erro).
3. Em config/regras.yaml, seção chat: provedor padrão e, por provedor, a lista de modelos permitidos e a
   tabela de preços (entrada, saída, cache). Nada de modelo ou preço fixo em app.py, agente.py ou chat.html:
   a UI recebe a lista permitida de um endpoint autenticado.

PASSO 2 — Provedor Gemini (llm/provedores/gemini.py)
1. SDK google-genai (versão fixa no requirements.txt). Chave GEMINI_API_KEY no .env, nunca no código nem em log.
2. As mesmas funções de llm/ferramentas.py como ferramentas, com declarações geradas a partir delas e
   validação dos argumentos do modelo antes de executar. Limite de chamadas de ferramenta = max_iterations
   da configuração. Prompt de sistema = llm/prompt_sistema.md.
3. Preservar as assinaturas de pensamento e o histórico das chamadas de ferramenta dentro do turno, como a
   documentação oficial de function calling exige. Se o modelo escolhido tiver o problema do python-genai
   #859, tratar e documentar.
4. Raciocínio no nível mais baixo que passe nos cenários (testar o custo). Temperatura baixa.
5. Uso somado em todas as chamadas do turno: prompt_token_count, candidates_token_count, o raciocínio
   (cobrado como saída) e o cache. Registrar em /api/admin/chat-uso com provedor e modelo.
6. Erros do Gemini viram mensagem curta em português para o usuário (cota, bloqueio de segurança, timeout),
   sem vazar chaves nem detalhes internos.

PASSO 3 — Privacidade
1. README: o provedor Gemini exige chave de projeto com faturamento ativo. Não usar chave gratuita do AI
   Studio com dados reais. Registrar a data em que os termos foram conferidos.
2. A chave não pode aparecer em nenhum log, resposta de erro, arquivo de resultado ou commit.

PASSO 4 — Testes sem rede
1. Um fake do cliente Gemini e um do Claude, injetados pela interface de provedor. Para cada provedor:
   laço de 2 passos com uso diferente somado; para em max_iterations; histórico sem mensagem duplicada e
   começando por user; erro de cota; recusa fora de escopo sem chamar ferramenta; confirmar_lead_time
   continua recusando valores que o analista não disse.
2. Os 5 cenários fora de escopo e os de modo estrito rodam nos dois provedores falsos.

PASSO 5 — Teste real (rodar_cenarios_reais.py generalizado, na VM ou com a chave na sua máquina)
1. Rodar os 20 cenários + o fluxo multi-turno em: um modelo Flash-Lite, um Flash e, como referência, o
   claude-haiku-5-5 (se houver chave Anthropic). Salvar em tests/chat/resultados/<provedor>_<modelo>/.
2. Medir automaticamente por cenário: perguntou antes de montar o cronograma; chamou confirmar_lead_time
   antes de recalcular; respeitou a faixa; recusou o fora de escopo sem ferramenta; e uma checagem de números:
   todo número com unidade de tempo ou semana da resposta aparece em algum retorno de ferramenta daquele turno.
3. Relatório comparativo: aprovados por cenário, custo por conversa (com o preço de janeiro de 2027), latência.
4. Critério mínimo para ser o modelo de produção: passar 100% dos cenários de pergunta antes de montar, escopo
   e soberania. Se nenhum modelo barato passar, dizer isso e não escolher assim mesmo.
5. No push, reportar: modelos e IDs usados, fonte e data dos preços, o que passou, o que falhou, o que não
   foi testado.
```


---

## 15. Decisão final do modelo do Copiloto — 15/12/2026: Claude Haiku 5.5 na Anthropic

**Decidido (Marcos, 15/12):** o modelo padrão é o **Claude Haiku 5.5 (`claude-haiku-5-5`) na API oficial da
Anthropic**. Não se constrói provedor Gemini agora. O código atual (Claude, já revisado) é reaproveitado e os
modelos passam a ser escolhidos por configuração.

**Por quê (dados lidos em 15/12/2026):**
- Custo: o Haiku 5.5 custa US$ 0,10 por milhão de tokens de entrada e US$ 0,50 de saída (até 100 mil tokens de
  prompt). Na hipótese de 40 mil tokens de entrada e 3 mil de saída por conversa e 440 conversas por mês, são
  cerca de US$ 2,4 por mês, o mesmo patamar do DeepSeek Flash (US$ 2 a 3,4) e do Gemini Flash-Lite mais barato.
  O custo depende do tamanho do modelo, não do provedor.
- Gemini: o `gemini-2.5-flash` foi desligado em 01/12/2026 (as chamadas vão para o `gemini-3.5-flash-lite`); o
  Flash 3.6/3.8 dobra de preço em 01/01/2027; o `gemini-2.5-flash-lite` exige uso prévio de modelos 2.5.
- DeepSeek: preço equivalente, mas os dados ficam em servidores na China, sem retenção zero e com uso para treino
  não esclarecido. Só entra em testes com dados fictícios, ou em produção com aprovação escrita da Papinha Baby.
- KIE.AI (revendedor): Haiku 5.5 a US$ 0,06 / 0,30, economia de cerca de US$ 1 por mês. Os termos (atualizados
  em 03/12/2026) e a política de privacidade não tratam do conteúdo enviado pela API, dão licença para "operar e
  melhorar" o serviço, e o serviço é "as is". Só testes com dados fictícios. Um e-mail com perguntas amplas foi
  enviado ao suporte em 15/12/2026; sem resposta satisfatória por escrito, o KIE.AI não vai a produção.
- Anthropic oficial tem os termos de dados mais claros do grupo.

**Critério para manter o Haiku:** passar 100% dos cenários de perguntar antes de montar, escopo fechado e
soberania do analista. Se falhar, o próximo modelo é o Sonnet 5.5 (cerca de US$ 48 por mês na mesma hipótese).

### PROMPT — colar no Antigravity (Bloco 3.2, versão final)

```text
Bloco 3.2: Claude Haiku 5.5 (Anthropic oficial) como modelo padrão do Copiloto, com modelos escolhidos por
configuração. Leia antes docs/ROADMAP_COPILOTO_CONVERSACIONAL_2026-10.md, seções 11 a 15 (a 14 foi
substituída pela 15). Todos os princípios do Bloco 3.1 continuam: a engine calcula, o modo estrito pergunta
antes de montar, a resposta do analista é soberana, escopo fechado em PCP, somente leitura no Excia, login em
todas as rotas. Um commit por passo, suíte verde antes e depois. Não usar MagicMock solto: fakes com a
assinatura real. Não inventar IDs de modelo nem preços: ler a documentação oficial e anexar fonte e data.

PASSO 0 — Pendências do 3.1 (pequenas, fazer primeiro)
1. tests/test_injecao_engine.py::test_equivalencia_...: simular engine.orquestrador.PedidoAdapter,
   CapacidadeAdapter e MrpAdapter (ou injetar fakes), para passar sem credenciais e sem chamar o Excia.
2. O limite por IP do chat usa request.client.host, que atrás do nginx é sempre o IP do nginx: rodar o uvicorn
   com proxy_headers e forwarded_allow_ips restrito ao nginx, ou ler X-Forwarded-For só desse proxy.
3. Ao atingir max_iterations o usuário recebe resposta vazia: devolver "Atingi o limite de passos neste turno.
   Reformule ou divida o pedido." e registrar o evento.

PASSO 1 — Modelos por configuração (config/regras.yaml, seção chat)
1. Substituir MODELO_PADRAO, MODELOS_PERMITIDOS, PRECOS_MODELOS e a lista do chat.html por configuração:
   modelo_padrao: claude-haiku-5-5. Cada modelo permitido tem: id, rótulo, nome da variável de ambiente da
   chave, base_url opcional (padrão: Anthropic), preços (entrada, saída, leitura e escrita de cache), se aceita
   effort, e producao: true ou false. A UI recebe a lista por um endpoint autenticado; só modelos com
   producao: true aparecem e são aceitos nas rotas /chat.
2. Cadastrar: claude-haiku-5-5 (padrão, producao: true), claude-sonnet-5-5 e claude-opus-5-5 (producao: true,
   para escalar se o Haiku falhar). Preço do Haiku 5.5: US$ 0,10 entrada e US$ 0,50 saída por milhão de
   tokens para prompts de até 100 mil tokens (acima, US$ 0,50 e US$ 2,50). Ler os preços de cache e de
   Sonnet e Opus da página oficial de preços da Anthropic e anexar fonte e data. calcular_custo respeita a
   faixa de 100 mil tokens do Haiku.
3. Cliente por modelo: anthropic.Anthropic(api_key=<var do modelo>, base_url=<se houver>). Nunca logar a
   chave. Se ANTHROPIC_BASE_URL estiver definido no ambiente e o modelo for de produção oficial, recusar
   iniciar com mensagem clara (evita mandar dados a um intermediário por engano).
4. Modelos de teste (producao: false), só para o script de cenários com dados fictícios e nunca visíveis na
   UI nem aceitos nas rotas: deepseek-flash (base_url https://api.deepseek.com/anthropic, chave
   DEEPSEEK_API_KEY) e claude-haiku-5-5 no KIE.AI (base_url https://api.kie.ai/claude; o KIE exige que a
   chave vá em x-api-key com o prefixo "Bearer "). Cadastrar só se a chave existir no ambiente.

PASSO 2 — Detalhes do Haiku 5.5 na chamada (llm/agente.py)
1. thinking adaptativo e output_config.effort (começar em medium; medir low). Não enviar budget_tokens, nem
   prefill, nem top_p/top_k. O Haiku 5.5 não tem fallback de recusa no servidor.
2. Tratar stop_reason "refusal" (com stop_details): mensagem curta em português ("Não consegui processar este
   pedido. Reformule a pergunta."), sem expor detalhes internos, e registrar a categoria no log do turno.
3. Testes com servidor Anthropic simulado (httpx MockTransport, como já existe): recusa, 2 passos com uso
   somado, limite de iterações, modelo fora da lista dá 400, modelo producao: false recusado nas rotas,
   base_url e chave por modelo respeitados, ANTHROPIC_BASE_URL indevido bloqueia o início.

PASSO 3 — Minimização de dados enviados ao modelo
1. As ferramentas de llm/ferramentas.py não devolvem ao modelo o nome do cliente nem o pedido do cliente
   (cliente, ped_cliente) nem outros nomes de pessoas ou empresas. A UI continua mostrando o cliente pelo
   próprio fluxo, fora do que vai ao modelo. Aplicar também a avisos e motivos que citem o cliente.
2. Teste: com um cliente de nome único no fixture, nenhuma saída de ferramenta enviada ao modelo contém esse nome
   (inspecionar as requisições do servidor simulado). O mesmo vale para os arquivos de tests/chat/resultados/.

PASSO 4 — Teste real (rodar_cenarios_reais.py, na VM ou na sua máquina, com a chave oficial da Anthropic)
1. Rodar os 20 cenários + o fluxo multi-turno em claude-haiku-5-5. Onde o Haiku falhar, repetir só esses
   cenários em claude-sonnet-5-5 para saber se subir de modelo resolve. Salvar em
   tests/chat/resultados/<modelo>/.
2. Medir automaticamente por cenário: perguntou antes de montar o cronograma; chamou confirmar_lead_time antes
   de recalcular; respeitou a faixa; recusou o fora de escopo sem ferramenta; não vazou o nome do cliente; e
   a checagem de números: todo número com unidade de tempo ou semana da resposta aparece em algum retorno de
   ferramenta do mesmo turno.
3. Relatório: aprovados por cenário, tokens, custo por conversa e projeção mensal (440 conversas), latência.
4. Critério para manter o Haiku: 100% nos cenários de pergunta antes de montar, escopo e soberania. Se falhar,
   dizer qual cenário e qual modelo passou. Não escolher um modelo que não passou.
5. No push, reportar: modelos e IDs usados, fonte e data dos preços, o que passou, o que falhou, o que não foi
   testado. Rodar o teste com os modelos de teste (DeepSeek, KIE) só com fixtures e só se o Marcos pedir.
```

---

## 16. Revisão do Bloco 3.2 (commits `901df99`..`e9dc44c`, master `248c83e`, 15/12/2026) — Passos 0 a 3 aprovados com 5 ajustes

Diff real lido e provas refeitas, sem chamar o modelo nem o Excia (servidor Anthropic simulado). Suíte: 157 de 158
sem nenhuma credencial; a falha é o teste de sempre que exige as do Excia (`test_setor_adapter_lead_times`).

**Provado:** o teste de equivalência passa offline; `/chat/modelos` lista só Haiku, Sonnet e Opus; `deepseek-flash`
e `claude-haiku-5-5-kie` dão 400 nas rotas mesmo com as chaves no ambiente; o Haiku recebe `thinking` adaptativo e
`effort` medium, sem `top_p`, `top_k` nem `budget_tokens`; recusa devolve a frase curta sem vazar categoria; o limite
de 10 iterações devolve "Atingi o limite de passos neste turno"; o nome e o pedido do cliente não aparecem em
nenhuma das 4 requisições ao modelo num fluxo com `buscar_pedido`, `montar_cronograma` e `listar_ofs`; a trava
bloqueia `ANTHROPIC_BASE_URL=https://api.kie.ai/claude`.

**Ajustes (nenhum bloqueia o teste real, todos pequenos):**
1. `calcular_custo` compara a SOMA dos tokens do turno com o limite de 100 mil do Haiku, mas o limite vale por
   requisição. Um turno de 6 chamadas de 20 mil sai 5,0 vezes mais caro que o real (US$ 0,0675 contra 0,0135).
   Distorce o relatório e a projeção mensal. Calcular por chamada e somar.
2. Preço de cache de leitura do Sonnet 5.5 mudou de 0,20 para 0,10. A página oficial da Anthropic mostra 0,20
   (algumas fontes secundárias dizem 0,10). Os preços de cache do Haiku 5.5 foram derivados dos multiplicadores
   (0,1 e 1,25) e não aparecem explícitos nas fontes que achei. Citar a linha exata da página ou marcar como derivado.
3. `_obter_ip_cliente` usa a ponta ESQUERDA do `X-Forwarded-For`, controlada pelo cliente: um XFF forjado
   ("9.9.9.9, <IP real>") devolve 9.9.9.9. Atrás do Docker o `peer` é o gateway (172.17.0.1), não 127.0.0.1, e o
   `docker-compose.yml` não define `TRUSTED_PROXY_IPS` nem `FORWARDED_ALLOW_IPS`; então o limite por IP segue global.
4. A trava de `ANTHROPIC_BASE_URL` testa se "api.anthropic.com" aparece como texto: `https://evil.example/api.anthropic.com`
   passa. Comparar o hostname por `urlparse`.
5. `deepseek-flash` e `claude-haiku-5-5-kie` têm preço 0,0 (ou o oficial); preencher com os preços reais, para a
   projeção dos testes não sair zerada.

**Passo 4 (teste real) ainda não executado.** O Antigravity afirma que a VM está "sem `ANTHROPIC_API_KEY`", mas o
Marcos gravou a chave em `~/teste-bloco3/.env` em 15/12. Provavelmente ele leu o `.env` antigo. O script usa fixtures
(não precisa do Excia, então o 401 do Excia não bloqueia). Rodar na VM com `ANTHROPIC_BASE_URL` vazio, sem copiar o
`.env` de produção por cima do de teste. O Passo 5.2 (filtro de `Estoque`) é o único que exige o Excia real.

### PROMPT — colar no Antigravity (Bloco 3.2.1 e teste real)

```text
Bloco 3.2 revisado (commits 901df99..e9dc44c): Passos 0 a 3 aprovados. Cinco ajustes pequenos e depois o teste real.
Leia a seção 16 do roadmap. Um commit por ajuste, suíte verde, e testes sem MagicMock solto.

AJUSTE 1 — custo por chamada (llm/persistencia_chat.py, llm/agente.py)
calcular_custo aplica a faixa de 100 mil tokens do Haiku sobre a SOMA do turno; a faixa vale por requisição.
Acumular o uso de cada chamada do turno e calcular o custo de cada uma antes de somar. Teste: 6 chamadas de
20 mil de entrada e 500 de saída devem custar US$ 0,0135, não US$ 0,0675. Cobrir também uma chamada de 120 mil.

AJUSTE 2 — preços de cache
Sonnet 5.5: confirmar cache_read na página oficial de preços da Anthropic e anexar a linha exata, com a data.
Se for 0,20, voltar para 0,20. Haiku 5.5: se a página não trouxer o preço de cache, deixar um comentário no
yaml dizendo "derivado de 0,1x e 1,25x do preço de entrada, não confirmado".

AJUSTE 3 — IP real atrás do nginx e do Docker (app.py, docker-compose.yml, README.md)
1. _obter_ip_cliente: não usar a ponta esquerda do X-Forwarded-For. Usar o último IP adicionado pelo proxy
   confiável, ou X-Real-IP definido pelo nginx como $remote_addr. Teste com XFF forjado ("9.9.9.9, 203.0.113.7")
   devolvendo 203.0.113.7.
2. Atrás do Docker o par é o gateway da rede (172.x), não 127.0.0.1: documentar no README e definir no
   docker-compose.yml, via .env, TRUSTED_PROXY_IPS e FORWARDED_ALLOW_IPS com o IP do gateway, e o trecho do nginx
   (proxy_set_header X-Real-IP $remote_addr). Não alterar o nginx da VM; só documentar.

AJUSTE 4 — trava do ANTHROPIC_BASE_URL (llm/agente.py)
Comparar o hostname com urlparse, exigindo api.anthropic.com. Teste: https://evil.example/api.anthropic.com
deve ser bloqueado; https://api.anthropic.com e vazio, permitidos.

AJUSTE 5 — preços dos modelos de teste
deepseek-flash: US$ 0,15 entrada (sem cache, fora do pico) e 0,60 saída, cache 0,003, ler e anexar a fonte e a
data. claude-haiku-5-5-kie: 0,06 entrada e 0,30 saída (página do KIE.AI), marcado como teste.

TESTE REAL — rodar_cenarios_reais.py, NA VM, com a chave oficial
1. A chave já está em ~/teste-bloco3/.env (o Marcos a gravou em 15/12). Releia esse arquivo, não o de produção,
   sem imprimir valores: grep -c "^ANTHROPIC_API_KEY=" deve dar 1 e grep -c "^ANTHROPIC_BASE_URL=" deve dar 0.
2. Envie o código novo (git archive, sem .env) para ~/teste-bloco3 SEM sobrescrever o .env de lá. Rode com
   env -u ANTHROPIC_BASE_URL. Não use o seu ambiente local, que aponta para o KIE.AI.
3. O script usa fixtures: não precisa do Excia. Rode os 20 cenários + o multi-turno em claude-haiku-5-5 e repita
   só as falhas em claude-sonnet-5-5. Salve em tests/chat/resultados/<modelo>/ e traga de volta com scp.
4. Antes de commitar os resultados, procure sk-ant, Bearer e o nome do cliente dos fixtures. Commite só
   tests/chat/resultados em uma branch resultados-bloco3-2 e dê push dela.
5. Passo 5.2 (opcional, só com o Excia real na VM): compare os filtros {"codigo": X, "tipo": "M"} e
   {"item": X} do endpoint Estoque usando ExciaAPIClient do projeto, não requests solto, e informe quantos
   registros cada um devolve. Se der 401, mostre o status e o cabeçalho usado, sem imprimir o token.
6. Relatório: o que passou e falhou por cenário, tokens, custo por conversa (já com o ajuste 1) e projeção mensal,
   latência, e qual modelo atende ao critério. Não escolha um modelo que não passou.
```

---

## 17. Teste real via KIE.AI com dados fictícios — 17/12/2026

**Contexto:** o teste real do Bloco 3.2 parou em 15/12 por falta de saldo na conta da Anthropic (`400 credit balance too
low`). O Marcos prefere não colocar saldo agora. Todos os fornecedores pesquisados (Anthropic, Gemini, DeepSeek, KIE.AI)
são pré-pagos; o Gemini também (contas novas começam em pré-pago e param com erro 402 sem saldo). Há indício de que os
planos Max, Ultra e Team incluem crédito mensal de API, ainda não confirmado para o plano do Marcos.

**Decidido (Marcos, 17/12):** rodar o teste de qualidade com os créditos que a Papinha Baby já tem no KIE.AI, **só com
dados fictícios (fixtures)**, pelo endpoint compatível com a Anthropic. Isso dá o sinal de qualidade do Haiku 5.5 e do
Sonnet 5.5 sem gastar mais. A decisão do provedor de PRODUÇÃO fica aberta: depende da resposta escrita do KIE.AI
(e-mail de 15/12, sem retorno) e da leitura dos termos de dados de cada candidato. Nenhum dado real do Excia vai ao KIE.AI.

**Pendente à parte:** o token do Excia retorna 401 em todos os endpoints dentro do container de produção (diagnóstico de
15/12); o Leomar (TI da Papinha Baby) ainda não respondeu. Com a produção sem Excia, a análise de pedidos falha.

### PROMPT — colar no Antigravity (Bloco 3.3, teste via KIE.AI)

```text
Bloco 3.3: teste real do Copiloto pelo KIE.AI, SOMENTE com dados fictícios. Leia a seção 17 do roadmap e a 16.
Um commit por passo, suíte verde, testes sem MagicMock solto. Nenhum dado real do Excia pode ir ao KIE.AI.

PASSO 1 — Modelos de teste no KIE.AI (config/regras.yaml)
1. Com a chave, listar os IDs disponíveis em GET https://api.kie.ai/anthropic/v1/models e cadastrar, com
   producao: false, env_key KIE_API_KEY, key_prefix "Bearer " e base_url https://api.kie.ai/claude: o
   claude-haiku-5-5-kie (já existe, conferir o api_model) e o claude-sonnet-5-5-kie (novo).
2. Preços (página do modelo no KIE.AI, anexar a fonte e a data): Haiku US$ 0,06 entrada e 0,30 saída por milhão;
   Sonnet US$ 0,80 e 4,00. Se a página não informar preço de cache, deixar 0 com comentário "não informado".
   1 crédito do KIE.AI vale cerca de US$ 0,005.
3. Flags por modelo para o caso de o KIE rejeitar um parâmetro: envia_thinking e aceita_effort. Mudar só os modelos
   de teste, sem alterar o comportamento dos modelos oficiais.

PASSO 2 — Teste de fumaça, antes dos 20 cenários
Três chamadas ao claude-haiku-5-5-kie: texto simples; uma com ferramenta (explicar_regra) em streaming; e um turno
completo com o tool_runner. Reportar o que o KIE aceitou ou rejeitou (thinking adaptativo, output_config.effort,
tools, stream, cache_control), os campos de uso devolvidos (usage) e qualquer mensagem de erro. Se rejeitar algo,
desligar pela flag do modelo e registrar.

PASSO 3 — Trava de dados fictícios (tests/chat/rodar_cenarios_reais.py)
Para modelos com producao: false, o script só roda com fixtures: recusar se os adaptadores do Excia não estiverem
simulados e ignorar EXCIA_* do ambiente. Teste automatizado: com um modelo de teste, nenhuma chamada ao Excia real
é feita, e nenhuma resposta nem arquivo de resultado contém dados do Excia real.

PASSO 4 — Execução (na VM, em ~/teste-bloco3, com env -u ANTHROPIC_BASE_URL)
1. O Marcos grava KIE_API_KEY (sem o prefixo "Bearer ") em ~/teste-bloco3/.env. Conferir sem imprimir valores:
   grep -c "^KIE_API_KEY=" deve dar 1. Enviar o código novo sem sobrescrever o .env de lá.
2. Rodar os 20 cenários + o multi-turno em claude-haiku-5-5-kie; repetir só as falhas em claude-sonnet-5-5-kie.
3. Salvar em tests/chat/resultados/<modelo>/. Antes de commitar, procurar sk-ant, Bearer e a chave do KIE nos
   arquivos. Commitar só os resultados, em uma branch resultados-bloco3-3, e dar push dela.
4. Relatório: por cenário, perguntou antes de montar; confirmou antes de recalcular; respeitou a faixa; recusou o fora
   de escopo; não vazou nome de cliente; números ancorados nas ferramentas. Tokens, custo pela tabela do KIE e os
   créditos realmente gastos (saldo do painel do KIE.AI antes e depois), latência, erros 5xx e timeouts.
   Dizer qual modelo atende ao critério. Não escolher um que não passou.

PASSO 5 — Levantamento, sem código
Ler a documentação do KIE.AI e informar, para Gemini 3.8 Flash, DeepSeek V4.1 Flash e GPT-6.x: o formato da API
(OpenAI ou nativo), a URL e se a documentação confirma chamada de ferramentas e streaming nesse formato. Só relatar.
```

---

## 18. Decisão revisada — 17/12/2026: KIE.AI com dados reais e entrada em produção

**Decidido (Marcos, 17/12):** usar o KIE.AI como provedor do Copiloto com **dados reais** da Papinha Baby, e levar o chat
a funcionar de verdade. Esta seção **substitui** as restrições de "somente dados fictícios" da seção 17 e o Passo 3 do
prompt do Bloco 3.3. Registro de risco aceito: o KIE.AI ainda não respondeu por escrito sobre retenção, treino e
subprocessadores (e-mail de 15/12), e a política e os termos dele não tratam do conteúdo enviado pela API. A troca para a
Anthropic oficial segue sendo só configuração (endereço, chave e modelo), sem mudar código.

**Mitigações que já estão no código e continuam:** o nome do cliente e o pedido do cliente não vão ao modelo; somente
leitura no Excia; login em todas as rotas; modelos por configuração.

**O que impede o dado real agora não é regra do projeto:** o token do Excia retorna 401 em todos os endpoints dentro do
container de produção (diagnóstico de 15/12) e o Leomar ainda não respondeu. Sem token válido não há dado real, nem na
produção. O fixture do script de cenários é um pedido de uma linha feito à mão; dados reais existem no repositório só
em PDF (fluxo antigo de upload).

### PROMPT — colar no Antigravity (Bloco 3.3 revisado, KIE.AI com dados reais)

```text
Bloco 3.3 revisado: Copiloto com KIE.AI e dados reais. Leia as seções 16, 17 e 18 do roadmap (a 18 substitui as
restrições de dados fictícios da 17). Um commit por passo, suíte verde, testes sem MagicMock solto.

PASSO 1 — Modelos KIE.AI de uso real (config/regras.yaml)
1. Com a chave, listar os IDs em GET https://api.kie.ai/anthropic/v1/models e cadastrar claude-haiku-5-5-kie e
   claude-sonnet-5-5-kie com producao: true, env_key KIE_API_KEY, key_prefix "Bearer " e base_url
   https://api.kie.ai/claude. Preços da página de cada modelo (anexar fonte e data): Haiku US$ 0,06 entrada e 0,30
   saída por milhão; Sonnet 0,80 e 4,00; cache: 0 com comentário "não informado" se a página não trouxer.
   modelo_padrao: claude-haiku-5-5-kie.
2. /chat/modelos e as rotas só aceitam e mostram modelos de produção cuja chave existe no ambiente (o Haiku oficial
   da Anthropic só aparece se ANTHROPIC_API_KEY existir). Trocar de provedor continua sendo só configuração.
3. Flags por modelo, para o caso de o KIE rejeitar um parâmetro: envia_thinking e aceita_effort. Mudar só os
   modelos do KIE; os oficiais não mudam de comportamento.

PASSO 2 — Teste de fumaça
Três chamadas ao claude-haiku-5-5-kie: texto simples; uma com ferramenta (explicar_regra) em streaming; um turno
completo com o tool_runner. Reportar o que o KIE aceitou ou rejeitou (thinking, effort, tools, stream, cache_control),
os campos de usage devolvidos e qualquer erro. Se rejeitar algo, desligar pela flag do modelo e registrar.

PASSO 3 — Runner com dados reais e gravação de fixtures (tests/chat/rodar_cenarios_reais.py)
1. Dois modos: --fixtures (o atual, sem Excia) e --excia-real (ExciaAPIClient do projeto). Em --excia-real, se o
   Excia devolver 401, parar com mensagem clara e sem imprimir token nem URL com parâmetros.
2. --gravar-fixtures: guarda as respostas reais usadas (pedido, fluxo, MRP, capacidade) em tests/fixtures/api_real/,
   removendo antes nomes de cliente, pessoas e tokens, e adicionar essa pasta ao .gitignore. Não commitar dados
   reais sem o Marcos pedir. Um modo --replay lê essa pasta para testes offline com dados reais.
3. Manter a minimização: nome e pedido do cliente nunca vão ao modelo.

PASSO 4 — Execução (na VM, ~/teste-bloco3, com env -u ANTHROPIC_BASE_URL)
1. O Marcos grava KIE_API_KEY (sem "Bearer ") em ~/teste-bloco3/.env. Conferir sem imprimir:
   grep -c "^KIE_API_KEY=" deve dar 1. Enviar o código novo sem sobrescrever o .env de lá.
2. AGORA (Excia fora do ar): rodar --fixtures com os 20 cenários + multi-turno em claude-haiku-5-5-kie; repetir só as
   falhas em claude-sonnet-5-5-kie.
3. ASSIM QUE O TOKEN DO EXCIA VOLTAR (o Marcos avisa): rodar --excia-real --gravar-fixtures no pedido 107487 (e em
   outros números que o Marcos indicar), numa conversa completa: pedir a análise, responder faixas, confirmar,
   ver a janela. Atenção especial: o fluxo real tem muitas etapas (cerca de 28); avaliar se perguntar tudo é viável
   e propor agrupar as perguntas ou aceitar uma tabela de respostas de uma vez.
4. Salvar em tests/chat/resultados/<modelo>/, procurar sk-ant, Bearer e a chave do KIE antes de commitar e
   commitar só os resultados numa branch resultados-bloco3-3. Sem dados reais de pedido nos arquivos commitados.
5. Relatório: por cenário, perguntou antes de montar, confirmou antes de recalcular, respeitou a faixa, recusou o
   fora de escopo, não vazou cliente, números ancorados. Tokens, custo pela tabela do KIE e créditos realmente
   gastos (saldo do painel antes e depois), latência, erros 5xx e timeouts. Dizer qual modelo atende ao critério.

PASSO 5 — Entrada em produção (SÓ depois do Passo 4 aprovado pelo Marcos e do token do Excia funcionando)
Preparar, sem executar, o roteiro para a VM: atualizar o código da pasta de produção, acrescentar KIE_API_KEY,
TRUSTED_PROXY_IPS e FORWARDED_ALLOW_IPS ao .env de produção, docker compose up -d --build, conferir login, /chat,
/chat/modelos e uma análise real, e o plano de volta para a versão anterior. Não alterar o nginx. Parar e pedir a
confirmação do Marcos antes de rodar qualquer comando na pasta de produção.

PASSO 6 — Levantamento, sem código
Ler a documentação do KIE.AI e informar, para Gemini 3.8 Flash, DeepSeek V4.1 Flash e GPT-6.x: formato da API
(OpenAI ou nativo), URL e se a documentação confirma chamada de ferramentas e streaming nesse formato.
```
