"""Modo contínuo: ciclos de "pesquisa → plano de N passos → execução", um atrás do outro.

Cada ciclo é feito por uma IA (Manus, Claude Code ou Codex), que:
  1. estuda o repositório (no estado atual do branch de trabalho);
  2. pesquisa algo NOVO para melhorar;
  3. monta uma linha de raciocínio com N passos (padrão 15);
  4. executa os N passos e roda os testes.

O agente grava o resultado como um commit no branch de trabalho (ex.: manus/evolucao)
e todos os ciclos se acumulam num único Pull Request. O próximo ciclo começa do
resultado do anterior e recebe a lista do que já foi feito.

Os ciclos rodam sem pausa até: todas as chaves ficarem sem crédito/limite, a meta de
ciclos (ex.: 250) ser atingida, ou o tempo máximo da execução acabar. A execução
seguinte continua de onde parou.
"""
import datetime as dt
import subprocess
import tempfile
import time
from pathlib import Path

from manus import CreditsExhausted, file_attachment
from providers import RESULT_FILE, clean_env

COMMON = """ETAPA 1 — PESQUISA (sempre procurando coisas NOVAS)
- Investigue o código, os testes, problemas comuns desse tipo de software, boas práticas,
  bibliotecas e técnicas atuais (pesquise na internet quando for útil e possível).
- Escolha UMA área de melhoria que ainda NÃO foi trabalhada nos ciclos anteriores.
{focus_line}
{history}
ETAPA 2 — LINHA DE RACIOCÍNIO COM {steps} PASSOS
- Monte um plano com exatamente {steps} passos concretos, em ordem, para essa melhoria
  (entender → localizar → projetar → implementar → testar → documentar).

ETAPA 3 — EXECUÇÃO
- Execute os {steps} passos, um atrás do outro, tomando as decisões sozinho.
- Rode os testes ({test_hint}). Só entregue mudanças com os testes passando.
- Mudanças reais, seguras e revisáveis. Não reescreva o projeto inteiro, não apague
  funcionalidades, não adicione segredos nem dados pessoais, mantenha o estilo do projeto.
"""

META_FORMAT = """{{
  "title": "título curto da melhoria deste ciclo",
  "area": "área trabalhada (ex.: desempenho do motor, testes do servidor, UI)",
  "plan": ["passo 1 ...", "passo 2 ...", "... até o passo {steps}"],
  "summary": "o que foi feito e por quê, em português",
  "tests": "comando rodado e resultado",
  "next_ideas": ["ideias novas para ciclos futuros"]
}}"""

REMOTE_PROMPT = """Você é um engenheiro de software sênior trabalhando de forma TOTALMENTE AUTÔNOMA
no repositório GitHub "{repo}". Este é o ciclo {cycle} de {total}.

PREPARAÇÃO
- Clone o código: git clone --depth 1 --branch {branch} {clone_url} repo
{clone_note}
- Leia o README e os arquivos principais para entender o projeto.

""" + COMMON + """
ENTREGA (obrigatório)
1) Gere o patch a partir da raiz do repositório:  git add -A && git diff --cached > changes.patch
   e anexe o arquivo "changes.patch" na saída da tarefa.
2) Responda com um bloco ```json neste formato:
""" + META_FORMAT + """
Se não conseguir anexar arquivos, coloque o patch inteiro num bloco ```diff na resposta.
"""

LOCAL_PROMPT = """Você é um engenheiro de software sênior trabalhando de forma TOTALMENTE AUTÔNOMA
no repositório GitHub "{repo}". Este é o ciclo {cycle} de {total}.
Você já está na raiz do repositório. Edite os arquivos diretamente aqui.
NÃO rode git commit, git push nem mude a configuração do git: o agente faz isso depois.

""" + COMMON + """
ENTREGA (obrigatório)
Ao terminar, crie o arquivo {result_file} na raiz do repositório com este formato:
""" + META_FORMAT + "\n"


def log(*a):
    print(f"[{dt.datetime.now():%H:%M:%S}]", *a, flush=True)


def git(args, cwd, check=True):
    # Ignora hooks e fsmonitor do repositório: nada de código do repositório roda aqui.
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args],
                          cwd=cwd, check=check, text=True, capture_output=True)


def run_tests(cmd, cwd):
    if not cmd:
        return True, "sem comando de teste configurado"
    try:
        t = subprocess.run(cmd, shell=True, cwd=cwd, text=True, capture_output=True,
                           env=clean_env(), timeout=1800)
    except subprocess.TimeoutExpired:
        return False, "testes passaram do tempo limite (30 min)"
    return t.returncode == 0, (t.stdout + t.stderr)[-2500:]


# ---------------------------------------------------------------- Branch e PR

def push(repo, token, branch, workdir, force=False):
    url = f"https://x-access-token:{token}@github.com/{repo}.git"
    args = ["push", "--quiet"] + (["--force"] if force else []) + [url, f"{branch}:{branch}"]
    r = git(args, cwd=workdir, check=False)
    if r.returncode != 0:
        raise RuntimeError("git push falhou: " + r.stderr.replace(token, "***")[:400])


def prepare_branch(repo, token, workdir, base, branch, gh_api):
    url = f"https://x-access-token:{token}@github.com/{repo}.git"
    git(["clone", "--quiet", "--depth", "50", "--no-single-branch", url, str(workdir)], cwd=None)
    # Tira o token do .git/config: o código gerado não deve conseguir lê-lo.
    git(["remote", "set-url", "origin", f"https://github.com/{repo}.git"], cwd=workdir)
    git(["config", "user.name", "Agent N7"], cwd=workdir)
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


def ensure_pr(repo, token, branch, base, pr, repo_cfg, total, gh_api):
    if pr:
        return pr
    body = ("Melhorias contínuas feitas por IA (Manus, Claude ou Codex), um ciclo por commit.\n\n"
            "Cada ciclo: pesquisa → linha de raciocínio com "
            f"{repo_cfg.get('steps_per_cycle', 15)} passos → execução → testes.\n"
            f"Meta: {total} ciclos. Cada ciclo novo é registrado nos comentários.\n\n"
            "Faça o merge quando quiser: o agente recomeça um branch novo a partir da main.\n\n"
            "---\n_Gerado automaticamente pelo Agente N7._")
    pr = gh_api("POST", f"/repos/{repo}/pulls", token, {
        "title": "[Agente N7] Evolução contínua do projeto", "head": branch, "base": base,
        "body": body, "draft": bool(repo_cfg.get("draft_prs", True)),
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


def build_prompt(provider, repo_cfg, cfg, state, cycle, public):
    repo = repo_cfg["repo"]
    fields = dict(
        repo=repo, cycle=cycle, total=int(repo_cfg.get("cycles_total", 250)),
        steps=int(repo_cfg.get("steps_per_cycle", cfg.get("steps_per_cycle", 15))),
        branch=repo_cfg.get("work_branch", "manus/evolucao"),
        clone_url=f"https://github.com/{repo}.git", result_file=RESULT_FILE,
        clone_note="" if public else ("- O repositório é PRIVADO: se o clone falhar, use o anexo "
                                      "repo_context.txt e gere o patch em relação a ele."),
        test_hint=repo_cfg.get("test_command") or "descubra pelo README/CI",
        focus_line=f"- Prioridades do dono do projeto: {repo_cfg['focus']}" if repo_cfg.get("focus") else "",
        history=history_text(state, repo),
    )
    tpl = REMOTE_PROMPT if provider.kind == "manus" else LOCAL_PROMPT
    return tpl.format(**fields)


def run_cycle(repo_cfg, provider, token, cfg, state, cycle, gh_api, dry_run=False):
    repo = repo_cfg["repo"]
    total = int(repo_cfg.get("cycles_total", 250))
    branch = repo_cfg.get("work_branch", "manus/evolucao")

    info = gh_api("GET", f"/repos/{repo}", token)
    base = repo_cfg.get("base_branch") or info.get("default_branch", "main")
    public = not info.get("private", True)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        pr = prepare_branch(repo, token, work, base, branch, gh_api)
        prompt = build_prompt(provider, repo_cfg, cfg, state, cycle, public)
        if dry_run:
            log(f"[DRY_RUN] Ciclo {cycle} com {provider.label} — prompt:\n{prompt}")
            return None
        if provider.kind == "manus":
            push(repo, token, branch, work)  # a Manus clona o estado atual do GitHub

        attachments = None
        if provider.kind == "manus" and not public:
            from run import build_context  # evita import circular
            ctx = build_context(work, int(cfg.get("max_context_bytes", 400_000)),
                                int(cfg.get("max_file_bytes", 120_000)))
            attachments = [file_attachment("repo_context.txt", ctx.encode())]

        start = git(["rev-parse", "HEAD"], cwd=work).stdout.strip()
        log(f"Ciclo {cycle}/{total} com {provider.label}")
        meta = provider.work(prompt, work, attachments,
                             timeout_s=int(cfg.get("task_timeout_minutes", 90)) * 60)
        rec = {"repo": repo, "cycle": cycle, "provider": provider.label,
               "task": meta.get("task", ""), "title": str(meta.get("title", ""))[:150],
               "area": meta.get("area", ""),
               "next_ideas": [str(i)[:200] for i in (meta.get("next_ideas") or [])][:5]}
        if meta.get("_result"):
            rec["result"] = meta["_result"]
            return rec

        # Se a IA fez commits por conta própria, desfaz os commits mas mantém as mudanças.
        if git(["rev-parse", "HEAD"], cwd=work).stdout.strip() != start:
            git(["reset", "--soft", start], cwd=work)
        (work / RESULT_FILE).unlink(missing_ok=True)

        ok, _ = run_tests(repo_cfg.get("test_command", ""), work)
        if not ok:
            log("Testes falharam; ciclo descartado.")
            rec["result"] = "testes falharam"
            rec["next_ideas"].insert(0, f"Ciclo {cycle} ({rec['title']}) quebrou os testes; tente outra abordagem")
            return rec

        git(["add", "-A"], cwd=work)
        if not git(["status", "--porcelain"], cwd=work).stdout.strip():
            rec["result"] = "sem mudanças"
            return rec
        plan = meta.get("plan") or []
        msg = (f"Ciclo {cycle}: {rec['title'] or 'melhoria automática'}\n\n"
               f"{meta.get('summary', '')}\n\nFeito por: {provider.label}")
        git(["commit", "-m", msg], cwd=work)
        push(repo, token, branch, work)

        pr = ensure_pr(repo, token, branch, base, pr, repo_cfg, total, gh_api)
        comment = (f"### Ciclo {cycle}/{total}: {rec['title']}\n**Área:** {rec['area']}  \n"
                   f"**Feito por:** {provider.label}\n\n{meta.get('summary', '')}\n\n"
                   f"<details><summary>Linha de raciocínio ({len(plan)} passos)</summary>\n\n" +
                   "\n".join(f"{i + 1}. {s}" for i, s in enumerate(plan)) +
                   f"\n</details>\n\n**Testes:** {meta.get('tests', '')}")
        try:
            gh_api("POST", f"/repos/{repo}/issues/{pr['number']}/comments", token, {"body": comment})
        except Exception as e:  # noqa: BLE001
            log("Não consegui comentar no PR:", e)
        rec["result"] = "commit"
        rec["pr"] = pr.get("html_url")
        return rec


# ---------------------------------------------------------------- Laço sem pausa

def run_continuous(repo_cfg, providers, token, cfg, state, save_state, gh_api, dry_run=False):
    """Roda ciclos um atrás do outro. Retorna quantas chaves ficaram sem crédito."""
    repo = repo_cfg["repo"]
    total = int(repo_cfg.get("cycles_total", 250))
    deadline = time.time() + float(cfg.get("max_run_minutes", 320)) * 60
    counters = state.setdefault("cycles", {})
    ki = 0
    fails_in_row = 0
    while counters.get(repo, 0) < total:
        if ki >= len(providers):
            log("Todas as chaves estão sem créditos/limite. Continua na próxima execução.")
            break
        if time.time() > deadline:
            log("Tempo máximo desta execução atingido. Continua na próxima.")
            break
        cycle = counters.get(repo, 0) + 1
        prov = providers[ki]
        log(f"Ciclo {cycle}/{total} usando {prov.label} (chave {ki + 1} de {len(providers)})")
        try:
            rec = run_cycle(repo_cfg, prov, token, cfg, state, cycle, gh_api, dry_run)
        except CreditsExhausted as e:
            log(f"{prov.label} sem créditos/limite: {e}")
            ki += 1
            if ki < len(providers):
                log(f"Trocando para {providers[ki].label} e refazendo o ciclo {cycle}.")
            continue
        except Exception as e:  # noqa: BLE001
            rec = {"repo": repo, "cycle": cycle, "provider": prov.label, "result": f"erro: {str(e)[:300]}"}
        if rec is None:  # dry run
            break
        rec["date"] = dt.datetime.now().isoformat(timespec="seconds")
        state["runs"].append(rec)
        counters[repo] = cycle
        save_state(state)
        log(f"Ciclo {cycle}/{total} terminou: {rec['result']}")
        fails_in_row = 0 if rec["result"] == "commit" else fails_in_row + 1
        if fails_in_row >= int(cfg.get("max_failures_in_row", 5)):
            log("Muitas falhas seguidas; parando esta execução para não desperdiçar créditos.")
            break
    if counters.get(repo, 0) >= total:
        log(f"{repo}: meta de {total} ciclos concluída!")
    return ki
