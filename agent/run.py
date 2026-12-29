"""Agente N7: usa os créditos diários da Manus para melhorar repositórios do GitHub.

Cada repositório do config.json segue um dos modos:
  - "continuous" (continuous.py): ciclos um atrás do outro, num único Pull Request;
  - padrão (single_pr.py): um Pull Request por repositório, em rodízio.
Nada vai direto para a main. Quando a chave fica sem créditos, passa para a próxima.
"""
import datetime as dt
import os
import signal
import sys
import time

import continuous
import history
import painel
import pendente
import settings
import single_pr
from github import GitHub
from manus import ManusClient
from registro import log, protect, when

SETUP = ("config.json", "segredo da Manus", "segredo do GitHub")  # sem isto o agente nem começa
DRY_RUN = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")


def still_paused(state, clients):
    """Pausa: só quando todas as chaves ficaram sem créditos."""
    until = history.paused_until(state)
    if until:
        # Consulta o saldo (não gasta créditos): se alguma chave recebeu créditos antes
        # do horário previsto (renovação em outro horário, compra, virada do mês), volta já.
        saldos = [c.available_credits() for c in clients]
        state["saldo"] = max((s for s in saldos if s is not None), default=None)
        log("Saldos: " + ", ".join(f"#{i} {'?' if s is None else s}" for i, s in enumerate(saldos, 1)))
        if not any(s is not None and s >= c.min_credits for s, c in zip(saldos, clients)):
            log(f"Em pausa até {when(until)} ({state.get('motivo_pausa') or 'sem créditos'}). Nada a fazer agora.")
            return True
        log("Uma chave recebeu créditos antes do previsto; saindo da pausa.")
    history.end_pause(state)
    return False


def modes(repo_cfg):
    """As peças de cada modo que o resgate de uma tarefa pendente precisa."""
    if repo_cfg.get("mode") == "continuous":
        return continuous.finish_cycle, continuous.fix_request, continuous.record
    return single_pr.deliver, single_pr.fix_request, single_pr.record


def work(repos, clients, github, cfg, state, deadline):
    if not DRY_RUN:
        for repo_cfg in repos:
            if repo_cfg.get("mode") == "continuous":
                continuous.listen(repo_cfg, github, state, cfg)  # não depende de créditos nem da pausa
    if not DRY_RUN and (not pendente.collect(repos, clients, github, state, deadline, modes)
                        or still_paused(state, clients)):
        return
    single = [r for r in repos if r.get("mode") != "continuous"]
    endless = [r for r in repos if r.get("mode") == "continuous"]
    if single:
        # Primeiro os de um PR por dia, que têm fim. Os contínuos gastariam tudo antes de chegar a vez deles.
        single_pr.run_queue(single, clients, github, cfg, state, DRY_RUN, deadline, pause=not endless)
    if endless and not state.get("pendente"):
        continuous.run_continuous(endless, clients, github, cfg, state, DRY_RUN, deadline)


def rest(cfg):
    """Pausado no config.json: não trabalha nem gasta, mas ainda responde ao dono no PR e mostra a pausa no painel."""
    log('O agente está pausado ("pausado": true no config.json). Nenhum ciclo vai rodar.')
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        return
    protect(token, *settings.load_keys())
    state, github = history.load(), GitHub(token)
    for repo_cfg in settings.repos(cfg):
        if repo_cfg.get("mode") == "continuous":
            continuous.listen(repo_cfg, github, state, cfg)
    painel.publish(state, cfg, dt.datetime.now(dt.timezone.utc))


def stop(key, text):
    """Falta algo que só o dono arruma: anota no painel, para ele ser avisado, e encerra."""
    if not DRY_RUN:
        state = history.load()
        for other in SETUP:
            history.solved(state, other)
        history.warn(state, key, text)
        painel.publish(state, {}, dt.datetime.now(dt.timezone.utc))
    sys.exit(text)


def main():
    cfg = settings.run_overrides(settings.load_config())
    if cfg.get("pausado") and not DRY_RUN:
        rest(cfg)
        return
    keys = settings.limit_keys(settings.load_keys(), cfg)
    gh_token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    protect(gh_token, *settings.load_keys())
    log(f"{len(keys)} chave(s) da Manus em uso.")
    if not keys and not DRY_RUN:
        stop("segredo da Manus", "Falta a chave da Manus: crie o segredo MANUS_API_KEYS (ou MANUS_API_KEY_1) neste repositório.")
    if not gh_token:
        stop("segredo do GitHub", "Falta o token do GitHub: crie o segredo GH_PAT com um token que tenha acesso aos repositórios "
                         "do config.json.")
    repos = settings.repos(cfg)
    if not repos:
        sys.exit("Nenhum repositório em config.json")

    options = settings.client_options(cfg)
    clients = [ManusClient(k, **options) for k in keys or ["dry-run"]]
    state = history.load()
    for key in SETUP:
        history.solved(state, key)
    started = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    # Um só limite para a execução inteira, com folga para o job do GitHub (350 min) salvar o histórico.
    deadline = time.time() + float(cfg.get("max_run_minutes", 320)) * 60
    # O GitHub cancela com SIGTERM: sair como num erro comum deixa o painel e o histórico gravados.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("Execução cancelada."))
    github = GitHub(gh_token)
    try:
        work(repos, clients, github, cfg, state, deadline)
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # um segundo aviso não interrompe a gravação
        if not DRY_RUN:
            painel.check_token(state, github)
            painel.publish(state, cfg, started)


if __name__ == "__main__":
    try:
        main()
    except settings.ConfigError as e:
        stop("config.json", f"Arrume o config.json: {e}")
    except KeyboardInterrupt:
        sys.exit("Interrompido. Se havia uma tarefa rodando na Manus, a próxima execução busca o resultado.")
