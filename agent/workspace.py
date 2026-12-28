"""O clone de trabalho: o que vai dele para a Manus, o que a Manus devolve e os testes."""
import ast
import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import unicodedata
import warnings
from pathlib import Path, PurePosixPath

try:
    import tomllib  # Python 3.11 ou mais novo
except ImportError:
    tomllib = None

from github import git
from registro import log

TEXT_EXT = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".go", ".rs",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".dart", ".lua", ".sh",
    ".html", ".css", ".scss", ".vue", ".svelte", ".sql", ".json", ".yml", ".yaml",
    ".toml", ".md", ".txt", ".cfg", ".ini", ".gradle", ".xml",
}
DATA_EXT = {".json", ".yml", ".yaml", ".toml", ".txt", ".cfg", ".ini", ".xml", ".md"}
SKIP_DIRS = {".git", "node_modules", "dist", "build", "venv", ".venv", "__pycache__",
             "vendor", ".next", "target", "coverage", ".idea", ".vscode"}
# Nunca entram num commit do agente, em nenhum repositório. O token do agente nem tem permissão para
# mudar automações do GitHub: com elas no commit, o envio inteiro seria recusado.
ALWAYS_PROTECTED = (".github/workflows/",)
JUNK_DIRS = {"__pycache__", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
JUNK_FILES = {"changes.patch", "repo_context.txt", "ja_feito.md"}  # arquivos da própria conversa com a Manus
SKIP_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock"}


MAX_FILE_MB = 25
MAX_FILES = 300
TEST_PATH = re.compile(r"(?i)(^|/)(tests?|__tests__|spec)/.*\.\w+$|(^|/)test_[^/]*\.\w+$|[._-](test|spec)\.\w+$")
SECRETS = re.compile("|".join([
    r"gh[pousr]_[A-Za-z0-9]{36}", r"github_pat_[A-Za-z0-9_]{50,}", r"AKIA[0-9A-Z]{16}", r"AIza[0-9A-Za-z_-]{35}",
    r"xox[baprs]-[0-9A-Za-z-]{20,}", r"sk-[A-Za-z0-9_-]{32,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"]))


def is_sensitive(path):
    name = path.name.lower()
    return (name.startswith((".env", "id_rsa", "id_ed25519")) or name.endswith((".pem", ".key", ".pfx", ".p12"))
            or bool(re.search(r"(^|[._-])(secrets?|credentials?|credenciais|senhas?|chaves|tokens?)[._-]", name)
                    and path.suffix.lower() in DATA_EXT))


def build_context(repo_dir, max_bytes, max_file_bytes):
    """O código em texto para mandar à Manus. Arquivos de senha ficam de fora e chaves soltas viram ***."""
    tree, chunks, used = [], [], 0
    for path in sorted(repo_dir.rglob("*")):
        rel = path.relative_to(repo_dir)
        if (any(p in SKIP_DIRS for p in rel.parts) or path.is_symlink() or not path.is_file()
                or is_sensitive(path)):
            continue
        if path.suffix.lower() not in TEXT_EXT or path.name in SKIP_FILES:
            tree.append(str(rel))
            continue
        size = path.stat().st_size
        if size > max_file_bytes or used + size > max_bytes:
            tree.append(f"{rel}  [conteúdo não enviado: não coube]")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            tree.append(f"{rel}  [conteúdo não enviado: não é texto UTF-8]")
            continue
        tree.append(str(rel))
        chunks.append(f"\n===== FILE: {rel} =====\n{SECRETS.sub('***', text)}")
        used += size
    header = "ÁRVORE DE ARQUIVOS:\n" + "\n".join(tree[:3000])
    return header + "\n\nCONTEÚDO:\n" + "".join(chunks)


def find_json(text, accept):
    """Primeiro objeto JSON do texto que passa em accept, num bloco de código ou solto no meio de outras coisas."""
    decoder = json.JSONDecoder(strict=False)  # aceita quebra de linha dentro de um texto
    end = 0
    for m in re.finditer(r"\{", text):
        if m.start() < end:
            continue  # está dentro de um objeto já lido
        try:
            data, end = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        inside = [data, *data.values()] if isinstance(data, dict) else []  # às vezes vem embrulhado: {"result": {...}}
        found = next((d for d in inside if isinstance(d, dict) and accept(d)), None)
        if found:
            return found
    return None


def write_files(repo_dir, files):
    """Grava os arquivos completos enviados pela Manus, só dentro do repositório. Devolve o que mudou."""
    applied = []
    root = Path(repo_dir).resolve()
    for f in files:
        if not isinstance(f, dict):
            continue
        rel = str(f.get("path") or "").strip().lstrip("/")
        try:
            target = (root / rel).resolve()
            if not rel or root not in target.parents or ".git" in Path(rel).parts:
                log("Ignorando caminho inseguro:", rel)
            elif f.get("action") == "delete":
                if target.exists():
                    target.unlink()
                    applied.append(f"remove {rel}")
            elif isinstance(f.get("content"), str):
                target.parent.mkdir(parents=True, exist_ok=True)
                text = f["content"]
                if target.is_file() and "\r\n" not in text and b"\r\n" in target.read_bytes():
                    text = text.replace("\n", "\r\n")  # mantém o final de linha do Windows que o arquivo já usa
                target.write_bytes(text.encode("utf-8"))
                applied.append(f"edita {rel}")
        except (OSError, ValueError) as e:
            log(f"Não consegui gravar {rel}: {e}")
    return applied


def is_protected(path, prefixes):
    """O caminho é um dos protegidos ou está dentro de um deles? Aceita curingas ("*.iss", "docs/**").

    Não diferencia maiúsculas nem a forma do acento."""
    def norm(p):
        return unicodedata.normalize("NFC", p).casefold().strip("/")
    path = norm(path)
    parents = [path, *(str(p) for p in PurePosixPath(path).parents if str(p) != ".")]
    for prefix in filter(None, map(norm, prefixes)):
        if any(c in prefix for c in "*?["):
            # Como no .gitignore: sem barra, o curinga vale para o nome em qualquer pasta.
            names = parents if "/" in prefix else [p.rsplit("/", 1)[-1] for p in parents]
            if any(fnmatch.fnmatchcase(name, prefix) for name in names):
                return True
        elif prefix in parents:
            return True
    return False


def _is_junk(path):
    parts = path.split("/")
    return (bool(JUNK_DIRS & set(parts)) or path in JUNK_FILES or parts[-1] in (".DS_Store", "Thumbs.db")
            or path.endswith((".pyc", ".orig", ".rej", ".bak", ".swp", "~"))
            or (path.endswith(".log") and "/" not in path))


def stage_changes(repo_dir, protected):
    """Prepara o commit com o que a Manus mudou, menos caminhos protegidos e lixo de ferramentas.

    Devolve (arquivos no commit, caminhos descartados). O que os testes criarem depois disto fica de fora."""
    git(["add", "-A"], cwd=repo_dir)
    kept, dropped = [], []
    for path in _staged(repo_dir):
        existed = git(["cat-file", "-e", f"HEAD:{path}"], cwd=repo_dir, check=False).returncode == 0
        if is_protected(path, [*ALWAYS_PROTECTED, *protected]):
            dropped.append(path)
        elif not (_is_junk(path) and not existed):
            kept.append(path)
            continue
        if existed:
            git(["--literal-pathspecs", "checkout", "HEAD", "--", path], cwd=repo_dir)
        else:
            git(["--literal-pathspecs", "rm", "-q", "-f", "--cached", "--", path], cwd=repo_dir)
            (Path(repo_dir) / path).unlink(missing_ok=True)
    return kept, dropped


def change_size(repo_dir):
    """(linhas novas, linhas removidas) do commit preparado, sem contar as que só mudaram de espaço."""
    out = git(["diff", "--cached", "--numstat", "-w", "--no-renames"], cwd=repo_dir).stdout
    rows = [line.split("\t")[:2] for line in out.splitlines()]
    return sum(int(a) for a, _ in rows if a.isdigit()), sum(int(d) for _, d in rows if d.isdigit())


def only_whitespace(repo_dir):
    """A mudança inteira é só de espaços e linhas em branco? Em Python o recuo é código, então não conta."""
    out = git(["diff", "--cached", "--raw", "--no-renames", "-z"], cwd=repo_dir).stdout.split("\0")
    entries = list(zip(out[0::2], out[1::2]))
    if any(info.split()[-1] != "M" or info.split()[0].lstrip(":") != info.split()[1] or path.endswith(
            (".py", ".yml", ".yaml", ".md")) for info, path in entries):
        return False
    return git(["diff", "--cached", "-w", "--ignore-blank-lines", "--quiet"], cwd=repo_dir, check=False).returncode == 0


def deletes_tests(repo_dir):
    """Os arquivos de teste que o commit preparado apaga (mover ou renomear não conta)."""
    out = git(["diff", "--cached", "--name-only", "-M", "--diff-filter=D", "-z"], cwd=repo_dir).stdout
    return [p for p in out.split("\0") if p and TEST_PATH.search(p)]


def too_big(repo_dir):
    """Explica se o commit preparado apaga ou mexe em boa parte do projeto, ou None. Costuma ser patch feito errado."""
    deleted = git(["diff", "--cached", "--name-only", "--no-renames", "--diff-filter=D", "-z"], cwd=repo_dir).stdout
    added = git(["diff", "--cached", "--name-only", "--no-renames", "--diff-filter=A", "-z"], cwd=repo_dir).stdout
    touched = len(_staged(repo_dir))
    if touched > MAX_FILES:
        return f"mexe em {touched} arquivos de uma vez; confira se não entrou alguma biblioteca ou pasta gerada"
    total = git(["ls-tree", "-r", "--name-only", "-z", "HEAD"], cwd=repo_dir).stdout.count("\0")
    lost = deleted.count("\0") - added.count("\0")  # arquivos só movidos não contam
    return f"apaga {lost} dos {total} arquivos do projeto" if lost >= 5 and lost > total * 0.3 else None


CUT = "o patch chegou cortado no meio."
SHORTSTAT = re.compile(r"(?m)^\s*(\d+) files? changed(?:, (\d+) insertions?\(\+\))?(?:, (\d+) deletions?\(-\))?")


def apply_patch(repo_dir, patch):
    """Aplica o patch (texto lido com surrogateescape). Devolve o erro do git ou None."""
    if re.search(r"(?m)^diff --git .*\r$", patch):
        patch = patch.replace("\r\n", "\n")  # o arquivo inteiro chegou com finais de linha do Windows
    if misses_part(patch):
        return CUT
    pf = Path(repo_dir).with_name("changes.patch")
    errors = []
    fixed = _match_line_endings(repo_dir, patch)
    # --recount perdoa contagens erradas nos cabeçalhos, mas aceitaria também um patch cortado no meio.
    loose = [] if is_truncated(patch) else [(patch, ["--recount"]), (patch, ["--recount", "--3way"]),
                                            (fixed, ["--recount"])]
    for text, options in [(patch, []), (patch, ["--3way"]), (fixed, []), *loose]:
        pf.write_bytes((text if text.endswith("\n") else text + "\n").encode("utf-8", errors="surrogateescape"))
        r = git(["apply", "--whitespace=nowarn", *options, str(pf)], cwd=repo_dir, check=False)
        if r.returncode == 0:
            return None
        errors.append(r.stderr.strip())
        git(["reset", "-q", "--hard"], cwd=repo_dir)  # a tentativa com 3way pode deixar conflitos na pasta
        git(["clean", "-fdq"], cwd=repo_dir)
    return errors[0] if loose else f"{CUT} {errors[0]}"


def misses_part(patch):
    """O patch traz menos arquivos ou linhas do que o total que o pedido manda escrever antes dele?"""
    start = re.search(r"(?m)^diff --git ", patch)
    total = SHORTSTAT.search(patch[:start.start()]) if start else None
    if not total:
        return False
    with tempfile.NamedTemporaryFile(suffix=".patch") as f:
        f.write(patch[start.start():].encode("utf-8", errors="surrogateescape"))
        f.flush()
        rows = (git(["apply", "--numstat", f.name], check=False).stdout
                or git(["apply", "--numstat", "--recount", f.name], check=False).stdout).splitlines()
    lines = [sum(int(n) for n in column if n.isdigit()) for column in zip(*(r.split("\t")[:2] for r in rows))] or [0, 0]
    # Sem nenhuma linha lida o patch tem outro defeito, que o git explica melhor.
    return bool(rows) and (len(rows), *lines) != tuple(int(n or 0) for n in total.groups()) and (
        len(rows) < int(total.group(1)) or sum(lines) < int(total.group(2) or 0) + int(total.group(3) or 0))


def is_truncated(patch):
    """O último trecho do patch tem menos linhas do que o cabeçalho dele promete?"""
    heads = list(re.finditer(r"(?m)^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@.*$", patch))
    if not heads:
        return False
    head = heads[-1]
    # Uma linha em branco do código vale nos dois lados, mesmo que o espaço do começo tenha se perdido.
    body = [line[:1] or " " for line in patch[head.end() + 1:].rstrip("\n").split("\n")]
    old = sum(mark in (" ", "-") for mark in body)
    new = sum(mark in (" ", "+") for mark in body)
    lost_old, lost_new = int(head.group(1) or 1) - old, int(head.group(2) or 1) - new
    # Linhas em branco do fim costumam sumir na cópia: faltam nos dois lados por igual e não fazem falta.
    return max(lost_old, lost_new) > 0 and (lost_old != lost_new or lost_old > 3)


def _match_line_endings(repo_dir, patch):
    """Um arquivo com finais de linha do Windows recebe um patch que perdeu os \\r no caminho: devolve os \\r."""
    parts = re.split(r"(?m)^(?=diff --git )", patch)
    for i, part in enumerate(parts):
        m = re.search(r"(?m)^--- a/(.+?)\t?$", part)
        target = Path(repo_dir) / m.group(1) if m else None
        if target and "\r\n" not in part and target.is_file() and b"\r\n" in target.read_bytes():
            head, sep, hunks = part.partition("\n@@")
            parts[i] = head + sep + re.sub(r"(?m)^([ +-].*)$", "\\1\r", hunks)
    return "".join(parts)


def _staged(repo_dir):
    # -z: nomes com acento ou espaço chegam inteiros. --no-renames: um arquivo movido aparece nos dois lugares.
    out = git(["diff", "--cached", "--name-only", "--no-renames", "-z"], cwd=repo_dir).stdout
    return [p for p in out.split("\0") if p]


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


def _script_error(data, path):
    """O erro de sintaxe de um JavaScript (solto ou dentro de uma página) ou de um script de shell, ou None.

    node --check e bash -n só leem, não executam. Sem o programa na máquina, não há conferência."""
    if path.endswith(".sh"):
        return _parse_error(["bash", "-n"], [".sh"], data)
    if path.endswith((".html", ".htm")):
        blocks = [body for kind, body in INLINE_SCRIPT.findall(data)
                  if not re.search(rb"(?i)\btype\s*=", kind) or re.search(rb"(?i)javascript|module", kind)]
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
                r = subprocess.run([*command, str(script)], capture_output=True, env=_safe_env(), timeout=60, check=False)
            except (OSError, subprocess.TimeoutExpired):
                return None
            if r.returncode == 0:
                return None
            lines = r.stderr.decode(errors="replace").replace(str(script), "trecho").splitlines()
            error = error or next((x for x in lines if "Error" in x), lines[0] if lines else "erro de sintaxe")
    # JSX não é JavaScript puro, mas é código normal em projetos React.
    return None if "Unexpected token '<'" in error else error[:300]


DEPENDENCIES = re.compile(r"(^|/)(requirements[^/]*\.txt|pyproject\.toml|setup\.(py|cfg)|Pipfile|package(-lock)?\.json|"
                          r"yarn\.lock|pnpm-lock\.yaml|pubspec\.(yaml|lock)|build\.gradle(\.kts)?|pom\.xml|go\.(mod|sum)|"
                          r"Cargo\.(toml|lock)|Gemfile(\.lock)?|composer\.(json|lock)|[^/]+\.csproj|Dockerfile)$")


HOST = re.compile(r"(?i)\b(?:https?|wss?|ftp)://([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})")
HARMLESS_HOST = re.compile(r"(^|\.)(example\.(com|org|net)|w3\.org|test|invalid|local|localhost)$")
DOC_PATH = re.compile(r"(?i)(\.(md|rst|txt)$|(^|/)(docs?|tests?)/|(^|/)test_)")


def worth_checking(repo_dir, files):
    """O que o dono deve olhar com atenção no commit preparado: o que ele instala ou não consegue ler no diff."""
    notes = []
    changed = [f for f in files if DEPENDENCIES.search(f)]
    if changed:
        notes.append("mudou o que o projeto instala (" + ", ".join(changed[:5]) + ")")
    numbers = git(["diff", "--cached", "--numstat", "--no-renames", "--diff-filter=A", "-z"], cwd=repo_dir).stdout
    binaries = [line.split("\t")[2] for line in numbers.split("\0") if line.startswith("-\t-\t")]
    if binaries:
        notes.append("trouxe arquivo binário novo (" + ", ".join(binaries[:5]) + ")")
    hosts = _new_hosts(repo_dir)
    if hosts:
        notes.append("passou a usar no código endereço novo da internet (" + ", ".join(hosts[:5]) + ")")
    return notes


def _new_hosts(repo_dir):
    """Sites que o commit preparado cita no código e que não apareciam em nenhum lugar do projeto."""
    diff = git(["diff", "--cached", "--no-color", "--no-ext-diff", "-U0"], cwd=repo_dir).stdout
    found, name = [], ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            name = line[6:]
        elif line.startswith("+") and not DEPENDENCIES.search(name) and not DOC_PATH.search(name):
            found += [h.lower() for h in HOST.findall(line)]
    return [h for h in dict.fromkeys(found) if not HARMLESS_HOST.search(h)
            and git(["grep", "-qiF", "-e", h, "HEAD"], cwd=repo_dir, check=False).returncode != 0]


def only_files(patch, paths):
    """Só as partes do patch que mexem nestes arquivos."""
    heads = {f"diff --git a/{p} b/{p}" for p in paths}
    parts = re.split(r"(?m)^(?=diff --git )", patch)
    return "".join(p for p in parts if _plain_name(p.split("\n", 1)[0].rstrip("\r")) in heads)


def _plain_name(head):
    """O git escreve nomes com acento entre aspas e em octal: "a/a\\303\\247ao.md". Volta ao nome normal."""
    if '"' not in head:
        return head
    raw = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), head.replace('"', ""))
    return raw.encode("latin-1", errors="replace").decode("utf-8", errors="replace")


def check_content(repo_dir, paths):
    """O que o GitHub recusaria ou que não pode ir para um repositório: credencial, arquivo enorme, atalho para fora."""
    problems = []
    root = Path(repo_dir).resolve()
    for path in paths:
        full = Path(repo_dir) / path
        if full.is_symlink():
            if root not in full.resolve().parents:
                problems.append(f"{path}: atalho para fora do projeto")
        elif full.is_file() and full.stat().st_size > MAX_FILE_MB * 2 ** 20:
            problems.append(f"{path}: arquivo com mais de {MAX_FILE_MB} MB")
    diff = git(["diff", "--cached", "--no-color", "--no-ext-diff", "-U0"], cwd=repo_dir).stdout
    name = "?"
    for line in diff.splitlines():
        if line.startswith("+++ "):
            name = line[6:]
        elif line.startswith("+") and SECRETS.search(line):
            problems.append(f"{name}: parece haver uma chave ou senha de verdade escrita no código. Se for só um "
                            "exemplo para teste, monte o valor em tempo de execução")
    return list(dict.fromkeys(problems))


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


def _safe_env():
    """O código testado veio da Manus: ele não vê chaves, senhas nem os arquivos de controle do GitHub Actions."""
    secret = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|(^|_)PAT($|_)", re.I)
    return {k: v for k, v in os.environ.items()
            if not secret.search(k) and not k.startswith(("MANUS_", "GH_", "GITHUB_", "ACTIONS_", "RUNNER_"))}


def _kill_tree(proc):
    """Encerra tudo o que os testes deixaram rodando."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    proc.wait()


def run_tests(cmd, cwd, timeout_s=1800):
    """(passou, fim da saída). passou é None quando não há comando de teste."""
    if not cmd:
        return None, "sem comando de teste configurado"
    # A saída vai para um arquivo: um processo esquecido pelos testes não prende o agente à espera dele.
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(cmd, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, env=_safe_env(), start_new_session=True)
        try:
            code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            _kill_tree(proc)
        if code is None:
            return False, f"testes passaram do tempo limite ({timeout_s // 60} min)"
        out.seek(max(0, out.seek(0, 2) - 3000))
        return code == 0, out.read().decode(errors="replace")
