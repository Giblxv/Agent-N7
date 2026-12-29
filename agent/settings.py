"""Configuração do agente: config.json, variáveis de ambiente e chaves da Manus."""
import difflib
import json
import os
import re
from pathlib import Path

from registro import log

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("AGENT_CONFIG", ROOT / "config.json"))
KEY_VARS = ["MANUS_API_KEYS", "MANUS_API_KEY"] + [f"MANUS_API_KEY_{i}" for i in range(1, 21)]

# Valem quando o config.json não diz outra coisa. Cada repositório pode trocar qualquer um deles.
DEFAULTS = {
    "max_files_per_task": 8,
    "max_context_bytes": 400_000,
    "max_file_bytes": 120_000,
    "task_timeout_minutes": 90,
    "draft_prs": True,
    "cycles_total": 0,  # 0 = sem limite
    "steps_per_cycle": 15,
    "work_branch": "manus/evolucao",
    "avoid_last_areas": 3,
    "ci_wait_minutes": 30,  # quanto esperar o CI do ciclo anterior antes de começar o próximo (0 = não espera)
    "skip_pr_if_tests_fail": True,
    "second_chance": True,  # pede a correção na mesma tarefa quando a entrega não serve
}


# O que cada opção aceita. Só entram as que um valor errado derrubaria no meio do trabalho.
NUMBERS = {"max_files_per_task", "max_context_bytes", "max_file_bytes", "task_timeout_minutes", "cycles_total",
           "steps_per_cycle", "avoid_last_areas", "ci_wait_minutes", "max_run_minutes", "max_failures_in_row", "max_keys", "max_files",
           "tasks_per_key_per_day", "credits_reset_hour_utc", "min_credits_per_task", "max_cycles_per_run"}
TEXTS = {"default_focus", "test_command", "base_branch", "work_branch", "repo", "mode", "agent_profile"}
FLAGS = {"pausado", "draft_prs", "skip_pr_if_tests_fail", "second_chance"}
OTHERS = {"repos", "skills", "protected_paths", "focus"}


class ConfigError(Exception):
    """O config.json pede algo que não dá para fazer. A mensagem é para o dono ler."""


def load_config():
    """Lê e confere o config.json. ConfigError diz, em português, o que arrumar."""
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"não encontrei o arquivo {CONFIG_PATH.name}.") from None
    except ValueError as e:
        line = getattr(e, "lineno", "?")
        raise ConfigError(f"o {CONFIG_PATH.name} não é um JSON válido (linha {line}). Os erros mais comuns são "
                          "vírgula sobrando ou faltando e aspas sem fechar.") from None
    if not isinstance(cfg, dict):
        raise ConfigError(f"o {CONFIG_PATH.name} precisa começar com {{ e terminar com }}.")
    if not isinstance(cfg.get("repos"), list):
        raise ConfigError('falta a lista "repos", com os repositórios no formato "dono/nome".')
    _check(cfg, "")
    seen = set()
    for repo in cfg["repos"]:
        name = repo.get("repo") if isinstance(repo, dict) else repo
        if not isinstance(name, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", name):
            raise ConfigError(f'repositório inválido em "repos": {name!r}. Use "dono/nome".')
        if name.lower() in seen:
            raise ConfigError(f"{name} aparece duas vezes em \"repos\". Deixe só uma.")
        seen.add(name.lower())
        if isinstance(repo, dict):
            _check(repo, f"{name}: ")
    return cfg


def _check(options, where):
    for key, value in options.items():
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if key in NUMBERS and (not number or value < 0):
            raise ConfigError(f'{where}"{key}" precisa ser um número, sem aspas. Está {value!r}.')
        if key in TEXTS and not isinstance(value, str):
            raise ConfigError(f'{where}"{key}" precisa ser um texto entre aspas. Está {value!r}.')
        if key in FLAGS and not isinstance(value, bool):
            raise ConfigError(f'{where}"{key}" precisa ser true ou false, sem aspas. Está {value!r}.')
        if key == "focus" and not (isinstance(value, str) or value and isinstance(value, list) and all(
                isinstance(v, str) and v.strip() for v in value)):
            raise ConfigError(f'{where}"focus" precisa ser um texto entre aspas ou uma lista de textos. Está {value!r}.')
        if key == "protected_paths" and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            raise ConfigError(f'{where}"protected_paths" precisa ser uma lista de caminhos entre aspas.')
        if key == "skills" and not (isinstance(value, dict) and set(value) <= {"force", "enable"} and all(
                isinstance(v, list) and all(isinstance(n, str) for n in v) for v in value.values())):
            raise ConfigError(f'{where}"skills" precisa ter só as listas "force" e "enable", com nomes entre aspas.')
        known = NUMBERS | TEXTS | FLAGS | OTHERS
        if key not in known:
            close = difflib.get_close_matches(key, known, 1)
            log(f'Aviso: {where}a opção "{key}" do config.json não existe e foi ignorada.'
                + (f' Você quis dizer "{close[0]}"?' if close else ""))


def run_overrides(cfg):
    """O que foi digitado no Run workflow vale só para esta execução, por cima do config.json."""
    focus = os.environ.get("AGENT_FOCUS", "").strip()
    cycles = os.environ.get("AGENT_MAX_CYCLES", "").strip()
    if cycles:
        if not cycles.isdigit():
            raise ConfigError(f'o campo de ciclos do Run workflow precisa ser um número. Está "{cycles}".')
        cfg["max_cycles_per_run"] = int(cycles)
    if focus:
        cfg["repos"] = [{**(r if isinstance(r, dict) else {"repo": r}), "focus": focus[:1500]} for r in cfg["repos"]]
    return cfg


def repos(cfg):
    """Repositórios da lista, cada um já com todas as opções: a dele, a geral ou a padrão."""
    general = {k: v for k, v in cfg.items() if k in DEFAULTS}
    return [{**DEFAULTS, **general, **(r if isinstance(r, dict) else {"repo": r})} for r in cfg["repos"]]


def load_keys():
    """Junta as chaves de MANUS_API_KEYS (separadas por vírgula, ponto e vírgula,
    espaço ou linha) e de MANUS_API_KEY, MANUS_API_KEY_1 ... MANUS_API_KEY_20."""
    keys = []
    for var in KEY_VARS:
        for k in re.split(r"[,;\s]+", os.environ.get(var, "")):
            if k and k not in keys:
                keys.append(k)
    return keys


def limit_keys(keys, cfg):
    """Usa só as primeiras `max_keys` chaves (0 ou ausente = todas)."""
    limite = int(cfg.get("max_keys") or 0)
    return keys[:limite] if limite > 0 else keys


def client_options(cfg):
    """Opções do ManusClient. A variável de ambiente vence o config.json."""
    skills = cfg.get("skills") or {}

    def names(var, configured):
        value = os.environ.get(var)
        return configured if value is None else [n.strip() for n in re.split(r"[,;\n]+", value) if n.strip()]

    return {
        "agent_profile": os.environ.get("MANUS_AGENT_PROFILE", str(cfg.get("agent_profile", "lite"))),
        "min_credits": int(os.environ.get("MANUS_MIN_CREDITS", cfg.get("min_credits_per_task", 30))),
        "force_skills": names("MANUS_SKILLS_FORCE", skills.get("force", [])),
        "enable_skills": names("MANUS_SKILLS_ENABLE", skills.get("enable", [])),
    }
