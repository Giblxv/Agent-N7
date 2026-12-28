"""Modo contínuo: ciclos de "pesquisa → plano de N passos → execução", um atrás do outro.

Cada ciclo é uma tarefa da Manus que:
  1. clona o repositório (no estado do branch de trabalho) no ambiente da própria Manus;
  2. pesquisa o código e a internet atrás de algo NOVO para melhorar;
  3. monta uma linha de raciocínio com N passos (padrão 15);
  4. executa os N passos, roda os testes e devolve um patch.

O agente aplica o patch no branch de trabalho (ex.: manus/evolucao), roda os testes
de novo aqui, faz commit e push. Todos os ciclos se acumulam num único Pull Request.
O próximo ciclo começa a partir do resultado do anterior e recebe a lista do que
já foi feito, para sempre procurar coisas novas.

Os ciclos rodam sem pausa (cycles_total = 0 significa sem limite) até: os créditos de todas as chaves acabarem, o total de
ciclos (ex.: 250) ser atingido, ou o tempo máximo da execução acabar. Na execução
seguinte (no dia seguinte, com créditos novos) ele continua de onde parou.
"""
import datetime as dt
import re
import tempfile
import time
from pathlib import Path

import history
from github import git, mask
from manus import CreditsExhausted, ManusError, describe, download, extract_outputs, file_attachment
from registro import log
from workspace import build_context, find_json, run_tests, write_files

CYCLE_PROMPT = """Você é um engenheiro de software sênior trabalhando de forma TOTALMENTE AUTÔNOMA
no repositório GitHub "{repo}". Este é o ciclo {cycle} de {total}.

PREPARAÇÃO
- Clone o código: git clone --depth 1 --branch {branch} {clone_url} repo
{clone_note}
- Leia o README e os arquivos principais para entender o projeto.
- Como rodar os testes: {test_hint}

ETAPA 1 — PESQUISA (sempre procurando coisas NOVAS)
- Investigue o código, os testes, issues comuns desse tipo de software, boas práticas,
  bibliotecas e técnicas atuais (pesquise na internet quando for útil).
- Escolha UMA área de melhoria que ainda NÃO foi trabalhada nos ciclos anteriores.
- VARIE: a área deste ciclo tem de ser DIFERENTE das áreas dos últimos ciclos listados abaixo
  (outro módulo/arquivo principal e outro tema). Não continue nem refine o trabalho deles.
{focus_line}
{history}
{avoid}
{recent}
ETAPA 2 — LINHA DE RACIOCÍNIO COM {steps} PASSOS
- Monte um plano com exatamente {steps} passos concretos, em ordem, para essa melhoria
  (entender → localizar → projetar → implementar → testar → documentar).

ETAPA 3 — EXECUÇÃO
- Execute os {steps} passos, um atrás do outro, tomando as decisões sozinho.
- Rode os testes. Só entregue mudanças com os testes passando.
- Mudanças reais, seguras e revisáveis. Não reescreva o projeto inteiro, não apague
  funcionalidades, não adicione segredos nem dados pessoais, mantenha o estilo do projeto.
- NÃO crie notas de versão/release (ex.: docs/releases/*), NÃO mude o número da versão do
  projeto e NÃO mexa no instalador: quem publica as versões é o dono do projeto.
{protected_note}

ENTREGA (obrigatório)
1) Gere o patch a partir da raiz do repositório:  git add -A && git diff --cached > changes.patch
   e anexe o arquivo "changes.patch" na saída da tarefa.
2) Responda com um bloco ```json neste formato:
{{
  "title": "título curto da melhoria deste ciclo",
  "area": "área trabalhada (ex.: desempenho do motor, testes do servidor, UI)",
  "plan": ["passo 1 ...", "passo 2 ...", "... até o passo {steps}"],
  "summary": "o que foi feito e por quê, em português",
  "tests": "comando rodado e resultado",
  "next_ideas": ["ideias novas para ciclos futuros"]
}}
3) Coloque TAMBÉM o patch inteiro num bloco ```diff na sua resposta final (mesmo que tenha anexado o arquivo).
Se o patch for grande demais para a resposta, o arquivo changes.patch anexado é obrigatório.
"""


def total_label(total):
    return "∞" if not total else str(total)


# ---------------------------------------------------------------- Resposta da Manus

def _find_patch(text):
    """Acha um diff no texto: num bloco de código ou solto (começando em 'diff --git')."""
    for m in re.finditer(r"```[a-zA-Z]*\s*\n(.*?)```", text, re.S):
        if "diff --git" in m.group(1) or re.search(r"^--- a/", m.group(1), re.M):
            return m.group(1)
    i = text.find("diff --git")
    if i >= 0:
        chunk = text[i:]
        j = chunk.find("```")
        return chunk[:j] if j > 0 else chunk
    return None


def _find_meta(text):
    return find_json(text, lambda d: "title" in d or "plan" in d or "files" in d)


def parse_cycle(task):
    texts, files = extract_outputs(task)
    patch, meta = None, None
    for name, url in files:
        low = name.lower()
        if not low.endswith((".patch", ".diff", ".json", ".txt", ".md")) and "." in low[-6:]:
            continue
        try:
            body = download(url).decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001
            log("Falha ao baixar", name, e)
            continue
        if patch is None:
            patch = _find_patch(body) if not body.lstrip().startswith("diff --git") else body
        if meta is None:
            meta = _find_meta(body)
    for t in reversed(texts):
        if meta is None:
            meta = _find_meta(t)
        if patch is None:
            patch = _find_patch(t)
    if meta is None:
        meta = {"title": "Ciclo automático", "summary": "\n".join(texts)[-3000:]}
    if patch is None:
        log(f"Nenhum patch encontrado. {len(texts)} texto(s), {len(files)} arquivo(s): "
            f"{[n for n, _ in files][:10]}")
        log("Estrutura da resposta da Manus:", describe(task))
        if texts:
            log("Fim do último texto da Manus:", texts[-1][-1500:].replace("\n", " | "))
    return meta, patch


# ---------------------------------------------------------------- Branch e PR

def active_branch(repo_cfg, state):
    """Branch de trabalho atual: o do config, ou o que o agente criou depois de um conflito."""
    return (state.get("work_branches") or {}).get(repo_cfg["repo"]) or repo_cfg["work_branch"]


def renew_branch(repo_cfg, state, old_pr, github, old_branch):
    """Escolhe um nome de branch novo e avisa no PR antigo."""
    new = f"{repo_cfg['work_branch']}-{dt.datetime.now(dt.timezone.utc):%Y%m%d-%H%M}"
    state.setdefault("work_branches", {})[repo_cfg["repo"]] = new
    try:
        github.comment(repo_cfg["repo"], old_pr["number"], (
            f"Este branch entrou em conflito com a base, provavelmente porque o trabalho dele "
            f"já entrou por outro PR. Os próximos ciclos continuam no branch `{new}`, "
            f"a partir da base atual. Se tudo daqui já estiver na base, pode fechar este PR.\n\n"
            "---\n_Gerado automaticamente pelo Agente N7._"))
    except Exception as e:  # noqa: BLE001
        log(f"Aviso: não consegui comentar no PR #{old_pr.get('number')}: {e}")
    log(f"Branch {old_branch} em conflito com a base; os ciclos seguem em {new}.")
    return new


def prepare_branch(repo_cfg, state, github, workdir, base, dry_run):
    """Clona e deixa o branch de trabalho pronto para o ciclo. Devolve (branch, PR aberto ou None)."""
    repo, branch = repo_cfg["repo"], active_branch(repo_cfg, state)
    github.clone(repo, workdir, "--depth", "50", "--no-single-branch")
    owner = repo.split("/")[0]
    prs = github.api("GET", f"/repos/{repo}/pulls?state=open&head={owner}:{branch}")
    remote_has = git(["rev-parse", "--verify", f"origin/{branch}"], cwd=workdir, check=False).returncode == 0
    if remote_has and prs:
        git(["checkout", "-B", branch, f"origin/{branch}"], cwd=workdir)
        if sync_with_base(workdir, base, branch):
            return branch, prs[0]
        # O branch não combina mais com a base (por exemplo, o trabalho dele já entrou na base
        # por outro PR). Ciclos em cima dele só aumentariam o conflito: recomeça num branch
        # novo a partir da base e deixa o PR antigo como está, para o dono decidir.
        if dry_run:
            log(f"[DRY_RUN] {branch} em conflito com a {base}; criaria um branch novo.")
            return branch, prs[0]
        branch = renew_branch(repo_cfg, state, prs[0], github, branch)
        remote_has = False
    # Sem PR aberto: o anterior foi aceito (merge) ou recusado. Recomeça a partir da base.
    git(["checkout", "-B", branch, f"origin/{base}"], cwd=workdir)
    if remote_has:
        push(repo, github, branch, workdir, force=True)
    return branch, None


def sync_with_base(workdir, base, branch):
    """Traz a main mais nova para o branch de trabalho, para a IA partir do código atual
    (outras IAs e pessoas também mexem no repositório)."""
    git(["fetch", "--quiet", "--depth", "500", "origin", base, branch], cwd=workdir, check=False)
    r = git(["merge", "--no-edit", "-m", f"Atualiza com a {base} mais recente", f"origin/{base}"],
            cwd=workdir, check=False)
    if r.returncode != 0:
        git(["merge", "--abort"], cwd=workdir, check=False)
        log(f"Aviso: conflito ao trazer a {base} para {branch}.")
        return False
    return True


def recent_activity(repo, github, workdir, base, branch):
    """Resumo do que foi feito recentemente no repositório por qualquer pessoa ou IA."""
    lines = []
    log_out = git(["log", f"origin/{base}", "-25", "--date=short", "--format=  * %ad %s"],
                  cwd=workdir, check=False).stdout.rstrip()
    if log_out:
        lines.append(f"- Últimos commits na {base}:\n{log_out}")
    try:
        prs = github.api("GET", f"/repos/{repo}/pulls?state=all&sort=updated&direction=desc&per_page=30")
    except Exception:  # noqa: BLE001
        prs = []
    open_prs, done_prs = [], []
    for pr in prs or []:
        if (pr.get("head") or {}).get("ref") == branch:
            continue
        item = f"  * #{pr.get('number')} {pr.get('title', '')}"
        if pr.get("state") == "open":
            open_prs.append(item + " (em andamento)")
        elif pr.get("merged_at"):
            done_prs.append(item + f" (entrou em {pr['merged_at'][:10]})")
    if open_prs:
        lines.append("- Pull requests ABERTOS agora (trabalho em andamento de outras IAs/pessoas — NÃO mexa "
                     "nessas mesmas coisas):\n" + "\n".join(open_prs[:15]))
    if done_prs:
        lines.append("- Pull requests que entraram recentemente (já feito — não repita):\n" +
                     "\n".join(done_prs[:15]))
    if not lines:
        return ""
    return ("- OUTRAS IAs E PESSOAS TAMBÉM TRABALHAM NESTE REPOSITÓRIO. Antes de escolher a melhoria,\n"
            "  confira o que já foi feito ou está em andamento e escolha algo DIFERENTE:\n" +
            "\n".join(lines) + "\n")


def push(repo, github, branch, workdir, force=False, attempts=3):
    """Envia o branch. Se outra pessoa ou IA tiver enviado commits nele enquanto o ciclo
    rodava, traz esses commits (merge) e tenta de novo, em vez de perder o ciclo."""
    url = github.push_url(repo)
    args = ["push", "--quiet"] + (["--force"] if force else []) + [url, f"{branch}:{branch}"]
    for attempt in range(attempts):
        r = git(args, cwd=workdir, check=False)
        if r.returncode == 0:
            return
        err = r.stderr
        rejected = any(w in err for w in ("fetch first", "non-fast-forward", "rejected"))
        if force or not rejected or attempt == attempts - 1:
            raise RuntimeError("git push falhou: " + err[:400])
        log(f"O branch {branch} recebeu commits de outra pessoa/IA; trazendo e tentando de novo.")
        f = git(["fetch", "--quiet", url, branch], cwd=workdir, check=False)
        m = git(["merge", "--no-edit", "-m", f"Atualiza com o {branch} remoto", "FETCH_HEAD"],
                cwd=workdir, check=False) if f.returncode == 0 else f
        if m.returncode != 0:
            git(["merge", "--abort"], cwd=workdir, check=False)
            raise RuntimeError("git push falhou (conflito com commits novos no branch): "
                               + (m.stderr or mask(m.stdout))[:300])


def ensure_pr(repo_cfg, github, branch, base, pr):
    if pr:
        return pr
    body = ("Melhorias contínuas feitas pela Manus, um ciclo por commit.\n\n"
            "Cada ciclo: pesquisa → linha de raciocínio com "
            f"{repo_cfg['steps_per_cycle']} passos → execução → testes.\n"
            f"Meta: {repo_cfg['cycles_total'] or 'sem limite de'} ciclos. Cada ciclo novo é registrado nos comentários.\n\n"
            "Faça o merge quando quiser: o agente recomeça um branch novo a partir da main.\n\n"
            "---\n_Gerado automaticamente pelo Agente N7 usando créditos da Manus._")
    pr = github.open_pr(repo_cfg["repo"], "[Manus] Evolução contínua do projeto", body, branch, base,
                        repo_cfg["draft_prs"])
    log("PR aberto:", pr.get("html_url"))
    return pr


# ---------------------------------------------------------------- Um ciclo

def history_text(state, repo, limit=40):
    done = [r for r in state.get("runs", []) if r.get("repo") == repo and r.get("cycle")]
    if not done:
        return ""
    lines = [f"  * ciclo {r['cycle']}: [{r.get('area', '?')}] {r.get('title', '')} ({r.get('result')})"
             for r in done[-limit:]]
    ideas = []
    for r in reversed(done[-5:]):
        ideas += r.get("next_ideas", [])
    out = "- JÁ FEITO nos ciclos anteriores (NÃO repita, procure algo novo):\n" + "\n".join(lines) + "\n"
    if ideas:
        out += "- Ideias anotadas em ciclos anteriores (use só se forem de uma área diferente das proibidas):\n" + \
               "\n".join(f"  * {i}" for i in ideas[:10]) + "\n"
    return out


def avoid_text(state, repo, n):
    """Áreas dos últimos ciclos com commit: o próximo ciclo deve ir para outra área."""
    done = [r for r in state.get("runs", []) if r.get("repo") == repo and r.get("result") == "commit"]
    if not done:
        return ""
    lines = [f"  * [{r.get('area', '?')}] {r.get('title', '')}" for r in done[-n:]]
    return ("- ÁREAS PROIBIDAS NESTE CICLO (trabalhadas nos últimos ciclos; escolha outra bem diferente):\n"
            + "\n".join(lines) + "\n")


def revert_protected(workdir, prefixes):
    """Desfaz mudanças em caminhos protegidos (ex.: notas de versão). Devolve os caminhos desfeitos."""
    if not prefixes:
        return []
    out = git(["status", "--porcelain", "--untracked-files=all"], cwd=workdir).stdout
    reverted = []
    for line in out.splitlines():
        status, path = line[:2], line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if not any(path == p.rstrip("/") or path.startswith(p) for p in prefixes):
            continue
        if status.strip() in ("??", "A"):
            git(["rm", "-q", "--cached", "--ignore-unmatch", "--", path], cwd=workdir, check=False)
            (Path(workdir) / path).unlink(missing_ok=True)
        else:
            git(["checkout", "HEAD", "--", path], cwd=workdir, check=False)
        reverted.append(path)
    return reverted


def _credits_used(task):
    """Créditos gastos pela tarefa (campo credit_usage do task.detail), se vier um número."""
    cu = task.get("credit_usage")
    if isinstance(cu, (int, float)):
        return cu
    if isinstance(cu, dict):
        for k in ("total", "total_credits", "credits", "used", "amount"):
            if isinstance(cu.get(k), (int, float)):
                return cu[k]
    return None


def apply_answer(workdir, meta, patch):
    """Aplica o que a Manus devolveu: o patch ou, na falta dele, os arquivos completos. Devolve o erro ou None."""
    if patch and patch.strip():
        pf = Path(workdir).with_name("changes.patch")
        pf.write_text(patch if patch.endswith("\n") else patch + "\n")
        ap = git(["apply", "--whitespace=nowarn", "--recount", str(pf)], cwd=workdir, check=False)
        if ap.returncode != 0:
            ap = git(["apply", "--3way", "--whitespace=nowarn", str(pf)], cwd=workdir, check=False)
        if ap.returncode != 0:
            log("Patch não aplicou:", ap.stderr[:500])
            return "patch não aplicou"
        return None
    if isinstance(meta.get("files"), list) and write_files(workdir, meta["files"]):
        log("Usando os arquivos completos enviados pela Manus (sem patch).")
        return None
    return "sem patch"


def run_cycle(repo_cfg, client, github, state, cycle, dry_run):
    repo = repo_cfg["repo"]
    total = int(repo_cfg["cycles_total"])
    test_cmd = repo_cfg.get("test_command", "")
    protected = list(repo_cfg.get("protected_paths", []))

    info = github.api("GET", f"/repos/{repo}")
    base = repo_cfg.get("base_branch") or info.get("default_branch", "main")
    public = not info.get("private", True)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        branch, pr = prepare_branch(repo_cfg, state, github, work, base, dry_run)
        # O branch precisa existir no GitHub para a Manus clonar o estado atual.
        if not dry_run:
            push(repo, github, branch, work)

        attachments = None
        clone_note = ""
        if not public:
            ctx = build_context(work, int(repo_cfg["max_context_bytes"]), int(repo_cfg["max_file_bytes"]))
            attachments = [file_attachment("repo_context.txt", ctx.encode())]
            clone_note = ("- O repositório é PRIVADO: se o clone falhar, use o anexo repo_context.txt, "
                          "recrie os arquivos necessários e gere o patch em relação a ele.")
        prompt = CYCLE_PROMPT.format(
            repo=repo, cycle=cycle, total=total_label(total), steps=int(repo_cfg["steps_per_cycle"]), branch=branch,
            clone_url=f"https://github.com/{repo}.git", clone_note=clone_note,
            test_hint=test_cmd or "descubra pelo README/CI",
            focus_line=f"- Prioridades do dono do projeto: {repo_cfg['focus']}" if repo_cfg.get("focus") else "",
            history=history_text(state, repo),
            avoid=avoid_text(state, repo, int(repo_cfg["avoid_last_areas"])),
            protected_note=("- NÃO altere estes caminhos (mudanças neles são descartadas): "
                            + ", ".join(protected)) if protected else "",
            recent=recent_activity(repo, github, work, base, branch),
        )
        if dry_run:
            log(f"[DRY_RUN] Ciclo {cycle} — prompt:\n{prompt}")
            return None

        task_id = client.create_task(prompt, attachments)
        log(f"Ciclo {cycle}/{total_label(total)}: tarefa Manus {task_id}")
        used = client.skills_used
        log(f"  skills: {', '.join(used)}" if used else "  skills: nenhuma (só as padrão da conta)")
        task = client.wait(task_id, timeout_s=int(repo_cfg["task_timeout_minutes"]) * 60)
        meta, patch = parse_cycle(task)
        rec = {"repo": repo, "cycle": cycle, "task": task_id,
               "title": str(meta.get("title", ""))[:150], "area": meta.get("area", ""),
               "next_ideas": [str(i)[:200] for i in (meta.get("next_ideas") or [])][:5]}
        if used:
            rec["skills"] = list(used)
        gasto = _credits_used(task)
        if gasto is not None:
            rec["credits"] = gasto
            log(f"  créditos gastos: {gasto}")

        error = apply_answer(work, meta, patch)
        if error:
            rec["result"] = error
            return rec
        dropped = revert_protected(work, protected)
        if dropped:
            log("Mudanças descartadas em caminhos protegidos:", ", ".join(dropped))
        ok, _ = run_tests(test_cmd, work)
        if not ok:
            log("Testes falharam; ciclo descartado.")
            rec["result"] = "testes falharam"
            rec["next_ideas"].insert(0, f"Ciclo {cycle} ({rec['title']}) quebrou os testes; tente outra abordagem")
            return rec

        plan = meta.get("plan") or []
        git(["add", "-A"], cwd=work)
        if not git(["status", "--porcelain"], cwd=work).stdout.strip():
            rec["result"] = "sem mudanças"
            return rec
        msg = (f"Ciclo {cycle}: {rec['title'] or 'melhoria automática'}\n\n"
               f"{meta.get('summary', '')}\n\nTarefa Manus: {task_id}")
        git(["commit", "-m", msg], cwd=work)
        push(repo, github, branch, work)

        pr = ensure_pr(repo_cfg, github, branch, base, pr)
        comment = (f"### Ciclo {cycle}/{total_label(total)}: {rec['title']}\n**Área:** {rec['area']}\n\n"
                   f"{meta.get('summary', '')}\n\n<details><summary>Linha de raciocínio ({len(plan)} passos)"
                   "</summary>\n\n" + "\n".join(f"{i + 1}. {s}" for i, s in enumerate(plan)) +
                   f"\n</details>\n\n**Testes:** {meta.get('tests', '')}\n\n"
                   f"**Testes no agente:** ✅ passaram\n\n_Tarefa Manus `{task_id}`_")
        try:
            github.comment(repo, pr["number"], comment)
        except Exception as e:  # noqa: BLE001
            log("Não consegui comentar no PR:", e)
        rec["result"] = "commit"
        rec["pr"] = pr.get("html_url")
        return rec


# ---------------------------------------------------------------- Laço sem pausa

def run_continuous(repo_cfg, clients, github, cfg, state, dry_run):
    """Roda ciclos um atrás do outro, uma chave por vez. Devolve as chaves que ainda têm créditos."""
    repo = repo_cfg["repo"]
    total = int(repo_cfg["cycles_total"])
    deadline = time.time() + float(cfg.get("max_run_minutes", 330)) * 60
    counters = state.setdefault("cycles", {})
    ki = 0
    fails_in_row = 0
    while not total or counters.get(repo, 0) < total:
        if ki >= len(clients):
            until = history.pause_until_reset(state, cfg)
            log(f"Todas as chaves estão sem créditos. Próximas execuções esperam até {until:%d/%m %H:%M} UTC.")
            break
        if time.time() > deadline:
            log("Tempo máximo desta execução atingido. Continua na próxima.")
            break
        cycle = counters.get(repo, 0) + 1
        try:
            if not dry_run:
                clients[ki].check_credits()
            log(f"Ciclo {cycle}/{total_label(total)} usando a chave #{ki + 1} de {len(clients)}")
            rec = run_cycle(repo_cfg, clients[ki], github, state, cycle, dry_run)
        except CreditsExhausted as e:
            log(f"Chave #{ki + 1} sem créditos: {e}")
            ki += 1
            if ki < len(clients):
                log(f"Trocando para a chave #{ki + 1} de {len(clients)} e refazendo o ciclo {cycle}.")
            continue
        except ManusError as e:
            rec = {"repo": repo, "cycle": cycle, "result": f"erro manus: {str(e)[:300]}"}
        except Exception as e:  # noqa: BLE001
            rec = {"repo": repo, "cycle": cycle, "result": f"erro: {str(e)[:300]}"}
        if rec is None:  # dry run
            break
        counters[repo] = cycle
        history.add_run(state, rec)
        log(f"Ciclo {cycle}/{total_label(total)} terminou: {rec['result']}")
        fails_in_row = 0 if rec["result"] == "commit" else fails_in_row + 1
        if fails_in_row >= int(cfg.get("max_failures_in_row", 5)):
            # Sem pausa longa: a pausa até a renovação só acontece quando TODAS as chaves
            # ficam sem créditos. Aqui a execução só termina e a próxima recomeça em minutos.
            log(f"{fails_in_row} falhas seguidas; encerrando esta execução. A próxima recomeça em seguida.")
            break
    if total and counters.get(repo, 0) >= total:
        log(f"{repo}: meta de {total} ciclos concluída!")
    return clients[ki:]
