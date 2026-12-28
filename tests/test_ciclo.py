"""O ciclo inteiro, de ponta a ponta: o agente de verdade, com Manus e GitHub simulados."""
import json
import sys
import time
import unittest

from apoio import REPO, TOKEN, Mundo, sh

NOVO = "def soma(a, b):\n    \"\"\"Soma.\"\"\"\n    return a + b\n"
CRIAR, DETALHE, MENSAGENS = "/v2/task.create", "/v2/task.detail", "/v2/task.listMessages"
PULLS = f"/repos/{REPO}/pulls"


class Base(unittest.TestCase):
    def mundo(self, *a, **k):
        m = Mundo(*a, **k)
        self.addCleanup(m.fecha)
        return m

    def confere_commit(self, m):
        self.assertEqual(m.ultimo()["result"], "commit", m.saida)
        self.assertIn(b"Soma.", m.arquivo("app.py"))
        self.assertNotIn("pendente", m.estado())


class CicloNormal(Base):
    def test_vira_commit_e_pr_sem_tocar_na_main(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        m.roda()
        self.confere_commit(m)
        self.assertEqual((len(m.github.prs), len(m.github.comentarios)), (1, 1))
        self.assertNotIn(b"Soma.", m.arquivo("app.py", "main"))
        self.assertNotIn(TOKEN, m.saida + m.estado_path.read_text())
        self.assertEqual(m.estado()["cycles"], {REPO: 1})

    def test_ciclos_se_acumulam_no_mesmo_pr(self):
        m = self.mundo({"cycles_total": 2})
        m.entrega_patch({"app.py": NOVO})
        m.entrega_patch({"outro.py": "x = 1\n"})
        m.roda()
        self.assertEqual([r["result"] for r in m.estado()["runs"]], ["commit", "commit"], m.saida)
        self.assertEqual(len(m.github.prs), 1)
        self.assertEqual(m.arquivo("outro.py"), b"x = 1\n")

    def test_comentario_nao_inventa_testes(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        m.roda()
        texto = m.github.comentarios[0][1]
        self.assertIn("não rodaram", texto)
        self.assertNotIn("✅", texto)

    def test_comentario_diz_quando_os_testes_passaram(self):
        m = self.mundo({"test_command": f"{sys.executable} -c 'import app; assert app.soma(1, 2) == 3'"})
        m.entrega_patch({"app.py": NOVO})
        m.roda()
        self.confere_commit(m)
        self.assertIn("✅ passaram", m.github.comentarios[0][1])

    def test_testes_quebrados_descartam_o_ciclo(self):
        m = self.mundo({"test_command": f"{sys.executable} -c 'import app; assert app.soma(1, 2) == 3'"})
        m.entrega_patch({"app.py": "def soma(a, b):\n    return a - b\n"})
        m.roda()
        self.assertEqual(m.ultimo()["result"], "testes falharam", m.saida)
        self.assertEqual(m.github.prs, [])
        self.assertNotIn(b"a - b", m.arquivo("app.py"))

    def test_erro_de_sintaxe_descarta_o_ciclo(self):
        m = self.mundo()
        m.entrega_patch({"app.py": "def soma(a, b:\n    return a + b\n"})
        m.roda()
        self.assertEqual(m.ultimo()["result"], "erro de sintaxe", m.saida)
        self.assertEqual(m.github.prs, [])

    def test_dry_run_nao_envia_nada(self):
        m = self.mundo()
        # Branch de trabalho antigo, sem PR aberto: é o caso em que o agente recomeça o branch.
        sh("git", "push", "-q", "origin", "main:manus/evolucao", cwd=m.trabalho)
        m.publica({"velho.py": "x = 1\n"}, "manus/evolucao")
        m.github.abre_pr("manus/evolucao")["state"] = "closed"
        antes = m.commits()
        m.roda(DRY_RUN="true")
        self.assertIn("[DRY_RUN] Ciclo 1", m.saida)
        self.assertEqual(m.commits(), antes)
        self.assertEqual(m.manus.pedidos, [])
        self.assertEqual([p for p in m.github.pedidos if p[0] != "GET"], [])


class FalhaPassageira(Base):
    def test_manus_cai_durante_a_espera(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        m.manus.falhas[DETALHE].extend([None, "cai", 500, 503, 502, 429, "cai", 500])
        m.manus.falhas[MENSAGENS].extend([500, "cai"])
        m.roda()
        self.confere_commit(m)
        self.assertEqual(m.manus.conta("POST", CRIAR), 1)

    def test_download_do_patch_cai(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        m.manus.falhas["/arquivo/Tarefa0000000000000001/changes.patch"].extend(["cai", 503])
        m.roda()
        self.confere_commit(m)

    def test_resposta_da_criacao_se_perde_sem_pagar_duas_vezes(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        m.manus.falhas[CRIAR].append(("depois", "cai"))
        m.roda()
        self.confere_commit(m)
        self.assertEqual(len(m.manus.tarefas), 1)

    def test_criacao_que_nao_aconteceu_e_refeita(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        m.manus.falhas[CRIAR].extend(["cai", 503])
        m.roda()
        self.confere_commit(m)
        self.assertEqual(len(m.manus.tarefas), 1)

    def test_pedidos_demais_por_minuto_nao_e_falta_de_creditos(self):
        limite = (429, {"ok": False, "error": {"code": "rate_limited",
                                               "message": "Rate limit exceeded. Please retry after a short backoff."}})
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        m.manus.falhas[CRIAR].extend([limite, limite])
        m.manus.falhas["/v2/usage.availableCredits"].append(limite)
        m.roda()
        self.confere_commit(m)
        self.assertNotIn("sem_creditos_ate", m.estado())

    def test_pedido_invalido_nao_pausa_o_agente(self):
        m = self.mundo()
        m.manus.falhas[CRIAR].append((400, {"ok": False, "error": {
            "code": "invalid_argument", "message": "input over the limit, insufficient room"}}))
        m.roda()
        self.assertIn("erro manus", m.ultimo()["result"], m.saida)
        self.assertNotIn("sem_creditos_ate", m.estado())

    def test_github_fora_do_ar_por_instantes(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        m.github.falhas[f"/repos/{REPO}"].extend([503, "cai"])
        m.github.falhas[PULLS].extend([502, None, 503])
        m.roda()
        self.confere_commit(m)

    def test_pr_que_falha_ao_abrir_e_tentado_de_novo(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        # início (lista, atividade), entrega (lista) e então a abertura do PR, que cai depois de atendida
        m.github.falhas[PULLS].extend([None, None, None, ("depois", "cai")])
        m.roda()
        self.confere_commit(m)
        self.assertEqual(len(m.github.prs), 1)

    def test_commit_sem_pr_nao_e_apagado_no_ciclo_seguinte(self):
        m = self.mundo()
        sh("git", "push", "-q", "origin", "main:manus/evolucao", cwd=m.trabalho)
        m.publica({"pago.py": "x = 1\n"}, "manus/evolucao", "Ciclo 7: trabalho pago")
        m.entrega_patch({"app.py": NOVO}, "manus/evolucao")
        m.roda()
        self.confere_commit(m)
        self.assertEqual(m.arquivo("pago.py"), b"x = 1\n")
        self.assertEqual(len(m.github.prs), 1)


class Retomada(Base):
    def test_execucao_acaba_e_a_proxima_busca_o_resultado(self):
        m = self.mundo(max_run_minutes=0.02)
        m.entrega_patch({"app.py": NOVO}, consultas=10**6)
        m.roda()
        self.assertEqual(m.estado()["pendente"]["cycle"], 1, m.saida)
        self.assertEqual(m.estado()["runs"], [])
        # A pausa por falta de créditos não segura o que já foi pago, e o workflow volta em 2 minutos.
        estado = m.estado()
        estado["sem_creditos_ate"] = "2099-01-01T12:00+00:00"
        m.grava_estado(estado)
        m.manus.creditos = 0
        self.assertEqual(m.roda("next_run.py").strip(), "120")
        m.manus.tarefas["Tarefa0000000000000001"]["r"]["consultas"] = 0
        m.cfg["max_run_minutes"] = 5
        m.roda()
        self.confere_commit(m)
        self.assertEqual(m.manus.conta("POST", CRIAR), 1)

    def test_entrega_interrompida_depois_do_push_so_abre_o_pr(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO})
        m.manus.nova_tarefa(m.manus.respostas.popleft())
        sh("git", "push", "-q", "origin", "main:manus/evolucao", cwd=m.trabalho)
        m.publica({"app.py": NOVO}, "manus/evolucao", "Ciclo 1: x\n\nTarefa Manus: Tarefa0000000000000001")
        m.grava_estado({"runs": [], "pendente": {"repo": REPO, "cycle": 1, "task": "Tarefa0000000000000001",
                                                 "base": "main", "skills": [], "inicio": 0, "tentativas": 1}})
        m.roda()
        self.confere_commit(m)
        self.assertEqual(len(m.github.prs), 1)
        self.assertEqual(sum("Ciclo 1" in c for c in m.commits()), 1)

    def test_tarefa_que_passou_do_tempo_e_parada(self):
        m = self.mundo({"task_timeout_minutes": 0})
        m.entrega_patch({"app.py": NOVO}, consultas=10**6)
        m.manus.respostas[0]["criada"] = 0
        m.roda()
        self.assertGreaterEqual(m.manus.conta("POST", "/v2/task.stop"), 1, m.saida)

    def test_tarefa_esperando_resposta_nao_segura_a_execucao(self):
        m = self.mundo()
        m.entrega_patch({"app.py": NOVO}, status="waiting")
        inicio = time.time()
        m.roda()
        self.assertLess(time.time() - inicio, 20)
        self.assertEqual(m.manus.conta("POST", "/v2/task.stop"), 1)
        self.confere_commit(m)


class Protecao(Base):
    def test_caminhos_protegidos_voltam_ao_original(self):
        original = {"README.md": "# x\n", "app.py": "a = 1\n", "docs/versões/ação.md": "original\n",
                    "docs/versões/fica.md": "fica\n", "instalador.iss": "v1\n"}
        m = self.mundo({"protected_paths": ["docs/versões/", "instalador.iss"]}, original)
        m.entrega_patch({"app.py": "a = 2\n", "docs/versões/ação.md": "mudado\n", "docs/versões/novo.md": "n\n",
                         "docs/versões/fica.md": None, "copiado.md": "fica\n", "instalador.iss": None,
                         "instalador.iss.txt": "livre\n", ".github/workflows/x.yml": "on: push\n"})
        m.roda()
        self.assertEqual(m.ultimo()["result"], "commit", m.saida)
        self.assertEqual(m.arquivo("docs/versões/ação.md"), "original\n".encode())
        self.assertEqual(m.arquivo("docs/versões/fica.md"), b"fica\n")
        self.assertEqual(m.arquivo("instalador.iss"), b"v1\n")
        self.assertEqual(m.arquivo("docs/versões/novo.md"), b"")
        self.assertEqual(m.arquivo(".github/workflows/x.yml"), b"")
        self.assertEqual(m.arquivo("instalador.iss.txt"), b"livre\n")
        self.assertEqual(m.arquivo("app.py"), b"a = 2\n")

    def test_sobras_dos_testes_ficam_fora_do_commit(self):
        m = self.mundo({"test_command": "echo lixo > relatorio.txt; echo mudou >> README.md"})
        m.entrega_patch({"app.py": NOVO, "__pycache__/app.pyc": b"\0\1", "changes.patch": "velho"})
        m.roda()
        self.confere_commit(m)
        for sobra in ("relatorio.txt", "__pycache__/app.pyc", "changes.patch"):
            self.assertEqual(m.arquivo(sobra), b"", sobra)
        self.assertEqual(m.arquivo("README.md"), b"# Projeto\n")

    def test_arquivo_fora_de_utf8_nao_e_corrompido(self):
        antigo, novo = "título=ação\nfim=1\n".encode("latin-1"), "título=ação\nfim=2\n".encode("latin-1")
        m = self.mundo(arquivos={"app.ini": antigo})
        m.entrega_patch({"app.ini": novo})
        m.roda()
        self.assertEqual(m.ultimo()["result"], "commit", m.saida)
        self.assertEqual(m.arquivo("app.ini"), novo)


class Creditos(Base):
    def test_pausa_ate_a_hora_informada_pela_manus(self):
        m = self.mundo()
        m.manus.creditos = 5
        renova = int(time.time()) + 3 * 3600
        m.manus.extra_saldo = {"next_refresh_time": str(renova), "refresh_interval": "daily"}
        m.roda()
        espera = int(m.roda("next_run.py"))
        self.assertAlmostEqual(espera, 3 * 3600, delta=130)
        self.assertEqual(m.manus.conta("POST", CRIAR), 0)

    def test_sem_a_hora_vale_o_horario_do_config(self):
        m = self.mundo(credits_reset_hour_utc=12)
        m.manus.creditos = 5
        m.roda()
        self.assertIn("T12:00", m.estado()["sem_creditos_ate"])

    def test_pedido_grande_cabe_no_limite_e_leva_o_resto_em_anexo(self):
        m = self.mundo({"cycles_total": 0}, max_failures_in_row=1)
        m.manus.custo = 280
        m.grava_estado({"cycles": {REPO: 190}, "runs": [
            {"repo": REPO, "cycle": i, "result": "commit", "title": f"Título bem comprido do ciclo {i} " * 8,
             "area": "uma área com nome comprido", "next_ideas": ["ideia " * 30] * 5} for i in range(1, 191)]})
        m.roda()
        partes = next(p for _, rota, p in m.manus.pedidos if rota == CRIAR)["message"]["content"]
        self.assertLessEqual(len(partes[0]["text"]), 13_000)
        self.assertEqual([p.get("filename") for p in partes[1:]], ["ja_feito.md"])
        self.assertIn("ENTREGA (obrigatório)", partes[0]["text"])


class Historico(Base):
    def test_historico_corrompido_volta_a_versao_guardada(self):
        m = self.mundo()
        m.grava_estado({"runs": [], "cycles": {REPO: 41}})
        for args in (["init", "-q"], ["add", "state"],
                     ["-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "x"]):
            sh("git", *args, cwd=m.n7)
        m.grava_estado('{"runs": [{"repo": "do')
        m.cfg["repos"][0]["cycles_total"] = 42
        self.assertIn("120", m.roda("next_run.py").splitlines())
        m.entrega_patch({"app.py": NOVO})
        m.roda()
        self.confere_commit(m)
        self.assertEqual(m.estado()["cycles"], {REPO: 42})
        self.assertTrue((m.n7 / "state" / "history.corrompido.json").exists())


class UmPorVez(Base):
    """Modo padrão: um PR por repositório."""

    def test_abre_pr_e_respeita_caminho_protegido(self):
        m = self.mundo({"mode": "pr", "protected_paths": ["fixo.txt"]}, {"app.py": "a = 1\n", "fixo.txt": "1\n"})
        m.manus.entrega("```json\n" + json.dumps({"title": "T", "summary": "s", "files": [
            {"path": "app.py", "content": "a = 2\n"}, {"path": "fixo.txt", "content": "2\n"}, "lixo"]}) + "\n```")
        m.roda()
        self.assertEqual(m.ultimo()["result"], "pr aberto", m.saida)
        ramo = m.github.prs[0]["head"]["ref"]
        self.assertEqual(m.arquivo("app.py", ramo), b"a = 2\n")
        self.assertEqual(m.arquivo("fixo.txt", ramo), b"1\n")
        self.assertNotIn("fixo.txt", m.github.prs[0]["body"])


if __name__ == "__main__":
    unittest.main()
