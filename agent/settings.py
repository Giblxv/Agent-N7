"""Configuração do agente: config.json, variáveis de ambiente e chaves da Manus."""
import json
import os
import re
from pathlib import Path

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
    "skip_pr_if_tests_fail": True,
}


def load_config():
    return json.loads(CONFIG_PATH.read_text())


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
