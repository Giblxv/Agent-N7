"""Cliente mínimo da API da Manus (somente biblioteca padrão)."""
import base64
import json
import os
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

    def __init__(self, api_key, agent_profile=None, min_credits=None):
        self.api_key = api_key
        self.agent_profile = agent_profile or os.environ.get("MANUS_AGENT_PROFILE", "lite")
        self.min_credits = int(min_credits if min_credits is not None
                               else os.environ.get("MANUS_MIN_CREDITS", "30"))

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

    def create_task(self, prompt, attachments=None):
        credits = self.available_credits()
        if credits is not None and credits < self.min_credits:
            raise CreditsExhausted(f"saldo de {credits} créditos (mínimo {self.min_credits})")
        content = [{"type": "text", "text": prompt}] + list(attachments or [])
        payload = {
            "message": {"content": content},
            "agent_profile": self.agent_profile,
            "interactive_mode": False,
            "hide_in_task_list": False,
        }
        try:
            res = self._request("POST", "/v2/task.create", payload)
        except CreditsExhausted:
            raise
        except ManusError as e:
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
