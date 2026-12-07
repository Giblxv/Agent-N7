# Agente N7: melhora seus repositórios usando os créditos diários da Manus

Todo dia o agente roda sozinho no GitHub Actions (de graça) e faz o seguinte:

1. Escolhe um repositório da sua lista. A ordem muda a cada dia.
2. Clona o código e envia para a Manus como anexo.
3. Pede melhorias e recebe os arquivos alterados.
4. Cria um branch `manus/AAAAMMDD-...`, roda seus testes (se você configurar) e abre um **Pull Request em rascunho**.
5. Quando uma chave da Manus fica sem créditos, passa para a próxima chave.

Nada vai direto para a `main`. Você revisa cada PR e decide se faz merge.

## Configuração (5 minutos)

### 1. Chaves da Manus
Gere sua chave de API no painel da Manus (Settings → API / Integrations).
No GitHub, abra **este repositório → Settings → Secrets and variables → Actions → New repository secret**:

| Nome | Valor |
|---|---|
| `MANUS_API_KEYS` | sua chave. Se tiver várias contas, coloque todas separadas por vírgula: `chave1,chave2` |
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
  "tasks_per_key_per_day": 1
}
```

| Campo | O que faz |
|---|---|
| `repos` | lista de `dono/repositorio`, como texto simples ou objeto com opções |
| `focus` | o que pedir à Manus naquele repositório (sem isso, usa `default_focus`) |
| `test_command` | comando de teste. Se falhar, o PR não é aberto (`skip_pr_if_tests_fail`) |
| `base_branch` | branch de destino do PR (padrão: branch principal) |
| `tasks_per_key_per_day` | quantas tarefas cada chave faz por dia. Aumente se os créditos diários sobrarem |
| `max_files_per_task` | limite de arquivos alterados por PR |
| `max_context_bytes` | quanto código é enviado à Manus (mais código gasta mais créditos) |
| `draft_prs` | abre os PRs como rascunho |

### 4. Teste
Vá em **Actions → Agente N7 (Manus) → Run workflow**.
- Com **dry_run** marcado, ele só mostra o prompt e não gasta créditos.
- Sem dry_run, faz o trabalho de verdade.

Depois disso, ele roda sozinho todo dia às 06:17 (horário de Brasília). Para mudar o horário, edite o `cron` em `.github/workflows/agent.yml`.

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
- **Créditos:** confira no painel da Manus se as chamadas pela API usam os créditos diários gratuitos do seu plano. Se algum dia sobrarem créditos, aumente `tasks_per_key_per_day`.
- **Segurança:** os testes rodam o código gerado sem as chaves no ambiente, e caminhos fora do repositório são ignorados. Mesmo assim, revise todo PR antes do merge.
- **Várias contas:** use mais de uma conta só se os termos de uso da Manus permitirem.
