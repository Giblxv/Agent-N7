"""Provedores de IA que o agente sabe usar: Manus, Claude (Claude Code) e ChatGPT (Codex).

Cada provedor recebe um pedido e deixa as mudanças aplicadas na pasta do repositório.
Quando a chave fica sem créditos/limite, levanta CreditsExhausted e o agente passa
para a próxima chave da lista.

Chaves aceitas (segredos do GitHub / variáveis de ambiente):
  Manus   MANUS_API_KEYS (várias, separadas por vírgula), MANUS_API_KEY, MANUS_API_KEY_1..20
  Claude  ANTHROPIC_API_KEYS / ANTHROPIC_API_KEY / ANTHROPIC_API_KEY_1..20   (chave de API, paga por uso)
          CLAUDE_CODE_OAUTH_TOKENS / CLAUDE_CODE_OAUTH_TOKEN / _1..20       (assinatura Pro/Max: `claude setup-token`)
  Codex   OPENAI_API_KEYS / OPENAI_API_KEY / OPENAI_API_KEY_1..20           (chave de API, paga por uso)
          CODEX_AUTH_JSON / CODEX_AUTH_JSON_1..20                            (assinatura ChatGPT: conteúdo de ~/.codex/auth.json)
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from manus import CreditsExhausted, ManusClient, ManusError, download, extract_outputs

LIMIT_WORDS = ("usage limit", "rate limit", "rate_limit", "quota", "credit balance",
               "insufficient", "billing", "exceeded", "limit reached", "429", "402",
               "out of credits", "upgrade your plan", "invalid api key", "authentication",
               "unauthorized", "401", "expired")

RESULT_FILE = "AGENT_RESULT.json"


def _names(base):
    return [base + "S", base] + [f"{base}_{i}" for i in range(1, 21)]


def _collect(base, split=True):
    out = []
    for var in _names(base):
        raw = os.environ.get(var, "")
        parts = re.split(r"[,;\s]+", raw) if split else [raw.strip()]
        for p in parts:
            if p and p not in out:
                out.append(p)
    return out


def secret_env_names():
    names = set()
    for b in ("MANUS_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
              "OPENAI_API_KEY", "CODEX_AUTH_JSON"):
        names.update(_names(b))
    names.update({"GH_TOKEN", "GITHUB_TOKEN"})
    return names


def clean_env():
    """Ambiente sem nenhum segredo, para rodar código gerado por IA."""
    secrets = secret_env_names()
    return {k: v for k, v in os.environ.items() if k not in secrets}


# ---------------------------------------------------------------- Manus

class ManusProvider:
    kind = "manus"

    def __init__(self, key, n):
        self.client = ManusClient(key)
        self.label = f"Manus #{n}"

    def work(self, prompt, workdir, attachments=None, timeout_s=5400):
        task_id, _ = self.client.create_task(prompt, attachments)
        task = self.client.wait(task_id, timeout_s=timeout_s)
        meta, patch = _parse_manus(task)
        meta.setdefault("task", task_id)
        if not patch or not patch.strip():
            meta["_result"] = "sem patch"
            return meta
        pf = Path(workdir).parent / "changes.patch"
        pf.write_text(patch if patch.endswith("\n") else patch + "\n")
        ok = False
        for args in (["apply", "--whitespace=nowarn", "--recount"], ["apply", "--3way", "--whitespace=nowarn"]):
            if subprocess.run(["git", *args, str(pf)], cwd=workdir, capture_output=True).returncode == 0:
                ok = True
                break
        if not ok:
            meta["_result"] = "patch não aplicou"
        return meta


def _parse_manus(task):
    texts, files = extract_outputs(task)
    patch, meta = None, None
    for name, url in files:
        low = name.lower()
        try:
            if low.endswith((".patch", ".diff")) and patch is None:
                patch = download(url).decode("utf-8", errors="replace")
            elif low.endswith(".json") and meta is None:
                meta = json.loads(download(url).decode("utf-8"))
        except Exception:  # noqa: BLE001
            pass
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
    if not isinstance(meta, dict):
        meta = {"title": "Ciclo automático", "summary": "\n".join(texts)[-3000:]}
    return meta, patch


# ---------------------------------------------------------------- CLIs (Claude Code / Codex)

def _sandbox_user():
    return os.environ.get("AI_SANDBOX_USER", "")


def _chown(path, owner):
    subprocess.run(["sudo", "-n", "chown", "-R", owner, str(path)], check=True, capture_output=True)


def run_cli(cmd, workdir, env_extra, timeout_s, home):
    """Roda a CLI de IA. No GitHub Actions roda como um usuário separado e sem
    permissão de escrita no .git, para que o código gerado não alcance os tokens."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home),
           "LANG": "C.UTF-8", "CI": "1", **env_extra}
    user = _sandbox_user()
    cmd = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]  # caminho completo (o sudo troca o PATH)
    if user:
        me = f"{os.getuid()}:{os.getgid()}"
        _chown(home, user)
        _chown(workdir, user)
        _chown(Path(workdir) / ".git", me)  # .git só leitura para a IA (hooks/config protegidos)
        # A IA roda como outro usuário: precisa conseguir entrar nas pastas temporárias.
        for d in {Path(workdir).parent, Path(home)}:
            os.chmod(d, 0o755)
        full = ["sudo", "-n", "-u", user, f"--preserve-env={','.join(env)}", *cmd]
    else:
        full = cmd
    try:
        r = subprocess.run(full, cwd=workdir, env=env, text=True, capture_output=True,
                           timeout=timeout_s, stdin=subprocess.DEVNULL)
        out, code = r.stdout + "\n" + r.stderr, r.returncode
    except subprocess.TimeoutExpired as e:
        out = f"{e.stdout or ''}\n{e.stderr or ''}\n(tempo limite atingido)"
        code = -1
    finally:
        if user:
            _chown(workdir, f"{os.getuid()}:{os.getgid()}")
    return code, out


def _looks_limited(text):
    low = text.lower()
    return any(w in low for w in LIMIT_WORDS)


def _read_result(workdir, fallback_text):
    rf = Path(workdir) / RESULT_FILE
    meta = None
    if rf.exists():
        try:
            meta = json.loads(rf.read_text())
        except json.JSONDecodeError:
            pass
        rf.unlink()
    if meta is None:
        for block in re.findall(r"```json\s*(\{.*?\})\s*```", fallback_text or "", re.S):
            try:
                meta = json.loads(block)
            except json.JSONDecodeError:
                pass
    return meta if isinstance(meta, dict) else {"title": "Ciclo automático",
                                                 "summary": (fallback_text or "")[-2000:]}


class ClaudeProvider:
    kind = "claude"

    def __init__(self, cred, mode, n, model=""):
        self.cred, self.mode, self.model = cred, mode, model
        self.label = f"Claude #{n} ({'assinatura' if mode == 'oauth' else 'API'})"

    def work(self, prompt, workdir, attachments=None, timeout_s=5400):
        env = {"ANTHROPIC_API_KEY": self.cred} if self.mode == "api" else {"CLAUDE_CODE_OAUTH_TOKEN": self.cred}
        cmd = ["claude", "-p", prompt, "--dangerously-skip-permissions", "--output-format", "json"]
        if self.model:
            cmd += ["--model", self.model]
        with tempfile.TemporaryDirectory() as home:
            code, out = run_cli(cmd, workdir, env, timeout_s, home)
        result_text = out
        try:
            j = json.loads(out.strip().splitlines()[0]) if out.strip().startswith("{") else None
            if j:
                result_text = str(j.get("result", ""))
                if j.get("is_error") and _looks_limited(result_text):
                    raise CreditsExhausted(result_text[:300])
        except (json.JSONDecodeError, IndexError):
            pass
        if code != 0 and _looks_limited(out):
            raise CreditsExhausted(out[-300:])
        if code != 0 and not Path(workdir, RESULT_FILE).exists():
            raise ManusError(f"Claude Code terminou com código {code}: {out[-400:]}")
        return _read_result(workdir, result_text)


class CodexProvider:
    kind = "codex"

    def __init__(self, cred, mode, n, model=""):
        self.cred, self.mode, self.model = cred, mode, model
        self.label = f"Codex #{n} ({'assinatura ChatGPT' if mode == 'chatgpt' else 'API'})"

    def work(self, prompt, workdir, attachments=None, timeout_s=5400):
        with tempfile.TemporaryDirectory() as home:
            codex_home = Path(home) / ".codex"
            codex_home.mkdir()
            env = {"CODEX_HOME": str(codex_home)}
            if self.mode == "chatgpt":
                (codex_home / "auth.json").write_text(self.cred)
            else:
                env["OPENAI_API_KEY"] = self.cred
                env["CODEX_API_KEY"] = self.cred
            last = Path(home) / "last.txt"
            cmd = ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox",
                   "--skip-git-repo-check", "-o", str(last)]
            if self.model:
                cmd += ["-m", self.model]
            cmd.append(prompt)
            code, out = run_cli(cmd, workdir, env, timeout_s, home)
            last_text = last.read_text() if last.exists() else ""
        if code != 0 and _looks_limited(out):
            raise CreditsExhausted(out[-300:])
        if code != 0 and not Path(workdir, RESULT_FILE).exists():
            raise ManusError(f"Codex terminou com código {code}: {out[-400:]}")
        return _read_result(workdir, last_text or out)


# ---------------------------------------------------------------- Lista de provedores

def load_providers(order=None, models=None):
    """Monta a lista de chaves na ordem dos provedores (padrão: manus, claude, codex)."""
    order = order or ["manus", "claude", "codex"]
    models = models or {}
    out = []
    for kind in order:
        if kind == "manus":
            for i, k in enumerate(_collect("MANUS_API_KEY"), 1):
                out.append(ManusProvider(k, i))
        elif kind == "claude":
            creds = [(k, "oauth") for k in _collect("CLAUDE_CODE_OAUTH_TOKEN")] + \
                    [(k, "api") for k in _collect("ANTHROPIC_API_KEY")]
            if creds and not shutil.which("claude"):
                print("Aviso: chaves do Claude encontradas, mas a CLI `claude` não está instalada.")
                continue
            for i, (k, m) in enumerate(creds, 1):
                out.append(ClaudeProvider(k, m, i, models.get("claude", "")))
        elif kind == "codex":
            creds = [(k, "chatgpt") for k in _collect("CODEX_AUTH_JSON", split=False)] + \
                    [(k, "api") for k in _collect("OPENAI_API_KEY")]
            if creds and not shutil.which("codex"):
                print("Aviso: chaves do Codex encontradas, mas a CLI `codex` não está instalada.")
                continue
            for i, (k, m) in enumerate(creds, 1):
                out.append(CodexProvider(k, m, i, models.get("codex", "")))
    return out
