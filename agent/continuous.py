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
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from manus import CreditsExhausted, ManusError, download, extract_outputs, file_attachment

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
{focus_line}
{history}
ETAPA 2 — LINHA DE RACIOCÍNIO COM {steps} PASSOS
- Monte um plano com exatamente {steps} passos concretos, em ordem, para essa melhoria
  (entender → localizar → projetar → implementar → testar → documentar).

ETAPA 3 — EXECUÇÃO
- Execute os {steps} passos, um atrás do outro, tomando as decisões sozinho.
- Rode os testes. Só entregue mudanças com os testes passando.
- Mudanças reais, seguras e revisáveis. Não reescreva o projeto inteiro, não apague
  funcionalidades, não adicione segredos nem dados pessoais, mantenha o estilo do projeto.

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
Se não conseguir anexar arquivos, coloque o patch inteiro num bloco ```diff na resposta.
"""


def total_label(total):
    return "∞" if not total else str(total)


def next_reset(cfg):
    """Próximo horário em que a Manus renova os créditos (padrão 12:00 UTC = 9h em Brasília)."""
    hour = int(cfg.get("credits_reset_hour_utc", 12))
    now = dt.datetime.now(dt.timezone.utc)
    reset = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if reset <= now:
        reset += dt.timedelta(days=1)
    return reset


def log(*a):
    print(f"[{dt.datetime.now():%H:%M:%S}]", *a, flush=True)


def git(args, cwd, check=True):
    return subprocess.run(["git", *args], cwd=cwd, check=check, text=True, capture_output=True)


# ---------------------------------------------------------------- Resposta da Manus

def parse_cycle(task):
    texts, files = extract_outputs(task)
    patch, meta = None, None
    for name, url in files:
        low = name.lower()
        try:
            if low.endswith((".patch", ".diff")) and patch is None:
                patch = download(url).decode("utf-8", errors="replace")
            elif low.endswith(".json") and meta is None:
                meta = json.loads(download(url).decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            log("Falha ao baixar", name, e)
    for t in reversed(texts):
        if meta is None:
            for block in re.findall(r"```json\s*(\{.*?\})\s*```", t, re.S):
                try:
                    meta = json.loads(block)
                    break
                except json.JSONDecodeError:
                    pass
        if patch is None:
            m = re.search(r"```(?:diff|patch)\s*\n(.*?)```", t, re.S)
            if m:
                patch = m.group(1)
    if meta is None:
        meta = {"title": "Ciclo automático", "summary": "\n".join(texts)[-3000:]}
    return meta, patch


# ---------------------------------------------------------------- Testes

def run_tests(cmd, cwd):
    if not cmd:
        return True, "sem comando de teste configurado"
    safe_env = {k: v for k, v in os.environ.items()
                if not k.startswith("MANUS_API_KEY") and k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    try:
        t = subprocess.run(cmd, shell=True, cwd=cwd, text=True, capture_output=True,
                           env=safe_env, timeout=1800)
    except subprocess.TimeoutExpired:
        return False, "testes passaram do tempo limite (30 min)"
    return t.returncode == 0, (t.stdout + t.stderr)[-2500:]


# ---------------------------------------------------------------- Branch e PR

def prepare_branch(repo, token, workdir, base, branch, gh_api):
    url = f"https://x-access-token:{token}@github.com/{repo}.git"
    git(["clone", "--quiet", "--depth", "50", "--no-single-branch", url, str(workdir)], cwd=None)
    # Tira o token do .git/config: o código gerado não deve conseguir lê-lo.
    git(["remote", "set-url", "origin", f"https://github.com/{repo}.git"], cwd=workdir)
    git(["config", "user.name", "Agent N7 (Manus)"], cwd=workdir)
    git(["config", "user.email", "agent-n7@users.noreply.github.com"], cwd=workdir)
    owner = repo.split("/")[0]
    prs = gh_api("GET", f"/repos/{repo}/pulls?state=open&head={owner}:{branch}", token)
    remote_has = git(["rev-parse", "--verify", f"origin/{branch}"], cwd=workdir, check=False).returncode == 0
    if remote_has and prs:
        git(["checkout", "-B", branch, f"origin/{branch}"], cwd=workdir)
        return prs[0]
    # Sem PR aberto: o anterior foi aceito (merge) ou recusado. Recomeça a partir da base.
    git(["checkout", "-B", branch, f"origin/{base}"], cwd=workdir)
    if remote_has:
        push(repo, token, branch, workdir, force=True)
    return None


def push(repo, token, branch, workdir, force=False):
    url = f"https://x-access-token:{token}@github.com/{repo}.git"
    args = ["push", "--quiet"] + (["--force"] if force else []) + [url, f"{branch}:{branch}"]
    r = git(args, cwd=workdir, check=False)
    if r.returncode != 0:
        raise RuntimeError("git push falhou: " + r.stderr.replace(token, "***")[:400])


def ensure_pr(repo, token, branch, base, pr, cfg, total, gh_api):
    if pr:
        return pr
    body = ("Melhorias contínuas feitas pela Manus, um ciclo por commit.\n\n"
            "Cada ciclo: pesquisa → linha de raciocínio com "
            f"{cfg.get('steps_per_cycle', 15)} passos → execução → testes.\n"
            f"Meta: {total or 'sem limite de'} ciclos. Cada ciclo novo é registrado nos comentários.\n\n"
            "Faça o merge quando quiser: o agente recomeça um branch novo a partir da main.\n\n"
            "---\n_Gerado automaticamente pelo Agente N7 usando créditos da Manus._")
    pr = gh_api("POST", f"/repos/{repo}/pulls", token, {
        "title": "[Manus] Evolução contínua do projeto", "head": branch, "base": base,
        "body": body, "draft": bool(cfg.get("draft_prs", True)),
    })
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
        out += "- Ideias anotadas em ciclos anteriores (use se ainda fizerem sentido):\n" + \
               "\n".join(f"  * {i}" for i in ideas[:10]) + "\n"
    return out


def run_cycle(repo_cfg, client, token, cfg, state, cycle, gh_api, dry_run=False):
    repo = repo_cfg["repo"]
    total = int(repo_cfg.get("cycles_total", 0))  # 0 = sem limite
    steps = int(repo_cfg.get("steps_per_cycle", cfg.get("steps_per_cycle", 15)))
    branch = repo_cfg.get("work_branch", "manus/evolucao")
    test_cmd = repo_cfg.get("test_command", "")

    info = gh_api("GET", f"/repos/{repo}", token)
    base = repo_cfg.get("base_branch") or info.get("default_branch", "main")
    public = not info.get("private", True)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        pr = prepare_branch(repo, token, work, base, branch, gh_api)
        # O branch precisa existir no GitHub para a Manus clonar o estado atual.
        if not dry_run:
            push(repo, token, branch, work)

        attachments = None
        clone_note = ""
        if not public:
            from run import build_context  # evita import circular
            ctx = build_context(work, int(cfg.get("max_context_bytes", 400_000)),
                                int(cfg.get("max_file_bytes", 120_000)))
            attachments = [file_attachment("repo_context.txt", ctx.encode())]
            clone_note = ("- O repositório é PRIVADO: se o clone falhar, use o anexo repo_context.txt, "
                          "recrie os arquivos necessários e gere o patch em relação a ele.")
        prompt = CYCLE_PROMPT.format(
            repo=repo, cycle=cycle, total=total_label(total), steps=steps, branch=branch,
            clone_url=f"https://github.com/{repo}.git", clone_note=clone_note,
            test_hint=test_cmd or "descubra pelo README/CI",
            focus_line=f"- Prioridades do dono do projeto: {repo_cfg['focus']}" if repo_cfg.get("focus") else "",
            history=history_text(state, repo),
        )
        if dry_run:
            log(f"[DRY_RUN] Ciclo {cycle} — prompt:\n{prompt}")
            return None

        task_id, _ = client.create_task(prompt, attachments)
        log(f"Ciclo {cycle}/{total_label(total)}: tarefa Manus {task_id}")
        task = client.wait(task_id, timeout_s=int(cfg.get("task_timeout_minutes", 90)) * 60)
        meta, patch = parse_cycle(task)
        rec = {"repo": repo, "cycle": cycle, "task": task_id,
               "title": str(meta.get("title", ""))[:150], "area": meta.get("area", ""),
               "next_ideas": [str(i)[:200] for i in (meta.get("next_ideas") or [])][:5]}

        if not patch or not patch.strip():
            rec["result"] = "sem patch"
            return rec
        pf = Path(tmp) / "changes.patch"
        pf.write_text(patch if patch.endswith("\n") else patch + "\n")
        ap = git(["apply", "--whitespace=nowarn", "--recount", str(pf)], cwd=work, check=False)
        if ap.returncode != 0:
            ap = git(["apply", "--3way", "--whitespace=nowarn", str(pf)], cwd=work, check=False)
        if ap.returncode != 0:
            log("Patch não aplicou:", ap.stderr[:500])
            rec["result"] = "patch não aplicou"
            return rec
        bad = [p for p in git(["diff", "--name-only"], cwd=work).stdout.split() if p.startswith(".git/")]
        if bad:
            git(["checkout", "--", "."], cwd=work)
            rec["result"] = "patch rejeitado (caminho inseguro)"
            return rec

        ok, out = run_tests(test_cmd, work)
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
        push(repo, token, branch, work)

        pr = ensure_pr(repo, token, branch, base, pr, repo_cfg, total, gh_api)
        comment = (f"### Ciclo {cycle}/{total_label(total)}: {rec['title']}\n**Área:** {rec['area']}\n\n"
                   f"{meta.get('summary', '')}\n\n<details><summary>Linha de raciocínio ({len(plan)} passos)"
                   "</summary>\n\n" + "\n".join(f"{i + 1}. {s}" for i, s in enumerate(plan)) +
                   f"\n</details>\n\n**Testes:** {meta.get('tests', '')}\n\n"
                   f"**Testes no agente:** ✅ passaram\n\n_Tarefa Manus `{task_id}`_")
        try:
            gh_api("POST", f"/repos/{repo}/issues/{pr['number']}/comments", token, {"body": comment})
        except Exception as e:  # noqa: BLE001
            log("Não consegui comentar no PR:", e)
        rec["result"] = "commit"
        rec["pr"] = pr.get("html_url")
        return rec


# ---------------------------------------------------------------- Laço sem pausa

def run_continuous(repo_cfg, keys, token, cfg, state, save_state, gh_api, client_cls, dry_run=False):
    """Roda ciclos um atrás do outro. Retorna o índice da próxima chave com créditos."""
    repo = repo_cfg["repo"]
    total = int(repo_cfg.get("cycles_total", 0))  # 0 = sem limite
    deadline = time.time() + float(cfg.get("max_run_minutes", 330)) * 60
    counters = state.setdefault("cycles", {})
    ki = 0
    fails_in_row = 0
    while not total or counters.get(repo, 0) < total:
        if ki >= len(keys):
            until = next_reset(cfg)
            state["sem_creditos_ate"] = until.isoformat(timespec="minutes")
            save_state(state)
            log(f"Todas as chaves estão sem créditos. Próximas execuções esperam até {until:%d/%m %H:%M} UTC.")
            break
        if time.time() > deadline:
            log("Tempo máximo desta execução atingido. Continua na próxima.")
            break
        cycle = counters.get(repo, 0) + 1
        log(f"Ciclo {cycle}/{total_label(total)} usando a chave #{ki + 1} de {len(keys)}")
        try:
            rec = run_cycle(repo_cfg, client_cls(keys[ki]), token, cfg, state, cycle, gh_api, dry_run)
        except CreditsExhausted as e:
            log(f"Chave #{ki + 1} sem créditos: {e}")
            ki += 1
            if ki < len(keys):
                log(f"Trocando para a chave #{ki + 1} de {len(keys)} e refazendo o ciclo {cycle}.")
            continue
        except ManusError as e:
            rec = {"repo": repo, "cycle": cycle, "result": f"erro manus: {str(e)[:300]}"}
        except Exception as e:  # noqa: BLE001
            rec = {"repo": repo, "cycle": cycle, "result": f"erro: {str(e)[:300]}"}
        if rec is None:  # dry run
            break
        rec["date"] = dt.datetime.now().isoformat(timespec="seconds")
        state["runs"].append(rec)
        counters[repo] = cycle
        save_state(state)
        log(f"Ciclo {cycle}/{total_label(total)} terminou: {rec['result']}")
        fails_in_row = 0 if rec["result"] == "commit" else fails_in_row + 1
        if fails_in_row >= int(cfg.get("max_failures_in_row", 5)):
            minutes = int(cfg.get("pause_after_failures_minutes", 120))
            until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)
            state["sem_creditos_ate"] = until.isoformat(timespec="minutes")
            save_state(state)
            log(f"Muitas falhas seguidas; pausando por {minutes} min para não desperdiçar créditos.")
            break
    if total and counters.get(repo, 0) >= total:
        log(f"{repo}: meta de {total} ciclos concluída!")
    return ki
