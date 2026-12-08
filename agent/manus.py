"""Cliente mínimo da API da Manus (somente biblioteca padrão)."""
import base64
import json
import os
import time
import urllib.error
import urllib.request

BASE_URL = os.environ.get("MANUS_BASE_URL", "https://api.manus.ai").rstrip("/")
AUTH_HEADER = os.environ.get("MANUS_AUTH_HEADER", "API_KEY")


class ManusError(Exception):
    pass


class CreditsExhausted(ManusError):
    """A chave não tem mais créditos (ou atingiu o limite) hoje."""


def _looks_like_no_credits(status, body):
    text = (body or "").lower()
    return status in (402, 429) or any(
        w in text for w in ("credit", "quota", "insufficient", "limit exceeded")
    )


class ManusClient:
    def __init__(self, api_key, agent_profile=None, task_mode=None):
        self.api_key = api_key
        self.agent_profile = agent_profile or os.environ.get("MANUS_AGENT_PROFILE", "manus-1.6")
        self.task_mode = task_mode or os.environ.get("MANUS_TASK_MODE", "agent")

    def _request(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            BASE_URL + path,
            data=data,
            method=method,
            headers={
                AUTH_HEADER: self.api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            if _looks_like_no_credits(e.code, body):
                raise CreditsExhausted(f"HTTP {e.code}: {body[:300]}")
            raise ManusError(f"HTTP {e.code} em {path}: {body[:500]}")

    def create_task(self, prompt, attachments=None):
        payload = {
            "prompt": prompt,
            "agentProfile": self.agent_profile,
            "taskMode": self.task_mode,
            "hideInTaskList": False,
        }
        if attachments:
            payload["attachments"] = attachments
        try:
            res = self._request("POST", "/v1/tasks", payload)
        except CreditsExhausted:
            raise
        except ManusError as e:
            # Chave inválida, bloqueada ou com limite: nada foi gasto, tenta a próxima chave.
            raise CreditsExhausted(f"chave recusada ao criar tarefa: {e}")
        task_id = res.get("task_id") or res.get("id") or res.get("taskId")
        if not task_id:
            raise ManusError(f"Resposta inesperada ao criar tarefa: {res}")
        return task_id, res

    def get_task(self, task_id):
        return self._request("GET", f"/v1/tasks/{task_id}")

    def wait(self, task_id, timeout_s=3600, poll_s=20):
        start = time.time()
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
            if status in ("completed", "succeeded", "finished", "done"):
                return task
            if status in ("failed", "error", "cancelled", "canceled", "stopped"):
                err = task.get("error") or task.get("message") or ""
                if _looks_like_no_credits(0, json.dumps(task)):
                    raise CreditsExhausted(f"Tarefa {task_id} parou por créditos: {err}")
                raise ManusError(f"Tarefa {task_id} terminou com status {status}: {err}")
            time.sleep(poll_s)
        raise ManusError(f"Tempo esgotado esperando a tarefa {task_id}")


def file_attachment(filename, raw_bytes, mime="text/plain"):
    b64 = base64.b64encode(raw_bytes).decode()
    return {"filename": filename, "fileData": f"data:{mime};base64,{b64}"}


URL_KEYS = ("fileUrl", "file_url", "url", "downloadUrl", "download_url", "signedUrl", "signed_url")
NAME_KEYS = ("fileName", "file_name", "filename", "name", "title")
TEXT_KEYS = ("text", "content", "value", "message", "result", "output_text", "final_answer", "answer")


def extract_outputs(task):
    """Retorna (textos, [(nome, url)]) de uma tarefa concluída.

    Percorre a resposta inteira, sem depender de um formato exato, e ignora
    mensagens do usuário (que contêm o próprio prompt)."""
    texts, files = [], []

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
