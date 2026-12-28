"""Conflito entre o branch de trabalho e a main: a Manus resolve, para o PR não ser abandonado com tudo o que tem.

É tentado uma vez. Se não der certo, os ciclos seguem num branch novo, como antes."""
import tempfile
from pathlib import Path

import pendente
from github import git
from manus import credits_used, file_attachment
from registro import clean, log
from resposta import parse_cycle, quiet
from sintaxe import check_syntax
from workspace import (ALWAYS_PROTECTED, CUT, SECRETS, apply_patch, is_protected, is_sensitive,
                       misses_part, only_files, run_tests)

MAX_FILES = 20  # acima disso resolver sai mais caro do que recomeçar
AREA = "conflito com a base"

PROMPT = """Você é um engenheiro de software sênior trabalhando de forma TOTALMENTE AUTÔNOMA no repositório
GitHub "{repo}". O branch {branch} entrou em conflito com o {base}. Sua única tarefa é resolver esse conflito.

- Clone e reproduza: git clone --branch {branch} https://github.com/{repo}.git repo && cd repo &&
  git fetch origin {base} && git merge origin/{base}
- Arquivos em conflito (o conteúdo, com as marcas, está no anexo conflito.txt):
{files}
- Entenda o que cada lado quis fazer e mantenha as DUAS intenções. Se forem incompatíveis, vale a do {base},
  que é onde o dono do projeto trabalha.
- Não faça nenhuma outra melhoria e não mexa em outros arquivos. Rode os testes: {test_hint}

ENTREGA (obrigatório)
1) Só dos arquivos em conflito, já resolvidos, a diferença em relação ao {base}:
   (git diff --shortstat origin/{base} -- <arquivos>; git diff origin/{base} -- <arquivos>) > changes.patch
   Anexe o changes.patch e coloque o patch também num bloco ```diff na resposta final.
2) Um bloco ```json neste formato:
{{
  "title": "Conflito com o {base} resolvido",
  "summary": "em português, o que cada lado queria e como ficou",
  "keep_base": ["arquivos que devem ficar exatamente como no {base}, sem nada do nosso branch"],
  "tests": "comando rodado e resultado"
}}
"""


class Conflict(Exception):
    """O branch de trabalho não combina com a base. files: {arquivo: conteúdo com as marcas de conflito}."""

    def __init__(self, branch, files):
        super().__init__(f"{branch} em conflito: {', '.join(files)}")
        self.branch, self.files = branch, files


def unmerged(workdir):
    out = git(["diff", "--name-only", "--diff-filter=U", "-z"], cwd=workdir, check=False).stdout
    return [p for p in out.split("\0") if p]


def read_conflict(workdir):
    """{arquivo: conteúdo com as marcas} do merge que acabou de falhar."""
    found = {}
    for path in unmerged(workdir):
        full = Path(workdir) / path
        found[path] = ("(conteúdo não enviado)" if is_sensitive(Path(path))
                       else full.read_bytes().decode("utf-8", errors="replace") if full.is_file()
                       else "(apagado de um lado)")
    return found


def worth_trying(state, repo, branch, files):
    return 0 < len(files) <= MAX_FILES and state.get("conflitos", {}).get(repo) != branch


def already_in_base(workdir, base, branch):
    """O trabalho do branch já entrou na base por outro caminho (outro PR, squash)? Devolve o commit, como texto, ou None.

    Procura um commit da base em que a maioria dos arquivos mudados no branch já estava igual à versão do branch."""
    start_point = git(["merge-base", f"origin/{base}", f"origin/{branch}"], cwd=workdir, check=False).stdout.strip()
    if not start_point:
        return None

    def differing(ref):
        out = git(["diff", "--name-only", "--no-renames", "-z", ref, f"origin/{branch}"], cwd=workdir).stdout
        return set(out.split("\0")) - {""}

    changed = differing(start_point)
    commits = git(["rev-list", "--first-parent", "-200", f"{start_point}..origin/{base}"], cwd=workdir).stdout.split()
    best, equal = None, 0
    for commit in reversed(commits):  # do mais antigo ao mais novo: o primeiro com a maior parte é o que trouxe tudo
        same = len(changed - differing(commit))
        if same > equal:
            best, equal = commit, same
    if not changed or equal < 0.6 * len(changed):
        return None
    return git(["show", "-s", "--format=%h, %s", best], cwd=workdir).stdout.strip()[:120]


def start(repo_cfg, client, state, cycle, conflict, base, private):
    """Cria a tarefa que resolve o conflito e a anota no histórico."""
    repo = repo_cfg["repo"]
    log(f"{conflict}. Pedindo para a Manus resolver, para não abandonar o PR.")
    title = f"Agent-N7: {repo.split('/')[-1]}, ciclo {cycle} (conflito)"
    prompt = PROMPT.format(repo=repo, branch=conflict.branch, base=base,
                           files="\n".join(f"  * {f}" for f in conflict.files),
                           test_hint=repo_cfg.get("test_command") or "descubra pelo README/CI")
    text = "\n\n".join(f"===== {name} =====\n{body}" for name, body in conflict.files.items())
    task_id = pendente.already_created(client, state, title) or client.create_task(
        prompt, [file_attachment("conflito.txt", text.encode("utf-8", errors="replace")[:400_000])], title,
        connectors=private)
    log(f"Ciclo {cycle}: tarefa Manus {task_id}, só para resolver o conflito")
    pendente.note(state, client, repo, task_id, base, private, cycle=cycle, conflito=list(conflict.files),
                  branch=conflict.branch)


def finish(repo_cfg, pending, task, github, push):
    """Faz o merge com os arquivos que a Manus resolveu e envia. Devolve o registro ou levanta Refused."""
    repo, base, branch = pending["repo"], pending["base"], pending["branch"]
    mark = f"Tarefa Manus: {pending['task']}"
    meta, patch = parse_cycle(task)
    rec = {"title": f"Conflito com o {base} resolvido", "area": AREA, "next_ideas": []}
    protected = [*ALWAYS_PROTECTED, *(repo_cfg.get("protected_paths") or [])]
    wanted = [f for f in pending["conflito"] if not is_protected(f, protected)]  # os protegidos ficam como na base

    owner = repo.split("/")[0]
    prs = github.api("GET", f"/repos/{repo}/pulls?state=open&head={owner}:{branch}")
    if not prs:
        log("O PR foi fechado enquanto a Manus resolvia o conflito; não há mais o que juntar.")
        return {**rec, "result": "sem mudanças"}
    rec["pr"] = prs[0].get("html_url")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        github.clone(repo, work, "--depth", "50", "--no-single-branch")
        github.fetch(repo, work, [base, branch], "--unshallow")
        if git(["log", f"origin/{branch}", "--fixed-strings", f"--grep={mark}", "--format=%H", "-1"],
               cwd=work).stdout.strip():
            return {**rec, "result": "commit"}
        solved = _solved_files(work, base, wanted, patch or "", meta, rec)
        git(["checkout", "-q", "-B", branch, f"origin/{branch}"], cwd=work)
        git(["merge", "--no-commit", "--no-ff", f"origin/{base}"], cwd=work, check=False)
        for path in pending["conflito"]:
            full = work / path
            data = solved.get(path, _show(work, f"origin/{base}", path))
            if data is None:
                full.unlink(missing_ok=True)
            else:
                full.parent.mkdir(parents=True, exist_ok=True)
                full.write_bytes(data)
        git(["add", "-A", "--", *pending["conflito"]], cwd=work)
        left = unmerged(work)
        if left:
            raise pendente.Refused("conflito novo", f"o {base} mudou enquanto você trabalhava e agora também há conflito "
                                   "em: " + ", ".join(left), rec, patch)
        problems = check_syntax(work, [f for f in wanted if (work / f).is_file()])
        if problems:
            raise pendente.Refused("erro de sintaxe", "; ".join(problems[:10]), rec, patch)
        ok, output = run_tests(repo_cfg.get("test_command") or "", work)
        if ok is False:
            raise pendente.Refused("testes falharam", output, rec, patch)
        git(["commit", "-m", clean(quiet(f"Ciclo {pending['cycle']}: conflito com o {base} resolvido\n\n"
                                         f"{meta['summary']}\n\n{mark}"))], cwd=work)
        git(["reset", "-q", "--hard"], cwd=work)
        git(["clean", "-fdq"], cwd=work)
        push(repo, github, branch, work)
    spent = credits_used(task)
    try:
        github.comment(repo, prs[0]["number"], quiet(
            f"### Ciclo {pending['cycle']}: conflito com o `{base}` resolvido\nArquivos: "
            + ", ".join(f"`{f}`" for f in pending["conflito"]) + f"\n\n{meta['summary']}\n\n"
            f"**Testes, segundo a Manus:** {meta['tests'] or 'não informou'}\n\n_Tarefa Manus `{pending['task']}`"
            + (f", {spent} créditos_" if spent is not None else "_")))
    except Exception as e:  # noqa: BLE001
        log("Não consegui comentar no PR:", e)
    return {**rec, "result": "commit"}


def _show(work, ref, path):
    """O arquivo como está em ref, em bytes, ou None se não existe lá."""
    r = git(["show", f"{ref}:{path}"], cwd=work, check=False, binary=True)
    return r.stdout if r.returncode == 0 else None


def _solved_files(work, base, wanted, patch, meta, rec):
    """{arquivo: conteúdo final, ou None se deve sumir}, aplicando o patch da Manus sobre a base."""
    if misses_part(patch):
        raise pendente.Refused("patch não aplicou", CUT, rec, patch)
    patch = only_files(patch, wanted)
    missing = [f for f in wanted if f not in meta["keep_base"] and not only_files(patch, [f])]
    if missing:
        raise pendente.Refused("faltou resolver", "o changes.patch não traz estes arquivos em conflito: "
                               + ", ".join(missing) + f'. Se algum deve ficar igual ao do {base}, ponha-o em "keep_base"',
                               rec, patch)
    git(["checkout", "-q", "--detach", f"origin/{base}"], cwd=work)
    if patch:
        error = apply_patch(work, patch)
        if error:
            raise pendente.Refused("patch não aplicou", f"o patch tem de ser em relação ao {base}. {error}", rec, patch)
    solved = {}
    for path in wanted:
        full = work / path
        solved[path] = full.read_bytes() if full.is_file() and not full.is_symlink() else None
        text = (solved[path] or b"").decode("utf-8", errors="replace")
        known = (_show(work, f"origin/{base}", path) or b"").decode("utf-8", errors="replace")
        if any(m.group(0) not in known for m in SECRETS.finditer(text)):
            raise pendente.Refused("conteúdo recusado", f"{path}: parece haver uma chave ou senha de verdade", rec, patch)
    git(["reset", "-q", "--hard"], cwd=work)
    git(["clean", "-fdq"], cwd=work)
    return solved


def fix_request():
    return ("O conflito ainda NÃO foi resolvido. Motivo: {result}.\n\n{detail}\n\n"
            "Corrija nesta mesma tarefa, gastando o mínimo: atualize os dois branches, refaça o merge, resolva todos os "
            "arquivos em conflito e entregue de novo, no mesmo formato do começo.")
