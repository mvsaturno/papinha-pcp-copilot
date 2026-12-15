# Papinha PCP Copilot

O **Papinha PCP Copilot** é um assistente tático inteligente para o setor de Planejamento e Controle de Produção (PCP) da **Papinha Baby**.
Ele conecta a inteligência conversacional avançada da IA a uma *engine* determinística em Python rigorosamente parametrizada, garantindo entregas pontuais, transparência total e zero improviso.

---

## 🤖 Camada Conversacional (Copiloto com IA — Bloco 3)

O Copiloto agora opera em modo conversacional interativo via interface web (`/chat` ou aba na tela principal) e Server-Sent Events (SSE) em tempo real.

### Princípios Não Negociáveis: O Que a IA Faz e NÃO Faz
1. **A IA NUNCA calcula datas, prazos, capacidades ou vereditos de cabeça**: Todos os cálculos são executados exclusivamente pelas funções determinísticas da engine Python (`montar_cronograma`, `consultar_capacidade`, etc.).
2. **A IA NUNCA assume lead times em silêncio**: Para cada etapa do fluxo do artigo, se não houver confirmação, o agente apresenta o histórico/sugestão e pergunta ao analista.
3. **A resposta do analista é SEMPRE soberana**: Valores informados na conversa têm prioridade absoluta sobre históricos ou cadastros legados e nunca são contestados.
4. **Somente leitura no ERP Excia**: Nenhuma ferramenta ou ação executa POST, PATCH ou DELETE na API do ERP.
5. **Rastreabilidade total**: Todo número exibido na tela possui rastreabilidade visível no expansor *"Como cheguei nisso"*, com ferramentas, argumentos e tempos de execução.

---

## ⚙️ Configuração da Chave Anthropic e Modelos

Adicione sua chave de API da Anthropic ao arquivo `.env` na raiz do projeto:

```ini
EXCIA_BASE_URL=http://vpn.papinhababy.com.br:2211
EXCIA_TOKEN=SEU_TOKEN_AQUI
ANTHROPIC_API_KEY=sk-ant-api03-sua-chave-aqui
```

### Modelos Disponíveis e Custos Estimados

O Copiloto suporta dois modelos da família Claude 5.5:

| Modelo | Papel Recomendado | Custo por 1M Tokens (In / Out / Cache Read) | Custo Teórico por Conversa (~5 turnos)* |
|---|---|---|---|
| **`claude-opus-5-5`** *(Padrão)* | Raciocínio tático profundo em cenários complexos de múltiplos gargalos | US$ 4.00 / US$ 20.00 / US$ 0.20 | Estimativa teórica (pendente medição real) |
| **`claude-sonnet-5-5`** *(Econômico)* | Consultas diretas, alta velocidade e operações diárias estruturadas | US$ 2.00 / US$ 10.00 / US$ 0.20 | Estimativa teórica (pendente medição real) |

*\* Valores teóricos baseados na tabela de preços; a medição real com o modelo na VM será registrada após o Passo 7.*

Você pode alternar dinamicamente entre os modelos pelo seletor no topo da tela do chat ou acompanhar o consumo diário consolidado na aba **"Uso e Custos IA"** do Painel Administrativo (`/admin`).

---

## 🚀 Como Rodar o Sistema

### 1. Instalação de Dependências
```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Executar a Aplicação Localmente
```bash
python app.py
```
Acesse no navegador:
- **Interface Principal (Análise + Copiloto)**: `http://localhost:8000`
- **Copiloto Conversacional Direto**: `http://localhost:8000/chat`
- **Painel Administrativo & Gestão de Custos**: `http://localhost:8000/admin`

### 3. Proxy Reverso (nginx + Docker)
Quando o container roda atrás do nginx no host, o par TCP visto pelo Uvicorn é o gateway da rede Docker (`172.x.0.1`, ex.: `172.17.0.1` ou o gateway da rede compose), e não `127.0.0.1`.
Defina no `.env` (lido pelo `docker-compose.yml`):
```env
TRUSTED_PROXY_IPS=172.17.0.1,127.0.0.1
FORWARDED_ALLOW_IPS=172.17.0.1,127.0.0.1
```
E no bloco `location` do nginx configure:
```nginx
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
```

### 4. Rodar a Suíte de Testes Automatizados
O projeto conta com mais de 135 testes automatizados (unitários, golden tests, isolamento de imports AST e cenários ponta a ponta):
```bash
python -m pytest tests/ -q
```

---

## 📅 Recursos da Engine Determinística
- **Janela de Produção [Semana W, Semana Z]**: Cálculo simultâneo dos cenários otimista (dias mínimos) e pessimista (dias máximos), refletindo a incerteza real do chão de fábrica.
- **Motor Just-in-Time (Backward Scheduling)**: Programação reversa a partir da data de entrega acordada com o cliente.
- **Persistência Leve de Confirmações**: Armazenamento SQLite (`data/lead_times_confirmados.sqlite`) com histórico de durações confirmadas pelo analista por artigo e setor.
- **Calendário Fabril Inteligente**: Feriados nacionais e paradas programadas/férias coletivas (`config/calendario.yaml`).
