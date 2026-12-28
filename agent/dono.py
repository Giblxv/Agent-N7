"""O que o dono diz ao agente pelo Pull Request: pedidos em comentários e melhorias recusadas."""
import datetime as dt
import re

from registro import log

REQUEST = re.compile(r"^\s*(?:/|@)?agente\b\s*[:,\-]?\s*(.+)", re.I | re.S)
UNDO = re.compile(r"(?:desfazer|desfa[çc]a|reverter|reverta|tirar|tire)\s+(?:o\s+)?(?:ciclo\s+)?#?(\d+)[.!]*", re.I)
MAX_TRIES = 2


def _messages(repo, github, number):
    """Comentários do dono do repositório que começam com "agente", do mais antigo ao mais novo: (id, texto).

    Os de outras pessoas não contam."""
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
    found = []
    for page in range(1, 11):
        comments = github.api("GET", f"/repos/{repo}/issues/{number}/comments"
                                     f"?per_page=100&page={page}&since={since:%Y-%m-%dT%H:%M:%SZ}")
        for c in comments:
            m = REQUEST.match(str(c.get("body") or ""))
            if m and c.get("author_association") == "OWNER":
                found.append((str(c["id"]), " ".join(m.group(1).split())[:1200]))
        if len(comments) < 100:
            break
    return found


def _command(text):
    """"pausar", "continuar" ou None se for um pedido de trabalho."""
    word = text.strip(" .!").casefold()
    if word in ("pausar", "pause", "pausa", "parar", "pare"):
        return "pausar"
    return "continuar" if word in ("continuar", "continue", "continua", "voltar", "volte") else None


def _last_pr_number(repo, state):
    """O PR mais recente do agente, aberto ou não: é nele que o dono comenta. None se ainda não houve um."""
    url = next((str(r["pr"]) for r in reversed(state["runs"]) if r.get("repo") == repo and r.get("pr")), "")
    number = url.rsplit("/", 1)[-1]
    return int(number) if number.isdigit() else None


def _pending_messages(repo, github, number, state):
    done = state.get("pedidos", {}).get(repo, {})
    try:
        return [(i, text) for i, text in _messages(repo, github, number) if done.get(i, 0) < MAX_TRIES] if number else []
    except Exception as e:  # noqa: BLE001
        log("Aviso: não consegui ler os comentários do PR:", e)
        return []


def next_request(repo, github, pr, state):
    """O pedido mais antigo ainda não atendido: (id, texto), ou None."""
    number = pr["number"] if pr else _last_pr_number(repo, state)
    return next((m for m in _pending_messages(repo, github, number, state)
                 if not _command(m[1]) and not UNDO.fullmatch(m[1])), None)


def undo_requests(repo, github, state):
    """Pedidos "agente: desfazer 12" ainda não atendidos: [(id, número do ciclo)]."""
    found = _pending_messages(repo, github, _last_pr_number(repo, state), state)
    return [(i, int(m.group(1))) for i, m in ((i, UNDO.fullmatch(text)) for i, text in found) if m]


def paused(repo, github, state):
    """O último comando do dono no PR mais recente foi "agente: pausar"? A resposta fica no histórico."""
    number = _last_pr_number(repo, state)
    if not number:
        return False
    try:
        orders = [c for c in (_command(text) for _, text in _messages(repo, github, number)) if c]
    except Exception as e:  # noqa: BLE001
        log("Aviso: não consegui ler os comentários do PR:", e)
        return bool(state.get("pausado_pelo_dono"))
    if orders and orders[-1] == "pausar":
        state["pausado_pelo_dono"] = True
    elif orders:
        state.pop("pausado_pelo_dono", None)
    return bool(state.get("pausado_pelo_dono"))  # sem comando recente, continua como estava


def attended(state, repo, request_id, ok):
    """Conta a tentativa. Um pedido que não deu certo é tentado mais uma vez. Devolve True na desistência."""
    done = state.setdefault("pedidos", {}).setdefault(repo, {})
    done[request_id] = MAX_TRIES if ok else done.get(request_id, 0) + 1
    return not ok and done[request_id] >= MAX_TRIES


def tell(repo, github, state, text):
    """Responde ao dono no PR."""
    try:
        github.comment(repo, _last_pr_number(repo, state),
                       f"{text}\n\n---\n_Gerado automaticamente pelo Agente N7._")
    except Exception as e:  # noqa: BLE001
        log("Não consegui responder ao pedido no PR:", e)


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
