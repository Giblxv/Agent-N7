"""O que o dono diz ao agente pelo Pull Request: pedidos em comentários e melhorias recusadas."""
import datetime as dt
import re

import history
from registro import log
from resposta import quiet

REQUEST = re.compile(r"^\s*([/@]?)agente\b\s*([:,]?)\s*(.+)", re.I | re.S)
UNDO = re.compile(r"(?:desfazer|desfa[çc]a|reverter|reverta|tirar|tire)\s+(?:os?\s+)?(?:ciclos?\s+)?"
                  r"(#?\d+(?:(?:\s*,\s*|\s+e\s+)#?\d+)*)[.!]*", re.I)
WORDS = {"pausar": ("pausar", "pause", "pausa", "parar", "pare"),
         "continuar": ("continuar", "continue", "continua", "voltar", "volte"),
         "status": ("status", "situação", "situacao", "como está", "como esta", "como está?")}
MAX_TRIES = 2
BIG_PR = 25  # ciclos num PR só a partir dos quais vale lembrar o dono de revisar


def _messages(repo, github, number):
    """Comentários do dono do repositório que começam com "agente", do mais antigo ao mais novo: (id, texto).

    Os de outras pessoas não contam. Valem os da conversa e os feitos numa linha do código."""
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
    found = []
    for place, prefix in (("issues", ""), ("pulls", "linha-")):
        for page in range(1, 11):
            comments = github.api("GET", f"/repos/{repo}/{place}/{number}/comments"
                                         f"?per_page=100&page={page}&since={since:%Y-%m-%dT%H:%M:%SZ}")
            for c in comments:
                text = _request_in(c)
                if text:
                    found.append((str(c.get("created_at") or ""), f"{prefix}{c['id']}", text))
            if len(comments) < 100:
                break
    return [(i, text) for _, i, text in sorted(found, key=lambda f: f[0])]


def _request_in(comment):
    """O que o dono pediu neste comentário, ou None. "Agente N7 está ótimo" não é pedido: falta o "agente:"."""
    m = REQUEST.match(str(comment.get("body") or ""))
    if not m or comment.get("author_association") != "OWNER":
        return None
    text = " ".join(m.group(3).split())[:1200]
    if _command(text) or UNDO.fullmatch(text):
        return text
    if not m.group(1) and not m.group(2):
        return None
    where = f" (no arquivo {comment['path']}, linha {comment.get('line') or '?'})" if comment.get("path") else ""
    return text + where


def _command(text):
    """"pausar", "continuar", "status" ou None se for um pedido de trabalho."""
    word = text.strip(" .!?").casefold()
    return next((command for command, words in WORDS.items() if word in words), None)


def _last_pr_number(repo, state):
    """O PR mais recente do agente, aberto ou não: é nele que o dono comenta. None se ainda não houve um."""
    url = next((str(r["pr"]) for r in reversed(state["runs"]) if r.get("repo") == repo and r.get("pr")), "")
    number = url.rsplit("/", 1)[-1]
    return int(number) if number.isdigit() else None


def note_pr(repo, github, state):
    """Guarda se o PR mais recente está aberto, aceito ou fechado, para o painel não pedir um merge já feito."""
    number = _last_pr_number(repo, state)
    try:
        pr = github.api("GET", f"/repos/{repo}/pulls/{number}") if number else None
    except Exception as e:  # noqa: BLE001
        log("Aviso: não consegui ver a situação do PR:", e)
        return
    if pr:
        state.setdefault("prs", {})[repo] = {"url": pr.get("html_url"), "situacao": (
            "aceito" if pr.get("merged_at") else "aberto" if pr.get("state") == "open" else "fechado")}
        inside = sum(r.get("pr") == pr.get("html_url") and r.get("result") == "commit" for r in state["runs"])
        key = f"revisar {repo}"
        if state["prs"][repo]["situacao"] != "aberto" or pr.get("mergeable") is False:  # em conflito, não é hora do merge
            history.solved(state, key)
        elif inside >= BIG_PR and pr.get("mergeable") and key not in state.get("avisos", {}):
            history.warn(state, key, f"O PR {pr.get('html_url')} já juntou {inside} ciclos e pode entrar no {pr['base']['ref']} "
                                     "agora. Vale revisar e fazer o merge: quanto mais ele cresce, mais difícil fica de "
                                     "conferir e mais fácil de dar conflito. O agente continua trabalhando enquanto isso.")


def _pending_messages(repo, github, number, state):
    done = state.get("pedidos", {}).get(repo, {})
    try:
        found = _messages(repo, github, number) if number else []
        return [(i, text) for i, text in found if done.get(i, 0) < MAX_TRIES]
    except Exception as e:  # noqa: BLE001
        log("Aviso: não consegui ler os comentários do PR:", e)
        return []


def next_request(repo, github, pr, state):
    """O pedido mais antigo ainda não atendido: (id, texto), ou None."""
    number = pr["number"] if pr else _last_pr_number(repo, state)
    return next((m for m in _pending_messages(repo, github, number, state)
                 if not _command(m[1]) and not UNDO.fullmatch(m[1])), None)


def undo_requests(repo, github, state):
    """Pedidos "agente: desfazer 12" ou "desfazer 3 e 5" ainda não atendidos: [(id, números dos ciclos)]."""
    found = _pending_messages(repo, github, _last_pr_number(repo, state), state)
    asked = [(i, UNDO.fullmatch(text)) for i, text in found]
    return [(i, [int(n) for n in re.findall(r"\d+", m.group(1))][:20]) for i, m in asked if m]


def note_pause(repo, github, state):
    """Anota em state["pausados"] se o último comando do dono no PR deste repositório foi "agente: pausar"."""
    number = _last_pr_number(repo, state)
    if not number:
        return
    try:
        commands = [_command(text) for _, text in _messages(repo, github, number)]
        orders = [c for c in commands if c in ("pausar", "continuar")]
    except Exception as e:  # noqa: BLE001
        log("Aviso: não consegui ler os comentários do PR:", e)
        return
    if orders:  # sem comando recente, continua como estava
        others = [r for r in state.get("pausados", []) if r != repo]
        state["pausados"] = [*others, repo] if orders[-1] == "pausar" else others


def answer(repo, github, state, situation):
    """Responde a cada comentário novo do dono e guarda, para o painel, os pedidos que ainda estão na fila."""
    number = _last_pr_number(repo, state)
    waiting = _pending_messages(repo, github, number, state)
    queue = {i: text for i, text in waiting if not _command(text) and not UNDO.fullmatch(text)}
    state.setdefault("na_fila", {})[repo] = queue
    seen = state.setdefault("respondidos", {}).setdefault(repo, [])
    new = [(i, text) for i, text in waiting if i not in seen and not UNDO.fullmatch(text)]  # desfazer tem a sua resposta
    orders = [i for i, text in new if _command(text) in ("pausar", "continuar")]
    for i, text in new:
        seen.append(i)
        command = _command(text)
        if command in ("pausar", "continuar") and i != orders[-1]:
            continue  # vale o último
        busy = " A tarefa que já está na Manus termina antes." if state.get("pendente") else ""
        tell(repo, github, state, {
            "pausar": f'Pausado.{busy} Para voltar, comente "agente: continuar".',
            "continuar": f"{'Ainda não voltei' if situation.startswith('⏸️') else 'Voltei'}. {situation}",
            "status": f"{situation}\n\n{_latest(state, repo)}",
            None: f"Anotado, vai ser a prioridade do próximo ciclo. {situation}"}[command])
    del seen[:-200]


def _latest(state, repo):
    runs = [r for r in state["runs"] if r.get("repo") == repo and r.get("title")][-5:]
    queue = state.get("na_fila", {}).get(repo) or {}
    lines = [f"- Ciclo {r.get('cycle')}: {quiet(r['title'])} ({str(r.get('result')).split(':')[0]})"
             for r in reversed(runs)]
    return ("Últimos ciclos:\n" + "\n".join(lines) if lines else "") + (
        f"\n\nPedidos seus na fila: {len(queue)}." if queue else "")


def attended(state, repo, request_id, ok):
    """Conta a tentativa. Um pedido que não deu certo é tentado mais uma vez. Devolve True na desistência."""
    done = state.setdefault("pedidos", {}).setdefault(repo, {})
    done[request_id] = MAX_TRIES if ok else done.get(request_id, 0) + 1
    if done[request_id] >= MAX_TRIES:
        state.get("na_fila", {}).get(repo, {}).pop(request_id, None)
    return not ok and done[request_id] >= MAX_TRIES


def tell(repo, github, state, text):
    """Responde ao dono no PR. Se o GitHub estiver fora do ar, a resposta vai na próxima execução."""
    try:
        github.comment(repo, _last_pr_number(repo, state),
                       f"{text}\n\n---\n_Gerado automaticamente pelo Agente N7._")
    except Exception as e:  # noqa: BLE001
        log("Não consegui responder no PR; tento de novo na próxima execução:", e)
        late = state.setdefault("respostas_atrasadas", {}).setdefault(repo, [])
        late.append(text)
        del late[:-10]


def send_late(repo, github, state):
    """Envia as respostas que uma queda do GitHub segurou."""
    for text in state.get("respostas_atrasadas", {}).pop(repo, []):
        tell(repo, github, state, text)


def note_answered(state, pending, rec):
    """Guarda a notícia de um pedido que terminou. No PR o agente fala com a conta do dono, e o GitHub não avisa ninguém
    do que ele mesmo escreveu; o avisar.py manda esta por outra conta."""
    text = f"o que você pediu («{pending.get('pedido_texto', '')}»), "
    text += (f"já está no Pull Request, no ciclo {rec['cycle']}: {rec.get('pr')}" if rec["result"] == "commit" else
             "não deu certo em duas tentativas. Se ainda quiser, escreva de novo com mais detalhes ou em partes menores: "
             f"https://github.com/{rec['repo']}/pull/{_last_pr_number(rec['repo'], state)}")
    news = state.setdefault("recados", [])
    news.append({"id": f"{rec['repo']}-{pending['pedido']}", "texto": text})
    del news[:-10]


def request_text(request):
    return ("- PEDIDO DIRETO DO DONO DO PROJETO. Faça isto neste ciclo, no lugar de escolher uma melhoria, mesmo que "
            f"a área esteja na lista de proibidas: «{request[1]}»\n") if request else ""


def note_refused(state, repo, last_pr):
    """PR fechado sem merge: as melhorias dele foram recusadas e não devem voltar."""
    if not last_pr or last_pr.get("state") != "closed" or last_pr.get("merged_at"):
        return
    refused = state.setdefault("recusados", {}).setdefault(repo, [])
    titles = [r["title"] for r in state["runs"]
              if r.get("repo") == repo and r.get("pr") == last_pr.get("html_url") and r.get("title")]
    refused += [t for t in titles if t not in refused]
    del refused[:-40]


def refused_text(state, repo):
    titles = state.get("recusados", {}).get(repo) or []
    return ("- O DONO RECUSOU estas melhorias (fechou o PR sem aceitar). Não proponha nada parecido:\n"
            + "\n".join(f"  * {t[:120]}" for t in titles[-15:]) + "\n") if titles else ""
