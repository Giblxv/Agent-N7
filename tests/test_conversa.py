"""Conflito com a main resolvido pela Manus, variedade dos ciclos e a conversa com o dono pelo PR."""
import base64
import unittest

from apoio import REPO, sh
from test_ciclo import CRIAR, MENSAGEM, NOVO, Base


class Conflito(Base):
    """A main e o branch de trabalho mudaram as mesmas linhas."""

    def com_conflito(self, **cfg):
        m = self.mundo({"cycles_total": 0, **cfg}, max_cycles_per_run=1)
        m.entrega_patch({"app.py": NOVO, "b.py": "b = 1\n"}, titulo="Primeira")
        m.roda()
        m.publica({"app.py": "def soma(a, b):\n    # Do dono.\n    return a + b\n", "dono.py": "d = 1\n"})
        m.manus.creditos = 300
        return m

    def resolve(self, m, texto="def soma(a, b):\n    # Do dono. Soma.\n    return a + b\n", **k):
        m.entrega_patch({"app.py": texto}, "main", titulo="Conflito", **k)

    def test_manus_resolve_e_o_pr_continua(self):
        m = self.com_conflito()
        self.resolve(m)
        m.roda()
        self.assertEqual((m.ultimo()["result"], m.ultimo()["title"]), ("commit", "Conflito com o main resolvido"), m.saida)
        pedido = [p for _, r, p in m.manus.pedidos if r == CRIAR][-1]["message"]["content"]
        self.assertIn("  * app.py\n", pedido[0]["text"])
        self.assertIn(b"<<<<<<<", base64.b64decode(pedido[1]["file_data"].split(",")[1]))
        self.assertIn(b"Do dono. Soma.", m.arquivo("app.py"))
        self.assertEqual((m.arquivo("b.py"), m.arquivo("dono.py")), (b"b = 1\n", b"d = 1\n"))
        self.assertEqual(sh("git", "merge-base", "--is-ancestor", "main", "manus/evolucao", cwd=m.bare), "")
        self.assertEqual(len(m.github.prs), 1)
        self.assertNotIn("work_branches", m.estado())
        # O ciclo seguinte trabalha normalmente no mesmo PR.
        m.manus.creditos = 300
        m.entrega_patch({"c.py": "c = 1\n"}, "manus/evolucao")
        m.roda()
        self.assertEqual((m.ultimo()["result"], len(m.github.prs)), ("commit", 1), m.saida)

    def test_sem_solucao_segue_noutro_branch_e_avisa(self):
        m = self.com_conflito(second_chance=False)
        m.entrega_patch({"b.py": "b = 9\n"}, "manus/evolucao")  # não traz o arquivo em conflito
        m.roda()
        self.assertEqual(m.ultimo()["result"], "faltou resolver", m.saida)
        m.manus.creditos = 300
        m.entrega_patch({"c.py": "c = 1\n"})
        m.roda()
        self.assertEqual((m.ultimo()["result"], len(m.github.prs)), ("commit", 2), m.saida)
        self.assertIn("pull/1 ficou para trás: conflito com o branch principal em app.py", m.painel())
        m.github.prs[0]["state"] = "closed"
        m.manus.creditos = 300
        m.entrega_patch({"d.py": "d = 1\n"}, m.estado()["work_branches"][REPO])
        m.roda()
        self.assertEqual(m.ultimo()["result"], "commit", m.saida)
        self.assertNotIn("ficou para trás", m.painel())

    def test_arquivo_que_deve_ficar_como_na_base(self):
        m = self.com_conflito()
        m.entrega_patch({}, patch=b"", meta={"keep_base": ["app.py"]})
        m.roda()
        self.assertEqual(m.ultimo()["result"], "commit", m.saida)
        self.assertNotIn(b"Soma", m.arquivo("app.py"))
        self.assertEqual(m.arquivo("b.py"), b"b = 1\n")

    def test_marcas_de_conflito_esquecidas_nao_entram(self):
        m = self.com_conflito(second_chance=False)
        antes = m.github.sha("manus/evolucao")
        self.resolve(m, "<<<<<<< HEAD\nx = 1\n=======\nx = 2\n>>>>>>> main\n")
        m.roda()
        self.assertEqual(m.ultimo()["result"], "erro de sintaxe", m.saida)
        self.assertEqual(m.github.sha("manus/evolucao"), antes)

    def test_segunda_chance(self):
        m = self.com_conflito()
        m.entrega_patch({"b.py": "b = 9\n"}, "manus/evolucao")
        self.resolve(m, correcao=True)
        m.roda()
        self.assertEqual((m.ultimo()["result"], m.ultimo().get("corrigido")), ("commit", "faltou resolver"), m.saida)

    def test_execucao_morta_depois_do_envio_nao_repete(self):
        m = self.com_conflito()
        self.resolve(m)
        m.roda()
        estado = m.estado()
        feito = estado["runs"].pop()
        estado["cycles"][REPO] = 1
        estado["pendente"] = {"repo": REPO, "cycle": 2, "task": feito["task"], "base": "main", "skills": [], "inicio": 0,
                              "tentativas": 1, "conflito": ["app.py"], "branch": "manus/evolucao"}
        m.grava_estado(estado)
        antes, m.manus.creditos = m.github.sha("manus/evolucao"), 0
        m.roda()
        self.assertEqual((m.ultimo()["result"], m.ultimo()["cycle"]), ("commit", 2), m.saida)
        self.assertNotIn("pendente", m.estado())
        self.assertEqual(m.github.sha("manus/evolucao"), antes)

    def test_main_muda_de_novo_enquanto_a_manus_resolve(self):
        m = self.com_conflito(second_chance=False)
        self.resolve(m, consultas=10**6)
        m.cfg["max_run_minutes"] = 0.03
        m.roda()
        self.assertIn("pendente", m.estado(), m.saida)
        m.publica({"b.py": "b = 'do dono'\n"})
        for tarefa in m.manus.tarefas.values():
            tarefa["r"]["consultas"] = 0
        antes = m.github.sha("manus/evolucao")
        m.cfg["max_run_minutes"] = 5
        m.manus.creditos = 0
        m.roda()
        self.assertEqual(m.ultimo()["result"], "conflito novo", m.saida)
        self.assertEqual(m.github.sha("manus/evolucao"), antes)

    def test_arquivo_apagado_na_main(self):
        m = self.mundo({"cycles_total": 0}, max_cycles_per_run=1)
        m.entrega_patch({"app.py": NOVO})
        m.roda()
        m.publica({"app.py": None, "novo.py": "a = 1\n"})
        m.manus.creditos = 300
        m.entrega_patch({}, patch=b"", meta={"keep_base": ["app.py"]})
        m.roda()
        self.assertEqual(m.ultimo()["result"], "commit", m.saida)
        self.assertEqual(m.arquivo("app.py"), b"")

    def test_nome_com_acento(self):
        m = self.mundo({"cycles_total": 0}, {"ação.py": "a = 1\n", "z.py": "z = 1\n"}, max_cycles_per_run=1)
        m.entrega_patch({"ação.py": "a = 2\n"})
        m.roda()
        m.publica({"ação.py": "a = 3\n"})
        m.manus.creditos = 300
        m.entrega_patch({"ação.py": "a = 5\n"})
        m.roda()
        self.assertEqual(m.ultimo()["result"], "commit", m.saida)
        self.assertEqual(m.arquivo("ação.py"), b"a = 5\n")

    def test_desfazer_ciclo_de_conflito_e_explicado(self):
        m = self.com_conflito()
        self.resolve(m)
        m.roda()
        m.github.conversa = [(1, "OWNER", "agente: desfazer 2")]
        m.manus.creditos = 0
        m.roda()
        self.assertIn("só juntou este PR com o main", m.github.comentarios[-1][1], m.saida)


class Variedade(Base):
    """Rodízio de prioridades, tipo de melhoria e o que o dono lê de cada ciclo."""

    def textos(self, m):
        return [p["message"]["content"][0]["text"] for _, r, p in m.manus.pedidos if r == CRIAR]

    def test_prioridades_se_revezam(self):
        m = self.mundo({"cycles_total": 3, "focus": ["velocidade", "tela"]})
        for i in range(3):
            m.entrega_patch({f"a{i}.py": "a = 1\n"})
        m.roda()
        textos = self.textos(m)
        self.assertEqual(["«velocidade»" in t for t in textos], [True, False, True], m.saida)
        self.assertEqual(["«tela»" in t for t in textos], [False, True, False])

    def test_assunto_que_domina_e_apontado(self):
        m = self.mundo({"cycles_total": 0})
        m.manus.custo = 280
        m.grava_estado({"cycles": {REPO: 20}, "runs": [
            {"repo": REPO, "cycle": i, "result": "commit", "title": f"Validar campo {i}",
             "area": "painel" if i % 3 == 0 else "robustez"} for i in range(1, 21)]})
        m.entrega_patch({"app.py": NOVO})
        m.roda()
        self.assertIn("Dos últimos 20 ciclos, 14 foram de confiabilidade", self.textos(m)[0])

    def test_beneficio_ideias_e_dependencias_no_pr(self):
        m = self.mundo({"cycles_total": 2})
        m.entrega_patch({"requirements.txt": "x\n", "logo.bin": b"\0\1\2"}, titulo="Cache da prévia",
                        meta={"benefit": "A prévia abre na hora."})
        m.entrega_patch({"b.py": "b = 1\n"}, titulo="Testes da fila")
        m.roda()
        comentario, corpo = m.github.comentarios[0][1], m.github.prs[0]["body"]
        self.assertIn("**O que muda para quem usa:** A prévia abre na hora.", comentario)
        self.assertIn("mudou o que o projeto instala (requirements.txt) e trouxe arquivo binário novo (logo.bin)",
                      comentario)
        self.assertIn("comente `agente: ` e a ideia", comentario)
        self.assertIn("**Desempenho** (1)\n- **Ciclo 1:** Cache da prévia. A prévia abre na hora. ⚠️ mudou", corpo)
        self.assertIn("**Testes** (1)\n- **Ciclo 2:** Testes da fila", corpo)
        self.assertNotIn("Confira", m.github.comentarios[1][1])

    def test_entrega_vazia_ganha_a_segunda_chance(self):
        m = self.mundo({"protected_paths": ["docs/"]})
        m.entrega_patch({"docs/x.md": "x\n"})
        m.entrega_patch({"app.py": NOVO}, correcao=True)
        m.roda()
        self.confere_commit(m)
        self.assertIn("docs/x.md", str(next(p for _, r, p in m.manus.pedidos if r == MENSAGEM)))


class Conversa(Base):
    def com_pr(self, **cfg):
        m = self.mundo({"cycles_total": 0, **cfg}, max_cycles_per_run=1)
        m.entrega_patch({"app.py": NOVO}, titulo="Primeira")
        m.roda()
        self.confere_commit(m)
        return m

    def test_desfazer_varios_ciclos_de_uma_vez(self):
        m = self.com_pr()
        for i in (2, 3):
            m.manus.creditos = 300
            m.entrega_patch({f"c{i}.py": "c = 1\n"}, "manus/evolucao", titulo=f"T{i}")
            m.roda()
        m.manus.creditos = 0
        m.github.conversa = [(1, "OWNER", "agente: desfazer os ciclos 1, 2 e 3")]
        m.roda()
        self.assertEqual([m.arquivo(a) for a in ("c2.py", "c3.py")], [b"", b""], m.saida)
        self.assertNotIn(b"Soma.", m.arquivo("app.py"))
        for i in (1, 2, 3):
            self.assertIn(f"o ciclo {i} saiu deste PR", m.github.comentarios[-1][1])

    def test_cada_comentario_seu_recebe_uma_resposta(self):
        m = self.com_pr()
        m.manus.creditos = 5
        antes = len(m.github.comentarios)
        m.github.conversa = [(1, "OWNER", "agente: botão maior"), (2, "OWNER", "agente: status"),
                             (3, "NONE", "agente: status"), (4, "OWNER", "agente: pausar"),
                             (5, "OWNER", "agente: continuar")]
        m.roda()
        m.roda()
        novos = [c[1] for c in m.github.comentarios[antes:]]
        self.assertEqual(len(novos), 3, novos)
        self.assertIn("Anotado, vai ser a prioridade do próximo ciclo", novos[0])
        self.assertIn("- Ciclo 1: Primeira (commit)", novos[1])
        self.assertIn("Pedidos seus na fila: 1", novos[1])
        self.assertIn("Voltei", novos[2])
        self.assertIn("**Seus pedidos na fila:** «botão maior»", m.painel())
        m.manus.creditos = 300
        m.entrega_patch({"b.py": "b = 1\n"}, "manus/evolucao")
        m.roda()
        ultimo = [p for _, r, p in m.manus.pedidos if r == CRIAR][-1]["message"]["content"][0]["text"]
        self.assertIn("«botão maior»", ultimo)
        self.assertNotIn("na fila", m.painel())

    def test_resposta_da_pausa_fala_da_tarefa_em_andamento(self):
        m = self.com_pr()
        m.entrega_patch({"b.py": "b = 1\n"}, "manus/evolucao", consultas=10**6)
        m.cfg["max_run_minutes"] = 0.03
        m.roda()
        self.assertIn("pendente", m.estado(), m.saida)
        m.github.conversa = [(1, "OWNER", "agente: pausar")]
        m.roda()
        self.assertIn("A tarefa que já está na Manus termina antes", m.github.comentarios[-1][1], m.saida)


del Base  # senão o unittest também procuraria testes nela por aqui

if __name__ == "__main__":
    unittest.main()
