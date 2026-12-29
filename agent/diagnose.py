"""Diagnóstico da API da Manus: NÃO cria tarefas e NÃO gasta créditos.

Consulta várias rotas sobre as últimas tarefas já concluídas e mostra no log o formato
de cada resposta, para descobrir onde ficam a resposta final e os arquivos da Manus.
"""
import contextlib
import datetime as dt
import io
import json
import os
import sys
import urllib.error
import urllib.request

import history
import settings
from github import GitHub
from manus import AUTH_HEADER, BASE_URL, ManusClient, ManusError
from registro import clean, protect, step_summary, when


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
            for header in dict.fromkeys(["x-manus-api-key", AUTH_HEADER]):
                code, body = 0, ""
                for i, key in enumerate(keys, 1):
                    code, body = raw_get(key, path, header=header)
                    if code in (401, 403, 404) and i < len(keys):
                        continue
                    break
                print(f"=== GET {path}  (header {header}, chave #{i}) -> HTTP {code}")
                try:
                    print(clean(json.dumps(shorten(json.loads(body)), ensure_ascii=False, indent=1)[:20000]))
                except json.JSONDecodeError:
                    print(clean(body[:500]))
                print()
                if code == 200:
                    break


def github_report(cfg):
    """O token do GitHub enxerga cada repositório e pode escrever nele? Só leitura."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    protect(token)
    print("=== GITHUB ===")
    if not token:
        print("Falta o token: crie o segredo GH_PAT.\n")
        return
    github = GitHub(token)
    for repo in settings.repos(cfg):
        try:
            info = github.repo_info(repo["repo"])
        except RuntimeError as e:
            print(f"{repo['repo']}: {clean(e)}")
            continue
        can_push = (info.get("permissions") or {}).get("push")
        print(f"{repo['repo']}: {'privado' if info.get('private') else 'público'}, "
              + ("o token pode enviar código." if can_push else "o token NÃO pode enviar código. Dê a ele "
                 "Contents: Read and write e Pull requests: Read and write."))
    if github.expires:
        print(f"O token vence em {when(github.expires)}.")
    print()


def credits_report(keys, cfg):
    print("=== SALDO POR CHAVE ===")
    for i, key in enumerate(keys, 1):
        client = ManusClient(key, **settings.client_options(cfg))
        balance = client.available_credits()
        if client.rejected:
            print(f"Chave #{i}: a Manus recusou esta chave.")
            continue
        renew = f", renova em {when(dt.datetime.fromtimestamp(client.next_refresh, dt.timezone.utc))}" \
            if client.next_refresh else ""
        print(f"Chave #{i}: {'não consegui consultar' if balance is None else f'{balance} créditos'}{renew}")
    print()


def skills_report(keys, cfg):
    """Mostra as skills de cada chave e quais das configuradas serão usadas (só leitura)."""
    options = settings.client_options(cfg)
    wanted = options["force_skills"] + options["enable_skills"]
    print("=== SKILLS POR CHAVE ===")
    for i, key in enumerate(keys, 1):
        client = ManusClient(key, **options)
        try:
            skills = client.list_skills()
        except ManusError as e:
            print(f"Chave #{i}: skill.list falhou: {e}")
            continue
        names = [str(s.get("name") or s.get("title") or s.get("id")) for s in skills]
        print(f"Chave #{i}: {len(skills)} skills na conta: {', '.join(names) or '(nenhuma)'}")
        if skills:
            print("  formato:", json.dumps(shorten(skills[0], 120), ensure_ascii=False)[:1500])
        force, enable, used = client.resolve_skills(skills)
        print(f"  usadas nos ciclos: {', '.join(used) or '(nenhuma)'}"
              f" | forçadas: {len(force)} | disponíveis: {len(enable)}")
        missing = [n for n in wanted if n.lower() not in {u.lower() for u in used}]
        if missing:
            print(f"  configuradas mas não encontradas nesta conta: {', '.join(missing)}")
    print()


def main():
    cfg = settings.load_config()
    keys = settings.limit_keys(settings.load_keys(), cfg)  # as mesmas chaves que o agente usa, nenhuma a mais
    protect(*settings.load_keys())
    report = io.StringIO()
    with contextlib.redirect_stdout(report):
        github_report(cfg)
        if keys:
            credits_report(keys, cfg)
            skills_report(keys, cfg)
    print(report.getvalue())
    step_summary(f"## Diagnóstico\n\n```text\n{report.getvalue().strip()}\n```")
    tasks = [r["task"] for r in history.load()["runs"] if r.get("task")][-2:]
    if not keys:
        sys.exit("Nenhuma chave da Manus para diagnosticar.")
    if not tasks:
        print("O histórico ainda não tem tarefas para consultar.")
        return
    print(f"Diagnosticando as tarefas {tasks} (nenhuma tarefa nova será criada)\n")
    probe_v2(keys, tasks)
    if os.environ.get("DIAGNOSTICO_DOCS"):  # são centenas de KB no log: só quando a API mudar
        docs_v2()


if __name__ == "__main__":
    try:
        main()
    except settings.ConfigError as e:
        sys.exit(f"Arrume o config.json: {e}")
