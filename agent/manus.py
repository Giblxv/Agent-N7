"""Cliente mínimo da API da Manus (somente biblioteca padrão)."""
import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = os.environ.get("MANUS_BASE_URL", "https://api.manus.ai").rstrip("/")
AUTH_HEADER = os.environ.get("MANUS_AUTH_HEADER", "x-manus-api-key")
CREDIT_WORDS = ("credit", "quota", "insufficient", "limit exceeded", "balance")


class ManusError(Exception):
    pass


class CreditsExhausted(ManusError):
    """A chave não tem mais créditos (ou atingiu o limite) hoje."""


def _looks_like_no_credits(status, body):
    text = (body or "").lower()
    return status in (402, 429) or any(w in text for w in CREDIT_WORDS)


class ManusClient:
    """Cliente da API v2 da Manus (https://open.manus.ai/docs/v2).

    - task.create cria a tarefa;
    - task.detail informa o status (running, waiting, stopped, error);
    - task.listMessages traz a conversa: respostas da Manus e arquivos gerados.
    """

    def __init__(self, api_key, agent_profile=None, min_credits=None,
                 force_skills=None, enable_skills=None):
        self.api_key = api_key
        self.agent_profile = agent_profile or os.environ.get("MANUS_AGENT_PROFILE", "lite")
        self.min_credits = int(min_credits if min_credits is not None
                               else os.environ.get("MANUS_MIN_CREDITS", "30"))
        # Skills pelo nome (ou ID), como aparecem na conta da Manus desta chave.
        self.force_names = _names(force_skills, "MANUS_SKILLS_FORCE")
        self.enable_names = _names(enable_skills, "MANUS_SKILLS_ENABLE")
        self._skills = None  # cache de skill.list
        self.skills_used = []  # nomes das skills mandadas na última tarefa

    def _request(self, method, path, payload=None, params=None):
        url = BASE_URL + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {AUTH_HEADER: self.api_key, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                res = json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            if _looks_like_no_credits(e.code, body):
                raise CreditsExhausted(f"HTTP {e.code}: {body[:300]}")
            raise ManusError(f"HTTP {e.code} em {path}: {body[:500]}")
        if isinstance(res, dict) and res.get("ok") is False:
            body = json.dumps(res.get("error") or res)
            if _looks_like_no_credits(0, body):
                raise CreditsExhausted(body[:300])
            raise ManusError(f"Erro em {path}: {body[:500]}")
        return res

    def available_credits(self):
        """Saldo de créditos da chave, ou None se não der para consultar."""
        try:
            res = self._request("GET", "/v2/usage.availableCredits")
        except CreditsExhausted:
            return 0
        except ManusError:
            return None
        total = res.get("total_credits")
        return total if isinstance(total, int) else None

    def list_skills(self):
        """Skills da conta desta chave (skill.list), cada uma como dict. Só leitura."""
        skills, cursor = [], None
        for _ in range(20):
            params = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            res = self._request("GET", "/v2/skill.list", params=params)
            items = next((res[k] for k in ("skills", "data", "items", "results")
                          if isinstance(res.get(k), list)), None)
            if items is None:
                items = next((v for v in res.values() if isinstance(v, list)), [])
            skills += [i for i in items if isinstance(i, dict)]
            cursor = res.get("next_cursor")
            if not res.get("has_more") or not cursor:
                break
        return skills

    def resolve_skills(self):
        """Converte os nomes configurados em IDs desta conta: (force_ids, enable_ids, nomes).

        Skills que a conta não tem são ignoradas; se skill.list falhar, segue sem skills."""
        if not (self.force_names or self.enable_names):
            return [], [], []
        if self._skills is None:
            try:
                self._skills = self.list_skills()
            except ManusError as e:
                print(f"[skills] não consegui listar as skills desta chave: {e}", flush=True)
                self._skills = []
        index = {}
        for sk in self._skills:
            sid = next((str(sk[k]) for k in ("id", "skill_id", "uid") if sk.get(k)), None)
            if not sid:
                continue
            index[_norm(sid)] = (sid, sid)
            for k in ("name", "title", "slug", "display_name"):
                if sk.get(k):
                    index.setdefault(_norm(sk[k]), (sid, str(sk[k])))
        force, enable, used = [], [], []
        for names, out in ((self.force_names, force), (self.enable_names, enable)):
            for n in names:
                hit = index.get(_norm(n))
                if hit and hit[0] not in force + enable:
                    out.append(hit[0])
                    used.append(hit[1])
        return force, enable, used

    def create_task(self, prompt, attachments=None):
        credits = self.available_credits()
        if credits is not None and credits < self.min_credits:
            raise CreditsExhausted(f"saldo de {credits} créditos (mínimo {self.min_credits})")
        content = [{"type": "text", "text": prompt}] + list(attachments or [])
        force, enable, self.skills_used = self.resolve_skills()
        message = {"content": content}
        if force:
            message["force_skills"] = force
        if enable:
            message["enable_skills"] = enable
        payload = {
            "message": message,
            "agent_profile": self.agent_profile,
            "interactive_mode": False,
            "hide_in_task_list": False,
        }
        try:
            res = self._request("POST", "/v2/task.create", payload)
        except CreditsExhausted:
            raise
        except ManusError as e:
            if force or enable:
                # Se a Manus recusar as skills, tenta de novo sem elas antes de trocar de chave.
                print(f"[skills] tarefa recusada com skills ({e}); tentando sem skills", flush=True)
                payload["message"] = {"content": content}
                self.skills_used = []
                try:
                    res = self._request("POST", "/v2/task.create", payload)
                except CreditsExhausted:
                    raise
                except ManusError as e2:
                    raise CreditsExhausted(f"chave recusada ao criar tarefa: {e2}")
            else:
                # Chave inválida, bloqueada ou com limite: nada foi gasto, tenta a próxima chave.
                raise CreditsExhausted(f"chave recusada ao criar tarefa: {e}")
        task_id = res.get("task_id")
        if not task_id:
            raise ManusError(f"Resposta inesperada ao criar tarefa: {res}")
        return task_id, res

    def get_task(self, task_id):
        return self._request("GET", "/v2/task.detail", params={"task_id": task_id}).get("task") or {}

    def list_messages(self, task_id):
        messages, cursor = [], None
        for _ in range(50):
            params = {"task_id": task_id, "order": "asc", "limit": 200}
            if cursor:
                params["cursor"] = cursor
            res = self._request("GET", "/v2/task.listMessages", params=params)
            messages += res.get("messages") or []
            cursor = res.get("next_cursor")
            if not res.get("has_more") or not cursor:
                break
        return messages

    def wait(self, task_id, timeout_s=3600, poll_s=20):
        """Espera a tarefa terminar e devolve o detalhe com as mensagens em "messages"."""
        start = time.time()
        stopped_at = None
        while time.time() - start < timeout_s:
            try:
                task = self.get_task(task_id)
            except ManusError as e:
                # Logo depois de criada, a tarefa às vezes ainda não aparece (404). Espera e tenta de novo.
                if "404" in str(e) and time.time() - start < 300:
                    time.sleep(poll_s)
                    continue
                raise
            status = (task.get("status") or "").lower()
            if status == "stopped":
                # Com trabalhos em segundo plano, a tarefa pode voltar a rodar: espera até 10 min.
                stopped_at = stopped_at or time.time()
                if not task.get("has_running_background_jobs") or time.time() - stopped_at > 600:
                    task["messages"] = self.list_messages(task_id)
                    return task
            elif status in ("error", "deleted"):
                task["messages"] = self.list_messages(task_id)
                errors = [m.get("error_message", {}).get("content", "") for m in task["messages"]
                          if m.get("type") == "error_message"]
                err = " | ".join(e for e in errors if e)[:500]
                if _looks_like_no_credits(0, err):
                    raise CreditsExhausted(f"Tarefa {task_id} parou por créditos: {err}")
                raise ManusError(f"Tarefa {task_id} terminou com status {status}: {err}")
            else:
                stopped_at = None
            time.sleep(poll_s)
        raise ManusError(f"Tempo esgotado esperando a tarefa {task_id}")


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _names(value, env_var):
    if value is None:
        value = os.environ.get(env_var, "")
    if isinstance(value, str):
        value = re.split(r"[,;\n]+", value)
    return [v.strip() for v in value if v and v.strip()]


def file_attachment(filename, raw_bytes, mime="text/plain"):
    """Arquivo anexado à mensagem (ContentPart do tipo "file" da API v2)."""
    b64 = base64.b64encode(raw_bytes).decode()
    return {"type": "file", "filename": filename, "mime_type": mime,
            "file_data": f"data:{mime};base64,{b64}"}


URL_KEYS = ("fileUrl", "file_url", "url", "downloadUrl", "download_url", "signedUrl", "signed_url")
NAME_KEYS = ("fileName", "file_name", "filename", "name", "title")
TEXT_KEYS = ("text", "content", "value", "message", "result", "output_text", "final_answer", "answer")


def extract_outputs(task):
    """Retorna (textos, [(nome, url)]) de uma tarefa concluída.

    API v2: lê as respostas da Manus (assistant_message) e seus anexos em "messages".

    Percorre a resposta inteira, sem depender de um formato exato, e ignora
    mensagens do usuário (que contêm o próprio prompt)."""
    texts, files = [], []
    if isinstance(task.get("messages"), list):
        for m in task["messages"]:
            if m.get("type") != "assistant_message":
                continue
            am = m.get("assistant_message") or {}
            if isinstance(am.get("content"), str) and am["content"].strip():
                texts.append(am["content"])
            for att in am.get("attachments") or []:
                url = att.get("url")
                if isinstance(url, str) and url.startswith("http"):
                    name = att.get("filename") or url.split("?")[0].rsplit("/", 1)[-1]
                    files.append((name, url))
        return texts, files

    def walk(node, in_user=False):
        if isinstance(node, dict):
            role = str(node.get("role", "")).lower()
            if role == "user" or (node.get("type") in ("input_text", "input_file")):
                return
            url = next((node[k] for k in URL_KEYS if isinstance(node.get(k), str)
                        and node[k].startswith("http")), None)
            if url:
                name = next((str(node[k]) for k in NAME_KEYS if node.get(k)), url.split("?")[0].rsplit("/", 1)[-1])
                files.append((name, url))
            for k, v in node.items():
                if k in ("input", "prompt", "instructions", "metadata"):
                    continue
                if isinstance(v, str) and k in TEXT_KEYS and v.strip():
                    texts.append(v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(task.get("output", task))
    for k in ("result", "final_output", "attachments", "files", "outputs"):
        if k in task and k != "output":
            walk(task[k])
    # remove duplicados mantendo a ordem
    seen = set()
    texts = [t for t in texts if not (t in seen or seen.add(t))]
    seen = set()
    files = [f for f in files if not (f[1] in seen or seen.add(f[1]))]
    return texts, files


def describe(task):
    """Resumo da ESTRUTURA da resposta (sem o conteúdo), para diagnóstico no log."""
    def shape(node, depth=0):
        if depth > 5:
            return "…"
        if isinstance(node, dict):
            return {k: shape(v, depth + 1) for k, v in list(node.items())[:25]}
        if isinstance(node, list):
            return [shape(node[0], depth + 1), f"({len(node)} itens)"] if node else []
        if isinstance(node, str):
            return f"str[{len(node)}]" if len(node) > 40 else node
        return node
    return json.dumps(shape(task), ensure_ascii=False)[:3000]


def download(url):
    with urllib.request.urlopen(url, timeout=120) as resp:
        return resp.read()
