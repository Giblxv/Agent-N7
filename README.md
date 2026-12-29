# Agente N7: melhora seus repositórios usando os créditos diários da Manus

O agente roda sozinho no GitHub Actions, de graça, enquanto houver créditos na sua conta da Manus. Cada repositório da lista segue um de dois modos:

- **Contínuo** (`"mode": "continuous"`, o que o Autorip usa): ciclos um atrás do outro. Em cada um, a Manus pesquisa algo novo para melhorar, faz, testa e entrega. Tudo se junta num único **Pull Request em rascunho**, com um comentário por ciclo.
- **Um PR por dia** (o padrão): a Manus recebe o código em anexo, devolve os arquivos melhorados, e cada tarefa vira um **Pull Request em rascunho** só dela.

O agente confere o que a Manus entrega antes de enviar. Nada vai direto para a `main`: você revisa o PR e decide se faz o merge.

**Acompanhe pelo [painel](state/PAINEL.md):** ele mostra se o agente está trabalhando ou em pausa, os últimos ciclos, o que entrou e quantos créditos cada um gastou. A página de cada execução, em **Actions**, traz o resumo do que ela fez.

## Configuração (5 minutos)

### 1. Chaves da Manus
Gere sua chave de API no painel da Manus (Settings → API / Integrations).
No GitHub, abra **este repositório → Settings → Secrets and variables → Actions → New repository secret**:

| Nome | Valor |
|---|---|
| `MANUS_API_KEYS` (ou `MANUS_API_KEY_1`) | sua chave |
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

**Opções de cada repositório.** Valem para um só, dentro dele, ou para todos, no topo do arquivo:

| Campo | O que faz | Padrão |
|---|---|---|
| `mode` | `"continuous"` faz ciclos num PR só. Sem isso, um PR por repositório por dia | um PR por dia |
| `focus` | o que pedir à Manus naquele repositório. Pode ser um texto ou uma lista: `["velocidade", "tela inicial"]`. Com a lista, cada ciclo recebe uma prioridade, sempre a menos trabalhada | `default_focus` |
| `test_command` | comando de teste. Se falhar, a mudança não entra | sem testes |
| `base_branch` | branch de destino do PR | o principal |
| `protected_paths` | caminhos que o agente nunca altera. Aceita curinga: `"*.iss"`, `"docs/**"` | nenhum |
| `draft_prs` | abre os PRs como rascunho | `true` |
| `second_chance` | quando a entrega não serve, pede a correção uma vez na mesma tarefa. Gasta bem menos que um ciclo novo | `true` |
| `task_timeout_minutes` | tempo máximo de cada tarefa na Manus | `90` |
| `max_context_bytes`, `max_file_bytes` | quanto código vai em anexo para a Manus (mais código gasta mais créditos) | 400 mil e 120 mil |
| `cycles_total`, `steps_per_cycle`, `work_branch`, `avoid_last_areas` | só no modo contínuo, explicados abaixo | `0`, `15`, `manus/evolucao`, `3` |
| `ci_wait_minutes` | só no modo contínuo: quantos minutos esperar o CI do último ciclo antes de começar outro, para um erro não virar base do seguinte (`0` não espera) | `30` |
| `max_files_per_task` (ou `max_files` num repositório) | só no modo de um PR: limite de arquivos alterados | `8` |
| `skip_pr_if_tests_fail` | só no modo de um PR: não abre PR com testes quebrados | `true` |

**Opções gerais**, só no topo do arquivo:

| Campo | O que faz | Padrão |
|---|---|---|
| `repos` | lista de `dono/repositorio`, como texto simples ou objeto com opções (o nome vai em `repo`) | |
| `pausado` | `true` para o agente sem desligar o workflow. Se ele estiver trabalhando, para antes do próximo ciclo | `false` |
| `max_keys` | quantas chaves da Manus usar, na ordem dos segredos | todas |
| `default_focus` | o que pedir quando o repositório não tem `focus` | |
| `agent_profile` | modelo da Manus: `lite`, `standard`, `max`... | `lite` |
| `skills` | habilidades extras da Manus, explicadas abaixo | nenhuma |
| `min_credits_per_task` | abaixo desse saldo a chave não começa tarefa | `30` |
| `credits_reset_hour_utc` | hora da renovação, se a Manus não informar | `12` |
| `max_run_minutes` | tempo máximo de cada execução | `320` |
| `max_failures_in_row` | falhas seguidas que encerram a execução | `5` |
| `max_cycles_per_run` | ciclos por execução (`0` = sem limite) | `0` |
| `tasks_per_key_per_day` | só no modo de um PR: tarefas por chave por dia | `5` |

Se uma opção estiver escrita errada, o log avisa e sugere o nome certo.

### 4. Teste
Vá em **Actions → Agente N7 (Manus) → Run workflow**.
- Com **dry_run** marcado, ele só mostra o prompt e não gasta créditos.
- Em **foco**, escreva o que quer melhorado agora (vale só para esta execução). Em **ciclos**, quantos fazer.
- Sem dry_run, faz o trabalho de verdade.

Depois disso, ele roda sozinho **a cada 15 minutos, sem data para parar**. Cada execução trabalha até os créditos acabarem. Quando todas as chaves ficam sem créditos, as execuções seguintes terminam na hora até a hora em que a Manus diz que renova os créditos. Se ela não informar, vale 9h de Brasília (`credits_reset_hour_utc`: 12). O agente usa uma chave até ela ficar sem créditos e então passa para a próxima. Só entra em pausa quando **todas** as chaves ficam sem créditos. Durante a pausa, cada execução consulta o saldo das chaves, o que não gasta créditos. Se alguma chave recebeu créditos antes do horário (renovação em outro horário, compra ou virada do mês), o agente volta a trabalhar na hora. Antes de cada ciclo, o saldo da chave também é conferido: chave vazia é pulada sem clonar o repositório. O histórico guarda quantos créditos cada ciclo gastou. Depois de 5 falhas seguidas (`max_failures_in_row`), a execução termina e a próxima recomeça em cerca de 2 minutos, sem pausa longa. Para mudar o horário, edite o `cron` em `.github/workflows/agent.yml`.

## Modo contínuo (ciclos de 15 passos, um atrás do outro)

Em vez de um PR por dia, o repositório pode ser trabalhado em **ciclos sem pausa**:

```json
{
  "repo": "Giblxv/Autorip",
  "mode": "continuous",
  "cycles_total": 0,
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

Antes de começar outro ciclo, o agente espera o CI do anterior terminar. Se o CI do PR estiver quebrado, o ciclo seguinte recebe as mensagens de erro e conserta isso antes de qualquer melhoria nova. Se dois ciclos não resolverem, o painel avisa você.

Todos os ciclos se acumulam em **um único Pull Request**. A descrição dele lista o que já entrou, por tipo de melhoria, com uma frase sobre o que muda para quem usa, e o que você pode conferir abrindo o programa, em caixinhas para marcar. Ciclos que mexem no que o projeto instala vêm marcados com ⚠️. Cada ciclo vira um commit e um comentário no PR com a área trabalhada, o resumo e os 15 passos. Quando você fizer o merge, o agente começa um branch novo a partir da `main`.

Os ciclos rodam um atrás do outro até acontecer uma destas coisas:
- os créditos de todas as chaves acabarem;
- o número de `cycles_total` for atingido (se não for 0);
- a execução chegar perto do limite de 6 horas do GitHub Actions;
- 5 ciclos seguidos falharem.

Com `cycles_total` em 0, os ciclos não têm fim. Para parar depois de um número de ciclos, coloque esse número (ex.: 250). Na execução seguinte, ele continua do ciclo onde parou. O contador fica em `state/history.json`.

**Limite real:** os 300 créditos grátis por dia dão para poucos ciclos por dia, porque cada ciclo é uma tarefa completa da Manus. Então os ciclos se espalham ao longo dos dias, conforme os créditos renovam. Mais chaves ou um plano pago aceleram o processo.

**Mais de um repositório.** Os do modo contínuo se revezam a cada ciclo, então os créditos se dividem entre eles. Os do modo de um PR por dia vêm antes. Se o agente não conseguir trabalhar em um, segue com os outros.

**Testes:** por padrão, os testes são rodados pela própria Manus e pelo CI do repositório no PR. O agente confere, sem executar nada, se os arquivos mudados ainda abrem: Python (inclusive nome que ninguém criou nem importou), JavaScript solto ou dentro de uma página, script de shell, JSON e TOML. Se algo não abre, a Manus corrige uma vez na mesma tarefa; se continuar assim, o ciclo não entra. Usar `test_command` no modo contínuo roda o código gerado no runner do GitHub Actions, que também tem as suas chaves. Só ative se confiar no resultado.

**Fale com o agente pelo PR.** Um comentário seu que comece com `agente:`, na conversa ou numa linha do código, vira a prioridade do ciclo seguinte. Por exemplo: `agente: deixe o botão de imprimir maior`. Se não der certo em duas tentativas, ele responde ali mesmo dizendo por quê. Para parar pelo celular, comente `agente: pausar`; para voltar, `agente: continuar`. Com mais de um repositório, a pausa vale só para o do PR em que você comentou. Para tirar do PR o que um ciclo fez, comente `agente: desfazer 12`, com o número dele (ou `desfazer 3 e 5`): não gasta créditos. Para saber como está o trabalho, `agente: status`. Ele responde a cada comentário, até sem créditos, em geral em até 15 minutos. O comentário vale no PR mais recente do agente, mesmo que você já tenha feito o merge. Só valem comentários do dono do repositório. Se você fechar o PR sem fazer o merge, a Manus fica sabendo que aquelas melhorias foram recusadas e não propõe nada parecido.

Quando o que você pediu fica pronto, ou não dá certo, o agente avisa por uma issue neste repositório, porque o GitHub não notifica você dos comentários feitos com o seu próprio token. Ele também lembra você, uma vez, quando o PR passa de 25 ciclos.

**Nada pago se perde.** Assim que a tarefa é criada, o agente a anota em `state/history.json` (`pendente`). Quedas de rede da Manus ou do GitHub são tentadas de novo. Se a execução acabar no meio, a próxima busca o resultado da mesma tarefa, mesmo com os créditos zerados. Uma tarefa que passa de `task_timeout_minutes`, ou que para para fazer uma pergunta, é encerrada para não gastar mais, e o agente aproveita o que ela já entregou. Um patch que não entrou no PR fica guardado por 30 dias em **Artifacts**, no fim da página da execução (só para repositórios públicos).

**Trabalho que já entrou por outro PR.** Se você juntou o trabalho do agente à `main` por outro caminho, ele percebe, avisa que o PR antigo pode ser fechado e recomeça da `main`, sem gastar créditos.

**Branch em conflito.** Se o branch de trabalho não combina mais com a `main` (por exemplo, porque você mudou as mesmas linhas), o agente usa um ciclo para a Manus resolver o conflito, mantendo os dois lados. Assim o PR não é abandonado com tudo o que já tem. Se não der certo, ou se forem mais de 20 arquivos, ele não insiste: comenta no PR antigo e continua num branch novo a partir da `main` (`manus/evolucao-AAAAMMDD-HHMM`), que ganha um PR próprio. O nome do branch em uso fica em `state/history.json` (`work_branches`). O PR antigo fica aberto para você fechar ou aproveitar.

## Skills (habilidades extras da Manus)

A Manus aceita skills no formato `SKILL.md`. Elas ensinam métodos de trabalho, como implementar em passos pequenos e testados, depurar ou desenhar APIs. O agente manda as skills do bloco `skills` do `config.json` em cada ciclo:

- `force`: a Manus é obrigada a usar (hoje `incremental-implementation` e `test-driven-development`);
- `enable`: ficam disponíveis e a Manus escolhe conforme a área do ciclo.

As skills precisam estar importadas na conta de **cada** chave. No site da Manus: **Skills → + Add → Import from GitHub**, colando a URL da pasta da skill. Por exemplo:

- `https://github.com/addyosmani/agent-skills/tree/main/skills/incremental-implementation`
- `https://github.com/addyosmani/agent-skills/tree/main/skills/test-driven-development`
- `https://github.com/addyosmani/agent-skills/tree/main/skills/debugging-and-error-recovery`
- `https://github.com/addyosmani/agent-skills/tree/main/skills/code-review-and-quality`
- `https://github.com/addyosmani/agent-skills/tree/main/skills/code-simplification`
- `https://github.com/addyosmani/agent-skills/tree/main/skills/api-and-interface-design`
- `https://github.com/addyosmani/agent-skills/tree/main/skills/frontend-ui-engineering`
- `https://github.com/addyosmani/agent-skills/tree/main/skills/security-and-hardening`
- `https://github.com/addyosmani/agent-skills/tree/main/skills/performance-optimization`
- `https://github.com/addyosmani/agent-skills/tree/main/skills/documentation-and-adrs`
- `https://github.com/anthropics/skills/tree/main/skills/frontend-design`
- `https://github.com/obra/superpowers/tree/main/skills/systematic-debugging`

O agente procura as skills pelo nome em cada conta (`skill.list`). Skills que a conta não tem são ignoradas, então nada quebra antes da importação. Se a Manus recusar a tarefa por causa das skills, o agente tenta de novo sem elas. O log de cada ciclo mostra a linha `skills: ...`, e o histórico guarda quais foram usadas.

Para conferir sem gastar créditos, rode o workflow com **diagnostico** marcado: o log diz se o token do GitHub enxerga e pode escrever em cada repositório e quando ele vence, mostra o saldo e a hora da renovação, lista as skills de cada chave e avisa quais das configuradas não foram encontradas.

## O que fazer quando...

| Situação | O que fazer |
|---|---|
| ...você não gostou de um ciclo | comente `agente: desfazer 12` no PR, com o número do ciclo |
| ...gostou e quer aceitar tudo | no PR, clique em **Ready for review** e depois em **Merge pull request** |
| ...quer que ele melhore outro projeto também | acrescente o projeto em `repos`, no `config.json`, e dê ao token acesso a ele. Os créditos passam a se dividir |
| ...quer uma coisa específica | comente `agente: ` e o pedido no PR, ou use **foco** em **Run workflow** |
| ...quer saber como está o trabalho | comente `agente: status` no PR, ou abra o [painel](state/PAINEL.md) |
| ...quer parar um tempo | comente `agente: pausar` no PR (volta com `agente: continuar`), ou ponha `"pausado": true` no `config.json` (volta com `false`) |
| ...o painel diz que o token do GitHub venceu | gere outro com as mesmas permissões e troque o segredo `GH_PAT` |
| ...o painel diz que a Manus recusou a chave | gere outra na Manus, em Settings → API, e troque o segredo `MANUS_API_KEYS` |
| ...o painel diz que o CI continua quebrado | desfaça o ciclo que quebrou, ou conserte você mesmo no branch do PR |
| ...uma melhoria foi recusada e você queria aproveitar | baixe o patch em **Artifacts**, no fim da página da execução |
| ...nada acontece há horas | abra o [painel](state/PAINEL.md). Se ele não explicar, rode o workflow com **diagnostico** marcado |

O resultado de uma tarefa já paga espera você trocar o token ou a chave: nada se perde.

## Rodar no seu computador

```bash
export MANUS_API_KEYS="sua-chave"
export GH_TOKEN="seu-token-github"
python3 agent/run.py
```

No Windows, pelo PowerShell:

```powershell
$env:MANUS_API_KEYS = "sua-chave"
$env:GH_TOKEN = "seu-token-github"
python agent\run.py
```

Precisa só de Python 3.9+ e git, sem dependências extras.

## Testar mudanças no próprio agente

```bash
python3 -m unittest discover -s tests
```

Os testes rodam o agente de verdade contra uma Manus e um GitHub de mentira, na sua máquina: nenhum crédito é gasto. O workflow **Testes** faz o mesmo no GitHub a cada mudança no código do agente.

## Onde cada coisa mora

| Arquivo em `agent/` | Responsabilidade |
|---|---|
| `run.py` | começa aqui: decide se trabalha e chama o modo de cada repositório |
| `continuous.py` / `single_pr.py` | os dois modos: ciclos num PR só, ou um PR por repositório |
| `settings.py` | `config.json`, variáveis de ambiente, chaves e valores padrão. Todo padrão fica só aqui |
| `history.py` | `state/history.json` e a pausa por falta de créditos |
| `github.py` | API, clone e envio. O token do GitHub não sai deste arquivo |
| `manus.py` | API da Manus |
| `workspace.py` | o que vai para a Manus, o que volta dela e os testes |
| `sintaxe.py` | confere se os arquivos mudados ainda abrem |
| `avisar.py` | abre uma issue neste repositório quando algo só anda com você, e a fecha depois |
| `temas.py` | o rodízio de prioridades e o tipo de cada melhoria |
| `conflito.py` | conflito entre o branch de trabalho e a `main`, resolvido pela Manus |
| `dono.py` | seus pedidos em comentários do PR e as melhorias que você recusou |
| `resposta.py` | lê o que a Manus respondeu num ciclo |
| `pendente.py` | a tarefa já paga: retomada, correção e entrega recusada |
| `painel.py` | `state/PAINEL.md` e o resumo de cada execução |
| `salvar_estado.sh` | leva `state/` para a `main` no fim da execução |
| `next_run.py` / `disparar.sh` | quanto o workflow espera, e o disparo da próxima execução |
| `diagnose.py` | diagnóstico sem gastar créditos |

Opções como `draft_prs`, `steps_per_cycle` e `task_timeout_minutes` valem para todos os repositórios no topo do `config.json`, ou só para um quando estão dentro dele.

## Ajustes avançados (variáveis de ambiente)

| Variável | Padrão |
|---|---|
| `MANUS_BASE_URL` | `https://api.manus.ai` |
| `MANUS_AUTH_HEADER` | `x-manus-api-key` |
| `MANUS_AGENT_PROFILE` | `lite` (ou `agent_profile` no `config.json`: `lite`, `standard`, `max`...) |
| `MANUS_MIN_CREDITS` | `30` (ou `min_credits_per_task` no `config.json`): abaixo desse saldo, passa para a próxima chave |
| `MANUS_POLL_SECONDS` | `20`: intervalo entre as consultas a uma tarefa |
| `AGENT_RETRY_SECONDS` | `5`: espera antes de tentar de novo depois de uma queda (dobra a cada vez) |
| `DRY_RUN` | desligado |

O agente usa a **API v2 da Manus**. Ele cria a tarefa com `task.create`, acompanha o status com `task.detail` e lê a resposta e os arquivos (como o `changes.patch`) com `task.listMessages`. Antes de criar cada tarefa, consulta o saldo com `usage.availableCredits` e pula as chaves sem créditos.

Para pausar o agente sem desligar o workflow, coloque `"pausado": true` no `config.json`. Para investigar a API sem gastar créditos, rode o workflow à mão com a opção **diagnostico** marcada.

Para variar os temas, a cada ciclo o agente proíbe as áreas dos últimos ciclos (`avoid_last_areas` no `config.json`, padrão 3). Caminhos listados em `protected_paths` (para o Autorip: `docs/releases/` e `installer.iss`) nunca são alterados: o agente descarta mudanças neles antes do commit. As automações do GitHub (`.github/workflows/`) são sempre protegidas, em qualquer repositório. A Manus também é instruída a não criar notas de versão nem mudar o número da versão.

O histórico de tarefas fica em `state/history.json`. O agente usa esse histórico para não pedir a mesma melhoria duas vezes.

## Observações
- **Créditos:** a Manus libera 300 créditos grátis todo dia às 9h, até um teto de 1.500 por mês, que zera no dia 1. Por isso o agente costuma trabalhar no começo do mês e esperar o resto dele. Ele roda a cada 15 minutos e vai fazendo tarefas até os créditos acabarem. Uma tarefa costuma gastar algumas dezenas de créditos, mais em repositórios grandes. Para gastar menos por tarefa, diminua `max_context_bytes`.
- **Conectores:** em repositório público, a tarefa roda sem os conectores (e-mail, agenda e outros) ligados na sua conta da Manus, porque ela não precisa deles.
- **Segurança:** os testes rodam o código gerado sem chaves, senhas ou tokens no ambiente, e caminhos fora do repositório são ignorados. Mesmo assim, revise todo PR antes do merge.
- **Quando algo precisa de você** (token do GitHub vencido, chave da Manus recusada, repositório arquivado), ele abre uma issue neste repositório citando você, que o GitHub manda por e-mail e para o app do celular, e a fecha quando o problema acaba. O aviso também aparece no topo do [painel](state/PAINEL.md) e da página da execução. O agente não gasta créditos enquanto isso.
- **O que a Manus recebe:** em repositório privado, e no modo de um PR, o código vai em anexo. Arquivos de senha (`.env`, `*.key`, `credentials.json` e parecidos) ficam de fora.
- **O que é barrado antes do envio:** chave ou senha escrita no código, arquivo com mais de 25 MB, atalho para fora do projeto, patch que chegou cortado, mudança que mexe em mais de 300 arquivos ou apaga boa parte deles, e mudança que apaga testes (a não ser que você tenha pedido).
- **Os testes do seu repositório:** o CI do repositório melhorado roda o código que a Manus escreveu, com os segredos que você deu a esse CI. Deixe ali só o que os testes precisam. O agente nunca altera as automações (`.github/workflows/`) e destaca com ⚠️ os ciclos que mudam dependências, trazem arquivo binário ou citam um site novo.
- **Uma conta só:** o `max_keys` do `config.json` limita quantas chaves o agente usa, na ordem dos segredos. Hoje é `1`: ele usa só a primeira chave e ignora as outras. A conta grátis tem um teto de 1.500 créditos diários por mês, que zera no dia 1, e a Manus recomenda não manter várias contas.
