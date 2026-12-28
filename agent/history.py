"""state/history.json: tarefas feitas, contador de ciclos e pausa por falta de créditos."""
import datetime as dt
import json
import os
import subprocess

from registro import clean, log
from settings import ROOT

DONE = ("commit", "pr aberto")  # os resultados que viraram código num PR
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
    # O registro completo guarda 200 tarefas. Das mais antigas fica o nome do que foi feito, para nada se repetir.
    for old in state["runs"][:-200]:
        if old.get("title") and old.get("result") in DONE:
            line = f"[{old['area']}] {old['title']}" if old.get("area") else old["title"]
            state.setdefault("arquivo", {}).setdefault(old.get("repo"), []).append(line[:200])
    state["runs"] = state["runs"][-200:]
    # Grava ao lado e troca de uma vez: uma execução morta no meio não deixa o arquivo pela metade.
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(clean(json.dumps(state, indent=2, ensure_ascii=False)), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def add_run(state, record):
    state["runs"].append({**record, "date": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    save(state)


def parse(text):
    """A data gravada, ou None se não der para ler. As antigas não dizem o fuso: eram UTC."""
    try:
        moment = dt.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)


def run_time(record):
    return parse(record.get("date"))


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
    state.setdefault("parado_desde", now.isoformat(timespec="minutes"))
    save(state)
    return until


def paused_until(state):
    """Fim da pausa, ou None se não há pausa ou ela já venceu."""
    if not state.get("sem_creditos_ate"):
        return None
    return _future(state["sem_creditos_ate"])


def _future(text):
    """A data gravada, ou None se ela já passou ou não dá para ler."""
    moment = parse(text)
    return moment if moment and dt.datetime.now(dt.timezone.utc) < moment else None


def wait_until(state):
    return _future(state.get("esperar_ate"))


def retry_later(state, minutes=15):
    """Marca a próxima execução para daqui a pouco: algo está fora do ar e insistir a cada 2 min não ajuda."""
    until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)
    state["esperar_ate"] = until.isoformat(timespec="minutes")
    save(state)
    return until


def warn(state, key, text):
    """Anota um problema que só o dono resolve. Aparece no painel até deixar de existir."""
    notes = state.setdefault("avisos", {})
    if (notes.get(key) or {}).get("texto") != text:
        notes[key] = {"texto": text, "desde": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")}
    log(f"PRECISA DE VOCÊ: {text}")
    save(state)


def solved(state, key):
    state.get("avisos", {}).pop(key, None)


def end_pause(state):
    state.pop("sem_creditos_ate", None)
    state.pop("motivo_pausa", None)
