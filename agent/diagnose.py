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
from manus import AUTH_HEADER, BASE_URL, ManusClient, ManusError, describe, extract_outputs  # noqa: E402
from run import CONFIG_PATH, STATE_PATH, load_keys  # noqa: E402


def raw_get(key, path, header=AUTH_HEADER, base=BASE_URL):
    req = urllib.request.Request(base + path, headers={header: key, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def shorten(x, n=400):
    """Mostra a estrutura inteira, cortando só textos longos."""
    if isinstance(x, dict):
        return {k: shorten(v, n) for k, v in x.items()}
    if isinstance(x, list):
        return [shorten(v, n) for v in x[:40]] + ([f"... +{len(x) - 40}"] if len(x) > 40 else [])
    if isinstance(x, str) and len(x) > n:
        return x[:n] + f"... [{len(x)} chars]"
    return x


def docs_v2():
    """Baixa a especificação OpenAPI v2 da Manus (o runner do GitHub alcança o site de docs)."""
    for url in ["https://open.manus.ai/docs/v2/openapi_v2.json", "https://open.manus.im/docs/v2/openapi_v2.json"]:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "agent-n7"})
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read().decode(errors="replace")
            print(f"=== OPENAPI V2 ({url}, {len(body)} bytes) ===")
            print("<<<OPENAPI_BEGIN")
            print(body)
            print("OPENAPI_END>>>\n")
            return
        except Exception as e:  # noqa: BLE001
            print(f"Não consegui baixar {url}: {e}")


def probe_v2(keys, tasks):
    """API v2: task.detail e task.listMessages (só leitura)."""
    for tid in tasks:
        for path in [f"/v2/task.detail?task_id={tid}",
                     f"/v2/task.listMessages?task_id={tid}&order=asc&limit=100"]:
            for header in ["x-manus-api-key", AUTH_HEADER]:
                code, body = 0, ""
                for i, key in enumerate(keys, 1):
                    code, body = raw_get(key, path, header=header)
                    if code in (401, 403, 404) and i < len(keys):
                        continue
                    break
                print(f"=== GET {path}  (header {header}, chave #{i}) -> HTTP {code}")
                try:
                    print(json.dumps(shorten(json.loads(body)), ensure_ascii=False, indent=1)[:20000])
                except json.JSONDecodeError:
                    print(body[:500])
                print()
                if code == 200:
                    break


def skills_report(keys, cfg):
    """Mostra as skills de cada chave e quais das configuradas serão usadas (só leitura)."""
    sk = cfg.get("skills") or {}
    print("=== SKILLS POR CHAVE ===")
    for i, key in enumerate(keys, 1):
        client = ManusClient(key, force_skills=sk.get("force", []), enable_skills=sk.get("enable", []))
        try:
            skills = client.list_skills()
        except ManusError as e:
            print(f"Chave #{i}: skill.list falhou: {e}")
            continue
        names = [str(s.get("name") or s.get("title") or s.get("id")) for s in skills]
        print(f"Chave #{i}: {len(skills)} skills na conta: {', '.join(names) or '(nenhuma)'}")
        if skills:
            print("  formato:", json.dumps(shorten(skills[0], 120), ensure_ascii=False)[:1500])
        client._skills = skills
        force, enable, used = client.resolve_skills()
        wanted = sk.get("force", []) + sk.get("enable", [])
        print(f"  usadas nos ciclos: {', '.join(used) or '(nenhuma)'}"
              f" | forçadas: {len(force)} | disponíveis: {len(enable)}")
        missing = [n for n in wanted if n.lower() not in {u.lower() for u in used}]
        if missing:
            print(f"  configuradas mas não encontradas nesta conta: {', '.join(missing)}")
    print()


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
    cfg = json.loads(CONFIG_PATH.read_text())
    if keys:
        skills_report(keys, cfg)
    state = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else {"runs": []}
    tasks = [r["task"] for r in state.get("runs", []) if r.get("task")][-2:]
    if not keys or not tasks:
        sys.exit("Faltam chaves da Manus ou tarefas no histórico para diagnosticar.")
    print(f"Diagnosticando as tarefas {tasks} (nenhuma tarefa nova será criada)\n")
    probe_v2(keys, tasks)
    docs_v2()
    if "--v1" not in sys.argv:
        return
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
