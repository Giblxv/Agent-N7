"""O que o dono lê: state/PAINEL.md, sempre com a situação atual, e o resumo na página de cada execução."""
import datetime as dt
import os

import history
import settings
from registro import BRASILIA, clean, log, step_summary, when
from resposta import quiet
from settings import ROOT

PANEL_PATH = ROOT / "state" / "PAINEL.md"
MESSAGE_PATH = ROOT / ".mensagem"  # o commit que salva o histórico usa esta linha
RESULTS = {"commit": "✅ entrou no PR", "pr aberto": "✅ PR aberto", "sem mudanças": "➖ sem mudanças",
           "desfeito por você": "↩️ desfeito por você", "parada por você": "⏹️ parada por você",
           "apagada por você": "🗑️ apagada por você"}


def _cell(text, limit=90):
    return " ".join(str(text or "").split()).replace("|", "/").replace("<", "‹")[:limit]


def _result(run):
    text = str(run.get("result") or "?")
    if text in RESULTS:
        return RESULTS[text] + (" (depois de corrigido)" if run.get("corrigido") else "")
    return "❌ " + _cell(text.split(":")[0] if text.startswith("erro") else text, 60)


def _day(run):
    moment = history.run_time(run)
    return f"{moment.astimezone(BRASILIA):%d/%m %H:%M}" if moment else "?"


def situation(state, cfg, repo=None):
    """O que o agente está fazendo. Com repo, do ponto de vista de quem pergunta no PR daquele repositório."""
    if cfg.get("pausado"):
        return '⏸️ Pausado por você (`"pausado": true` no config.json). Para voltar, troque para `false`.'
    names = [repo] if repo else [r["repo"] for r in settings.repos(cfg)] if cfg.get("repos") else []
    if names and set(names) <= set(state.get("pausados", [])):
        return '⏸️ Pausado pelo seu comentário no PR. Para voltar, comente "agente: continuar".'
    if state.get("pendente"):
        started = dt.datetime.fromtimestamp(state["pendente"].get("inicio") or 0, dt.timezone.utc)
        return f"⏳ Tarefa em andamento na Manus desde {when(started)}. A próxima execução busca o resultado."
    until = history.paused_until(state)
    if until:
        reason = state.get("motivo_pausa") or "sem créditos"
        last = max((m for m in map(history.run_time, state.get("runs", [])) if m), default=None)
        since = history.parse(state.get("parado_desde")) or last
        text = f"💤 Em pausa até {when(until)}: {reason}" + (f", desde {when(since)}." if since else ".")
        if reason == "sem créditos" and last and dt.datetime.now(dt.timezone.utc) - last > dt.timedelta(days=2):
            text += (" A renovação diária não trouxe créditos: a conta grátis da Manus tem um teto por mês, que zera no "
                     "dia 1. O agente confere o saldo sozinho e volta assim que houver créditos.")
        return text
    until = history.wait_until(state)
    if until:
        return f"🔌 Esperando até {when(until)}: algum serviço está fora do ar ou recusando o agente."
    return "🟢 Trabalhando."


def _credits(runs, now):
    """Créditos gastos hoje e neste mês. O teto da conta grátis da Manus é por mês (horário de Greenwich)."""
    today = month = 0
    for r in runs:
        moment, spent = history.run_time(r), r.get("credits")
        if not moment or not isinstance(spent, (int, float)):
            continue
        if moment.astimezone(BRASILIA).date() == now.astimezone(BRASILIA).date():
            today += spent
        if (moment.year, moment.month) == (now.year, now.month):
            month += spent
    return f"**Créditos gastos:** {today:.0f} hoje, {month:.0f} neste mês." if month else ""


def _warnings(state):
    notes = state.get("avisos") or {}
    if not notes:
        return []
    return ["", "## ⚠️ Precisa de você", "", *(f"- {_cell(n.get('texto'), 500)}" for n in notes.values())]


def check_token(state, github):
    """Avisa quando o token do GitHub está para vencer. O dono precisa de tempo para trocar."""
    if not github.expires:
        return
    left = (github.expires - dt.datetime.now(dt.timezone.utc)).days
    if left < 10:
        history.warn(state, "token", f"O token do GitHub (segredo GH_PAT) vence em {when(github.expires)}. Crie outro "
                                     "em github.com/settings/personal-access-tokens e troque o segredo antes disso.")
    else:
        history.solved(state, "token")


def annotate(text):
    """Aviso em destaque no topo da página da execução, no GitHub Actions."""
    if os.environ.get("GITHUB_ACTIONS"):
        text = clean(text).replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        print(f"::error title=Precisa de você::{text}", flush=True)


def _details(run):
    parts = [run.get("linhas"), f"{run['minutos']} min" if run.get("minutos") else "",
             f"{run['credits']} créditos" if run.get("credits") else ""]
    return ", ".join(p for p in parts if p)


def _week(runs, now):
    """Uma linha por dia com trabalho nos últimos 7 dias. Vazio se não houve nenhum."""
    days = {}
    for r in runs:
        moment = history.run_time(r)
        if moment and now - moment < dt.timedelta(days=7):
            day = days.setdefault(f"{moment.astimezone(BRASILIA):%d/%m}", [0, 0, 0])
            day[0] += 1
            day[1] += r.get("result") in history.DONE
            day[2] += r.get("credits") or 0
    if not days:
        return []
    return ["", "| Dia | Tarefas | Entraram | Créditos |", "|---|---|---|---|",
            *(f"| {d} | {n} | {ok} | {spent:.0f} |" for d, (n, ok, spent) in reversed(days.items()))]


def _table(runs):
    rows = ["| Quando | Ciclo | O que foi feito | Resultado | Detalhes |", "|---|---|---|---|---|"]
    for r in reversed(runs):
        name = _cell(r.get("title")) or _cell(r.get("repo"))
        if str(r.get("pr") or "").startswith("https://github.com/"):
            name = f"[{name.replace('[', '(').replace(']', ')')}]({r['pr']})"
        rows.append(f"| {_day(r)} | {r.get('cycle') or ''} | {name} | {_result(r)} | {_details(r)} |")
    return "\n".join(rows)


def render(state, cfg):
    runs = state.get("runs", [])
    now = dt.datetime.now(dt.timezone.utc)
    spent_line = _credits(runs, now)
    lines = ["# Painel do Agente N7", "", situation(state, cfg), *_warnings(state), "",
             *([spent_line, ""] if spent_line else []),
             "_Atualizado pelo próprio agente a cada execução. Horários de Brasília._"]
    for repo in dict.fromkeys(r.get("repo") for r in runs):
        mine = [r for r in runs if r.get("repo") == repo]
        good = sum(r.get("result") in history.DONE for r in mine)
        spent = [r["credits"] for r in mine if isinstance(r.get("credits"), (int, float))]
        lines += ["", f"## {repo}", "", f"- **Aproveitamento:** {good} de {len(mine)} tarefas recentes viraram código."]
        if repo in state.get("pausados", []):
            lines.append('- **Pausado** pelo seu comentário no PR. Para voltar, comente "agente: continuar".')
        total = state.get("cycles", {}).get(repo)
        if total:
            lines.append(f"- **Ciclos desde o começo:** {total}.")
        if spent:
            average = sum(spent) / len(spent)
            balance = state.get("saldo")
            left = f" O saldo é de {balance}, para mais ou menos {balance / average:.0f} ciclos." \
                if balance and average and balance >= average else ""
            lines.append(f"- **Custo médio:** {average:.0f} créditos por tarefa.{left}")
        broken = (state.get("ci", {}).get(repo) or {}).get("quebrado")
        if broken:
            lines.append(f"- **CI do PR:** ❌ quebrado ({_cell(', '.join(broken))}). O próximo ciclo conserta.")
        pr = next((r["pr"] for r in reversed(mine) if r.get("pr")), None)
        if pr:
            inside = [r for r in mine if r.get("pr") == pr and r.get("result") == "commit"]
            first = history.run_time(inside[0]) if inside else None
            days = (now - first).days if first else 0
            known = state.get("prs", {}).get(repo) or {}
            status = known.get("situacao", "aberto") if known.get("url") == pr else "aberto"
            lines.append(f"- **Pull request mais recente:** {pr}"
                         + (f", com {len(inside)} ciclos" if len(inside) > 1 else "")
                         + (f", {status}" if status != "aberto" else f", aberto há {days} dias" if days > 1 else "")
                         + "."
                         + (" Já está grande: quanto mais cresce, mais difícil de revisar e mais fácil de dar conflito. "
                            "Vale revisar e fazer o merge." if len(inside) >= 50 and status == "aberto" else ""))
        queue = state.get("na_fila", {}).get(repo) or {}
        if queue:
            lines.append("- **Seus pedidos na fila:** " + "; ".join(f"«{_cell(t, 100)}»" for t in queue.values()) + ".")
        lines += [*_week(mine, now), "", _table(mine[-15:])]
    missing = state.get("skills_faltando")
    if missing:
        lines += ["", f"_{len(missing)} habilidades configuradas não estão na sua conta da Manus: "
                      f"{_cell(', '.join(missing), 600)}. O agente funciona sem elas; o README mostra como importar._"]
    return clean("\n".join(lines) + "\n")


def commit_message(state, new, cfg):
    """Uma linha dizendo o que mudou, para a lista de commits do histórico."""
    if new:
        last = new[-1]
        name = f"ciclo {last['cycle']}" if last.get("cycle") else str(last.get("repo"))
        more = f" (e mais {len(new) - 1})" if len(new) > 1 else ""
        return f"Histórico: {name}, {_result(last)[2:].strip()}{more}: {_cell(last.get('title'), 80)}".strip(": ")
    return f"Histórico: {situation(state, cfg)[2:].strip()}"


def publish(state, cfg, started):
    """Grava o painel e, no GitHub Actions, o resumo desta execução. Uma falha aqui não derruba o agente."""
    try:
        history.save(state)
        PANEL_PATH.write_text(render(state, cfg), encoding="utf-8")
        for note in (state.get("avisos") or {}).values():
            annotate(note.get("texto") or "")
        new = [r for r in state["runs"] if (history.run_time(r) or started) >= started and r.get("date")]
        MESSAGE_PATH.write_text(quiet(clean(commit_message(state, new, cfg)))[:200] + "\n", encoding="utf-8")
        step_summary("\n".join([f"## {situation(state, cfg)}", *_warnings(state), "",
                                _table(new) if new else "Nenhuma tarefa terminou nesta execução."]))
    except Exception as e:  # noqa: BLE001
        log("Aviso: não consegui gravar o painel:", e)
