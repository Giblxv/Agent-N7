"""GitHub: API, clone e envio. O token só aparece dentro deste módulo."""
import datetime as dt
import http.client
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request

from registro import clean

API_URL = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
RETRY_S = float(os.environ.get("AGENT_RETRY_SECONDS", 5))
GIT_TIMEOUT_S = 900
# O que o git escreve quando a culpa é da rede ou do servidor, e não do que foi pedido.
NETWORK_ERRORS = ("could not resolve", "could not connect", "failed to connect", "connection", "timed out",
                  "unexpected disconnect", "early eof", "hung up", "returned error: 5", "returned error: 429",
                  "rpc failed", "gnutls", "ssl", "tempo limite")


def git(args, cwd=None, check=True, binary=False):
    """Roda o git sem nunca parar para pedir senha. binary=True devolve a saída em bytes."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, env=env, timeout=GIT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        r = subprocess.CompletedProcess(["git"], 124, b"", b"tempo limite do git esgotado")
    r.stderr = clean(r.stderr.decode(errors="replace"))
    if not binary:
        r.stdout = r.stdout.decode(errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args[0]} falhou: {(r.stderr or clean(str(r.stdout)))[:400]}")
    return r


def git_network(args, cwd=None, attempts=4, before_retry=None):
    """git que fala com o GitHub: tenta de novo quando a falha é de rede. Devolve o resultado, sem levantar."""
    for attempt in range(1, attempts + 1):
        r = git(args, cwd=cwd, check=False)
        if r.returncode == 0 or attempt == attempts or not any(w in r.stderr.lower() for w in NETWORK_ERRORS):
            return r
        time.sleep(RETRY_S * 2 ** (attempt - 1))
        if before_retry:
            before_retry()


class GitHubDenied(RuntimeError):
    """O GitHub não deixa o agente trabalhar no repositório. Só o dono resolve; a mensagem é para ele."""


MAX_BODY = 60_000  # o GitHub recusa descrições e comentários com mais de 65.536 letras


def retry_wait(headers, attempt):
    """Quantos segundos esperar: o que o servidor pediu (Retry-After, até 2 min) ou o dobro da vez anterior."""
    asked = str((headers or {}).get("Retry-After") or "")
    return max(RETRY_S * 2 ** (attempt - 1), min(int(asked), 120) if asked.isdigit() else 0)


class GitHub:
    def __init__(self, token):
        self._token = token
        self.expires = None  # quando o token vence, se o GitHub informou

    def api(self, method, path, payload=None):
        """Chama a API. Leituras são repetidas em falha passageira; escritas não, para não duplicar."""
        attempts = 4 if method == "GET" else 1
        for attempt in range(1, attempts + 1):
            headers = None
            req = urllib.request.Request(
                API_URL + path,
                data=json.dumps(payload).encode() if payload is not None else None,
                method=method,
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "agent-n7",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    self._note_expiry(r.headers.get("GitHub-Authentication-Token-Expiration"))
                    return json.loads(r.read().decode() or "{}")
            except urllib.error.HTTPError as e:
                body, headers = e.read().decode(errors="replace"), e.headers
                error = RuntimeError(f"GitHub {method} {path}: HTTP {e.code} {clean(body)[:400]}")
                transient = e.code >= 500 or e.code == 429 or (e.code == 403 and "rate limit" in body.lower())
            except (OSError, http.client.HTTPException) as e:
                error = RuntimeError(f"GitHub {method} {path}: sem resposta ({e or type(e).__name__})")
                transient = True
            if not transient or attempt == attempts:
                raise error
            time.sleep(retry_wait(headers, attempt))

    def _note_expiry(self, text):
        # Vem como "2027-01-05 03:00:00 UTC" ou "2027-01-05 03:00:00 -0300".
        m = re.match(r"(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)", text or "")
        if m:
            self.expires = dt.datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}+00:00")

    def repo_info(self, repo):
        """Dados do repositório. GitHubDenied explica o que o dono precisa arrumar quando não dá para trabalhar."""
        try:
            info = self.api("GET", f"/repos/{repo}")
        except RuntimeError as e:
            if "rate limit" in str(e).lower():
                raise
            if "HTTP 401" in str(e):
                raise GitHubDenied("O token do GitHub (segredo GH_PAT) venceu ou foi apagado. Crie outro em "
                                   "github.com/settings/personal-access-tokens e troque o segredo.") from None
            if "HTTP 403" in str(e) or "HTTP 404" in str(e):
                raise GitHubDenied(f"O token do GitHub (segredo GH_PAT) não enxerga {repo}. Confira se o nome no "
                                   "config.json está certo e se o token tem acesso a esse repositório.") from None
            raise
        if info.get("archived"):
            raise GitHubDenied(f"{repo} está arquivado no GitHub e não aceita mudanças. Desarquive ou tire do "
                               "config.json.")
        return info

    def push_url(self, repo):
        return f"https://x-access-token:{self._token}@github.com/{repo}.git"

    def clone(self, repo, dest, *options):
        # Um clone interrompido deixa a pasta pela metade, e o git recusa clonar por cima dela.
        r = git_network(["clone", "--quiet", *options, self.push_url(repo), str(dest)],
                        before_retry=lambda: shutil.rmtree(dest, ignore_errors=True))
        if r.returncode != 0:
            raise RuntimeError(f"git clone falhou: {r.stderr[:400]}")
        # Tira o token do .git/config: o código gerado não deve conseguir lê-lo.
        git(["remote", "set-url", "origin", f"https://github.com/{repo}.git"], cwd=dest)
        git(["config", "user.name", "Agent N7 (Manus)"], cwd=dest)
        git(["config", "user.email", "agent-n7@users.noreply.github.com"], cwd=dest)

    def fetch(self, repo, workdir, branches, *options):
        """Atualiza origin/<branch> de cada branch. Usa o token: num repositório privado, sem ele não funciona."""
        refs = [f"+refs/heads/{b}:refs/remotes/origin/{b}" for b in branches]
        return git_network(["fetch", "--quiet", *options, self.push_url(repo), *refs], cwd=workdir)

    def open_pr(self, repo, title, body, head, base, draft):
        """Abre o PR. Numa falha passageira tenta de novo, sem abrir dois: antes procura o que já exista."""
        payload = {"title": clean(title), "head": head, "base": base, "body": clean(body)[:MAX_BODY], "draft": bool(draft)}
        for attempt in range(1, 4):
            try:
                return self.api("POST", f"/repos/{repo}/pulls", payload)
            except RuntimeError as e:
                time.sleep(RETRY_S)
                existing = self.api("GET", f"/repos/{repo}/pulls?state=open&head={repo.split('/')[0]}:{head}")
                if existing:
                    return existing[0]
                if attempt == 3 or "HTTP 4" in str(e):
                    raise

    def edit_pr(self, repo, number, body, title=None):
        changes = {"body": clean(body)[:MAX_BODY], **({"title": clean(title)} if title else {})}
        self.api("PATCH", f"/repos/{repo}/pulls/{number}", changes)

    def comment(self, repo, number, body):
        self.api("POST", f"/repos/{repo}/issues/{number}/comments", {"body": clean(body)[:MAX_BODY]})
