"""Confere pedidos e respostas contra as especificações publicadas da Manus e do GitHub (só o que o agente usa).

Vale para todos os testes: um campo que a API de verdade não conhece derruba o teste em que ele apareceu."""
import json
import re
from pathlib import Path

API = json.loads((Path(__file__).with_name("manus_api.json")).read_text(encoding="utf-8"))
GITHUB = json.loads((Path(__file__).with_name("github_api.json")).read_text(encoding="utf-8"))
TIPOS = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list,
         "null": type(None)}


def problemas(valor, forma, onde):
    if "$ref" in forma:
        forma = API["tipos"][forma["$ref"]]
    for chave in ("oneOf", "anyOf"):
        if chave in forma:
            erros = [problemas(valor, f, onde) for f in forma[chave]]
            return [] if not all(erros) else min(erros, key=len)
    achados = []
    tipos = forma.get("type")
    if tipos:
        tipos = tipos if isinstance(tipos, list) else [tipos]
        if not any(isinstance(valor, TIPOS[t]) and (t == "boolean" or not isinstance(valor, bool)) for t in tipos):
            return [f"{onde}: devia ser {'/'.join(tipos)}, veio {valor!r:.80}"]
    if "enum" in forma and valor not in forma["enum"]:
        achados.append(f"{onde}: {valor!r:.80} não está entre {forma['enum']}")
    if "pattern" in forma and isinstance(valor, str) and not re.search(forma["pattern"], valor):
        achados.append(f"{onde}: {valor!r:.80} não segue {forma['pattern']}")
    if isinstance(valor, dict) and "properties" in forma:
        achados += [f"{onde}.{c}: a API não tem este campo" for c in valor if c not in forma["properties"]]
        achados += [f"{onde}.{c}: falta" for c in forma.get("required", []) if c not in valor]
        for c, v in valor.items():
            if c in forma["properties"]:
                achados += problemas(v, forma["properties"][c], f"{onde}.{c}")
    if isinstance(valor, list) and "items" in forma:
        for i, v in enumerate(valor):
            achados += problemas(v, forma["items"], f"{onde}[{i}]")
    return achados


def confere_pedido(metodo, rota, params, corpo):
    regra = API["rotas"].get(f"{metodo} {rota}")
    if regra is None:
        return [f"{metodo} {rota}: a API não tem esta rota"]
    return _pedido(regra, rota, params, corpo)


def _pedido(regra, rota, params, corpo):
    if "pedido" in regra:
        return problemas(corpo, regra["pedido"], rota)
    achados = [f"{rota}: falta {n}" for n, f in regra["params"].items() if f.get("obrigatorio") and n not in params]
    for nome, valor in params.items():
        forma = regra["params"].get(nome)
        if forma is None:
            achados.append(f"{rota}: a API não tem o parâmetro {nome}")
            continue
        if "integer" in (forma.get("type") or "") and valor.isdigit():
            valor = int(valor)
        achados += problemas(valor, forma, f"{rota}?{nome}")
    return achados


def confere_resposta(metodo, rota, corpo):
    return problemas(corpo, API["rotas"][f"{metodo} {rota}"]["resposta"], f"resposta de {rota}")


def confere_github(metodo, rota, params, corpo, status, resposta):
    achada = next((r for r in GITHUB if re.fullmatch(re.sub(r"\{\w+\}", "[^/]+", r), f"{metodo} {rota}")), None)
    if achada is None:
        return [f"{metodo} {rota}: o GitHub não tem esta rota"]
    regra = GITHUB[achada]
    achados = _pedido(regra, rota, params, corpo)
    if status < 300:
        achados += [] if status == regra["status"] else [f"{rota}: o GitHub responde {regra['status']}, e não {status}"]
        achados += problemas(resposta, regra["resposta"], f"resposta de {rota}")
    return achados
