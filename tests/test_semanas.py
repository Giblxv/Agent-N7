"""Semanas de uso sorteadas, para achar o que só aparece quando tudo se mistura.

O dono aceita, junta por fora, fecha, comenta, muda a main e quebra o CI; a Manus erra, para e fica sem créditos; o GitHub
cai. Depois de cada execução, confere o que nunca pode acontecer. CAOS=20 sorteia mais semanas que o padrão."""
import collections
import json
import os
import random
import re
import subprocess
import unittest

from apoio import REPO, Mundo, sh

EVENTOS = {"nada": 6, "merge": 2, "squash": 1, "fecha": 1, "main": 4, "pedido": 2, "desfaz": 2, "pausa": 1, "continua": 2,
           "status": 1, "ci": 1, "config": 1, "fecha issue": 1, "queda": 3, "sem créditos": 1}
DONO = ["git", "-c", "user.name=Dono", "-c", "user.email=d@x"]
QUEDAS = {"manus": ["/v2/task.create", "/v2/task.detail", "/v2/task.listMessages"],
          "github": [f"/repos/{REPO}/pulls", f"/repos/{REPO}"]}


class Vida:
    def __init__(self, semente, outro=False):
        self.r = random.Random(semente)
        self.m = Mundo({"cycles_total": 0, "focus": ["velocidade", "tela", "testes"]},
                       {f"m{i}.py": f"a = {i}\nb = {i}\nc = {i}\n" for i in range(12)},
                       max_cycles_per_run=2, max_failures_in_row=3)
        if outro:  # um segundo repositório, onde ninguém mexe, divide os ciclos com o primeiro
            self.m.outro_repo(cycles_total=0)
        self.m.manus.custo = 20
        self.m.manus.improvisa = self.resolve_conflito
        self.semente, self.eventos, self.n = semente, [], 0
        self.resultados = collections.Counter()

    # ------------------------------------------------------------ o dono

    def estado(self):
        return self.m.estado() if self.m.estado_path.exists() else {"runs": []}

    def branch(self):
        return (self.estado().get("work_branches") or {}).get(REPO, "manus/evolucao")

    def aberto(self):
        return next((p for p in self.m.github.prs[::-1] if p["state"] == "open"), None)

    def comenta(self, texto):
        self.m.github.conversa = [*self.m.github.conversa, (len(self.eventos), "OWNER", f"agente: {texto}")]

    def junta(self, squash):
        pr, pasta = self.aberto(), self.m.trabalho
        if not pr:
            return
        sh("git", "fetch", "-q", cwd=pasta)
        sh("git", "checkout", "-q", "-B", "main", "origin/main", cwd=pasta)
        juntou = subprocess.run([*DONO, "merge", "-q", "--squash" if squash else "--no-edit",
                                 f"origin/{pr['head']['ref']}"], cwd=pasta, capture_output=True)
        if juntou.returncode:
            sh("git", "reset", "-q", "--hard", "origin/main", cwd=pasta)
            return
        if squash:  # por fora: o PR continua aberto
            subprocess.run([*DONO, "commit", "-qm", "v2 (#9)"], cwd=pasta, capture_output=True)
        else:
            pr.update(state="closed", merged_at="2026-01-01T00:00:00Z")
        sh("git", "push", "-q", "origin", "main", cwd=pasta)

    def acontece(self, evento):
        r, m, passo = self.r, self.m, len(self.eventos)
        m.manus.creditos = 0 if evento == "sem créditos" else r.choice([60, 300])
        if evento in ("merge", "squash"):
            self.junta(evento == "squash")
        elif evento == "fecha" and self.aberto():
            self.aberto()["state"] = "closed"
        elif evento == "main":
            i = r.randrange(12)
            m.publica({f"m{i}.py": f'a = {i}\nb = "dono{passo}"\nc = {i}\n', f"d{passo}.py": "d = 1\n"})
        elif evento == "desfaz":
            self.comenta(f"desfazer {r.randint(1, max(1, self.estado().get('cycles', {}).get(REPO, 1)))}")
        elif evento in ("pedido", "pausa", "continua", "status"):
            self.comenta({"pedido": f"faça a coisa {passo}", "pausa": "pausar", "continua": "continuar"}.get(evento, evento))
        elif evento == "ci" and m.github.sha(self.branch()):
            m.github.checks = {m.github.sha(self.branch()): [{"id": 1, "name": "t", "conclusion": "failure"}]}
        elif evento == "config":
            m.cfg["pausado"] = not m.cfg.get("pausado")
        elif evento == "fecha issue" and m.github.issues:
            m.github.issues[-1]["state"] = "closed"
        elif evento == "queda":
            for servico, rotas in QUEDAS.items():
                for rota in rotas:
                    getattr(m, servico).falhas[rota].extend(
                        r.choice([None, None, 500, "cai", ("depois", "cai")]) for _ in range(5))

    # ------------------------------------------------------------ a Manus

    def resolve_conflito(self, pedido):
        if "(conflito)" not in pedido.get("title", "") or self.r.random() < .3:
            return None
        arquivos = re.findall(r"(?m)^  \* (\S+)$", pedido["message"]["content"][0]["text"])
        novo = {a: (self.m.arquivo(a, "main").decode() or "x = 1\n") + "# junto\n" for a in arquivos}
        return {"texto": '```json\n{"title": "Conflito", "plan": [], "summary": "ok"}\n```',
                "arquivos": {"changes.patch": self.m.patch(novo)}}

    def prepara_entregas(self):
        m = self.m
        m.manus.respostas.clear()
        for _ in range(2):
            self.n += 1
            base = self.branch() if m.github.sha(self.branch()) else "main"
            sorte, i = self.r.random(), self.r.randrange(12)
            if sorte < .12:
                m.manus.entrega("nada")
            elif sorte < .2:
                m.manus.entrega(status="error")
            elif sorte < .55:
                m.entrega_patch({f"m{i}.py": f'a = {i}\nb = "manus{self.n}"\nc = {i}\n'}, base, titulo=f"Muda {self.n}")
            else:
                m.entrega_patch({f"n{self.n}.py": f"n = {self.n}\n"}, base, titulo=f"Novo {self.n}")

    # ------------------------------------------------------------ o que nunca pode acontecer

    def passo(self):
        m = self.m
        evento = self.r.choices(list(EVENTOS), list(EVENTOS.values()))[0]
        self.eventos.append(evento)
        self.acontece(evento)
        self.prepara_entregas()
        main, antes = m.github.sha("main"), len(self.estado()["runs"])
        saida = m.roda()
        m.roda("avisar.py", GITHUB_REPOSITORY="dono/agente")
        m.saida, avisos = saida, m.saida
        e = m.estado()
        self.conferencia_dos_avisos(e, avisos)
        novos = e["runs"][antes:]
        for run in novos:
            self.resultados[run["result"].split(":")[0]] += 1
        problema = next((nome for nome, ruim in self.proibidos(e, novos, main) if ruim), None)
        if problema:
            raise AssertionError(f"{problema} (semente {self.semente}, eventos {self.eventos})\n{m.saida[-3500:]}")

    def conferencia_dos_avisos(self, e, saida):
        if "Não consegui avisar" in saida:
            return  # o GitHub caiu: fica para a próxima
        abertas = [i for i in self.m.github.issues if i["state"] == "open"]
        textos = [a["texto"] for a in (e.get("avisos") or {}).values()]
        certo = len(abertas) <= 1 and (bool(textos) or not abertas) and "Traceback" not in saida
        certo = certo and not any("pode entrar no main agora" in t and "ficou para trás" in " ".join(textos) for t in textos)
        if not certo:
            raise AssertionError(f"avisos errados: {textos} x {abertas} (semente {self.semente}, {self.eventos})\n{saida}")

    def proibidos(self, e, novos, main):
        m, runs = self.m, e["runs"]
        yield "erro sem tratamento", "Traceback" in m.saida
        yield "mexeu na main", m.github.sha("main") != main
        tarefas = [x["task"] for x in runs if x.get("task")]
        do_outro = [x for x in runs if x["repo"] != REPO]
        yield "um repositório parou de ser trabalhado", (
            self.m.github.outros and not e.get("pausados") and len(runs) > 12 and len(do_outro) < len(runs) // 4)
        runs, novos = ([x for x in lista if x["repo"] == REPO] for lista in (runs, novos))
        yield "tarefa paga e esquecida", set(m.manus.tarefas) - {*tarefas, (e.get("pendente") or {}).get("task")}
        yield "tarefa contada duas vezes", len(tarefas) != len(set(tarefas))
        ciclos = [x["cycle"] for x in runs]
        yield "ciclo repetido", ciclos != sorted(set(ciclos))
        branches = {p["head"]["ref"] for p in m.github.prs}
        yield "ciclo dado como feito sem o arquivo no branch", any(
            x["result"] == "commit" and x["title"].startswith("Novo")
            and not any(m.arquivo(f"n{x['title'].split()[1]}.py", b) for b in branches) for x in novos)
        seguidas = 0
        for x in runs:
            seguidas = 0 if x["result"] == "commit" else seguidas + x.get("title", "").startswith("Conflito")
            yield "pagou de novo pelo mesmo conflito", seguidas > 1
        largados = sum(x.get("title", "").startswith("Conflito") and x["result"] != "commit" for x in runs)
        abertos = sum(p["state"] == "open" for p in m.github.prs)
        yield "abriu PRs demais", abertos > 1 + largados + self.eventos.count("squash")
        pedidos = {str(i) for i, quem, texto in m.github.conversa if texto.startswith("agente: faça")}
        conhecidos = {*(e.get("na_fila", {}).get(REPO) or {}), *(e.get("pedidos", {}).get(REPO) or {})}
        yield "pedido do dono perdido", (runs and runs[0].get("pr") and "não consegui ler" not in m.saida
                                         and self.eventos[-1] != "queda" and pedidos - conhecidos)
        respostas = sum(texto.startswith("Anotado") for _, _, texto in m.github.conversa)
        yield "respondeu duas vezes ao mesmo pedido", respostas > len(pedidos)


def vive(semente, passos, outro=False):
    vida = Vida(semente, outro)
    try:
        for _ in range(passos):
            vida.passo()
        json.dumps(vida.m.estado())
        return dict(vida.resultados)
    finally:
        vida.m.fecha()


class Semanas(unittest.TestCase):
    def test_semanas_sorteadas(self):
        for semente in range(max(1, int(os.environ.get("CAOS", 6)) // 3)):
            with self.subTest(semente=semente):
                vive(semente, 10, outro=semente % 2 == 1)


if __name__ == "__main__":
    unittest.main()
