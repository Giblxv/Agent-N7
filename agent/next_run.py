"""Quantos segundos o workflow espera antes de disparar a próxima execução (-1 = não disparar)."""
import contextlib
import datetime as dt
import sys

import history
from registro import log
from settings import ConfigError, load_config

MINIMO = 2 * 60
MAXIMO = 330 * 60  # limite de um job; se faltar mais, a próxima execução espera de novo


def seconds_to_wait():
    if load_config().get("pausado"):
        return -1
    state = history.load()
    if state.get("pendente"):
        return MINIMO  # há uma tarefa paga esperando para ser buscada
    until = history.paused_until(state)
    falta = (until - dt.datetime.now(dt.timezone.utc)).total_seconds() + 60 if until else 0
    return int(min(max(falta, MINIMO), MAXIMO))


if __name__ == "__main__":
    # O workflow lê a saída como número: qualquer aviso vai para o log de erros.
    with contextlib.redirect_stdout(sys.stderr):
        try:
            seconds = seconds_to_wait()
        except ConfigError as e:
            log(f"Arrume o config.json: {e}")
            seconds = MAXIMO  # nada anda até o dono arrumar; o agendamento confere de novo antes disso
    print(seconds)
