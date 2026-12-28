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
    if state.get("pendente"):
        started = dt.datetime.fromtimestamp(state["pendente"].get("inicio") or 0, dt.timezone.utc)
        return f"⏳ Tarefa em andamento na Manus desde {when(started)}. A próxima execução busca o resultado."
    until = history.paused_until(state)
    if until:
        return f"💤 Em pausa até {when(until)}: {state.get('motivo_pausa') or 'sem créditos'}."
    return "🟢 Trabalhando."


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
    lines = ["# Painel do Agente N7", "", situation(state, cfg), "",
             "_Atualizado pelo próprio agente a cada execução. Horários de Brasília._"]
    for repo in dict.fromkeys(r.get("repo") for r in runs):
        mine = [r for r in runs if r.get("repo") == repo]
        good = sum(r.get("result") in ("commit", "pr aberto") for r in mine)
        spent = [r["credits"] for r in mine if isinstance(r.get("credits"), (int, float))]
        lines += ["", f"## {repo}", "", f"- **Aproveitamento:** {good} de {len(mine)} tarefas recentes viraram código."]
        total = state.get("cycles", {}).get(repo)
        if total:
            lines.append(f"- **Ciclos desde o começo:** {total}.")
        if spent:
            lines.append(f"- **Custo médio:** {sum(spent) / len(spent):.0f} créditos por tarefa.")
        pr = next((r["pr"] for r in reversed(mine) if r.get("pr")), None)
        if pr:
            lines.append(f"- **Pull request mais recente:** {pr}")
        lines += ["", _table(mine[-15:])]
    return clean("\n".join(lines) + "\n")


def publish(state, cfg, started):
    """Grava o painel e, no GitHub Actions, o resumo desta execução. Uma falha aqui não derruba o agente."""
    try:
        PANEL_PATH.parent.mkdir(exist_ok=True)
        PANEL_PATH.write_text(render(state, cfg), encoding="utf-8")
        path = os.environ.get("GITHUB_STEP_SUMMARY")
        if path:
            new = [r for r in state["runs"] if (history.run_time(r) or started) >= started and r.get("date")]
            with open(path, "a", encoding="utf-8") as f:
                f.write(clean(f"## {situation(state, cfg)}\n\n"
                              + (_table(new) if new else "Nenhuma tarefa terminou nesta execução.") + "\n"))
    except Exception as e:  # noqa: BLE001
        log("Aviso: não consegui gravar o painel:", e)
