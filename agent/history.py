"""state/history.json: tarefas feitas, contador de ciclos e pausa por falta de créditos."""
import datetime as dt
import json
import os
import subprocess

from registro import clean, log
from settings import ROOT

STATE_PATH = ROOT / "state" / "history.json"


def load():
    """O histórico gravado. Se o arquivo estiver corrompido, volta à última versão guardada no git."""
    if not STATE_PATH.exists():
        return {"runs": []}
    text = STATE_PATH.read_text(encoding="utf-8", errors="replace")
    state = _parse(text)
    if state is not None:
        return state
    broken = STATE_PATH.with_name("history.corrompido.json")
    broken.write_text(text, encoding="utf-8")
    committed = subprocess.run(["git", "show", f"HEAD:./{STATE_PATH.name}"], cwd=STATE_PATH.parent,
                               capture_output=True, check=False).stdout.decode(errors="replace")
    state = _parse(committed)
    log(f"Aviso: o histórico estava corrompido (cópia em state/{broken.name}). "
        + ("Voltei à última versão guardada." if state else "Comecei um novo."))
    return state or {"runs": []}


def _parse(text):
    try:
        state = json.loads(text)
    except ValueError:
        return None
    if not isinstance(state, dict) or not isinstance(state.get("runs", []), list):
        return None
    state.setdefault("runs", [])
    return state


def save(state):
    STATE_PATH.parent.mkdir(exist_ok=True)
    state["runs"] = state["runs"][-200:]
    # Grava ao lado e troca de uma vez: uma execução morta no meio não deixa o arquivo pela metade.
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(clean(json.dumps(state, indent=2, ensure_ascii=False)), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def add_run(state, record):
    state["runs"].append({**record, "date": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    save(state)


def run_time(record):
    """Quando o registro foi gravado, ou None. Os antigos não dizem o fuso: eram UTC."""
    try:
        when = dt.datetime.fromisoformat(record["date"])
    except (KeyError, TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def pause_until_reset(state, cfg, renew_at=(), reason="sem créditos"):
    """Pausa até a Manus renovar os créditos: na hora que ela informou (renew_at, em segundos) ou,
    sem essa informação, no horário padrão (12:00 UTC = 9h em Brasília). Nunca mais de 24 horas."""
    now = dt.datetime.now(dt.timezone.utc)
    until = now.replace(hour=int(cfg.get("credits_reset_hour_utc", 12)), minute=0, second=0, microsecond=0)
    if until <= now:
        until += dt.timedelta(days=1)
    known = [t for t in renew_at if t and t > now.timestamp()]
    if known:
        until = min(dt.datetime.fromtimestamp(min(known), dt.timezone.utc), now + dt.timedelta(days=1))
    state["sem_creditos_ate"] = until.isoformat(timespec="minutes")
    state["motivo_pausa"] = reason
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
    state.pop("motivo_pausa", None)
