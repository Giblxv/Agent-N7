"""Linha de log com hora, a mesma em todos os módulos."""
import datetime as dt


def log(*a):
    print(f"[{dt.datetime.now():%H:%M:%S}]", *a, flush=True)
