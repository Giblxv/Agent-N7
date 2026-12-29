"""Modo padrão: um Pull Request por repositório, em rodízio.

A Manus recebe o código como anexo e devolve um JSON com os arquivos alterados. As mudanças vão
para um branch novo, passam pelos testes (se configurados) e viram um Pull Request."""
import datetime as dt
import tempfile
import time
from pathlib import Path

import history
import pendente
import temas
from github import GitHubDenied, git, git_network
from manus import CreditsExhausted, download, extract_outputs, file_attachment
from registro import BRASILIA, clean, log, when
from resposta import quiet
from sintaxe import check_syntax
from workspace import (build_context, check_content, deletes_tests, find_json, run_tests,
                       stage_changes, too_big, write_files)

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


def recent_titles(state, repo, n=40):
    titles = [str(r["title"])[:150] for r in state["runs"] if r.get("repo") == repo and r.get("title")]
    return [*state.get("arquivo", {}).get(repo, []), *titles][-n:]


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
    return None


def start(repo_cfg, client, github, cfg, state, dry_run):
    """Manda o código para a Manus e anota a tarefa. Devolve False no dry run."""
    repo = repo_cfg["repo"]
    max_files = int(repo_cfg.get("max_files", repo_cfg["max_files_per_task"]))
    if not dry_run:
        client.check_credits()
    info = github.repo_info(repo)

    with tempfile.TemporaryDirectory() as tmp:
        repo_dir = Path(tmp) / "repo"
        github.clone(repo, repo_dir, "--depth", "1")
        base = repo_cfg.get("base_branch") or git(
            ["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir).stdout.strip()
        context = build_context(repo_dir, int(repo_cfg["max_context_bytes"]), int(repo_cfg["max_file_bytes"]))
    prev = recent_titles(state, repo)
    done = ("- Melhorias já propostas antes (não repita):\n" +
            "\n".join(f"  * {t}" for t in prev) + "\n") if prev else ""
    prompt = PROMPT.format(repo=repo, focus=temas.focus_text(repo_cfg) or cfg.get("default_focus"),
                           max_files=max_files, history=done)
    if dry_run:
        log(f"[DRY_RUN] Prompt para {repo} ({len(context)} bytes de contexto):\n{prompt}")
        return False

    title = f"Agent-N7: {repo.split('/')[-1]}, {today():%d/%m/%Y}"
    task_id = pendente.already_created(client, state, title) or client.create_task(
        prompt, [file_attachment("repo_context.txt", context.encode("utf-8"))], title)
    log(f"Tarefa Manus criada: {task_id} para {repo}")
    pendente.note(state, client, repo, task_id, base, info.get("private", True))
    return True


def deliver(repo_cfg, pending, task, github, state):
    """Leva o resultado da tarefa até um Pull Request novo. Devolve o registro."""
    repo, task_id, base = pending["repo"], pending["task"], pending["base"]
    max_files = int(repo_cfg.get("max_files", repo_cfg["max_files_per_task"]))
    changes = parse_changes(task)
    if not changes:
        raise pendente.Refused("sem mudanças legíveis", "não encontrei na resposta o bloco ```json com a lista "
                               '"files" (caminho, ação e conteúdo completo de cada arquivo)', {})
    branch = f"manus/{task_id}"
    owner = repo.split("/")[0]
    opened = github.api("GET", f"/repos/{repo}/pulls?state=all&head={owner}:{branch}")
    if opened:  # a execução anterior morreu logo depois de abrir o PR
        return {"title": opened[0].get("title"), "pr": opened[0].get("html_url"), "result": "pr aberto"}

    with tempfile.TemporaryDirectory() as tmp:
        repo_dir = Path(tmp) / "repo"
        github.clone(repo, repo_dir, "--depth", "1", "--branch", base)
        git(["checkout", "-b", branch], cwd=repo_dir)
        applied = write_files(repo_dir, changes["files"][:max_files])
        files, dropped = stage_changes(repo_dir, repo_cfg.get("protected_paths") or [])
        if dropped:
            log("Mudanças descartadas (caminhos protegidos ou sobras):", ", ".join(dropped))
            applied = [a for a in applied if a.split(" ", 1)[1] not in dropped]
        if not files:
            return {"result": "sem mudanças"}
        title = " ".join(str(changes.get("title") or "Melhorias automáticas").split())[:120]
        rec = {"title": title}
        problems = check_content(repo_dir, files)
        if problems:
            raise pendente.Refused("conteúdo recusado", "; ".join(problems[:10]), rec)
        problems = check_syntax(repo_dir, files)
        if problems:
            raise pendente.Refused("erro de sintaxe", "; ".join(problems[:10]), rec)
        wipe = too_big(repo_dir)
        if wipe:
            raise pendente.Refused("mudança grande demais", wipe, rec)

        lost_tests = deletes_tests(repo_dir)
        if lost_tests:
            raise pendente.Refused("apaga testes", "não apague testes: " + ", ".join(lost_tests[:10]), rec)

        test_note = ""
        if repo_cfg.get("test_command"):
            ok, output = run_tests(repo_cfg["test_command"], repo_dir)
            test_note = f"\n\n**Testes (`{repo_cfg['test_command']}`):** {'✅ passaram' if ok else '❌ falharam'}"
            if not ok:
                if repo_cfg["skip_pr_if_tests_fail"]:
                    raise pendente.Refused("testes falharam", output, rec)
                test_note += f"\n```\n{output}\n```"

        git(["commit", "-m", clean(quiet(f"{title}\n\nGerado pelo Agente N7 com Manus (tarefa {task_id})"))],
            cwd=repo_dir)
        r = git_network(["push", "--quiet", "--force", github.push_url(repo), f"{branch}:{branch}"], cwd=repo_dir)
        if r.returncode != 0:
            raise RuntimeError("git push falhou: " + r.stderr[:400])

        body = (f"{changes.get('summary', '')}\n\n**Arquivos:**\n" +
                "\n".join(f"- {a}" for a in applied) + test_note +
                f"\n\n---\n_Gerado automaticamente pelo Agente N7 usando créditos da Manus "
                f"(tarefa `{task_id}`). Revise antes de fazer merge._")
        pr = github.open_pr(repo, f"[Manus] {title}", quiet(body), branch, base, repo_cfg["draft_prs"])
        log("PR aberto:", pr.get("html_url"))
        return {**rec, "pr": pr.get("html_url"), "result": "pr aberto"}


def fix_request(state, pending):
    return ("A sua entrega ainda NÃO entrou no projeto. Motivo: {result}.\n\n{detail}\n\n"
            "Corrija nesta mesma tarefa, gastando o mínimo, e responda SOMENTE com o bloco ```json completo no mesmo "
            "formato pedido no começo, com todos os arquivos da mudança.")


def today():
    return dt.datetime.now(BRASILIA).date()


def record(state, repo_cfg, rec, pending, github):
    history.add_run(state, rec)
    log(f"{rec['repo']} terminou: {rec['result']}")


def worked_today(state):
    """Repositórios que já tiveram uma tarefa hoje. Uma queda antes de criar a tarefa não conta."""
    return {r.get("repo") for r in state["runs"] if r.get("task") and not r.get("cycle")
            and history.run_time(r) and history.run_time(r).astimezone(BRASILIA).date() == today()}


def run_queue(repos, clients, github, cfg, state, dry_run, deadline, pause=True):
    # Rodízio: cada dia começa por um repositório diferente. Cada um é trabalhado no máximo uma vez
    # por dia, para não abrir PRs conflitantes no mesmo código.
    offset = today().toordinal() % len(repos)
    done = set() if dry_run else worked_today(state)
    queue = [r for r in repos[offset:] + repos[:offset] if r["repo"] not in done]
    qi = 0

    # O agente continua até os créditos acabarem, a lista terminar ou o limite por chave.
    for ki, client in enumerate(clients):
        for _ in range(int(cfg.get("tasks_per_key_per_day", 5))):
            if qi >= len(queue):
                log("Todos os repositórios já foram trabalhados hoje.")
                return
            if time.time() > deadline:
                log("Tempo máximo desta execução atingido. Continua na próxima.")
                return
            repo_cfg = queue[qi]
            log(f"Chave #{ki + 1} -> {repo_cfg['repo']}")
            try:
                rec = pending = None
                if start(repo_cfg, client, github, cfg, state, dry_run):
                    pending = state["pendente"]
                    rec = pendente.finish(repo_cfg, client, github, state, deadline, deliver, fix_request)
                    if rec is None:
                        return
            except CreditsExhausted as e:
                log(f"Chave #{ki + 1} fora de uso hoje: {e}")
                if ki + 1 < len(clients):
                    log(f"Trocando para a chave #{ki + 2}.")
                break  # a próxima chave tenta o mesmo repositório
            except GitHubDenied as e:
                history.warn(state, repo_cfg["repo"], str(e))
            except Exception as e:  # noqa: BLE001
                # Nada foi pago: o repositório continua na fila de hoje e a próxima execução tenta de novo.
                log(f"Não consegui começar {repo_cfg['repo']}: {e}")
                history.retry_later(state)
            qi += 1
            if rec:
                record(state, repo_cfg, rec, pending, github)
    if pause and not dry_run and qi < len(queue):
        until = history.pause_until_reset(state, cfg, [c.next_refresh for c in clients])
        log(f"Os outros repositórios ficam para {when(until)}.")
