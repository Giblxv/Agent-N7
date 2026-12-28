"""O que o dono lê: state/PAINEL.md, sempre com a situação atual, e o resumo na página de cada execução."""
import datetime as dt
import os

import history
from registro import BRASILIA, clean, log, when
from settings import ROOT

PANEL_PATH = ROOT / "state" / "PAINEL.md"
RESULTS = {"commit": "✅ entrou no PR", "pr aberto": "✅ PR aberto", "sem mudanças": "➖ sem mudanças"}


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


def situation(state, cfg):
    if cfg.get("pausado"):
        return '⏸️ Pausado por você (`"pausado": true` no config.json).'
    if state.get("pausado_pelo_dono"):
        return '⏸️ Pausado pelo seu comentário no PR. Para voltar, comente "agente: continuar".'
    if state.get("pendente"):
        started = dt.datetime.fromtimestamp(state["pendente"].get("inicio") or 0, dt.timezone.utc)
        return f"⏳ Tarefa em andamento na Manus desde {when(started)}. A próxima execução busca o resultado."
    until = history.paused_until(state)
    if until:
        since = history.parse(state.get("parado_desde"))
        return (f"💤 Em pausa até {when(until)}: {state.get('motivo_pausa') or 'sem créditos'}"
                + (f", desde {when(since)}." if since else "."))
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


def _table(runs):
    rows = ["| Quando | Ciclo | O que foi feito | Resultado | Créditos |", "|---|---|---|---|---|"]
    for r in reversed(runs):
        name = _cell(r.get("title")) or _cell(r.get("repo"))
        if str(r.get("pr") or "").startswith("https://github.com/"):
            name = f"[{name.replace('[', '(').replace(']', ')')}]({r['pr']})"
        rows.append(f"| {_day(r)} | {r.get('cycle') or ''} | {name} | {_result(r)} | {r.get('credits', '')} |")
    return "\n".join(rows)


def render(state, cfg):
    runs = state.get("runs", [])
    spent_line = _credits(runs, dt.datetime.now(dt.timezone.utc))
    lines = ["# Painel do Agente N7", "", situation(state, cfg), *_warnings(state), "",
             *([spent_line, ""] if spent_line else []),
             "_Atualizado pelo próprio agente a cada execução. Horários de Brasília._"]
    for repo in dict.fromkeys(r.get("repo") for r in runs):
        mine = [r for r in runs if r.get("repo") == repo]
        good = sum(r.get("result") in history.DONE for r in mine)
        spent = [r["credits"] for r in mine if isinstance(r.get("credits"), (int, float))]
        lines += ["", f"## {repo}", "", f"- **Aproveitamento:** {good} de {len(mine)} tarefas recentes viraram código."]
        total = state.get("cycles", {}).get(repo)
        if total:
            lines.append(f"- **Ciclos desde o começo:** {total}.")
        if spent:
            lines.append(f"- **Custo médio:** {sum(spent) / len(spent):.0f} créditos por tarefa.")
        pr = next((r["pr"] for r in reversed(mine) if r.get("pr")), None)
        if pr:
            waiting = sum(r.get("pr") == pr and r.get("result") == "commit" for r in mine)
            lines.append(f"- **Pull request mais recente:** {pr}" + (f", com {waiting} ciclos" if waiting > 1 else ""))
        lines += ["", _table(mine[-15:])]
    return clean("\n".join(lines) + "\n")


def publish(state, cfg, started):
    """Grava o painel e, no GitHub Actions, o resumo desta execução. Uma falha aqui não derruba o agente."""
    try:
        PANEL_PATH.parent.mkdir(exist_ok=True)
        PANEL_PATH.write_text(render(state, cfg), encoding="utf-8")
        for note in (state.get("avisos") or {}).values():
            annotate(note.get("texto") or "")
        path = os.environ.get("GITHUB_STEP_SUMMARY")
        if path:
            new = [r for r in state["runs"] if (history.run_time(r) or started) >= started and r.get("date")]
            with open(path, "a", encoding="utf-8") as f:
                f.write(clean("\n".join([f"## {situation(state, cfg)}", *_warnings(state), "", ""])
                              + (_table(new) if new else "Nenhuma tarefa terminou nesta execução.") + "\n"))
    except Exception as e:  # noqa: BLE001
        log("Aviso: não consegui gravar o painel:", e)
