"""Modo padrão: um Pull Request por repositório, em rodízio.

A Manus recebe o código como anexo e devolve um JSON com os arquivos alterados. As mudanças vão
para um branch novo, passam pelos testes (se configurados) e viram um Pull Request."""
import datetime as dt
import tempfile
from pathlib import Path

import history
from github import git, git_network
from manus import CreditsExhausted, ManusError, download, extract_outputs, file_attachment
from registro import log
from workspace import build_context, check_syntax, find_json, run_tests, stage_changes, write_files

PROMPT = """Você é um engenheiro de software sênior revisando o repositório GitHub "{repo}".
O arquivo anexo "repo_context.txt" contém a árvore de arquivos e o código-fonte.

Objetivo desta rodada: {focus}

Regras:
- Faça melhorias reais, seguras e revisáveis (correção de bugs, robustez, legibilidade,
  desempenho, testes, documentação). Não reescreva o projeto inteiro.
- Altere no máximo {max_files} arquivos. Mantenha o estilo existente.
- Não invente dependências que o projeto não tenha, a menos que seja essencial.
- Nunca inclua segredos, tokens ou dados pessoais.
{history}
Responda SOMENTE com um bloco ```json contendo exatamente este formato:
{{
  "title": "título curto do pull request",
  "summary": "explicação em português do que foi melhorado e por quê",
  "files": [
    {{"path": "caminho/relativo/arquivo.ext", "action": "write", "content": "conteúdo COMPLETO do arquivo"}},
    {{"path": "caminho/arquivo_removido.ext", "action": "delete"}}
  ]
}}
Se preferir, salve o mesmo JSON num arquivo chamado "changes.json" na saída da tarefa.
"""


def recent_titles(state, repo, n=8):
    titles = [r["title"] for r in state["runs"] if r.get("repo") == repo and r.get("title")]
    return titles[-n:]


def parse_changes(task):
    texts, files = extract_outputs(task)
    candidates = []
    for name, url in files:
        if name.endswith(".json") or "changes" in name:
            try:
                candidates.append(download(url).decode("utf-8"))
            except Exception as e:  # noqa: BLE001
                log("Falha ao baixar arquivo de saída", name, e)
    for text in candidates + texts[::-1]:
        data = find_json(text, lambda d: isinstance(d.get("files"), list))
        if data:
            return data
    raise ManusError("Não encontrei o JSON de mudanças na resposta da Manus")


def improve(repo_cfg, client, github, cfg, state, dry_run):
    repo = repo_cfg["repo"]
    max_files = int(repo_cfg.get("max_files", repo_cfg["max_files_per_task"]))
    if not dry_run:
        client.check_credits()

    with tempfile.TemporaryDirectory() as tmp:
        repo_dir = Path(tmp) / "repo"
        github.clone(repo, repo_dir, "--depth", "1")
        base = repo_cfg.get("base_branch") or git(
            ["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir).stdout.strip()

        context = build_context(repo_dir, int(repo_cfg["max_context_bytes"]), int(repo_cfg["max_file_bytes"]))
        prev = recent_titles(state, repo)
        done = ("- Melhorias já propostas antes (não repita):\n" +
                "\n".join(f"  * {t}" for t in prev) + "\n") if prev else ""
        prompt = PROMPT.format(repo=repo, focus=repo_cfg.get("focus") or cfg.get("default_focus"),
                               max_files=max_files, history=done)
        if dry_run:
            log(f"[DRY_RUN] Prompt para {repo} ({len(context)} bytes de contexto):\n{prompt}")
            return None

        task_id = client.create_task(
            prompt, [file_attachment("repo_context.txt", context.encode("utf-8"))],
            title=f"Agent-N7: {repo.split('/')[-1]}, {dt.datetime.now(dt.timezone.utc):%d/%m %H:%M}")
        log(f"Tarefa Manus criada: {task_id} para {repo}")
        changes = parse_changes(client.wait(task_id, timeout_s=int(repo_cfg["task_timeout_minutes"]) * 60))

        branch = f"manus/{dt.date.today():%Y%m%d}-{task_id[:8]}"
        git(["checkout", "-b", branch], cwd=repo_dir)
        applied = write_files(repo_dir, changes["files"][:max_files])
        files, dropped = stage_changes(repo_dir, repo_cfg.get("protected_paths") or [])
        if dropped:
            log("Mudanças descartadas (caminhos protegidos ou sobras):", ", ".join(dropped))
            applied = [a for a in applied if a.split(" ", 1)[1] not in dropped]
        if not files:
            log("A Manus não produziu nenhuma mudança.")
            return {"repo": repo, "task": task_id, "result": "sem mudanças"}
        problems = check_syntax(repo_dir, files)
        if problems:
            log("A mudança tem erro de sintaxe; PR não será aberto:", "; ".join(problems[:10]))
            return {"repo": repo, "task": task_id, "result": "erro de sintaxe"}

        test_note = ""
        if repo_cfg.get("test_command"):
            ok, output = run_tests(repo_cfg["test_command"], repo_dir)
            test_note = f"\n\n**Testes (`{repo_cfg['test_command']}`):** {'✅ passaram' if ok else '❌ falharam'}"
            if not ok:
                test_note += f"\n```\n{output}\n```"
                if repo_cfg["skip_pr_if_tests_fail"]:
                    log("Testes falharam; PR não será aberto.")
                    return {"repo": repo, "task": task_id, "result": "testes falharam"}

        title = (changes.get("title") or "Melhorias automáticas").strip()[:120]
        git(["commit", "-m", f"{title}\n\nGerado pelo Agente N7 com Manus (tarefa {task_id})"], cwd=repo_dir)
        r = git_network(["push", "--quiet", github.push_url(repo), f"{branch}:{branch}"], cwd=repo_dir)
        if r.returncode != 0:
            raise RuntimeError("git push falhou: " + r.stderr[:400])

        body = (f"{changes.get('summary', '')}\n\n**Arquivos:**\n" +
                "\n".join(f"- {a}" for a in applied) + test_note +
                f"\n\n---\n_Gerado automaticamente pelo Agente N7 usando créditos da Manus "
                f"(tarefa `{task_id}`). Revise antes de fazer merge._")
        pr = github.open_pr(repo, f"[Manus] {title}", body, branch, base, repo_cfg["draft_prs"])
        log("PR aberto:", pr.get("html_url"))
        return {"repo": repo, "task": task_id, "title": title, "pr": pr.get("html_url"),
                "result": "pr aberto"}


def run_queue(repos, clients, github, cfg, state, dry_run):
    # Rodízio: cada dia começa por um repositório diferente.
    offset = dt.date.today().toordinal() % len(repos)
    queue = repos[offset:] + repos[:offset]
    qi = 0

    # Cada repositório é trabalhado no máximo uma vez por execução, para não abrir
    # PRs conflitantes no mesmo código. O agente continua até os créditos
    # acabarem, até a lista de repositórios terminar ou até o limite por chave.
    for ki, client in enumerate(clients):
        for _ in range(int(cfg.get("tasks_per_key_per_day", 5))):
            if qi >= len(queue):
                log("Todos os repositórios já foram trabalhados hoje.")
                return
            repo_cfg = queue[qi]
            log(f"Chave #{ki + 1} -> {repo_cfg['repo']}")
            try:
                result = improve(repo_cfg, client, github, cfg, state, dry_run)
            except CreditsExhausted as e:
                log(f"Chave #{ki + 1} sem créditos hoje: {e}")
                if ki + 1 < len(clients):
                    log(f"Trocando para a chave #{ki + 2}.")
                break  # a próxima chave tenta o mesmo repositório
            except Exception as e:  # noqa: BLE001
                log(f"Erro em {repo_cfg['repo']}: {e}")
                result = {"repo": repo_cfg["repo"], "result": f"erro: {str(e)[:300]}"}
            qi += 1
            if result:
                history.add_run(state, result)
