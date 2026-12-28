"""state/history.json: tarefas feitas, contador de ciclos e pausa por falta de créditos."""
import datetime as dt
import json

from settings import ROOT

STATE_PATH = ROOT / "state" / "history.json"


def load():
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {"runs": []}


def save(state):
    STATE_PATH.parent.mkdir(exist_ok=True)
    state["runs"] = state["runs"][-200:]
    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False))


def add_run(state, record):
    state["runs"].append({**record, "date": dt.datetime.now().isoformat(timespec="seconds")})
    save(state)


def pause_until_reset(state, cfg):
    """Pausa até a Manus renovar os créditos (padrão 12:00 UTC = 9h em Brasília)."""
    now = dt.datetime.now(dt.timezone.utc)
    until = now.replace(hour=int(cfg.get("credits_reset_hour_utc", 12)), minute=0, second=0, microsecond=0)
    if until <= now:
        until += dt.timedelta(days=1)
    state["sem_creditos_ate"] = until.isoformat(timespec="minutes")
    save(state)
    return until


def paused_until(state):
    """Fim da pausa, ou None se não há pausa ou ela já venceu."""
    if not state.get("sem_creditos_ate"):
        return None
    until = dt.datetime.fromisoformat(state["sem_creditos_ate"])
    return until if dt.datetime.now(dt.timezone.utc) < until else None


def end_pause(state):
    state.pop("sem_creditos_ate", None)
