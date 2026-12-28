"""O que o dono diz ao agente pelo Pull Request: pedidos em comentários e melhorias recusadas."""
import datetime as dt
import re

from registro import log

REQUEST = re.compile(r"^\s*(?:/|@)?agente\b\s*[:,\-]?\s*(.+)", re.I | re.S)
MAX_TRIES = 2


def next_request(repo, github, pr, state):
    """O pedido mais antigo ainda não atendido: (id, texto), ou None.

    Só vale comentário do dono do repositório que comece com "agente". Os outros são de terceiros."""
    if not pr:
        return None
    done = state.get("pedidos", {}).get(repo, {})
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
    try:
        for page in range(1, 11):
            comments = github.api("GET", f"/repos/{repo}/issues/{pr['number']}/comments"
                                         f"?per_page=100&page={page}&since={since:%Y-%m-%dT%H:%M:%SZ}")
            for c in comments:
                m = REQUEST.match(str(c.get("body") or ""))
                if m and c.get("author_association") == "OWNER" and done.get(str(c.get("id")), 0) < MAX_TRIES:
                    return str(c["id"]), " ".join(m.group(1).split())[:1200]
            if len(comments) < 100:
                break
    except Exception as e:  # noqa: BLE001
        log("Aviso: não consegui ler os comentários do PR:", e)
    return None


def attended(state, repo, request_id, ok):
    """Conta a tentativa. Um pedido que não deu certo é tentado mais uma vez."""
    done = state.setdefault("pedidos", {}).setdefault(repo, {})
    done[request_id] = MAX_TRIES if ok else done.get(request_id, 0) + 1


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
