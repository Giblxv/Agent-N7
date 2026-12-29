"""Quantos segundos o workflow espera antes de disparar a próxima execução (-1 = não disparar)."""
import contextlib
import datetime as dt
import sys

import history
import settings
from registro import BRASILIA, log
from single_pr import worked_today

MINIMO = 2 * 60
MAXIMO = 330 * 60  # limite de um job; se faltar mais, a próxima execução espera de novo


def seconds_to_wait():
    cfg = settings.load_config()
    if cfg.get("pausado"):
        return -1
    state = history.load()
    now = dt.datetime.now(dt.timezone.utc)
    later = history.wait_until(state)
    if state.get("pendente"):
        # Há uma tarefa paga esperando para ser buscada: não espera a pausa por créditos.
        return int(max(MINIMO, (later - now).total_seconds() + 60 if later else 0))
    # A pausa por créditos e a espera por algo fora do ar valem para todos os repositórios.
    until = [moment for moment in (history.paused_until(state), later) if moment]
    wait = max([(moment - now).total_seconds() + 60 for moment in until] or [0])
    return int(min(max(wait, _next_work(cfg, state, now), MINIMO), MAXIMO))


def _next_work(cfg, state, now):
    """Daqui a quantos segundos algum repositório tem trabalho: já, amanhã (um PR por dia) ou nunca (meta batida)."""
    done_today = worked_today(state)
    tomorrow = (now.astimezone(BRASILIA) + dt.timedelta(days=1)).replace(hour=0, minute=1, second=0)
    waits = []
    for repo in settings.repos(cfg):
        if repo.get("mode") == "continuous":
            total = int(repo["cycles_total"])
            met = total and state.get("cycles", {}).get(repo["repo"], 0) >= total
            # Pausado no PR: quem percebe o "agente: continuar" é o agendamento.
            waits.append(MAXIMO if met or repo["repo"] in state.get("pausados", []) else 0)
        else:
            waits.append((tomorrow - now).total_seconds() if repo["repo"] in done_today else 0)
    return min(waits or [MAXIMO])


if __name__ == "__main__":
    # O workflow lê a saída como número: qualquer aviso vai para o log de erros.
    with contextlib.redirect_stdout(sys.stderr):
        try:
            seconds = seconds_to_wait()
        except settings.ConfigError as e:
            log(f"Arrume o config.json: {e}")
            seconds = MAXIMO  # nada anda até o dono arrumar; o agendamento confere de novo antes disso
    print(seconds)
