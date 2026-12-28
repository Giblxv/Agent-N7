"""Quantos segundos o workflow espera antes de disparar a próxima execução (-1 = não disparar)."""
import datetime as dt

import history
from settings import load_config

MINIMO = 2 * 60
MAXIMO = 330 * 60  # limite de um job; se faltar mais, a próxima execução espera de novo


def seconds_to_wait():
    if load_config().get("pausado"):
        return -1
    until = history.paused_until(history.load())
    falta = (until - dt.datetime.now(dt.timezone.utc)).total_seconds() + 60 if until else 0
    return int(min(max(falta, MINIMO), MAXIMO))


if __name__ == "__main__":
    print(seconds_to_wait())
