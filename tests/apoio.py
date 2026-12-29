"""Manus e GitHub de mentira para os testes: nada sai da máquina e nenhum crédito é gasto.

O agente roda de verdade (agent/run.py num processo separado), com git de verdade sobre um
repositório local. Só as duas APIs são simuladas, e cada uma aceita falhas programadas.
"""
import base64
import collections
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import contrato

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "agent"))
TOKEN = "token-de-mentira-123"
REPO = "dono/projeto"


def sh(*args, cwd=None, check=True, env=None):
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=env)
    if check and r.returncode:
        raise AssertionError(f"{args}: {r.stdout}{r.stderr}")
    return r.stdout


class Servidor:
    """HTTP local. `falhas[rota]` é uma fila: um número vira esse status, um par (status, corpo)
    devolve o corpo, "cai" fecha a conexão sem resposta e None deixa passar."""

    def __init__(self):
        self.falhas = collections.defaultdict(collections.deque)
        self.pedidos = []  # (método, rota, dados)
        self.violacoes = []
        servidor = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _responde(self, status, corpo, cabecalhos=None):
                dados = corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode()
                self.send_response(status)
                for nome, valor in (cabecalhos or {}).items():
                    self.send_header(nome, valor)
                self.send_header("Content-Length", str(len(dados)))
                self.end_headers()
                self.wfile.write(dados)

            def _trata(self):
                url = urlsplit(self.path)
                params = {k: v[0] for k, v in parse_qs(url.query).items()}
                n = int(self.headers.get("Content-Length") or 0)
                corpo = json.loads(self.rfile.read(n) or b"null") if n else None
                servidor.pedidos.append((self.command, url.path, corpo if corpo is not None else params))
                fila = servidor.falhas[url.path]
                falha = fila.popleft() if fila else None
                depois = isinstance(falha, tuple) and falha[0] == "depois"  # atende e só então falha
                if falha is not None and not depois:
                    return self._falha(falha)
                status, resposta = servidor.atende(self.command, url.path, params, corpo, self.headers)
                servidor.confere(self.command, url.path, params, corpo, status, resposta)
                if depois:
                    return self._falha(falha[1])
                self._responde(status, resposta, servidor.cabecalhos())

            def _falha(self, falha):
                if falha == "cai":
                    self.close_connection = True
                    self.connection.close()
                    return
                status, corpo, *resto = falha if isinstance(falha, tuple) else (falha, {"message": f"falha {falha}"})
                self._responde(status, corpo, *resto)

            do_GET = do_POST = do_PATCH = _trata

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def cabecalhos(self):
        return {}

    def confere(self, metodo, rota, params, corpo, status, resposta):
        """Guarda em `violacoes` o que a API de verdade não aceitaria ou não responderia."""

    def conta(self, metodo, rota):
        return sum(1 for m, r, _ in self.pedidos if (m, r) == (metodo, rota))

    def fecha(self):
        self.http.shutdown()
        self.http.server_close()


class Manus(Servidor):
    def __init__(self):
        super().__init__()
        self.creditos = 300
        self.outras = {}  # outras contas: chave -> créditos
        self.custo = 50
        self.extra_saldo = {}
        self.tarefas = {}
        self.respostas = collections.deque()  # o que cada tarefa nova vai entregar
        self.arquivos = {}
        self.skills = []
        self.improvisa = None  # função que recebe o pedido e pode devolver a resposta na hora
        self.correcoes = collections.deque()  # respostas aos pedidos de correção

    def entrega(self, texto="", arquivos=None, **opcoes):
        """Programa a próxima tarefa. arquivos: {nome: bytes}. opcoes: status, consultas, mensagens."""
        self.respostas.append({"texto": texto, "arquivos": arquivos or {}, **opcoes})

    def corrige(self, texto="", arquivos=None):
        """Programa a resposta ao próximo pedido de correção (sendMessage)."""
        self.correcoes.append({"texto": texto, "arquivos": arquivos or {}})

    def confere(self, metodo, rota, params, corpo, status, resposta):
        if rota.startswith("/v2/"):
            self.violacoes += contrato.confere_pedido(metodo, rota, params, corpo)
            if status == 200:
                self.violacoes += contrato.confere_resposta(metodo, rota, resposta)

    def _mensagens(self, tid, r):
        if "mensagens" in r:
            return r["mensagens"]
        anexos = []
        for nome, dados in r["arquivos"].items():
            self.arquivos[f"/arquivo/{tid}/{nome}"] = dados
            anexos.append({"type": "file", "filename": nome, "url": f"{self.url}/arquivo/{tid}/{nome}"})
        return [{"type": "assistant_message", "assistant_message": {"content": r["texto"], "attachments": anexos}}]

    def nova_tarefa(self, resposta, titulo="", criada=None):
        tid = f"Tarefa{len(self.tarefas) + 1:016d}"
        self.tarefas[tid] = {"r": resposta, "consultas": 0, "titulo": titulo, "parada": False,
                             "criada": int(criada or time.time())}
        return tid

    def atende(self, metodo, rota, params, corpo, headers):
        if rota.startswith("/arquivo/"):
            return (200, self.arquivos[rota]) if rota in self.arquivos else (404, {})
        chave = headers.get("x-manus-api-key")
        if chave in self.outras:
            if rota == "/v2/usage.availableCredits":
                return 200, {"ok": True, "total_credits": self.outras[chave]}
        elif chave != "chave-de-mentira":
            return 401, {"ok": False, "error": {"code": "unauthenticated", "message": "Invalid API key"}}
        if rota == "/v2/usage.availableCredits":
            return 200, {"ok": True, "total_credits": self.creditos, **self.extra_saldo}
        if rota == "/v2/skill.list":
            return 200, {"ok": True, "data": self.skills}
        if rota == "/v2/task.create":
            r = self.improvisa and self.improvisa(corpo)
            r = r or (self.respostas.popleft() if self.respostas else {"texto": "", "arquivos": {}})
            self.creditos -= self.custo
            return 200, {"ok": True, "task_id": self.nova_tarefa(r, corpo.get("title", ""))}
        if rota == "/v2/task.list":
            return 200, {"ok": True, "data": [
                {"id": t, "title": d["titulo"], "created_at": d["criada"], "status": "running"}
                for t, d in reversed(list(self.tarefas.items()))]}
        tid = params.get("task_id") or (corpo or {}).get("task_id")
        d = self.tarefas.get(tid)
        if not d:
            return 404, {"ok": False, "error": {"code": "not_found", "message": "task not found"}}
        if rota == "/v2/task.stop":
            d["parada"] = True
            return 200, {"ok": True}
        if rota == "/v2/task.sendMessage":
            if d["r"].get("status") == "error":
                d["r"]["status"] = "stopped"
            d.setdefault("extra", []).append({"type": "user_message", "user_message": corpo["message"]})
            d["parada"], d["volta"] = False, 0
            self.creditos -= 10
            return 200, {"ok": True}
        if rota == "/v2/task.detail" and "volta" in d:
            # Como na Manus de verdade, o status demora a sair de "stopped" depois da mensagem.
            d["volta"] += 1
            if d["volta"] == 4 and self.correcoes:
                d["extra"] += self._mensagens(tid + "b", self.correcoes.popleft())
            status = "running" if d["volta"] in (2, 3) else "stopped"
            return 200, {"ok": True, "task": {"id": tid, "status": status, "credit_usage": self.custo + 10,
                                              "created_at": d["criada"]}}
        if rota == "/v2/task.detail":
            d["consultas"] += 1
            status = "running" if d["consultas"] < d["r"].get("consultas", 2) else d["r"].get("status", "stopped")
            if d["parada"]:
                status = "stopped"
            return 200, {"ok": True, "task": {"id": tid, "status": status, "credit_usage": self.custo,
                                              "created_at": d["criada"]}}
        if rota == "/v2/task.listMessages":
            return 200, {"ok": True, "messages": self._mensagens(tid, d["r"]) + d.get("extra", []),
                         "has_more": False}
        return 404, {"ok": False, "error": {"code": "not_found", "message": rota}}

    def pedidos_de_tarefa(self):
        """O texto de cada pedido de tarefa que chegou, na ordem."""
        return [c["message"]["content"][0]["text"] for _, r, c in self.pedidos if r == "/v2/task.create"]


class GitHubFalso(Servidor):
    def __init__(self, bare, repo=REPO):
        super().__init__()
        self.bare = bare
        self.repo = repo
        self.outros = {}  # nome -> GitHubFalso de outro repositório do mesmo dono
        self.prs = []
        self.comentarios = []
        self.privado = self.arquivado = False
        self.config_na_main = {}
        self.vence = None  # validade do token
        self.conversa = []  # comentários de pessoas: (id, autor, texto)
        self.linhas = []  # comentários em linhas do código, no formato do GitHub
        self.checks = {}  # sha -> lista de check runs
        self.anotacoes = {}  # id do check run -> lista de anotações
        self.issues = []  # as do repositório do agente

    def confere(self, metodo, rota, params, corpo, status, resposta):
        self.violacoes += contrato.confere_github(metodo, rota, params, corpo, status, resposta)

    def cabecalhos(self):
        return {"GitHub-Authentication-Token-Expiration": self.vence} if self.vence else {}

    def sha(self, ref):
        return sh("git", "rev-parse", "--verify", "-q", ref, cwd=self.bare, check=False).strip()

    def atende(self, metodo, rota, params, corpo, headers):
        outro = self.outros.get("/".join(rota.split("/")[2:4]))
        if outro:
            return outro.atende(metodo, rota, params, corpo, headers)
        base = f"/repos/{self.repo}"
        if rota == base:
            return 200, {"default_branch": "main", "private": self.privado, "archived": self.arquivado,
                         "permissions": {"push": True}}
        if rota.endswith("/contents/config.json"):
            return 200, {"content": base64.b64encode(json.dumps(self.config_na_main).encode()).decode()}
        if rota == f"{base}/pulls" and metodo == "GET":
            dono = REPO.split("/")[0]
            achados = [p for p in self.prs
                       if params.get("state", "open") in ("all", p["state"])
                       and params.get("head", f"{dono}:{p['head']['ref']}") == f"{dono}:{p['head']['ref']}"]
            for p in achados:
                if p["state"] == "open":
                    p["head"]["sha"] = self.sha(p["head"]["ref"])
            return 200, achados[::-1][:int(params.get("per_page", 30))]
        if rota == f"{base}/pulls":
            return 201, self.abre_pr(corpo["head"], corpo["title"], corpo["base"], corpo["body"], corpo["draft"])
        if metodo == "GET" and rota.startswith(f"{base}/pulls/") and rota.endswith("/comments"):
            return 200, self.linhas
        if metodo == "GET" and rota.startswith(f"{base}/pulls/"):
            n = int(rota.rsplit("/", 1)[1])  # só o PR pedido sozinho diz se dá para fazer o merge
            pr = self.prs[n - 1]
            return 200, {**pr, "mergeable": not self.sha(pr["head"]["ref"]) or subprocess.run(
                ["git", "merge-tree", "--write-tree", "main", pr["head"]["ref"]], cwd=self.bare,
                capture_output=True).returncode == 0}
        if metodo == "PATCH" and rota.startswith(f"{base}/pulls/"):
            pr = self.prs[int(rota.rsplit("/", 1)[1]) - 1]
            pr.update(corpo)
            return 200, pr
        if rota.endswith("/issues") and metodo == "GET":
            return 200, self.issues[::-1]
        if rota.endswith("/issues"):
            n = len(self.issues) + 1
            self.issues.append({"number": n, "state": "open", "html_url": f"https://github.com/x/y/issues/{n}", **corpo})
            return 201, self.issues[-1]
        if metodo == "PATCH" and "/issues/" in rota:
            issue = self.issues[int(rota.rsplit("/", 1)[1]) - 1]
            issue.update(corpo)
            return 200, issue
        if rota.endswith("/comments") and metodo == "GET":
            inicio = (int(params.get("page", 1)) - 1) * 100
            return 200, [{"id": i, "author_association": quem, "body": texto}
                         for i, quem, texto in self.conversa[inicio:inicio + 100]]
        if rota.endswith("/comments"):
            self.comentarios.append((int(rota.split("/")[-2]), corpo["body"]))
            # O agente usa o token do dono: para o GitHub, os comentários dele também são do dono.
            self.conversa = [*self.conversa, (9000 + len(self.comentarios), "OWNER", corpo["body"])]
            return 201, {}
        if rota.endswith("/check-runs"):
            ref = rota.split("/")[-2]
            achados = self.checks.get(ref) or self.checks.get(self.sha(ref)) or self.checks.get("todos", [])
            # Um check com "demora" fica rodando por esse número de consultas.
            for c in achados:
                if c.get("demora"):
                    c["demora"] -= 1
                    return 200, {"check_runs": [{"id": c["id"], "name": c["name"], "status": "in_progress",
                                                 "conclusion": None}]}
            return 200, {"check_runs": [{k: v for k, v in c.items() if k != "demora"} for c in achados]}
        if rota.endswith("/annotations"):
            return 200, self.anotacoes.get(rota.split("/")[-2], [])
        return 404, {"message": "Not Found"}

    def abre_pr(self, head, title="PR", base="main", body="", draft=True):
        n = len(self.prs) + 1
        pr = {"number": n, "state": "open", "title": title, "body": body, "draft": draft, "merged_at": None,
              "html_url": f"https://github.com/{self.repo}/pull/{n}", "head": {"ref": head, "sha": self.sha(head)},
              "base": {"ref": base}}
        self.prs.append(pr)
        return pr


class Mundo:
    """Uma cópia do agente numa pasta temporária, com config.json próprio, e os dois serviços falsos."""

    def __init__(self, repo_cfg=None, arquivos=None, **cfg):
        self.dir = Path(tempfile.mkdtemp(prefix="n7-teste-"))
        self.n7 = self.dir / "n7"
        shutil.copytree(RAIZ / "agent", self.n7 / "agent", ignore=shutil.ignore_patterns("__pycache__"))
        self.cfg = {"repos": [{"repo": REPO, "mode": "continuous", "cycles_total": 1, **(repo_cfg or {})}],
                    "max_failures_in_row": 1, **cfg}
        self.bare = self.dir / "github" / "dono" / "projeto.git"
        sh("git", "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.trabalho = self.dir / "autor"
        sh("git", "clone", "-q", str(self.bare), str(self.trabalho))
        sh("git", "checkout", "-q", "-B", "main", cwd=self.trabalho)
        self.publica(arquivos or {"README.md": "# Projeto\n", "app.py": "def soma(a, b):\n    return a + b\n"})
        self.manus = Manus()
        self.github = GitHubFalso(self.bare)

    def outro_repo(self, nome="dono/outro", **repo_cfg):
        """Mais um repositório no config.json, com cópia do conteúdo do primeiro. Devolve o GitHub falso dele."""
        bare = self.dir / "github" / f"{nome}.git"
        sh("git", "clone", "-q", "--bare", str(self.bare), str(bare))
        self.cfg["repos"].append({"repo": nome, "mode": "continuous", "cycles_total": 1, **repo_cfg})
        self.github.outros[nome] = GitHubFalso(bare, nome)
        return self.github.outros[nome]

    def grava(self, arquivos):
        for nome, conteudo in arquivos.items():
            p = self.trabalho / nome
            if conteudo is None:
                p.unlink()
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(conteudo if isinstance(conteudo, bytes) else conteudo.encode())

    def publica(self, arquivos, branch="main", mensagem="mudança do dono"):
        """Commit de outra pessoa, direto no GitHub falso."""
        if branch != "main":
            sh("git", "fetch", "-q", cwd=self.trabalho)
            sh("git", "checkout", "-q", "-B", branch, f"origin/{branch}", cwd=self.trabalho)
        self.grava(arquivos)
        sh("git", "add", "-A", cwd=self.trabalho)
        sh("git", "-c", "user.name=Dono", "-c", "user.email=d@x", "commit", "-q", "-m", mensagem, cwd=self.trabalho)
        sh("git", "push", "-q", "origin", branch, cwd=self.trabalho)
        sh("git", "checkout", "-q", "main", cwd=self.trabalho)

    def patch(self, arquivos, base="main"):
        """O diff (bytes) que leva `base` até `arquivos`, como a Manus faria."""
        sh("git", "fetch", "-q", cwd=self.trabalho)
        sh("git", "checkout", "-q", "--detach", f"origin/{base}", cwd=self.trabalho)
        self.grava(arquivos)
        sh("git", "add", "-A", cwd=self.trabalho)
        d = subprocess.run(["git", "diff", "--cached", "--binary"], cwd=self.trabalho, capture_output=True).stdout
        sh("git", "reset", "-q", "--hard", cwd=self.trabalho)
        sh("git", "checkout", "-q", "main", cwd=self.trabalho)
        return d

    def entrega_patch(self, arquivos, base="main", titulo="Melhoria", nome="changes.patch", patch=None, **opcoes):
        """Programa a próxima tarefa (ou, com correcao=True, a resposta ao pedido de correção)."""
        meta = {"title": titulo, "area": "área", "plan": ["a", "b"], "summary": "resumo", "tests": "ok",
                "next_ideas": ["ideia"], **opcoes.pop("meta", {})}
        entrega = self.manus.corrige if opcoes.pop("correcao", False) else self.manus.entrega
        entrega("```json\n" + json.dumps(meta, ensure_ascii=False) + "\n```",
                {nome: self.patch(arquivos, base) if patch is None else patch}, **opcoes)

    @property
    def estado_path(self):
        return self.n7 / "state" / "history.json"

    def estado(self):
        return json.loads(self.estado_path.read_text())

    def painel(self):
        return (self.n7 / "state" / "PAINEL.md").read_text()

    def grava_estado(self, estado):
        self.estado_path.parent.mkdir(exist_ok=True)
        self.estado_path.write_text(estado if isinstance(estado, str) else json.dumps(estado))

    def ambiente(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MANUS_", "GITHUB_", "GH_"))}
        env.update({
            "HOME": str(self.dir), "GIT_CONFIG_NOSYSTEM": "1",
            "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
            "MANUS_API_KEYS": "chave-de-mentira", "GH_TOKEN": TOKEN,
            "MANUS_BASE_URL": self.manus.url, "GITHUB_API_URL": self.github.url,
            "MANUS_POLL_SECONDS": "0.02", "AGENT_RETRY_SECONDS": "0.01",
            # O git troca o endereço do GitHub pelo repositório local.
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": f"url.file://{self.dir}/github/.insteadOf",
            "GIT_CONFIG_VALUE_0": f"https://x-access-token:{TOKEN}@github.com/",
            "GIT_CONFIG_KEY_1": f"url.file://{self.dir}/github/.insteadOf",
            "GIT_CONFIG_VALUE_1": "https://github.com/",
        })
        env.update(extra)
        return env

    def roda(self, programa="run.py", **env):
        (self.n7 / "config.json").write_text(json.dumps(self.cfg))
        r = subprocess.run([sys.executable, f"agent/{programa}"], cwd=self.n7, env=self.ambiente(**env),
                           capture_output=True, text=True, timeout=120)
        self.saida = r.stdout + r.stderr
        self.codigo = r.returncode
        return self.saida

    def ultimo(self):
        return self.estado()["runs"][-1]

    def arquivo(self, nome, branch="manus/evolucao"):
        return subprocess.run(["git", "show", f"{branch}:{nome}"], cwd=self.bare, capture_output=True).stdout

    def commits(self, branch="manus/evolucao"):
        return sh("git", "log", "--format=%s", branch, cwd=self.bare, check=False).splitlines()

    def fecha(self):
        self.manus.fecha()
        for servidor in (self.github, *self.github.outros.values()):
            servidor.fecha()
        shutil.rmtree(self.dir, ignore_errors=True)
        fora = list(dict.fromkeys(self.manus.violacoes + self.github.violacoes))
        if fora:
            raise AssertionError("Fora do contrato das APIs:\n" + "\n".join(fora[:10]))
