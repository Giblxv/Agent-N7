"""Agente N7: usa os créditos diários da Manus para melhorar repositórios do GitHub.

Cada repositório do config.json segue um dos modos:
  - "continuous" (continuous.py): ciclos um atrás do outro, num único Pull Request;
  - padrão (single_pr.py): um Pull Request por repositório, em rodízio.
Nada vai direto para a main. Quando a chave fica sem créditos, passa para a próxima.
"""
import os
import sys
import time

import history
import settings
from continuous import collect_pending, run_continuous
from github import GitHub
from manus import ManusClient
from registro import log
from single_pr import run_queue

DRY_RUN = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")


def still_paused(state, clients):
    """Pausa: só quando todas as chaves ficaram sem créditos (espera a renovação das 9h de Brasília)."""
    until = history.paused_until(state)
    if until:
        # Consulta o saldo (não gasta créditos): se alguma chave recebeu créditos antes
        # do horário previsto (renovação em outro horário, compra, virada do mês), volta já.
        saldos = [c.available_credits() for c in clients]
        log("Saldos: " + ", ".join(f"#{i} {'?' if s is None else s}" for i, s in enumerate(saldos, 1)))
        if not any(s is not None and s >= c.min_credits for s, c in zip(saldos, clients)):
            log(f"Pausado até {until:%d/%m %H:%M} UTC (todas as chaves sem créditos). Nada a fazer agora.")
            return True
        log("Uma chave recebeu créditos antes do previsto; saindo da pausa.")
    history.end_pause(state)
    return False


def main():
    cfg = settings.load_config()
    if cfg.get("pausado") and not DRY_RUN:
        log('O agente está pausado ("pausado": true no config.json). Nada a fazer.')
        return
    keys = settings.limit_keys(settings.load_keys(), cfg)
    log(f"{len(keys)} chave(s) da Manus em uso.")
    gh_token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not keys and not DRY_RUN:
        sys.exit("Nenhuma chave da Manus: defina MANUS_API_KEYS ou MANUS_API_KEY_1, MANUS_API_KEY_2, ...")
    if not gh_token:
        sys.exit("Defina GH_TOKEN com um token do GitHub com acesso aos repositórios.")
    repos = settings.repos(cfg)
    if not repos:
        sys.exit("Nenhum repositório em config.json")

    github = GitHub(gh_token)
    options = settings.client_options(cfg)
    clients = [ManusClient(k, **options) for k in keys or ["dry-run"]]
    state = history.load()
    # Um só limite para a execução inteira, com folga para o job do GitHub (350 min) salvar o histórico.
    deadline = time.time() + float(cfg.get("max_run_minutes", 320)) * 60
    if not DRY_RUN and (not collect_pending(repos, clients, github, state, deadline)
                        or still_paused(state, clients)):
        return

    for repo_cfg in repos:
        if repo_cfg.get("mode") == "continuous":
            clients = run_continuous(repo_cfg, clients, github, cfg, state, DRY_RUN, deadline)
            if not clients:
                return
    single = [r for r in repos if r.get("mode") != "continuous"]
    if single:
        run_queue(single, clients, github, cfg, state, DRY_RUN)


if __name__ == "__main__":
    main()
