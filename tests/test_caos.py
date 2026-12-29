"""Falhas sorteadas: em qualquer ordem de quedas, nada é pago duas vezes e nada se perde ou vaza.

CAOS=200 python3 -m unittest tests/test_caos.py roda mais sorteios que o padrão."""
import json
import os
import random
import signal
import subprocess
import sys
import time
import unittest

from apoio import REPO, TOKEN, Mundo

RODADAS = int(os.environ.get("CAOS", 6))
ROTAS_MANUS = ["/v2/usage.availableCredits", "/v2/task.create", "/v2/task.detail", "/v2/task.listMessages",
               "/v2/task.list", "/v2/task.sendMessage", "/arquivo/Tarefa0000000000000001/changes.patch"]
ROTAS_GITHUB = [f"/repos/{REPO}", f"/repos/{REPO}/pulls", f"/repos/{REPO}/issues/1/comments",
                f"/repos/{REPO}/pulls/1"]


class Caos(unittest.TestCase):
    def confere(self, m, semente, tarefas=1):
        dica = f"semente {semente}\n{m.saida}"
        self.assertLessEqual(len(m.manus.tarefas), tarefas, dica)
        self.assertEqual(m.commits("main"), ["mudança do dono"], dica)
        json.loads(m.estado_path.read_text())
        self.assertNotIn(TOKEN, m.saida + m.estado_path.read_text(), dica)
        self.assertNotIn("Traceback", m.saida, dica)
        self.assertLessEqual(sum(c.startswith("Ciclo 1:") for c in m.commits()), 1, dica)

    def test_quedas_sorteadas(self):
        for semente in range(RODADAS):
            with self.subTest(semente=semente):
                r = random.Random(semente)
                m = Mundo(max_failures_in_row=3)
                try:
                    m.entrega_patch({"app.py": f"x = {semente}\n"})
                    for servidor, rotas in ((m.manus, ROTAS_MANUS), (m.github, ROTAS_GITHUB)):
                        for rota in rotas:
                            for _ in range(6):
                                servidor.falhas[rota].append(r.choice(
                                    [None, None, None, None, "cai", 500, 503, ("depois", "cai")]))
                    m.roda()
                    self.confere(m, semente)
                    if m.estado()["runs"] and m.ultimo()["result"] == "commit":
                        self.assertEqual(m.arquivo("app.py"), f"x = {semente}\n".encode())
                        self.assertEqual(len(m.github.prs), 1)
                finally:
                    m.fecha()

    def test_correcao_com_quedas_sorteadas(self):
        """A primeira entrega não serve: a correção tem de sobreviver às mesmas quedas."""
        for semente in range(RODADAS):
            with self.subTest(semente=semente):
                r = random.Random(1000 + semente)
                m = Mundo()
                try:
                    m.manus.entrega("esqueci o patch")
                    m.entrega_patch({"app.py": f"x = {semente}\n"}, correcao=True)
                    for rota in ROTAS_MANUS:
                        for _ in range(8):
                            m.manus.falhas[rota].append(r.choice(
                                [None, None, None, "cai", 500, ("depois", "cai")]))
                    m.roda()
                    self.confere(m, semente)
                    chegaram = [e for t in m.manus.tarefas.values() for e in t.get("extra", [])
                                if e["type"] == "user_message"]
                    self.assertLessEqual(len(chegaram), 1, m.saida)
                    self.assertIn(m.ultimo()["result"].split(":")[0], ("commit", "sem patch", "erro manus"), m.saida)
                finally:
                    m.fecha()

    def test_conflito_com_quedas_sorteadas(self):
        """Resolver o conflito também sobrevive às quedas: nada do branch nem da main se perde."""
        for semente in range(RODADAS):
            with self.subTest(semente=semente):
                r = random.Random(2000 + semente)
                m = Mundo({"cycles_total": 0}, max_cycles_per_run=1)
                try:
                    m.entrega_patch({"app.py": "x = 1\n", "b.py": "b = 1\n"})
                    m.roda()
                    m.publica({"app.py": "x = 'dono'\n", "dono.py": "d = 1\n"})
                    m.manus.creditos = 300
                    m.entrega_patch({"app.py": f"x = {semente}\n"})
                    for servidor, rotas in ((m.manus, ROTAS_MANUS), (m.github, ROTAS_GITHUB)):
                        for rota in rotas:
                            for _ in range(6):
                                servidor.falhas[rota].append(r.choice([None, None, None, "cai", 500, ("depois", "cai")]))
                    for _ in range(4):
                        m.roda()
                        if m.ultimo()["cycle"] == 2:
                            break
                    self.assertEqual((m.ultimo()["cycle"], m.ultimo()["result"]), (2, "commit"), f"{semente} {m.saida}")
                    self.assertEqual(len(m.manus.tarefas), 2, m.saida)
                    self.assertEqual([m.arquivo(a) for a in ("app.py", "b.py", "dono.py")],
                                     [f"x = {semente}\n".encode(), b"b = 1\n", b"d = 1\n"], m.saida)
                    self.assertEqual(len(m.github.prs), 1)
                finally:
                    m.fecha()

    def test_execucao_morta_a_qualquer_momento(self):
        for semente in range(RODADAS):
            with self.subTest(semente=semente):
                m = Mundo()
                try:
                    m.entrega_patch({"app.py": f"x = {semente}\n"}, consultas=8)
                    (m.n7 / "config.json").write_text(json.dumps(m.cfg))
                    p = subprocess.Popen([sys.executable, "agent/run.py"], cwd=m.n7, env=m.ambiente(),
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    # Morre em algum ponto depois de a tarefa ter sido criada e anotada.
                    limite = time.time() + 20
                    while time.time() < limite and "pendente" not in (m.estado() if m.estado_path.exists() else {}):
                        time.sleep(0.01)
                    time.sleep(random.Random(semente).random() * 0.9)
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
                    m.roda()
                    self.confere(m, semente)
                    self.assertEqual(m.ultimo()["result"], "commit", m.saida)
                    self.assertEqual(m.arquivo("app.py"), f"x = {semente}\n".encode())
                    self.assertEqual(len(m.github.prs), 1)
                finally:
                    m.fecha()


if __name__ == "__main__":
    unittest.main()
