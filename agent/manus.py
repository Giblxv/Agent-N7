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
            task = self.get_task(task_id)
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


def extract_outputs(task):
    """Retorna (textos, urls_de_arquivos) da saída de uma tarefa concluída."""
    texts, files = [], []
    for msg in task.get("output") or []:
        if (msg.get("role") or "assistant") != "assistant":
            continue
        content = msg.get("content") or []
        if isinstance(content, str):
            texts.append(content)
            continue
        for part in content:
            if part.get("text"):
                texts.append(part["text"])
            url = part.get("fileUrl") or part.get("file_url") or part.get("url")
            if url:
                files.append((part.get("fileName") or part.get("filename") or "", url))
    return texts, files


def download(url):
    with urllib.request.urlopen(url, timeout=120) as resp:
        return resp.read()
