"""Lê a resposta da Manus num ciclo: o patch e os campos do JSON, venham como vierem."""
import re

from manus import describe, download, extract_outputs
from registro import log
from workspace import find_json


def _find_patch(text):
    """Acha um diff no texto: num bloco de código ou solto (começando em 'diff --git')."""
    # Dentro de um diff toda linha começa com espaço, + ou -: só ``` no começo da linha fecha o bloco.
    # Assim um patch que mexe em Markdown com blocos de código não chega cortado.
    for m in re.finditer(r"^(`{3,})[^\n`]*\n(.*?)^\1`*[ \t]*$", text, re.S | re.M):
        if re.search(r"^diff --git |^--- (a/|/dev/null)", m.group(2), re.M):
            return m.group(2)
    m = re.search(r"^diff --git ", text, re.M)
    if m:
        return re.split(r"^```", text[m.start():], maxsplit=1, flags=re.M)[0]
    return None


def _find_meta(text):
    # O patch pode trazer JSON do próprio projeto: procura fora dele, e primeiro pelo formato completo.
    text = re.sub(r"^```diff\s*\n.*?^```", "", text, flags=re.S | re.M)
    return (find_json(text, lambda d: "title" in d and ("plan" in d or "summary" in d or "files" in d))
            or find_json(text, lambda d: "title" in d or "plan" in d or "files" in d)
            or _loose_meta(text))


FIELDS = ("title", "area", "benefit", "how_to_check", "plan", "summary", "tests", "next_ideas", "keep_base")


def _loose_meta(text):
    """Os campos de um JSON com defeito (aspas soltas, vírgula sobrando, cortado no fim), lidos um a um."""
    heads = list(re.finditer(rf'["“”]({"|".join(FIELDS)})["“”]\s*:', text))
    if not any(h.group(1) == "title" for h in heads) or len(heads) < 3:
        return None
    meta = {}
    for head, following in zip(heads, [*heads[1:], None]):
        value = text[head.end():following.start() if following else len(text)].split("\n```")[0].strip()
        if value.startswith("["):
            meta[head.group(1)] = [_unquote(v) for v in re.findall(r'["“”]((?:\\.|[^"“”\\])*)["“”]', value)]
        else:
            value = re.sub(r"\s*//[^\n]*$", "", value)
            value = re.sub(r'["“”],\s*["“”]?\w*$', "", value)  # cortado no meio do campo seguinte
            meta[head.group(1)] = _unquote(re.sub(r'^["“”]|["“”]?\s*[,}\]\s]*$', "", value))
    return meta


def _unquote(value):
    return re.sub(r"\\([n\"])", lambda m: "\n" if m.group(1) == "n" else m.group(1), value)


def parse_cycle(task):
    """(meta, patch) da resposta. Vale sempre a versão mais nova: a Manus pode anexar rascunhos antes."""
    texts, files = extract_outputs(task)
    patch, meta = None, None
    files.reverse()
    files.sort(key=lambda f: not f[0].lower().endswith((".patch", ".diff")))  # os patches primeiro
    for name, url in files:
        low = name.lower()
        if not low.endswith((".patch", ".diff", ".json", ".txt", ".md")) and "." in low[-6:]:
            continue
        if patch is not None and (meta is not None or low.endswith((".patch", ".diff"))):
            continue
        try:
            # surrogateescape guarda os bytes como vieram: o patch pode tocar arquivos fora de UTF-8.
            body = download(url).decode("utf-8", errors="surrogateescape")
        except Exception as e:  # noqa: BLE001
            log("Falha ao baixar", name, e)
            continue
        if patch is None:
            # O pedido manda pôr o total de arquivos e linhas antes do patch.
            patch = body if re.match(r"\s*(\d+ files? changed.*\s+)?diff --git", body) else _find_patch(body)
        if meta is None and not low.endswith((".patch", ".diff")):
            meta = _find_meta(body)
    for t in reversed(texts):
        if meta is None:
            meta = _find_meta(t)
        if patch is None:
            patch = _find_patch(t)
    if meta is None:
        meta = {"title": "", "summary": "\n".join(texts)[-3000:]}
    if patch is None:
        log(f"Nenhum patch encontrado. {len(texts)} texto(s), {len(files)} arquivo(s): "
            f"{[n for n, _ in files][:10]}")
        log("Estrutura da resposta da Manus:", describe(task))
        if texts:
            log("Fim do último texto da Manus:", texts[-1][-1500:].replace("\n", " | "))
    return clean_meta(meta), patch


def clean_meta(meta):
    """Deixa cada campo no formato esperado, venha ele como vier (vazio, número, texto no lugar de lista)."""
    def text(value, limit):
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value)
        value = "" if value is None else str(value)
        return value.encode("utf-8", errors="replace").decode().strip()[:limit]

    def items(value, limit):
        if isinstance(value, str):
            value = value.splitlines()
        return [t for t in (text(v, limit) for v in value) if t] if isinstance(value, (list, tuple)) else []

    return {"title": " ".join(text(meta.get("title"), 150).split()), "area": text(meta.get("area"), 200),
            "benefit": " ".join(text(meta.get("benefit"), 300).split()),
            "how_to_check": " ".join(text(meta.get("how_to_check"), 400).split()),
            "summary": text(meta.get("summary"), 6000), "tests": text(meta.get("tests"), 2000),
            "plan": items(meta.get("plan"), 500)[:60], "next_ideas": items(meta.get("next_ideas"), 200)[:5],
            "files": meta.get("files"), "keep_base": items(meta.get("keep_base"), 300)}


def title_from_files(files):
    """Um nome para o ciclo que veio sem título."""
    names = [f.rsplit("/", 1)[-1] for f in files]
    return "Mudanças em " + ", ".join(names[:3]) + (f" e mais {len(names) - 3}" if len(names) > 3 else "")


def quiet(text):
    """Tira do texto o que faria o GitHub agir: menção que notifica alguém e "fixes #12", que fecha issue."""
    text = re.sub(r"(?<![\w`./])@(?=[A-Za-z0-9])", "@\u200b", text)
    return re.sub(r"(?i)\b((?:close|fixe?|resolve)[sd]?:?\s+)(?=#\d|[\w.-]+/[\w.-]+#\d|https?://github)",
                  "\\1\u200b", text)
