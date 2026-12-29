"""Confere se os arquivos que a Manus mudou ainda abrem, sem executar nada deles."""
import ast
import builtins
import json
import re
import shutil
import subprocess
import symtable
import tempfile
import warnings
from pathlib import Path

try:
    import tomllib  # Python 3.11 ou mais novo
except ImportError:
    tomllib = None

from github import git
from workspace import safe_env


def check_syntax(repo_dir, paths):
    """Confere os arquivos do commit SEM executar nada. Devolve os problemas que a mudança criou."""
    problems = []
    for path in paths:
        full = Path(repo_dir) / path
        if full.is_symlink() or not full.is_file():
            continue
        new = full.read_bytes()
        old = git(["show", f"HEAD:{path}"], cwd=repo_dir, check=False, binary=True)
        old = old.stdout if old.returncode == 0 else None
        if _has_conflict(new) and not (old and _has_conflict(old)):
            problems.append(f"{path}: marcas de conflito")
        elif old and old.strip() and not new.strip():
            problems.append(f"{path}: o arquivo ficou vazio")
        elif path.endswith((".py", ".pyw")):
            error = _python_error(new, path)
            if error and (old is None or not _python_error(old, path)):
                problems.append(error)
            missing = sorted(_undefined_names(new) - _undefined_names(old or b""))
            if missing:
                problems.append(f"{path}: usa nomes que não existem no arquivo ({', '.join(missing[:5])})")
        elif path.endswith(".json") and old is not None and _is_json(old) and not _is_json(new):
            problems.append(f"{path}: JSON inválido")
        elif path.endswith(".toml") and old is not None and _is_toml(old) and not _is_toml(new):
            problems.append(f"{path}: TOML inválido")
        elif path.endswith((".js", ".mjs", ".cjs", ".html", ".htm", ".sh")):
            error = _script_error(new, path)
            if error and (old is None or not _script_error(old, path)):
                problems.append(f"{path}: {error}")
    return problems


INLINE_SCRIPT = re.compile(rb"(?is)<script(?![^>]*\ssrc\s*=)([^>]*)>(.*?)</script\s*>")


# Página de modelo (Jinja, ERB, PHP): o trecho só vira JavaScript depois de preenchido.
TEMPLATE = re.compile(rb"\{\{\s*[\w.|()'\" -]+\s*\}\}|\{%|<%|<\?php")


def _script_error(data, path):
    """O erro de sintaxe de um JavaScript (solto ou dentro de uma página) ou de um script de shell, ou None.

    node --check e bash -n só leem, não executam. Sem o programa na máquina, não há conferência."""
    if path.endswith(".sh"):
        return _parse_error(["bash", "-n"], [".sh"], data)
    if path.endswith((".html", ".htm")):
        blocks = [body for kind, body in INLINE_SCRIPT.findall(data)
                  if not TEMPLATE.search(body)
                  and (not re.search(rb"(?i)\btype\s*=", kind) or re.search(rb"(?i)javascript|module", kind))]
    else:
        blocks = [data]
    # O mesmo código pode ser script ou módulo: só é erro se não servir como nenhum dos dois.
    return next(filter(None, (_parse_error(["node", "--check"], [".cjs", ".mjs"], b) for b in blocks)), None)


def _parse_error(command, suffixes, data):
    error = None
    if not shutil.which(command[0]):
        return None
    with tempfile.TemporaryDirectory() as folder:
        for suffix in suffixes:
            script = Path(folder) / f"trecho{suffix}"
            script.write_bytes(data)
            try:
                r = subprocess.run([*command, str(script)], capture_output=True, env=safe_env(), timeout=60, check=False)
            except (OSError, subprocess.TimeoutExpired):
                return None
            if r.returncode == 0:
                return None
            lines = r.stderr.decode(errors="replace").replace(str(script), "trecho").splitlines()
            error = error or next((x for x in lines if "Error" in x), lines[0] if lines else "erro de sintaxe")
    # JSX não é JavaScript puro, mas é código normal em projetos React.
    return None if "Unexpected token '<'" in error else error[:300]


def _has_conflict(data):
    return bool(re.search(rb"^<<<<<<< ", data, re.M) and re.search(rb"^>>>>>>> ", data, re.M))


def _python_error(data, path):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(data)
    except (SyntaxError, ValueError) as e:
        return f"{path}: {getattr(e, 'msg', e)} (linha {getattr(e, 'lineno', '?')})"
    return None


def _is_json(data):
    try:
        json.loads(data)
    except ValueError:
        return False
    return True


def _is_toml(data):
    if tomllib is None:
        return True
    try:
        tomllib.loads(data.decode("utf-8"))
    except ValueError:
        return False
    return True


BUILTINS = {*dir(builtins), "__file__", "__path__", "__class__", "__annotations__", "WindowsError",
            "__builtins__", "get_ipython",
            "_"}  # _ é a função de tradução do gettext, instalada no Python inteiro
DYNAMIC = re.compile(r"\bNameError\b|\bglobals\(\)|\bexec\(|\bversion_info\b|\bPY[23]\b")


def _undefined_names(data):
    """Nomes que o código Python usa e que ninguém criou nem importou: um import esquecido ou um erro de digitação.

    O programa abre normalmente e só quebra quando passa por aquela linha."""
    try:
        text = data.decode("utf-8-sig")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree, top = ast.parse(text), symtable.symtable(text, "x", "exec")
    except (SyntaxError, ValueError):
        return set()
    if DYNAMIC.search(text) or any(isinstance(n, ast.ImportFrom) and n.names[0].name == "*" for n in ast.walk(tree)):
        return set()  # o código cria nomes enquanto roda ou cuida dos que faltam: não dá para saber só lendo
    used, known, scopes = set(), set(BUILTINS), [top]
    while scopes:
        scope = scopes.pop()
        scopes += scope.get_children()
        for symbol in scope.get_symbols():
            made = symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()
            # is_global() erra dentro de uma função chamada "top": o que ela mesma cria é dela.
            if scope is not top and (not symbol.is_global() or symbol.is_parameter()
                                     or made and not symbol.is_declared_global()):
                continue
            if symbol.is_referenced():
                used.add(symbol.get_name())
            if made:
                known.add(symbol.get_name())
    return used - known
