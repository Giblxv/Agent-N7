"""Agente N7: usa os créditos diários da Manus para melhorar repositórios do GitHub.

Fluxo de cada tarefa:
  1. Escolhe o próximo repositório da lista (rodízio por dia).
  2. Clona o repositório e empacota o código num arquivo de contexto.
  3. Pede à Manus melhorias e recebe de volta um JSON com os arquivos alterados.
  4. Aplica as mudanças num branch novo, roda os testes (se configurado)
     e abre um Pull Request para você revisar. Nada vai direto para a main.
  5. Quando a chave fica sem créditos, passa para a próxima chave.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from manus import (  # noqa: E402
    CreditsExhausted,
    ManusClient,
    ManusError,
    download,
    extract_outputs,
    file_attachment,
)

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("AGENT_CONFIG", ROOT / "config.json"))
DRY_RUN = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")

TEXT_EXT = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".go", ".rs",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".dart", ".lua", ".sh",
    ".html", ".css", ".scss", ".vue", ".svelte", ".sql", ".json", ".yml", ".yaml",
    ".toml", ".md", ".txt", ".cfg", ".ini", ".gradle", ".xml",
}
SKIP_DIRS = {".git", "node_modules", "dist", "build", "venv", ".venv", "__pycache__",
             "vendor", ".next", "target", "coverage", ".idea", ".vscode"}
SKIP_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock"}


def log(*a):
    print(f"[{dt.datetime.now():%H:%M:%S}]", *a, flush=True)


def sh(cmd, cwd=None, check=True):
    log("$", " ".join(c if "x-access-token" not in c else "<url com token>" for c in cmd))
    try:
        return subprocess.run(cmd, cwd=cwd, check=check, text=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        err = re.sub(r"x-access-token:[^@]+@", "x-access-token:***@", e.stderr or "")
        raise RuntimeError(f"comando falhou ({cmd[0]} {cmd[1]}): {err[:400]}") from None


# ---------------------------------------------------------------- GitHub

def gh_api(method, path, token, payload=None):
    req = urllib.request.Request(
        "https://api.github.com" + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "agent-n7",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"GitHub {method} {path}: HTTP {e.code} {e.read().decode()[:400]}")


def clone(repo, token, dest):
    url = f"https://x-access-token:{token}@github.com/{repo}.git"
    sh(["git", "clone", "--depth", "1", url, str(dest)])
    # Tira o token do .git/config: o código gerado não deve conseguir lê-lo.
    sh(["git", "remote", "set-url", "origin", f"https://github.com/{repo}.git"], cwd=dest)
    sh(["git", "config", "user.name", "Agent N7 (Manus)"], cwd=dest)
    sh(["git", "config", "user.email", "agent-n7@users.noreply.github.com"], cwd=dest)


# ---------------------------------------------------------------- Contexto

def build_context(repo_dir, max_bytes, max_file_bytes):
    tree, chunks, used = [], [], 0
    for path in sorted(repo_dir.rglob("*")):
        rel = path.relative_to(repo_dir)
        if any(p in SKIP_DIRS for p in rel.parts) or not path.is_file():
            continue
        tree.append(str(rel))
        if path.suffix.lower() not in TEXT_EXT or path.name in SKIP_FILES:
            continue
        size = path.stat().st_size
        if size > max_file_bytes or used + size > max_bytes:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        chunks.append(f"\n===== FILE: {rel} =====\n{text}")
        used += size
    header = "ÁRVORE DE ARQUIVOS:\n" + "\n".join(tree[:3000])
    return header + "\n\nCONTEÚDO:\n" + "".join(chunks)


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


def parse_changes(task):
    texts, files = extract_outputs(task)
    candidates = []
    for name, url in files:
        if name.endswith(".json") or "changes" in name:
            try:
                candidates.append(download(url).decode("utf-8"))
            except Exception as e:  # noqa: BLE001
                log("Falha ao baixar arquivo de saída", name, e)
    for t in reversed(texts):
        candidates += re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", t, re.S)
        candidates.append(t)
    for c in candidates:
        start, end = c.find("{"), c.rfind("}")
        if start < 0 or end <= start:
            continue
        try:
            data = json.loads(c[start:end + 1])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and isinstance(data.get("files"), list):
            return data
    raise ManusError("Não encontrei o JSON de mudanças na resposta da Manus")


def apply_changes(repo_dir, changes, max_files):
    applied = []
    root = repo_dir.resolve()
    for f in changes["files"][:max_files]:
        rel = str(f.get("path", "")).strip().lstrip("/")
        target = (repo_dir / rel).resolve()
        if not rel or root not in target.parents or ".git" in Path(rel).parts:
            log("Ignorando caminho inseguro:", rel)
            continue
        if f.get("action") == "delete":
            if target.exists():
                target.unlink()
                applied.append(f"remove {rel}")
        elif isinstance(f.get("content"), str):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f["content"], encoding="utf-8")
            applied.append(f"edita {rel}")
    return applied


# ---------------------------------------------------------------- Estado

STATE_PATH = ROOT / "state" / "history.json"


def load_state():
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {"runs": []}


def save_state(state):
    STATE_PATH.parent.mkdir(exist_ok=True)
    state["runs"] = state["runs"][-200:]
    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False))


def recent_titles(state, repo, n=8):
    titles = [r["title"] for r in state["runs"] if r.get("repo") == repo and r.get("title")]
    return titles[-n:]


# ---------------------------------------------------------------- Uma tarefa

def improve(repo_cfg, client, gh_token, cfg, state):
    repo = repo_cfg["repo"]
    focus = repo_cfg.get("focus") or cfg.get("default_focus")
    max_files = int(repo_cfg.get("max_files", cfg.get("max_files_per_task", 8)))

    with tempfile.TemporaryDirectory() as tmp:
        repo_dir = Path(tmp) / "repo"
        clone(repo, gh_token, repo_dir)
        base = repo_cfg.get("base_branch") or sh(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir).stdout.strip()

        context = build_context(repo_dir, int(cfg.get("max_context_bytes", 400_000)),
                                int(cfg.get("max_file_bytes", 60_000)))
        prev = recent_titles(state, repo)
        history = ("- Melhorias já propostas antes (não repita):\n" +
                   "\n".join(f"  * {t}" for t in prev) + "\n") if prev else ""
        prompt = PROMPT.format(repo=repo, focus=focus, max_files=max_files, history=history)

        if DRY_RUN:
            log(f"[DRY_RUN] Prompt para {repo} ({len(context)} bytes de contexto):\n{prompt}")
            return None

        task_id, _ = client.create_task(
            prompt, [file_attachment("repo_context.txt", context.encode("utf-8"))])
        log(f"Tarefa Manus criada: {task_id} para {repo}")
        task = client.wait(task_id, timeout_s=int(cfg.get("task_timeout_minutes", 60)) * 60)
        changes = parse_changes(task)

        branch = f"manus/{dt.date.today():%Y%m%d}-{task_id[:8]}"
        sh(["git", "checkout", "-b", branch], cwd=repo_dir)
        applied = apply_changes(repo_dir, changes, max_files)
        if not sh(["git", "status", "--porcelain"], cwd=repo_dir).stdout.strip():
            log("A Manus não produziu nenhuma mudança.")
            return {"repo": repo, "task": task_id, "result": "sem mudanças"}

        test_note = ""
        if repo_cfg.get("test_command"):
            # O código veio da Manus: roda os testes SEM as chaves no ambiente.
            safe_env = {k: v for k, v in os.environ.items()
                        if not k.startswith("MANUS_API_KEY") and k not in ("GH_TOKEN", "GITHUB_TOKEN")}
            t = subprocess.run(repo_cfg["test_command"], shell=True, cwd=repo_dir,
                               text=True, capture_output=True, env=safe_env, timeout=1800)
            ok = t.returncode == 0
            test_note = f"\n\n**Testes (`{repo_cfg['test_command']}`):** {'✅ passaram' if ok else '❌ falharam'}"
            if not ok:
                test_note += f"\n```\n{(t.stdout + t.stderr)[-3000:]}\n```"
                if repo_cfg.get("skip_pr_if_tests_fail", True):
                    log("Testes falharam; PR não será aberto.")
                    return {"repo": repo, "task": task_id, "result": "testes falharam"}

        title = (changes.get("title") or "Melhorias automáticas").strip()[:120]
        sh(["git", "add", "-A"], cwd=repo_dir)
        sh(["git", "commit", "-m", f"{title}\n\nGerado pelo Agente N7 com Manus (tarefa {task_id})"],
           cwd=repo_dir)
        sh(["git", "push", "--quiet", f"https://x-access-token:{gh_token}@github.com/{repo}.git",
            f"{branch}:{branch}"], cwd=repo_dir)

        body = (f"{changes.get('summary', '')}\n\n**Arquivos:**\n" +
                "\n".join(f"- {a}" for a in applied) + test_note +
                f"\n\n---\n_Gerado automaticamente pelo Agente N7 usando créditos da Manus "
                f"(tarefa `{task_id}`). Revise antes de fazer merge._")
        pr = gh_api("POST", f"/repos/{repo}/pulls", gh_token, {
            "title": f"[Manus] {title}", "head": branch, "base": base,
            "body": body, "draft": bool(cfg.get("draft_prs", True)),
        })
        log("PR aberto:", pr.get("html_url"))
        return {"repo": repo, "task": task_id, "title": title, "pr": pr.get("html_url"),
                "result": "pr aberto"}


# ---------------------------------------------------------------- Main

KEY_VARS = ["MANUS_API_KEYS", "MANUS_API_KEY"] + [f"MANUS_API_KEY_{i}" for i in range(1, 21)]


def load_keys():
    """Junta as chaves de MANUS_API_KEYS (separadas por vírgula, ponto e vírgula,
    espaço ou linha) e de MANUS_API_KEY, MANUS_API_KEY_1 ... MANUS_API_KEY_20."""
    keys = []
    for var in KEY_VARS:
        for k in re.split(r"[,;\s]+", os.environ.get(var, "")):
            if k and k not in keys:
                keys.append(k)
    return keys


def limit_keys(keys, cfg):
    """Usa só as primeiras `max_keys` chaves (0 ou ausente = todas)."""
    limite = int(cfg.get("max_keys") or 0)
    return keys[:limite] if limite > 0 else keys


def main():
    cfg = json.loads(CONFIG_PATH.read_text())
    os.environ.setdefault("MANUS_AGENT_PROFILE", str(cfg.get("agent_profile", "lite")))
    os.environ.setdefault("MANUS_MIN_CREDITS", str(cfg.get("min_credits_per_task", 30)))
    skills = cfg.get("skills") or {}
    os.environ.setdefault("MANUS_SKILLS_FORCE", ",".join(skills.get("force", [])))
    os.environ.setdefault("MANUS_SKILLS_ENABLE", ",".join(skills.get("enable", [])))
    if cfg.get("pausado") and not DRY_RUN:
        log('O agente está pausado ("pausado": true no config.json). Nada a fazer.')
        return
    keys = limit_keys(load_keys(), cfg)
    log(f"{len(keys)} chave(s) da Manus em uso.")
    gh_token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not keys and not DRY_RUN:
        sys.exit("Nenhuma chave da Manus: defina MANUS_API_KEYS ou MANUS_API_KEY_1, MANUS_API_KEY_2, ...")
    if not gh_token:
        sys.exit("Defina GH_TOKEN com um token do GitHub com acesso aos repositórios.")

    repos = [r if isinstance(r, dict) else {"repo": r} for r in cfg["repos"]]
    if not repos:
        sys.exit("Nenhum repositório em config.json")
    from continuous import run_continuous
    per_key = int(cfg.get("tasks_per_key_per_day", 5))
    state = load_state()

    # Pausa: só quando todas as chaves ficaram sem créditos (espera a renovação das 9h de Brasília).
    pause = state.get("sem_creditos_ate")
    if pause and not DRY_RUN:
        until = dt.datetime.fromisoformat(pause)
        if dt.datetime.now(dt.timezone.utc) < until:
            # Consulta o saldo (não gasta créditos): se alguma chave recebeu créditos antes
            # do horário previsto (renovação em outro horário, compra, virada do mês), volta já.
            saldos = [ManusClient(k).available_credits() for k in keys]
            minimo = int(os.environ.get("MANUS_MIN_CREDITS", "30"))
            log("Saldos: " + ", ".join(f"#{i} {'?' if c is None else c}" for i, c in enumerate(saldos, 1)))
            if not any(c is not None and c >= minimo for c in saldos):
                log(f"Pausado até {until:%d/%m %H:%M} UTC (todas as chaves sem créditos). Nada a fazer agora.")
                return
            log("Uma chave recebeu créditos antes do previsto; saindo da pausa.")
        state.pop("sem_creditos_ate", None)

    # Repositórios em modo contínuo: ciclos sem pausa até acabar o crédito.
    continuous = [r for r in repos if r.get("mode") == "continuous"]
    repos = [r for r in repos if r.get("mode") != "continuous"]
    for repo_cfg in continuous:
        used = run_continuous(repo_cfg, keys or ["dry-run"], gh_token, cfg, state, save_state,
                              gh_api, ManusClient, DRY_RUN)
        keys = keys[used:]
        if not keys and not DRY_RUN:
            return
    if not repos:
        return

    # Rodízio: cada dia começa por um repositório diferente.
    offset = dt.date.today().toordinal() % len(repos)
    queue = repos[offset:] + repos[:offset]
    qi = 0

    # Cada repositório é trabalhado no máximo uma vez por execução, para não abrir
    # PRs conflitantes no mesmo código. O agente continua até os créditos
    # acabarem, até a lista de repositórios terminar ou até o limite por chave.
    for ki, key in enumerate(keys or ["dry-run"]):
        client = ManusClient(key)
        for _ in range(per_key):
            if qi >= len(queue):
                log("Todos os repositórios já foram trabalhados hoje.")
                return
            repo_cfg = queue[qi]
            qi += 1
            log(f"Chave #{ki + 1} -> {repo_cfg['repo']}")
            try:
                result = improve(repo_cfg, client, gh_token, cfg, state)
            except CreditsExhausted as e:
                log(f"Chave #{ki + 1} sem créditos hoje: {e}")
                if ki + 1 < len(keys):
                    log(f"Trocando para a chave #{ki + 2}.")
                qi -= 1  # tenta o mesmo repositório com a próxima chave
                break
            except Exception as e:  # noqa: BLE001
                log(f"Erro em {repo_cfg['repo']}: {e}")
                result = {"repo": repo_cfg["repo"], "result": f"erro: {str(e)[:300]}"}
            if result:
                result["date"] = dt.datetime.now().isoformat(timespec="seconds")
                state["runs"].append(result)
                save_state(state)


if __name__ == "__main__":
    main()
