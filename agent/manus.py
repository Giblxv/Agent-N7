"""Cliente mínimo da API da Manus (somente biblioteca padrão)."""
import base64
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from github import retry_wait
from registro import log

BASE_URL = os.environ.get("MANUS_BASE_URL", "https://api.manus.ai").rstrip("/")
AUTH_HEADER = os.environ.get("MANUS_AUTH_HEADER", "x-manus-api-key")
POLL_S = float(os.environ.get("MANUS_POLL_SECONDS", 20))
CREDIT_WORDS = ("credit", "quota", "insufficient", "limit exceeded", "balance")
# Erros em que palavras como "limit" ou "credit" não querem dizer que o saldo acabou.
NOT_CREDIT_CODES = ("rate_limited", "invalid_argument", "not_found", "internal", "unauthenticated")


class ManusError(Exception):
    pass


class ManusTransient(ManusError):
    """Falha passageira (rede, servidor fora do ar ou pedidos demais por minuto): vale tentar de novo."""

    headers = None  # da resposta, para respeitar o Retry-After

    def pause(self, attempt):
        time.sleep(retry_wait(self.headers, attempt))


class CreditsExhausted(ManusError):
    """A chave não tem mais créditos (ou atingiu o limite) hoje."""


class KeyRejected(CreditsExhausted):
    """A chave é inválida ou não tem permissão: passa para a próxima, como quando faltam créditos."""


class TaskDeleted(ManusError):
    """O dono apagou a tarefa no site ou no app da Manus."""


class TaskFailed(ManusError):
    """A tarefa parou com um erro interno da Manus. Às vezes basta pedir para ela continuar."""


class TaskPending(ManusError):
    """O tempo da execução acabou com a tarefa ainda rodando na Manus: a próxima execução busca o resultado."""


def _looks_like_no_credits(text):
    text = (text or "").lower()
    return "rate limit" not in text and any(w in text for w in CREDIT_WORDS)


def _error(status, path, body):
    """A exceção certa para uma resposta de erro. status 0: HTTP 200 com "ok": false."""
    try:
        err = json.loads(body).get("error")
    except (ValueError, AttributeError):
        err = None
    err = err if isinstance(err, dict) else {}
    code = str(err.get("code") or "")
    msg = f"HTTP {status} em {path}: {body[:300]}" if status else f"Erro em {path}: {body[:300]}"
    if status == 402 or (code not in NOT_CREDIT_CODES and status < 500 and _looks_like_no_credits(body)):
        return CreditsExhausted(msg)
    if status == 429 or status >= 500 or code in ("rate_limited", "internal", "unavailable"):
        return ManusTransient(msg)
    if status in (401, 403) or code in ("unauthenticated", "permission_denied"):
        return KeyRejected(msg)
    return ManusError(msg)


class ManusClient:
    """Cliente da API v2 da Manus (https://open.manus.ai/docs/v2).

    - task.create cria a tarefa;
    - task.detail informa o status (running, waiting, stopped, error);
    - task.listMessages traz a conversa: respostas da Manus e arquivos gerados.
    """

    def __init__(self, api_key, agent_profile, min_credits, force_skills, enable_skills):
        self.api_key = api_key
        self.agent_profile = agent_profile
        self.min_credits = min_credits
        # Skills pelo nome (ou ID), como aparecem na conta da Manus desta chave.
        self.force_names = force_skills
        self.enable_names = enable_skills
        self._skills = None  # cache de skill.list
        self.skills_used = []  # nomes das skills mandadas na última tarefa
        self.skills_missing = []  # configuradas que não existem nesta conta
        self.balance = None  # último saldo consultado
        self.rejected = False  # a Manus recusou a chave (inválida ou sem permissão)
        self.next_refresh = 0  # quando os créditos renovam (segundos desde 1970), se a Manus informou

    def _request(self, method, path, payload=None, params=None):
        url = BASE_URL + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {AUTH_HEADER: self.api_key, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        attempts = 4 if method == "GET" else 1  # só a leitura pode ser repetida sem risco
        for attempt in range(1, attempts + 1):
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                return self._send(req, path)
            except ManusTransient as e:
                if attempt == attempts:
                    raise
                e.pause(attempt)

    @staticmethod
    def _send(req, path):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                res = json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            error = _error(e.code, path, e.read().decode(errors="replace"))
            if isinstance(error, ManusTransient):
                error.headers = e.headers
            raise error
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise ManusTransient(f"sem resposta em {path}: {e or type(e).__name__}")
        if isinstance(res, dict) and res.get("ok") is False:
            raise _error(0, path, json.dumps(res))
        return res

    def available_credits(self):
        """Saldo de créditos da chave, ou None se não der para consultar."""
        try:
            res = self._request("GET", "/v2/usage.availableCredits")
        except KeyRejected:
            self.rejected = True
            return 0
        except CreditsExhausted:
            return 0
        except ManusError:
            return None
        try:
            self.next_refresh = int(res.get("next_refresh_time") or 0)
        except (TypeError, ValueError):
            self.next_refresh = 0
        total = res.get("total_credits")
        self.balance = total if isinstance(total, int) else None
        return self.balance

    def check_credits(self):
        """Levanta CreditsExhausted se o saldo é conhecido e não paga uma tarefa. Chame antes de clonar."""
        credits = self.available_credits()
        if self.rejected:
            raise KeyRejected("a Manus recusou esta chave; confira se ela ainda existe na sua conta")
        if credits is not None and credits < self.min_credits:
            raise CreditsExhausted(f"saldo de {credits} créditos (mínimo {self.min_credits})")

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

    def _account_skills(self):
        """Skills da conta, lidas uma vez por execução. None se não deu para ler: a tarefa segue sem elas."""
        if self._skills is None and (self.force_names or self.enable_names):
            try:
                self._skills = self.list_skills()
            except ManusError as e:
                log(f"Skills: não consegui listar as skills desta chave: {e}")
                return None
        return self._skills or []

    def resolve_skills(self, account_skills):
        """Converte os nomes configurados em IDs desta conta: (force_ids, enable_ids, nomes).

        Skills que a conta não tem são ignoradas."""
        index = {}
        for sk in account_skills or []:
            sid = next((str(sk[k]) for k in ("id", "skill_id", "uid") if sk.get(k)), None)
            if not sid:
                continue
            index[_norm(sid)] = (sid, sid)
            for k in ("name", "title", "slug", "display_name"):
                if sk.get(k):
                    index.setdefault(_norm(sk[k]), (sid, str(sk[k])))
        force, enable, used = [], [], []
        self.skills_missing = []
        for names, out in ((self.force_names, force), (self.enable_names, enable)):
            for n in names:
                hit = index.get(_norm(n))
                if hit and hit[0] not in force + enable:
                    out.append(hit[0])
                    used.append(hit[1])
                elif not hit and account_skills is not None:
                    self.skills_missing.append(n)
        return force, enable, used

    def create_task(self, prompt, attachments=None, title=None, connectors=False):
        """Cria a tarefa e devolve o ID. CreditsExhausted = tente outra chave; ManusError = o ciclo falhou.

        connectors: deixa a tarefa usar os conectores (e-mail, agenda...) ligados na conta da Manus."""
        content = [{"type": "text", "text": prompt}] + list(attachments or [])
        force, enable, self.skills_used = self.resolve_skills(self._account_skills())
        skills = {k: v for k, v in (("force_skills", force), ("enable_skills", enable)) if v}
        try:
            res = self._create(content, skills, title, connectors)
        except (CreditsExhausted, ManusTransient):
            raise
        except ManusError as e:
            # Se a Manus recusar as skills, tenta de novo sem elas.
            if not skills:
                raise
            log(f"Skills: tarefa recusada com skills ({e}); tentando sem skills")
            self.skills_used = []
            res = self._create(content, {}, title, connectors)
        task_id = res.get("task_id")
        if not task_id:
            raise ManusError(f"Resposta inesperada ao criar tarefa: {res}")
        return task_id

    def _create(self, content, skills, title, connectors):
        payload = {
            "message": {"content": content, **skills},
            "agent_profile": self.agent_profile,
            "interactive_mode": False,
            "hide_in_task_list": False,
            "locale": "pt-BR",
        }
        if title:
            payload["title"] = title
        if not connectors:
            payload["clear_connectors"] = True
        started = time.time()
        for attempt in range(1, 5):
            try:
                return self._request("POST", "/v2/task.create", payload)
            except ManusTransient as e:
                if attempt == 4:
                    raise
                e.pause(attempt)
                # Sem resposta, a tarefa pode ter sido criada mesmo assim: procura antes de criar (e pagar) outra.
                if not e.args[0].startswith("HTTP 429"):
                    if not title:
                        raise
                    found = self.find_task(title, started - 120)  # folga para relógios diferentes
                    if found:
                        log(f"Manus: a tarefa {found} já tinha sido criada; seguindo com ela")
                        return {"task_id": found}

    def find_task(self, title, since):
        """ID da tarefa com este título criada desde `since` (segundos), ou None."""
        tasks = self._request("GET", "/v2/task.list", params={"limit": 100}).get("data") or []
        return next((t.get("id") for t in tasks if isinstance(t, dict) and t.get("title") == title
                     and int(t.get("created_at") or 0) >= since), None)

    def send_message(self, task_id, text):
        """Continua uma tarefa que já terminou (por exemplo, para corrigir a entrega)."""
        for attempt in range(1, 5):
            try:
                self._request("POST", "/v2/task.sendMessage", {"task_id": task_id, "message": {"content": text}})
                return
            except ManusTransient as e:
                if attempt == 4:
                    raise
                e.pause(attempt)
                # Sem resposta, a mensagem pode ter chegado: mandar de novo faria (e cobraria) o trabalho duas vezes.
                sent = [str((m.get("user_message") or {}).get("content")) for m in self.list_messages(task_id)
                        if m.get("type") == "user_message"]
                if sent and " ".join(sent[-1].split())[:200] == " ".join(text.split())[:200]:
                    return

    def stop_task(self, task_id):
        """Para a tarefa, para ela não seguir gastando créditos. Uma falha aqui não atrapalha o ciclo."""
        try:
            self._request("POST", "/v2/task.stop", {"task_id": task_id})
        except ManusError as e:
            log(f"Manus: não consegui parar a tarefa {task_id}: {e}")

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

    def wait(self, task_id, timeout_s=3600, run_until=None, followup=False):
        """Espera a tarefa terminar e devolve o detalhe com as mensagens em "messages".

        A tarefa já está paga: falha passageira na consulta nunca a cancela. Depois de timeout_s (contado
        da criação) ou se a Manus ficar esperando uma resposta, a tarefa é parada e vale o que ela já
        entregou. Se a execução tiver de acabar antes (run_until), levanta TaskPending.
        followup: a tarefa foi retomada com send_message, então só vale depois de uma resposta nova."""
        start = beat = time.time()
        created = start
        stopped_at = waiting_since = last_error = None
        while True:
            now = time.time()
            if run_until and now >= run_until:
                raise TaskPending(f"a tarefa {task_id} continua rodando na Manus")
            try:
                task = self.get_task(task_id)
                created = start if followup else task.get("created_at") or created
                status = (task.get("status") or "").lower()
                waiting_since = (waiting_since or now) if status == "waiting" else None
                stopped_at = (stopped_at or now) if status == "stopped" else None
                if status == "stopped":
                    # Com trabalhos em segundo plano, a tarefa pode voltar a rodar: espera até 10 min.
                    if not task.get("has_running_background_jobs") or now - stopped_at > 600:
                        task["messages"] = self.list_messages(task_id)
                        if not followup or _answered(task["messages"]) or now - start > 15 * POLL_S:
                            return task
                elif status in ("error", "deleted"):
                    task["messages"] = self.list_messages(task_id)
                    errors = [(m.get("error_message") or {}).get("content", "") for m in task["messages"]
                              if m.get("type") == "error_message"]
                    err = " | ".join(e for e in errors if e)[:500]
                    if _looks_like_no_credits(err):
                        raise CreditsExhausted(f"Tarefa {task_id} parou por créditos: {err}")
                    if followup and not _answered(task["messages"]) and now - start < 15 * POLL_S:
                        time.sleep(POLL_S)  # o pedido para continuar ainda não chegou ao status
                        continue
                    kind = TaskFailed if status == "error" else TaskDeleted
                    raise kind(f"Tarefa {task_id} terminou com status {status}: {err}")
                late = now - created > timeout_s
                if late or (waiting_since and now - waiting_since > 6 * POLL_S):
                    log(f"Manus: parando a tarefa {task_id}: "
                          + ("passou do tempo" if late else "ela ficou esperando uma resposta"))
                    self.stop_task(task_id)
                    task["messages"] = self.list_messages(task_id)
                    task["parada_pelo_agente"] = True
                    return task
                last_error = None
                if now - beat > 300:
                    beat = now
                    log(f"Manus: a tarefa segue rodando há {int(now - created) // 60} min")
            except ManusTransient as e:
                if last_error is None:
                    log(f"Manus: consulta falhou, a tarefa segue rodando; tentando de novo ({e})")
                last_error = e
                if now - created > timeout_s + 1800:
                    raise ManusError(f"Tempo esgotado esperando a tarefa {task_id}: {e}")
            except CreditsExhausted:
                raise
            except ManusError as e:
                # Logo depois de criada, a tarefa às vezes ainda não aparece (404). Espera e tenta de novo.
                if "HTTP 404" not in str(e) or time.time() - start > 300:
                    raise
            time.sleep(POLL_S)


def _answered(messages):
    """Há resposta da Manus depois da última mensagem do agente?"""
    kinds = [m.get("type") for m in messages if m.get("type") in ("user_message", "assistant_message")]
    return bool(kinds) and kinds[-1] == "assistant_message"


def stopped_by_user(task):
    """O dono parou a tarefa no site ou no app da Manus?"""
    if task.get("parada_pelo_agente"):
        return False
    kinds = [m.get("type") for m in task.get("messages") or [] if m.get("type") != "status_update"]
    return bool(kinds) and kinds[-1] == "user_stop"


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def credits_used(task):
    """Créditos gastos pela tarefa (campo credit_usage do task.detail), se vier um número."""
    used = task.get("credit_usage")
    return used if isinstance(used, (int, float)) and not isinstance(used, bool) else None


def file_attachment(filename, raw_bytes, mime="text/plain"):
    """Arquivo anexado à mensagem (ContentPart do tipo "file" da API v2)."""
    b64 = base64.b64encode(raw_bytes).decode()
    return {"type": "file", "filename": filename, "mime_type": mime,
            "file_data": f"data:{mime};base64,{b64}"}


def extract_outputs(task):
    """Retorna (textos, [(nome, url)]) das respostas da Manus (assistant_message) numa tarefa de wait()."""
    texts, files = [], []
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


def download(url, attempts=4):
    """Baixa um arquivo entregue pela Manus, tentando de novo em falha passageira."""
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=120) as resp:
                return resp.read()
        except (OSError, http.client.HTTPException) as e:
            status = getattr(e, "code", 500)
            if attempt == attempts or (status < 500 and status != 429):
                raise
            time.sleep(retry_wait(getattr(e, "headers", None), attempt))
