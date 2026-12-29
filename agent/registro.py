"""Linha de log com hora e a lista do que nunca pode aparecer num texto que sai daqui."""
import contextlib
import datetime as dt
import os
import re
import sys

for _stream in (sys.stdout, sys.stderr):
    # Num terminal do Windows, um símbolo que ele não conhece vira "?" em vez de derrubar o agente.
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(errors="replace")

BRASILIA = dt.timezone(dt.timedelta(hours=-3))  # sem horário de verão desde 2019
_secrets = set()


def protect(*values):
    """Registra chaves e tokens. A partir daí eles somem de logs, do histórico e dos textos enviados."""
    _secrets.update(v for v in values if v and len(v) >= 8)


def clean(text):
    text = re.sub(r"x-access-token:[^@\s]+@", "x-access-token:***@", str(text or ""))
    for secret in _secrets:
        text = text.replace(secret, "***")
    return text


def log(*a):
    print(f"[{dt.datetime.now(BRASILIA):%H:%M:%S}]", *(clean(x) for x in a), flush=True)


def when(moment):
    """Data e hora como o dono lê: "29/12 às 9h" ou "29/12 às 9h30", em Brasília."""
    local = moment.astimezone(BRASILIA)
    return f"{local:%d/%m} às {local.hour}h" + (f"{local:%M}" if local.minute else "")


@contextlib.contextmanager
def group(title):
    """No GitHub Actions, junta as linhas num bloco que abre com um toque."""
    actions = bool(os.environ.get("GITHUB_ACTIONS"))
    if actions:
        print(f"::group::{clean(title)}", flush=True)
    try:
        yield
    finally:
        if actions:
            print("::endgroup::", flush=True)


def step_summary(text):
    """Acrescenta um trecho (Markdown) à página da execução, no GitHub Actions."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(clean(text) + "\n")
