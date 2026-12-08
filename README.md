# Agente N7: melhora seus repositórios usando os créditos diários da Manus

Todo dia o agente roda sozinho no GitHub Actions (de graça) e faz o seguinte:

1. Escolhe um repositório da sua lista. A ordem muda a cada dia.
2. Clona o código e envia para a Manus como anexo.
3. Pede melhorias e recebe os arquivos alterados.
4. Cria um branch `manus/AAAAMMDD-...`, roda seus testes (se você configurar) e abre um **Pull Request em rascunho**.
5. Quando uma chave da Manus fica sem créditos (ou é recusada), passa para a próxima chave e refaz a mesma tarefa. No dia seguinte, volta a começar pela chave 1, que já tem créditos novos.

Nada vai direto para a `main`. Você revisa cada PR e decide se faz merge.

## Configuração (5 minutos)

### 1. Chaves da Manus
Gere sua chave de API no painel da Manus (Settings → API / Integrations).
No GitHub, abra **este repositório → Settings → Secrets and variables → Actions → New repository secret**:

| Nome | Valor |
|---|---|
| `MANUS_API_KEYS` | sua chave. Se tiver várias contas, coloque todas separadas por vírgula: `chave1,chave2` |
| ou `MANUS_API_KEY_1`, `MANUS_API_KEY_2`, ... até `_10` | uma chave em cada segredo, se preferir |
| `GH_PAT` | um token do GitHub (veja abaixo) |

### 2. Token do GitHub (`GH_PAT`)
Crie um *fine-grained token* em https://github.com/settings/personal-access-tokens com:
- **Repository access:** os repositórios que o agente deve melhorar
- **Permissions:** `Contents: Read and write` e `Pull requests: Read and write`

### 3. Escolha os repositórios
Edite o `config.json`:

```json
{
  "repos": [
    { "repo": "seu-usuario/meu-app", "focus": "melhorar performance", "test_command": "npm ci && npm test" },
    "seu-usuario/outro-projeto"
  ],
  "tasks_per_key_per_day": 5
}
```

| Campo | O que faz |
|---|---|
| `repos` | lista de `dono/repositorio`, como texto simples ou objeto com opções |
| `focus` | o que pedir à Manus naquele repositório (sem isso, usa `default_focus`) |
| `test_command` | comando de teste. Se falhar, o PR não é aberto (`skip_pr_if_tests_fail`) |
| `base_branch` | branch de destino do PR (padrão: branch principal) |
| `tasks_per_key_per_day` | limite de tarefas por chave por dia. O agente para antes, quando os 300 créditos acabam ou quando todos os repositórios já foram trabalhados |
| `max_files_per_task` | limite de arquivos alterados por PR |
| `max_context_bytes` | quanto código é enviado à Manus (mais código gasta mais créditos) |
| `draft_prs` | abre os PRs como rascunho |

### 4. Teste
Vá em **Actions → Agente N7 (Manus) → Run workflow**.
- Com **dry_run** marcado, ele só mostra o prompt e não gasta créditos.
- Sem dry_run, faz o trabalho de verdade.

Depois disso, ele roda sozinho todo dia às 09:20 (horário de Brasília), logo depois que a Manus libera os 300 créditos grátis das 9h. Para mudar o horário, edite o `cron` em `.github/workflows/agent.yml`.

## Modo contínuo (ciclos de 15 passos, um atrás do outro)

Em vez de um PR por dia, o repositório pode ser trabalhado em **ciclos sem pausa**:

```json
{
  "repo": "Giblxv/Autorip",
  "mode": "continuous",
  "cycles_total": 250,
  "steps_per_cycle": 15,
  "work_branch": "manus/evolucao",
  "focus": "o que priorizar"
}
```

Cada ciclo é uma tarefa da Manus:
1. **Pesquisa:** clona o repositório, estuda o código e pesquisa na internet algo **novo**. Ela recebe a lista do que já foi feito para não repetir.
2. **Linha de raciocínio:** monta um plano com 15 passos.
3. **Execução:** executa os 15 passos sozinha, roda os testes e devolve um patch.

O agente aplica o patch no branch `manus/evolucao`, faz commit e push, e o próximo ciclo começa **a partir do resultado do anterior**.

Todos os ciclos se acumulam em **um único Pull Request**. Cada ciclo vira um commit e um comentário no PR com a área trabalhada, o resumo e os 15 passos. Quando você fizer o merge, o agente começa um branch novo a partir da `main`.

Os ciclos rodam um atrás do outro até acontecer uma destas coisas:
- os créditos de todas as chaves acabarem;
- os 250 ciclos terminarem;
- a execução chegar perto do limite de 6 horas do GitHub Actions;
- 5 ciclos seguidos falharem.

Na execução seguinte, ele continua do ciclo onde parou. O contador fica em `state/history.json`.

**Limite real:** os 300 créditos grátis por dia dão para poucos ciclos por dia, porque cada ciclo é uma tarefa completa da Manus. Então os 250 ciclos vão se espalhar por vários dias ou semanas. Mais chaves ou um plano pago aceleram o processo.

**Testes:** por padrão, os testes são rodados pela própria Manus e pelo CI do repositório no PR. Usar `test_command` no modo contínuo roda o código gerado no runner do GitHub Actions, que também tem as suas chaves. Só ative se confiar no resultado.

## Usar Claude e ChatGPT (Codex) além da Manus

O agente usa as chaves na ordem de `"providers"` do `config.json` (padrão: `["manus", "claude", "codex"]`).
Quando uma chave fica sem créditos ou bate no limite, ele passa para a próxima e refaz o mesmo ciclo:
primeiro todas as chaves da Manus, depois as do Claude e por último as do Codex.

| Provedor | Segredo no GitHub | Como conseguir | Custo |
|---|---|---|---|
| Claude (assinatura Pro/Max) | `CLAUDE_CODE_OAUTH_TOKEN` (ou `_1`, `_2`...) | no seu computador: `npm install -g @anthropic-ai/claude-code` e depois `claude setup-token`. Copie o token que ele mostrar | usa o limite da sua assinatura |
| Claude (API) | `ANTHROPIC_API_KEY` (ou `_1`, `_2`...) | https://console.anthropic.com → API Keys | pago por uso |
| ChatGPT / Codex (assinatura Plus/Pro) | `CODEX_AUTH_JSON` (ou `_1`, `_2`...) | no seu computador: `npm install -g @openai/codex`, depois `codex login`. Copie **todo o conteúdo** do arquivo `~/.codex/auth.json` (no Windows: `%USERPROFILE%\.codex\auth.json`) | usa o limite da sua assinatura |
| OpenAI (API) | `OPENAI_API_KEY` (ou `_1`, `_2`...) | https://platform.openai.com/api-keys | pago por uso |

Diferenças:
- **A Manus** trabalha nos servidores dela: clona o repositório e devolve um patch.
- **Claude Code e Codex** trabalham dentro do GitHub Actions, direto na cópia do repositório. Rodam como um usuário separado (`aiworker`), sem acesso aos tokens do GitHub nem à pasta `.git`.
- Para escolher o modelo, preencha `"models": {"claude": "...", "codex": "..."}` no `config.json`. Vazio usa o padrão de cada CLI.
- O login do Codex por assinatura (`auth.json`) pode expirar. Se o log mostrar erro de autenticação do Codex, faça `codex login` de novo e atualize o segredo.
- Confira os termos de uso de cada serviço antes de usar a assinatura em automação.

## Rodar no seu computador

```bash
export MANUS_API_KEYS="sua-chave"
export GH_TOKEN="seu-token-github"
python3 agent/run.py
```

Precisa só de Python 3.9+ e git, sem dependências extras.

## Ajustes avançados (variáveis de ambiente)

| Variável | Padrão |
|---|---|
| `MANUS_BASE_URL` | `https://api.manus.ai` |
| `MANUS_AUTH_HEADER` | `API_KEY` |
| `MANUS_AGENT_PROFILE` | `manus-1.6` |
| `MANUS_TASK_MODE` | `agent` |
| `DRY_RUN` | desligado |

O histórico de tarefas fica em `state/history.json`. O agente usa esse histórico para não pedir a mesma melhoria duas vezes.

## Observações
- **Créditos:** a Manus libera 300 créditos grátis todo dia às 9h. O agente roda às 9h20 e vai fazendo tarefas até os créditos acabarem. Uma tarefa costuma gastar algumas dezenas de créditos, mais em repositórios grandes. Para gastar menos por tarefa, diminua `max_context_bytes`. Confira no painel da Manus se as chamadas pela API usam esses créditos diários.
- **Segurança:** os testes rodam o código gerado sem as chaves no ambiente, e caminhos fora do repositório são ignorados. Mesmo assim, revise todo PR antes do merge.
- **Várias contas:** use mais de uma conta só se os termos de uso da Manus permitirem.
