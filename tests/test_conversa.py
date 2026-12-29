"""Conflito com a main resolvido pela Manus, variedade dos ciclos e a conversa com o dono pelo PR."""
import base64
import unittest

from apoio import REPO, sh
import painel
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

    def test_main_entra_em_conflito_no_meio_do_ciclo(self):
        """O ciclo já pago entra no PR de sempre. Quem cuida do conflito é o ciclo seguinte."""
        m = self.mundo({"cycles_total": 0}, max_cycles_per_run=1)
        m.entrega_patch({"app.py": NOVO, "b.py": "b = 1\n"})
        m.roda()
        m.manus.creditos = 300
        m.entrega_patch({"c.py": "c = 1\n"}, "manus/evolucao", consultas=10**6)
        m.cfg["max_run_minutes"] = 0.05
        m.roda()
        self.assertIn("pendente", m.estado(), m.saida)
        m.publica({"app.py": "def soma(a, b):\n    # Do dono.\n    return a + b\n"})
        m.manus.tarefas["Tarefa0000000000000002"]["r"]["consultas"] = 0
        m.cfg["max_run_minutes"], m.manus.creditos = 5, 0
        m.roda()
        self.assertEqual((m.ultimo()["cycle"], m.ultimo()["result"], len(m.github.prs)), (2, "commit", 1), m.saida)
        self.assertEqual((m.arquivo("b.py"), m.arquivo("c.py")), (b"b = 1\n", b"c = 1\n"))
        m.manus.creditos = 300
        self.resolve(m)
        m.roda()
        self.assertEqual((m.ultimo()["title"], len(m.github.prs)), ("Conflito com o main resolvido", 1), m.saida)
        self.assertEqual(m.arquivo("c.py"), b"c = 1\n")

    def test_desfazer_com_a_main_em_conflito_nao_troca_de_pr(self):
        m = self.com_conflito()
        m.manus.creditos = 0
        m.github.conversa = [(1, "OWNER", "agente: desfazer 1")]
        m.roda()
        self.assertIn("o ciclo 1 saiu deste PR", m.github.comentarios[-1][1], m.saida)
        self.assertNotIn("work_branches", m.estado())
        self.assertEqual(m.arquivo("b.py"), b"")

    def test_trabalho_que_ja_entrou_por_outro_pr(self):
        """O dono juntou tudo num commit só (squash) e seguiu mudando: não há o que resolver nem o que pagar."""
        m = self.mundo({"cycles_total": 0}, max_cycles_per_run=1)
        m.entrega_patch({"app.py": NOVO, "b.py": "b = 1\n", "c.py": "c = 1\n"})
        m.roda()
        m.publica({"app.py": NOVO, "b.py": "b = 1\n", "c.py": "c = 1\n"}, mensagem="v2: incorpora a evolução (#9)")
        m.publica({"app.py": NOVO.replace("Soma.", "Soma tudo."), "b.py": "b = 2\n"})
        m.manus.creditos = 300
        m.entrega_patch({"d.py": "d = 1\n"})
        m.roda()
        self.assertEqual((m.ultimo()["result"], len(m.github.prs)), ("commit", 2), m.saida)
        self.assertEqual(len(m.manus.tarefas), 2)
        self.assertIn("já está no branch principal", m.github.comentarios[1][1])
        self.assertRegex(m.painel(), "pull/1 pode ser fechado: o trabalho dele já entrou .*v2: incorpora a evolução")
        self.assertIn(b"Soma tudo.", m.arquivo("app.py", m.estado()["work_branches"][REPO]))
        m.manus.creditos = 0  # sem créditos até o mês que vem, mas o aviso some assim que o dono fecha o PR antigo
        m.github.prs[0]["state"] = "closed"
        m.roda()
        self.assertNotIn("pode ser fechado", m.painel(), m.saida)

    def test_pr_fechado_depois_de_entrar_por_outro_nao_e_recusa(self):
        m = self.mundo({"cycles_total": 0}, max_cycles_per_run=1)
        m.entrega_patch({"app.py": NOVO, "b.py": "b = 1\n"}, titulo="Aceita por fora")
        m.roda()
        m.publica({"app.py": NOVO, "b.py": "b = 1\n"}, mensagem="v2 (#9)")
        m.github.prs[0]["state"] = "closed"
        m.manus.creditos = 300
        m.entrega_patch({"d.py": "d = 1\n"})
        m.roda()
        self.assertEqual((m.ultimo()["result"], len(m.github.prs)), ("commit", 2), m.saida)
        self.assertNotIn("recusados", m.estado())
        self.assertNotIn("O DONO RECUSOU", [p for _, r, p in m.manus.pedidos if r == CRIAR][1]["message"]["content"][0]["text"])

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


class HistoricoCurto(Base):
    """O clone traz só parte do histórico. Isso não pode parecer um conflito."""

    def test_repositorio_privado_com_muitos_commits_na_main(self):
        m = self.mundo({"cycles_total": 0}, max_cycles_per_run=1)
        m.github.privado = True
        so_com_token = {"GIT_CONFIG_KEY_1": "url.file:///nao-existe/.insteadOf"}  # sem o token, nada responde
        m.entrega_patch({"app.py": NOVO})
        m.roda(**so_com_token)
        self.confere_commit(m)
        sh("bash", "-c", "for i in $(seq 60); do echo $i > n.txt; git add n.txt; "
           "git -c user.name=D -c user.email=d@x commit -qm $i; done; git push -q origin main", cwd=m.trabalho)
        m.manus.creditos = 300
        m.entrega_patch({"b.py": "b = 1\n"}, "manus/evolucao")
        m.roda(**so_com_token)
        self.assertEqual((m.ultimo()["result"], len(m.github.prs)), ("commit", 1), m.saida)
        self.assertNotIn("conflito", m.saida)
        self.assertEqual(m.arquivo("n.txt"), b"60\n")

    def test_mais_commits_do_que_o_agente_baixa_de_inicio(self):
        m = self.mundo({"cycles_total": 0}, max_cycles_per_run=1)
        m.entrega_patch({"app.py": NOVO})
        m.roda()
        sh("bash", "-c", "a=$(git rev-parse HEAD); t=$(git rev-parse HEAD^{tree}); for i in $(seq 520); do "
           "a=$(git -c user.name=D -c user.email=d@x commit-tree $t -p $a -m $i); done; git reset -q --hard $a; "
           "git push -q origin main", cwd=m.trabalho)
        m.manus.creditos = 300
        m.entrega_patch({"b.py": "b = 1\n"}, "manus/evolucao")
        m.roda()
        self.assertEqual((m.ultimo()["result"], len(m.github.prs)), ("commit", 1), m.saida)
        self.assertNotIn("conflito", m.saida)


class Variedade(Base):
    """Rodízio de prioridades, tipo de melhoria e o que o dono lê de cada ciclo."""

    def textos(self, m):
        return m.manus.pedidos_de_tarefa()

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
                        meta={"benefit": "A prévia abre na hora.", "how_to_check": "Abra Artes e\ntoque numa."})
        m.entrega_patch({"b.py": "b = 1\n"}, titulo="Testes da fila")
        m.roda()
        comentario, corpo = m.github.comentarios[0][1], m.github.prs[0]["body"]
        self.assertIn("**O que muda para quem usa:** A prévia abre na hora.", comentario)
        self.assertIn("mudou o que o projeto instala (requirements.txt) e trouxe arquivo binário novo (logo.bin)",
                      comentario)
        self.assertIn("comente `agente: ` e a ideia", comentario)
        self.assertIn("**Como conferir:** Abra Artes e toque numa.", comentario)
        self.assertIn("**Desempenho** (1)\n- **Ciclo 1:** Cache da prévia. A prévia abre na hora. ⚠️ mudou", corpo)
        self.assertIn("**Testes** (1)\n- **Ciclo 2:** Testes da fila", corpo)
        self.assertNotIn("Confira", m.github.comentarios[1][1])

    def test_caixinhas_marcadas_pelo_dono_continuam_marcadas(self):
        m = self.mundo({"cycles_total": 0}, max_cycles_per_run=2)
        for i in (1, 2):
            m.entrega_patch({f"n{i}.py": "n = 1\n"}, meta={"how_to_check": f"Toque em {i}."})
        m.roda()
        pr = m.github.prs[0]
        self.assertIn("- [ ] Ciclo 1: Toque em 1.\n- [ ] Ciclo 2: Toque em 2.", pr["body"])
        pr["body"] = pr["body"].replace("[ ] Ciclo 1", "[x] Ciclo 1")
        m.entrega_patch({"n3.py": "n = 1\n"}, meta={"how_to_check": "Toque em 3."})
        m.roda()
        self.assertIn("- [x] Ciclo 1: Toque em 1.\n- [ ] Ciclo 2: Toque em 2.\n- [ ] Ciclo 3: Toque em 3.", pr["body"])

    def test_site_novo_no_codigo_e_destacado(self):
        m = self.mundo({"cycles_total": 2}, {"app.py": "u = 'https://api.conhecido.com/a'\n"})
        m.entrega_patch({"b.py": "a = 'https://api.conhecido.com/b'\nb = 'https://novo-site.io/x'\n",
                         "LEIA.md": "https://documentacao.dev\n"})
        m.entrega_patch({"c.py": "a = 'http://localhost:8000', 'https://example.com'\n"})
        m.roda()
        self.assertIn("endereço novo da internet (novo-site.io)", m.github.comentarios[0][1])
        self.assertNotIn("Confira", m.github.comentarios[1][1])

    def test_descricao_do_pr_cabe_no_limite_do_github(self):
        m = self.mundo({"cycles_total": 0}, max_cycles_per_run=1)
        m.manus.custo = 1
        m.entrega_patch({"app.py": NOVO})
        m.roda()
        estado = m.estado()
        estado["cycles"][REPO] = 191
        estado["runs"] = [{"repo": REPO, "cycle": i, "result": "commit", "title": "T" * 150, "beneficio": "b" * 300, "como_conferir": "v" * 400,
                           "conferir": ["c" * 400], "pr": m.github.prs[0]["html_url"]} for i in range(1, 192)]
        m.grava_estado(estado)
        for i in (2, 3):
            m.entrega_patch({f"b{i}.py": "b = 1\n"}, "manus/evolucao", titulo=f"Nova {i}")
            m.roda()
        corpo = m.github.prs[0]["body"]
        self.assertLess(len(corpo), 60_000)
        self.assertEqual(corpo.count("O que já entrou neste PR (193)"), 1)
        self.assertEqual((corpo.count("<!-- agente-n7:ciclos -->"), corpo.count("Nova 3")), (1, 1))
        self.assertIn("Ready for review", corpo)

    def test_entrega_vazia_ganha_a_segunda_chance(self):
        m = self.mundo({"protected_paths": ["docs/"]})
        m.entrega_patch({"docs/x.md": "x\n"})
        m.entrega_patch({"app.py": NOVO}, correcao=True)
        m.roda()
        self.confere_commit(m)
        self.assertIn("docs/x.md", str(next(p for _, r, p in m.manus.pedidos if r == MENSAGEM)))


class Conversa(Base):
    def test_painel_sabe_que_o_pr_foi_aceito(self):
        m = self.com_pr()
        m.manus.creditos = 5
        m.github.prs[0].update(state="closed", merged_at="2026-01-01T00:00:00Z")
        m.roda()
        self.assertIn("pull/1, aceito.", m.painel())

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

    def test_elogio_nao_vira_pedido_pago(self):
        m = self.com_pr()
        m.manus.creditos = 5
        antes = len(m.github.comentarios)
        m.github.conversa = [(1, "OWNER", "Agente N7 está ótimo"), (2, "OWNER", "agente bom esse"),
                             (3, "OWNER", "Agente pausar")]
        m.roda()
        self.assertEqual([c[1][:8] for c in m.github.comentarios[antes:]], ["Pausado."], m.saida)
        self.assertNotIn("na fila", m.painel())

    def test_comentario_numa_linha_do_codigo(self):
        m = self.com_pr()
        m.github.linhas = [{"id": 1, "author_association": "OWNER", "body": "agente: troque este nome", "path": "app.py",
                            "line": 2}, {"id": 2, "author_association": "NONE", "body": "agente: x", "path": "app.py"}]
        m.entrega_patch({"b.py": "b = 1\n"}, "manus/evolucao")
        m.roda()
        ultimo = [p for _, r, p in m.manus.pedidos if r == CRIAR][-1]["message"]["content"][0]["text"]
        self.assertIn("«troque este nome (no arquivo app.py, linha 2)»", ultimo)

    def test_resposta_perdida_numa_queda_chega_depois(self):
        m = self.com_pr()
        m.manus.creditos = 5
        antes = len(m.github.comentarios)
        m.github.conversa = [(1, "OWNER", "agente: botão maior")]
        rota = f"/repos/{REPO}/issues/1/comments"
        m.github.falhas[rota].extend([None, None, None, 500])  # as leituras passam, o envio não
        m.roda()
        self.assertIn("Não consegui responder no PR", m.saida)
        m.roda()
        self.assertEqual([c[1][:7] for c in m.github.comentarios[antes:]], ["Anotado"], m.saida)

    def test_resposta_da_pausa_fala_da_tarefa_em_andamento(self):
        m = self.com_pr()
        m.entrega_patch({"b.py": "b = 1\n"}, "manus/evolucao", consultas=10**6)
        m.cfg["max_run_minutes"] = 0.03
        m.roda()
        self.assertIn("pendente", m.estado(), m.saida)
        m.github.conversa = [(1, "OWNER", "agente: pausar")]
        m.roda()
        self.assertIn("A tarefa que já está na Manus termina antes", m.github.comentarios[-1][1], m.saida)


class VariosRepositorios(Base):
    def ordem(self, m):
        return [r["repo"].split("/")[1] for r in m.estado()["runs"]]

    def dois(self, quantos=2, **cfg):
        m = self.mundo({"cycles_total": quantos}, **cfg)
        outro = m.outro_repo(cycles_total=quantos)
        for i in range(quantos * 2):
            m.entrega_patch({f"n{i}.py": f"n = {i}\n"})
        return m, outro

    def test_se_revezam_a_cada_ciclo(self):
        m, outro = self.dois()
        m.roda()
        self.assertEqual(self.ordem(m), ["projeto", "outro", "projeto", "outro"], m.saida)
        self.assertEqual((len(m.github.prs), len(outro.prs)), (1, 1))
        self.assertIn("## dono/outro", m.painel())

    def test_um_que_o_token_nao_enxerga_nao_para_o_outro(self):
        m, outro = self.dois(1)
        outro.repo = "dono/sumiu"
        m.cfg["repos"].reverse()
        m.roda()
        self.assertEqual(self.ordem(m), ["projeto"], m.saida)
        self.assertIn("não enxerga dono/outro", m.painel())
        self.assertNotIn("esperar_ate", m.estado())

    def test_pausar_no_pr_de_um_nao_pausa_o_outro(self):
        m, outro = self.dois(3, max_cycles_per_run=2)
        m.roda()
        m.github.conversa = [(1, "OWNER", "agente: pausar")]
        outro.conversa = [(2, "OWNER", "agente: continuar")]
        m.roda()
        self.assertEqual(self.ordem(m), ["projeto", "outro", "outro", "outro"], m.saida)
        self.assertIn("**Pausado** pelo seu comentário", m.painel())
        self.assertNotIn("⏸️", m.painel())
        self.assertIn("Pausado.", m.github.comentarios[-1][1])
        self.assertIn("Pausado pelo seu comentário", painel.situation(m.estado(), m.cfg, "dono/projeto"))

    def test_o_de_um_pr_por_dia_nao_espera_o_continuo_acabar(self):
        m = self.mundo({"cycles_total": 0}, max_cycles_per_run=1, tasks_per_key_per_day=1)
        m.outro_repo(mode="pr")
        m.outro_repo("dono/terceiro", mode="pr")
        m.manus.entrega('```json\n{"title": "T", "files": [{"path": "novo.py", "content": "a = 1\\n"}]}\n```')
        m.entrega_patch({"b.py": "b = 1\n"})
        m.roda()
        self.assertEqual(len(self.ordem(m)), 2, m.saida)
        self.assertEqual(self.ordem(m)[1], "projeto")
        self.assertNotIn("sem_creditos_ate", m.estado())  # o limite diário de um modo não pausa o outro


del Base  # senão o unittest também procuraria testes nela por aqui

if __name__ == "__main__":
    unittest.main()
