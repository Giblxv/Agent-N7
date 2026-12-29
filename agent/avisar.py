"""Avisa o dono quando algo só anda com ele: abre uma issue neste repositório, que o GitHub manda por e-mail e para o
celular, e a fecha quando o problema acaba. Quem olha só o PR não veria o painel."""
import os
import re

import history
from github import GitHub
from registro import clean, log, protect
from resposta import quiet

TITLE = "O Agente N7 precisa de você"
MARK = re.compile(r"<!-- agente-n7:avisos(.*?)-->", re.S)  # guarda quais problemas já foram avisados


def main():
    home, token = os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GH_TOKEN", "")
    if not home or not token:
        return
    protect(token)
    github = GitHub(token)
    notes = {" ".join(key.replace("|", "/").replace("--", "-").split()): quiet(clean(note.get("texto")))
             for key, note in (history.load().get("avisos") or {}).items()}
    issues = github.api("GET", f"/repos/{home}/issues?state=all&creator=github-actions%5Bbot%5D&per_page=50")
    for news in history.load().get("recados") or []:
        mark = f"<!-- agente-n7:recado {news['id']} -->"
        if not any(mark in str(i.get("body") or "") for i in issues):
            made = github.api("POST", f"/repos/{home}/issues", {
                "title": "Notícia do pedido que você fez ao Agente N7",
                "body": f"{mark}\n@{home.split('/')[0]}, {quiet(clean(news['texto']))}"})
            github.api("PATCH", f"/repos/{home}/issues/{made['number']}", {"state": "closed"})
    last = next((i for i in issues if MARK.search(str(i.get("body") or "")) and not i.get("pull_request")), None)
    told = [k.strip() for k in MARK.search(last["body"]).group(1).split("|") if k.strip()] if last else []
    is_open = bool(last) and last["state"] == "open"
    new = [key for key in notes if key not in told]
    owner = home.split("/")[0]
    body = (f"<!-- agente-n7:avisos {'|'.join(notes)} -->\n@{owner}, isto só anda com você:\n\n"
            + "\n".join(f"- {text}" for text in notes.values())
            + f"\n\nO [painel](https://github.com/{home}/blob/main/state/PAINEL.md) mostra a situação completa. "
              "Esta issue se fecha sozinha quando tudo estiver resolvido.")

    if not notes:
        if told:  # também quando você já a fechou: se o problema voltar, é um aviso novo
            changes = {"body": MARK.sub("<!-- agente-n7:avisos -->", last["body"], count=1)}
            if is_open:
                github.comment(home, last["number"], "Resolvido, obrigado.")
                changes["state"] = "closed"
            github.api("PATCH", f"/repos/{home}/issues/{last['number']}", changes)
            log("Avisos resolvidos.")
    elif is_open:
        if set(told) != set(notes):
            github.api("PATCH", f"/repos/{home}/issues/{last['number']}", {"body": body})
        if new:
            github.comment(home, last["number"],
                           f"@{owner}, apareceu mais isto:\n\n" + "\n".join(f"- {notes[key]}" for key in new))
            log("Avisei você na issue já aberta.")
    elif new:
        made = github.api("POST", f"/repos/{home}/issues", {"title": TITLE, "body": body})
        log("Avisei você numa issue:", made.get("html_url"))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        log("Não consegui avisar por issue (o painel mostra o mesmo):", e)
