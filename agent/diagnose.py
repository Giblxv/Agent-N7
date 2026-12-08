"""Diagnóstico da API da Manus: NÃO cria tarefas e NÃO gasta créditos.

Consulta várias rotas sobre as últimas tarefas já concluídas e mostra no log o formato
de cada resposta, para descobrir onde ficam a resposta final e os arquivos da Manus.
"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from manus import AUTH_HEADER, BASE_URL, describe, extract_outputs  # noqa: E402
from run import STATE_PATH, load_keys  # noqa: E402


def raw_get(key, path):
    req = urllib.request.Request(BASE_URL + path, headers={AUTH_HEADER: key, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def preview(body):
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return f"(não é JSON) {body[:300]!r}"
    out = [describe(data) if isinstance(data, dict) else describe({"lista": data})]
    if isinstance(data, dict):
        texts, files = extract_outputs(data)
        for t in texts[:5]:
            out.append(f"    texto[{len(t)}]: {t[:400]!r}")
        for name, url in files[:5]:
            out.append(f"    arquivo: {name} -> {url.split('?')[0][:120]}")
    return "\n".join(out)


def main():
    keys = load_keys()
    state = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else {"runs": []}
    tasks = [r["task"] for r in state.get("runs", []) if r.get("task")][-2:]
    if not keys or not tasks:
        sys.exit("Faltam chaves da Manus ou tarefas no histórico para diagnosticar.")
    print(f"Diagnosticando as tarefas {tasks} (nenhuma tarefa nova será criada)\n")
    for tid in tasks:
        paths = [
            f"/v1/tasks/{tid}",
            f"/v1/tasks/{tid}?verbose=true",
            f"/v1/tasks/{tid}?include_output=true",
            f"/v1/tasks/{tid}?convert=true",
            f"/v1/tasks/{tid}/messages",
            f"/v1/tasks/{tid}/events",
            f"/v1/tasks/{tid}/output",
            f"/v1/tasks/{tid}/attachments",
            f"/v1/tasks/{tid}/files",
            f"/v1/files?task_id={tid}",
            f"/v2/tasks/{tid}",
        ]
        for path in paths:
            # tenta com cada chave: a tarefa pertence à conta que a criou
            for i, key in enumerate(keys, 1):
                code, body = raw_get(key, path)
                if code == 404 and i < len(keys):
                    continue
                print(f"=== GET {path}  (chave #{i}) -> HTTP {code}")
                print(preview(body) if code == 200 else body[:300])
                print()
                break
    for path in ["/v1/tasks?limit=3", "/v1/tasks?limit=3&order=desc", "/v1/files?limit=5"]:
        code, body = raw_get(keys[0], path)
        print(f"=== GET {path} -> HTTP {code}")
        print(preview(body) if code == 200 else body[:300])
        print()


if __name__ == "__main__":
    main()
