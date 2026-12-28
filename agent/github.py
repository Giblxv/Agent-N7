"""GitHub: API, clone e envio. O token só aparece dentro deste módulo."""
import json
import re
import subprocess
import urllib.error
import urllib.request


def mask(text):
    """Tira o token de um texto antes de ele ir para o log ou para o histórico (que é público)."""
    return re.sub(r"x-access-token:[^@\s]+@", "x-access-token:***@", text or "")


def git(args, cwd=None, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True)
    r.stderr = mask(r.stderr)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args[0]} falhou: {(r.stderr or r.stdout)[:400]}")
    return r


class GitHub:
    def __init__(self, token):
        self._token = token

    def api(self, method, path, payload=None):
        req = urllib.request.Request(
            "https://api.github.com" + path,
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
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GitHub {method} {path}: HTTP {e.code} {e.read().decode()[:400]}")

    def push_url(self, repo):
        return f"https://x-access-token:{self._token}@github.com/{repo}.git"

    def clone(self, repo, dest, *options):
        git(["clone", "--quiet", *options, self.push_url(repo), str(dest)])
        # Tira o token do .git/config: o código gerado não deve conseguir lê-lo.
        git(["remote", "set-url", "origin", f"https://github.com/{repo}.git"], cwd=dest)
        git(["config", "user.name", "Agent N7 (Manus)"], cwd=dest)
        git(["config", "user.email", "agent-n7@users.noreply.github.com"], cwd=dest)

    def open_pr(self, repo, title, body, head, base, draft):
        return self.api("POST", f"/repos/{repo}/pulls", {
            "title": title, "head": head, "base": base, "body": body, "draft": bool(draft)})

    def comment(self, repo, number, body):
        self.api("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})
