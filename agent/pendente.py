"""A tarefa já paga: anotada em state["pendente"] ao ser criada e só esquecida depois de entregue.

Vale para os dois modos. Se a execução morrer, a próxima busca o resultado. Se a entrega não servir, a Manus
ganha uma chance de corrigir na mesma tarefa, que custa bem menos que um ciclo novo."""
import os
import re
import time

import history
from manus import CreditsExhausted, ManusError, TaskPending, download, extract_outputs
from registro import clean, log
from settings import ROOT

MAX_TRIES = 3  # quantas vezes tentar entregar no GitHub o resultado de uma mesma tarefa
OUT = ROOT / "saida"  # o workflow guarda esta pasta como arquivo da execução


class Refused(Exception):
    """A entrega não serve. result: o motivo curto; detail: a explicação para a Manus; rec: o registro até aqui."""

    def __init__(self, result, detail, rec, patch=None):
        super().__init__(result)
        self.result, self.detail, self.rec, self.patch = result, detail, rec, patch


def already_created(client, state, title):
    """A tarefa deste ciclo, se uma execução anterior a criou e morreu antes de salvar o histórico."""
    try:
        found = client.find_task(title, time.time() - 48 * 3600)
    except ManusError as e:
        log(f"Aviso: não consegui listar as tarefas da Manus: {e}")
        return None
    if not found or any(r.get("task") == found for r in state.get("runs", [])):
        return None
    log(f"A tarefa {found} deste ciclo já existia na Manus; seguindo com ela, sem pagar outra.")
    return found


def note(state, client, repo, task_id, base, private, **extra):
    """Anota a tarefa. A partir daqui ela está paga e a próxima execução sabe retomá-la."""
    used = list(client.skills_used)
    log(f"  skills: {', '.join(used)}" if used else "  skills: nenhuma (só as padrão da conta)")
    state["pendente"] = {"repo": repo, **extra, "task": task_id, "base": base, "privado": bool(private),
                         "skills": used, "inicio": int(time.time()), "tentativas": 0}
    history.save(state)


def finish(repo_cfg, client, github, state, deadline, deliver, fix_request=None):
    """Espera a tarefa e a entrega com deliver(). Devolve o registro, ou None se ela fica para a próxima execução."""
    pending = state["pendente"]
    rec = {k: pending[k] for k in ("repo", "cycle", "task") if k in pending}
    if pending.get("skills"):
        rec["skills"] = pending["skills"]
    timeout = int(repo_cfg["task_timeout_minutes"]) * 60
    task = {"messages": []}
    while True:
        try:
            task = client.wait(pending["task"], timeout, deadline, followup=bool(pending.get("correcao")))
            spent = _credits_used(task)
            if spent is not None:
                rec["credits"] = spent
            rec.update(deliver(repo_cfg, pending, task, github, state))
            if pending.get("correcao"):
                rec["corrigido"] = pending["correcao"]
        except TaskPending as e:
            log(f"Tempo desta execução acabou: {e}. A próxima execução busca o resultado.")
            return None
        except Refused as e:
            log(f"Entrega recusada ({e.result}): {e.detail[-1500:]}")
            if fix_request and repo_cfg["second_chance"] and _ask_fix(client, state, pending, e, fix_request(state, pending)):
                continue
            rec.update(e.rec, result=e.result)
            rec.setdefault("next_ideas", []).insert(0, f"\"{rec.get('title')}\" não entrou ({e.result}); "
                                                       "se voltar ao tema, tente outra abordagem")
            if e.patch:
                _keep(pending, "recusado.patch", e.patch.encode("utf-8", errors="surrogateescape"))
        except (CreditsExhausted, ManusError) as e:
            rec["result"] = f"erro manus: {str(e)[:300]}"
        except Exception as e:  # noqa: BLE001
            # O resultado já está pago e continua guardado na Manus: vale tentar entregar de novo.
            pending["tentativas"] += 1
            if pending["tentativas"] < MAX_TRIES:
                history.save(state)
                log(f"Não consegui entregar a tarefa {pending['task']} ({e}); tentando de novo.")
                continue
            rec["result"] = f"erro: {str(e)[:300]}"
            _keep_answer(pending, task)
        if "credits" in rec:
            log(f"  créditos gastos: {rec['credits']}")
        state.pop("pendente", None)
        return rec


def _ask_fix(client, state, pending, refused, text):
    """Pede a correção na mesma tarefa, uma vez só. Devolve True se a Manus voltou a trabalhar."""
    if pending.get("correcao"):
        return False
    if client.available_credits() == 0:
        log("Sem créditos para pedir a correção.")
        return False
    pending["correcao"] = refused.result
    history.save(state)
    try:
        client.send_message(pending["task"], clean(text.format(result=refused.result, detail=refused.detail[-2500:])))
    except ManusError as e:
        log(f"Não consegui pedir a correção: {e}")
        return False
    log("Pedi a correção na mesma tarefa; esperando.")
    return True


def _keep(pending, name, data):
    """Guarda uma entrega paga que não entrou, para dar para aproveitar à mão."""
    if pending.get("privado"):
        return  # os arquivos da execução são públicos: código de repositório privado não vai para lá
    OUT.mkdir(exist_ok=True)
    prefix = f"ciclo-{pending['cycle']}" if "cycle" in pending else pending["task"]
    name = f"{prefix}-{re.sub(r'[^A-Za-z0-9._-]', '_', name)[-80:]}"
    (OUT / name).write_bytes(clean(data.decode("utf-8", errors="surrogateescape"))
                             .encode("utf-8", errors="surrogateescape"))
    log(f"Guardei a entrega em saida/{name}"
        + (" (veja em Artifacts, no fim da página da execução)." if os.environ.get("GITHUB_ACTIONS") else "."))


def _keep_answer(pending, task):
    """Quando o erro é daqui e não da entrega, guarda a resposta inteira."""
    try:
        texts, files = extract_outputs(task)
        if texts:
            _keep(pending, "resposta.md", texts[-1].encode("utf-8", errors="replace"))
        for name, url in files[-5:]:
            _keep(pending, name, download(url))
    except Exception as e:  # noqa: BLE001
        log("Não consegui guardar a entrega:", e)


def _credits_used(task):
    """Créditos gastos pela tarefa (campo credit_usage do task.detail), se vier um número."""
    cu = task.get("credit_usage")
    if isinstance(cu, (int, float)):
        return cu
    if isinstance(cu, dict):
        for k in ("total", "total_credits", "credits", "used", "amount"):
            if isinstance(cu.get(k), (int, float)):
                return cu[k]
    return None


def collect(repos, clients, github, state, deadline, modes):
    """Busca o resultado de uma tarefa que a execução anterior deixou rodando. Ela já está paga, então vale
    mesmo sem créditos. Devolve False se ela ainda não terminou.

    modes: função que recebe o repositório e devolve (deliver, fix_request, record) do modo dele."""
    pending = state.get("pendente")
    if not pending:
        return True
    repo_cfg = next((r for r in repos if r["repo"] == pending["repo"]), None)
    if repo_cfg is None or ("cycle" in pending) != (repo_cfg.get("mode") == "continuous"):
        log(f"A tarefa {pending['task']} era de {pending['repo']}, que mudou no config.json; ignorando.")
        state.pop("pendente")
        history.save(state)
        return True
    log(f"Retomando a tarefa {pending['task']} de {pending['repo']}.")
    deliver, fix_request, record = modes(repo_cfg)
    rec = finish(repo_cfg, _owner_of(pending["task"], clients), github, state, deadline, deliver, fix_request)
    if rec is None:
        return False
    record(state, repo_cfg, rec)
    return True


def _owner_of(task_id, clients):
    """A chave que enxerga a tarefa (cada conta só vê as suas)."""
    for client in clients[:-1]:
        try:
            client.get_task(task_id)
            return client
        except ManusError:
            continue
    return clients[-1]
