"""O clone de trabalho: o que vai dele para a Manus, o que a Manus devolve e os testes."""
import json
import os
import re
import subprocess
from pathlib import Path

from registro import log

TEXT_EXT = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".go", ".rs",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".dart", ".lua", ".sh",
    ".html", ".css", ".scss", ".vue", ".svelte", ".sql", ".json", ".yml", ".yaml",
    ".toml", ".md", ".txt", ".cfg", ".ini", ".gradle", ".xml",
}
SKIP_DIRS = {".git", "node_modules", "dist", "build", "venv", ".venv", "__pycache__",
             "vendor", ".next", "target", "coverage", ".idea", ".vscode"}
SKIP_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock"}


def build_context(repo_dir, max_bytes, max_file_bytes):
    tree, chunks, used = [], [], 0
    for path in sorted(repo_dir.rglob("*")):
        rel = path.relative_to(repo_dir)
        if any(p in SKIP_DIRS for p in rel.parts) or not path.is_file():
            continue
        tree.append(str(rel))
        if path.suffix.lower() not in TEXT_EXT or path.name in SKIP_FILES:
            continue
        size = path.stat().st_size
        if size > max_file_bytes or used + size > max_bytes:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        chunks.append(f"\n===== FILE: {rel} =====\n{text}")
        used += size
    header = "ÁRVORE DE ARQUIVOS:\n" + "\n".join(tree[:3000])
    return header + "\n\nCONTEÚDO:\n" + "".join(chunks)


def find_json(text, accept):
    """Primeiro objeto JSON do texto (num bloco de código ou solto) que passa em accept."""
    for block in re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S) + [text]:
        start, end = block.find("{"), block.rfind("}")
        if start < 0 or end <= start:
            continue
        try:
            data = json.loads(block[start:end + 1])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and accept(data):
            return data
    return None


def write_files(repo_dir, files):
    """Grava os arquivos completos enviados pela Manus, só dentro do repositório. Devolve o que mudou."""
    applied = []
    root = Path(repo_dir).resolve()
    for f in files:
        rel = str(f.get("path", "")).strip().lstrip("/")
        target = (root / rel).resolve()
        if not rel or root not in target.parents or ".git" in Path(rel).parts:
            log("Ignorando caminho inseguro:", rel)
        elif f.get("action") == "delete":
            if target.exists():
                target.unlink()
                applied.append(f"remove {rel}")
        elif isinstance(f.get("content"), str):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f["content"], encoding="utf-8")
            applied.append(f"edita {rel}")
    return applied


def run_tests(cmd, cwd):
    """(passou, fim da saída). O código veio da Manus: roda SEM as chaves no ambiente."""
    if not cmd:
        return True, "sem comando de teste configurado"
    safe_env = {k: v for k, v in os.environ.items()
                if not k.startswith("MANUS_API_KEY") and k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    try:
        t = subprocess.run(cmd, shell=True, cwd=cwd, text=True, capture_output=True,
                           env=safe_env, timeout=1800)
    except subprocess.TimeoutExpired:
        return False, "testes passaram do tempo limite (30 min)"
    return t.returncode == 0, (t.stdout + t.stderr)[-3000:]
