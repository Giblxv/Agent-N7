"""O que o dono vê e mexe: painel, resumo da execução, config.json, diagnóstico e gravação do histórico."""
import datetime as dt
import json
import shutil
import subprocess
import sys
import types
import unittest
import unittest.mock

import contrato
from apoio import RAIZ, REPO, Mundo, sh
import dono
import history
import painel
import registro
import settings


class Base(unittest.TestCase):
    def mundo(self, *a, **k):
        m = Mundo(*a, **k)
        self.addCleanup(m.fecha)
        return m


class Painel(Base):
    def test_painel_e_resumo_depois_de_um_ciclo(self):
        m = self.mundo()
        m.entrega_patch({"app.py": "x = 1\n"}, titulo="Título | com barra <b>")
        resumo = m.dir / "resumo.md"
        m.roda(GITHUB_STEP_SUMMARY=str(resumo))
        texto = (m.n7 / "state" / "PAINEL.md").read_text()
        self.assertIn("🟢 Trabalhando", texto)
        self.assertIn("1 de 1 tarefas recentes", texto)
        self.assertIn("**Custo médio:** 50 créditos por tarefa. O saldo é de 250, para mais ou menos 5 ciclos.", texto)
        self.assertRegex(texto, r"\| \d\d/\d\d \| 1 \| 1 \| 50 \|")
        self.assertIn("| ✅ entrou no PR | +1 −2, 1 min, 50 créditos |", texto)
        self.assertEqual((m.n7 / ".mensagem").read_text(),
                         "Histórico: ciclo 1, entrou no PR: Título / com barra ‹b>\n")
        self.assertIn("[Título / com barra ‹b>](https://github.com/dono/projeto/pull/1)", texto)
        self.assertIn("✅ entrou no PR", resumo.read_text())
        # Sem novidade, o painel não muda: o histórico não ganha um commit à toa.
        m.roda()
        self.assertEqual((m.n7 / "state" / "PAINEL.md").read_text(), texto)

    def test_resumo_so_conta_esta_execucao_mesmo_com_historico_cheio(self):
        m = self.mundo({"cycles_total": 0})
        m.manus.custo = 280
        m.grava_estado({"cycles": {REPO: 300}, "runs": [
            {"repo": REPO, "cycle": i, "result": "commit", "title": f"velho {i}", "date": "2026-01-01T00:00:00"}
            for i in range(101, 301)]})
        m.entrega_patch({"app.py": "x = 1\n"}, titulo="Novo")
        resumo = m.dir / "resumo.md"
        m.roda(GITHUB_STEP_SUMMARY=str(resumo))
        self.assertIn("Novo", resumo.read_text())
        self.assertNotIn("velho", resumo.read_text())

    def test_situacoes(self):
        futuro = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5)).isoformat()
        for estado, cfg, trecho in (
                ({}, {"pausado": True}, "Pausado por você"),
                ({"pendente": {"inicio": 1767225600}}, {}, "andamento na Manus desde 31/12 às 21h"),
                ({"sem_creditos_ate": futuro}, {}, "sem créditos"),
                ({"sem_creditos_ate": futuro, "motivo_pausa": "a Manus recusou a chave"}, {}, "recusou")):
            self.assertIn(trecho, painel.situation(estado, cfg))


    def test_pausa_longa_e_tamanho_do_pr_sao_explicados(self):
        agora = dt.datetime.now(dt.timezone.utc)
        velha = (agora - dt.timedelta(days=5)).isoformat()
        estado = {"sem_creditos_ate": (agora + dt.timedelta(hours=5)).isoformat(), "runs": [
            {"repo": REPO, "cycle": i, "result": "commit", "title": "x", "date": velha,
             "pr": "https://github.com/dono/projeto/pull/1"} for i in range(60)]}
        texto = painel.render(estado, {})
        self.assertIn("teto por mês, que zera no dia 1", texto)
        self.assertIn("com 60 ciclos, aberto há 5 dias.", texto)

    def test_so_lembra_do_merge_quando_o_github_confirma_que_da(self):
        url = "https://github.com/dono/projeto/pull/1"
        for mergeable, lembra in ((None, False), (False, False), (True, True)):  # None: o GitHub ainda está calculando
            estado = {"runs": [{"repo": REPO, "cycle": i, "result": "commit", "pr": url} for i in range(30)]}
            github = types.SimpleNamespace(api=lambda *_, m=mergeable: {
                "html_url": url, "state": "open", "merged_at": None, "mergeable": m, "base": {"ref": "main"}})
            with unittest.mock.patch.object(history, "save"):
                dono.note_pr(REPO, github, estado)
            self.assertEqual(bool(estado.get("avisos")), lembra)

    def test_creditos_do_dia_e_do_mes(self):
        agora = dt.datetime(2026, 12, 28, 15, tzinfo=dt.timezone.utc)
        runs = [{"date": d, "credits": c} for d, c in (
            ("2026-12-28T10:00:00+00:00", 50), ("2026-12-28T01:00:00", 40),  # 22h do dia 27 em Brasília
            ("2026-12-02T10:00:00", 30), ("2026-11-30T10:00:00", 999), (None, 7))]
        self.assertIn("50 hoje, 120 neste mês", painel._credits(runs, agora))


    def test_habilidade_que_nao_existe_na_conta(self):
        m = self.mundo(skills={"force": ["existe"], "enable": ["sumiu"]})
        m.manus.skills = [{"id": "s1", "name": "existe"}]
        m.entrega_patch({"app.py": "x = 1\n"})
        m.roda()
        self.assertIn("1 habilidades configuradas não estão na sua conta da Manus: sumiu", m.painel())

    def test_consulta_que_falha_nao_acusa_habilidades(self):
        m = self.mundo(skills={"force": ["existe"], "enable": []})
        m.manus.falhas["/v2/skill.list"].extend([500] * 4)
        m.entrega_patch({"app.py": "x = 1\n"})
        m.roda()
        self.assertEqual(m.ultimo()["result"], "commit", m.saida)
        self.assertNotIn("habilidades configuradas", m.painel())

    def test_simulacao_e_diagnostico_aparecem_na_pagina_da_execucao(self):
        m = self.mundo()
        resumo = m.dir / "resumo.md"
        m.roda(DRY_RUN="true", GITHUB_STEP_SUMMARY=str(resumo))
        self.assertIn("Este seria o pedido", resumo.read_text())
        self.assertIn("ETAPA 3", resumo.read_text())
        m.roda("diagnose.py", GITHUB_STEP_SUMMARY=str(resumo))
        self.assertIn("Chave #1: 300 créditos", resumo.read_text())
        self.assertNotIn("token-de-mentira", resumo.read_text())


class Workflow(unittest.TestCase):
    """As travas de segurança do workflow, para nenhuma mudança futura tirá-las sem querer."""

    def test_travas(self):
        texto = (RAIZ / ".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn("\npermissions: {}", texto)
        self.assertEqual(texto.count("persist-credentials: false"), texto.count("actions/checkout@"))
        self.assertEqual(texto.count("ref: main"), texto.count("actions/checkout@"))
        # Só uma mudança sua no config.json começa uma execução; gravar o histórico não pode chamar outra.
        self.assertIn("  push:\n    branches: [main]\n    paths: [config.json]\n", texto)
        rodar = texto.split("- name: Rodar agente")[1].split("- name:")[0]
        self.assertEqual(texto.count("secrets."), rodar.count("secrets."))
        # Campos do Run workflow só entram por variável de ambiente, nunca dentro de um comando.
        dentro = False
        for linha in texto.splitlines():
            recuo = len(linha) - len(linha.lstrip())
            if dentro and linha.strip() and recuo <= dentro:
                dentro = False
            if recuo == 8 and linha.strip().startswith("run:"):
                dentro = recuo
            if dentro:
                self.assertNotIn("${{ inputs", linha)
                self.assertNotIn("${{ github.event", linha)


def passos():
    """{nome do passo: script} de agent.yml, lido sem biblioteca de YAML."""
    achados, nome, recuo = {}, None, None
    for linha in (RAIZ / ".github/workflows/agent.yml").read_text(encoding="utf-8").splitlines():
        if linha.startswith("      - name: "):
            nome, recuo = linha.split("name: ", 1)[1], None
        elif linha.startswith("        run: "):
            comando = linha.split("run: ", 1)[1]
            recuo = 10 if comando == "|" else None
            achados[nome] = [] if recuo else [comando]
        elif recuo and (linha.startswith(" " * recuo) or not linha.strip()):
            achados[nome].append(linha[recuo:])
        elif linha.strip():
            recuo = None
    return {n: "\n".join(linhas) for n, linhas in achados.items()}


class WorkflowRodando(Base):
    """Os comandos do workflow de verdade, na ordem dele, com python, gh e sleep no lugar dos do GitHub."""

    def setUp(self):
        self.m = m = self.mundo()
        m.publica({"state/history.json": '{"runs": []}', "config.json": json.dumps(m.cfg)})
        self.pasta = m.dir / "runner"
        sh("git", "clone", "-q", "--depth", "1", f"file://{m.bare}", str(self.pasta))
        shutil.copytree(RAIZ / "agent", self.pasta / "agent", ignore=shutil.ignore_patterns("__pycache__"))
        self.bin = m.dir / "bin"
        self.bin.mkdir()
        self.registro = m.dir / "chamadas.txt"
        for nome, corpo in {"python": f'exec "{sys.executable}" "$@"', "sleep": f'echo "sleep $1" >> "{self.registro}"',
                            "gh": f'echo "gh $*" >> "{self.registro}"; [ ! -e "{m.dir}/cai" ] || '
                                  f'{{ rm "{m.dir}/cai"; exit 1; }}'}.items():
            (self.bin / nome).write_text(f"#!/bin/bash\n{corpo}\n")
            (self.bin / nome).chmod(0o755)

    def passo(self, nome, **env):
        env = self.m.ambiente(REPO="eu/agente", TOKEN="t", **env)
        env["PATH"] = f"{self.bin}:{env['PATH']}"
        # O passo de salvar envia para github.com/eu/agente: aponta para o mesmo repositório local.
        env.update(GIT_CONFIG_COUNT="3", GIT_CONFIG_KEY_2=f"url.file://{self.m.bare}.insteadOf",
                   GIT_CONFIG_VALUE_2="https://x-access-token:t@github.com/eu/agente.git")
        r = subprocess.run(["bash", "-e", "-c", passos()[nome]], cwd=self.pasta, env=env, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def test_do_ciclo_ao_proximo_disparo(self):
        self.m.entrega_patch({"app.py": "x = 1\n"}, titulo="Pelo workflow")
        codigo, saida = self.passo("Rodar agente")
        self.assertEqual(codigo, 0, saida)
        codigo, saida = self.passo("Salvar histórico")
        self.assertEqual(codigo, 0, saida)
        self.assertEqual(self.m.commits("main")[0], "Histórico: ciclo 1, entrou no PR: Pelo workflow")
        self.assertIn(b"Pelo workflow", self.m.arquivo("state/PAINEL.md", "main"))
        (self.m.dir / "cai").touch()  # o primeiro disparo falha
        codigo, saida = self.passo("Esperar a próxima janela e disparar a próxima execução")
        self.assertEqual(codigo, 0, saida)
        chamadas = self.registro.read_text().splitlines()
        self.assertEqual([c.split()[0] for c in chamadas], ["sleep", "gh", "sleep", "gh"], saida)
        self.assertIn("repos/eu/agente/actions/workflows/agent.yml/dispatches -f ref=main", chamadas[-1])

    def test_avisa_o_dono_por_issue_uma_vez_e_fecha_quando_resolve(self):
        gh = self.m.github

        def avisa(avisos):
            (self.pasta / "state" / "history.json").write_text(json.dumps({"runs": [], "avisos": {
                k: {"texto": t} for k, t in avisos.items()}}))
            codigo, saida = self.passo("Avisar o dono", GITHUB_REPOSITORY="eu/agente", GH_TOKEN="t" * 9)
            self.assertEqual(codigo, 0, saida)
            return [(i["state"], i["body"]) for i in gh.issues], [texto for _, texto in gh.comentarios]

        self.assertEqual(avisa({}), ([], []))
        issues, ditos = avisa({"token": "O token vence amanhã, @fulano."})
        self.assertEqual((len(issues), ditos), (1, []))
        self.assertIn("@eu, isto só anda com você:\n\n- O token vence amanhã, @\u200bfulano.", issues[0][1])
        self.assertEqual(avisa({"token": "O token vence hoje."}), (issues, []))  # o mesmo problema não avisa de novo
        issues, ditos = avisa({"token": "O token vence hoje.", "CI de a/b": "CI quebrado"})
        self.assertIn("- O token vence hoje.\n- CI quebrado", issues[0][1])
        self.assertEqual(len(ditos), 1)
        self.assertNotIn("token", ditos[0])
        gh.issues[0]["state"] = "closed"  # fechada pelo dono: ele já sabe
        self.assertEqual(len(avisa({"token": "x", "CI de a/b": "y"})[0]), 1)
        self.assertEqual(len(avisa({})[1]), 1)
        self.assertEqual([e for e, _ in avisa({"token": "voltou"})[0]], ["closed", "open"])
        issues, ditos = avisa({})
        self.assertEqual([e for e, _ in issues], ["closed", "closed"])
        self.assertIn("Resolvido", ditos[-1])

    def test_avisa_que_o_pedido_do_dono_ficou_pronto(self):
        (self.pasta / "state" / "history.json").write_text(json.dumps({"runs": [], "recados": [
            {"id": "a/b-7", "texto": "o que você pediu («x»), já está no Pull Request"}]}))
        for _ in range(2):
            codigo, saida = self.passo("Avisar o dono", GITHUB_REPOSITORY="eu/agente", GH_TOKEN="t" * 9)
            self.assertEqual(codigo, 0, saida)
        self.assertEqual([i["state"] for i in self.m.github.issues], ["closed"])
        self.assertIn("@eu, o que você pediu («x»), já está", self.m.github.issues[0]["body"])

    def test_sem_segredo_ou_com_config_errado_o_aviso_sai(self):
        for env, config, esperado in (({"GH_TOKEN": ""}, None, "crie o segredo GH_PAT"),
                                      ({"MANUS_API_KEYS": ""}, None, "MANUS_API_KEYS"), ({}, "{", "JSON válido")):
            if config:
                (self.pasta / "config.json").write_text(config)
            codigo, saida = self.passo("Rodar agente", **env)
            self.assertEqual(codigo, 1, saida)
            self.passo("Avisar o dono", GITHUB_REPOSITORY="eu/agente", GH_TOKEN="t" * 9)
            self.assertIn(esperado, self.m.github.issues[-1]["body"])
            self.assertEqual(self.m.github.issues[-1]["body"].count("\n- "), 1)  # o que já foi arrumado saiu da lista
            self.assertIn(esperado, (self.pasta / "state" / "PAINEL.md").read_text())

    def test_pausado_nao_dispara(self):
        (self.pasta / "config.json").write_text(json.dumps({**self.m.cfg, "pausado": True}))
        codigo, saida = self.passo("Esperar a próxima janela e disparar a próxima execução")
        self.assertEqual(codigo, 0, saida)
        self.assertFalse(self.registro.exists(), saida)

    def test_diagnostico(self):
        codigo, saida = self.passo("Rodar agente", DIAGNOSTICO="true")
        self.assertEqual(codigo, 0, saida)
        self.assertIn("Chave #1: 300 créditos", saida)


class Contrato(unittest.TestCase):
    """A conferência contra as especificações da Manus e do GitHub enxerga um erro?"""

    def test_acusa_o_que_a_api_nao_aceita(self):
        certo = {"message": {"content": [{"type": "text", "text": "x"}]}, "agent_profile": "lite"}
        self.assertEqual(contrato.confere_pedido("POST", "/v2/task.create", {}, certo), [])
        for errado in ({"mesage": {}}, {**certo, "agent_profile": "turbo"}, {**certo, "clear_connectors": "sim"},
                       {"message": {"content": [{"type": "texto", "text": "x"}]}}):
            self.assertTrue(contrato.confere_pedido("POST", "/v2/task.create", {}, errado), errado)
        self.assertTrue(contrato.confere_pedido("GET", "/v2/skill.list", {"limit": "100"}, None))
        repo = "/repos/a/b"
        self.assertEqual(contrato.confere_github("GET", f"{repo}/pulls", {"state": "open"}, None, 200, []), [])
        self.assertTrue(contrato.confere_github("GET", f"{repo}/pulls", {"state": "aberto"}, None, 200, []))
        self.assertTrue(contrato.confere_github("GET", f"{repo}/pulos", {}, None, 200, []))


class Segredos(unittest.TestCase):
    def test_somem_de_qualquer_texto(self):
        registro.protect("chave-super-secreta", "", None)
        self.addCleanup(registro._secrets.discard, "chave-super-secreta")
        self.assertEqual(registro.clean("erro: chave-super-secreta recusada"), "erro: *** recusada")
        self.assertEqual(registro.clean("sem nada"), "sem nada")


class Config(Base):
    def roda_com(self, texto):
        m = self.mundo()
        (m.n7 / "config.json").write_text(texto)
        r = subprocess.run(["python3", "agent/run.py"], cwd=m.n7, env=m.ambiente(), capture_output=True, text=True)
        self.assertNotIn("Traceback", r.stderr)
        proxima = subprocess.run(["python3", "agent/next_run.py"], cwd=m.n7, env=m.ambiente(), capture_output=True,
                                 text=True)
        self.assertTrue(proxima.stdout.strip().isdigit(), proxima.stderr)
        return r.returncode, r.stdout + r.stderr

    def test_erros_explicados(self):
        for texto, trecho in {
            '{"repos": ["a/b"],\n}': "não é um JSON válido (linha",
            '{"repo": []}': 'falta a lista "repos"',
            '{"repos": ["sem-dono"]}': "repositório inválido",
            '{"repos": [{"repo": "a/b", "cycles_total": "250"}]}': '"cycles_total" precisa ser um número',
            '{"repos": ["a/b"], "pausado": "sim"}': "precisa ser true ou false",
            '{"repos": ["a/b", {"repo": "A/b"}]}': "aparece duas vezes",
            '{"repos": [{"repo": "a/b", "focus": []}]}': "uma lista de textos",
            '{"repos": ["a/b"], "skills": ["x"]}': 'só as listas "force" e "enable"',
        }.items():
            codigo, saida = self.roda_com(texto)
            self.assertEqual(codigo, 1, texto)
            self.assertIn(trecho, saida)

    def test_opcao_digitada_errado_gera_aviso(self):
        m = self.mundo(max_kes=1)
        m.roda(DRY_RUN="true")
        self.assertIn('Você quis dizer "max_keys"?', m.saida)

    def test_readme_explica_todas_as_opcoes(self):
        texto = (RAIZ / "README.md").read_text(encoding="utf-8")
        for opcao in settings.NUMBERS | settings.TEXTS | settings.FLAGS | settings.OTHERS:
            self.assertIn(f"`{opcao}`", texto)

    def test_config_de_verdade_e_valida(self):
        cfg = settings.load_config()
        self.assertEqual(cfg["max_keys"], 1)  # escolha do dono: uma conta só
        self.assertEqual(settings.repos(cfg)[0]["draft_prs"], True)


class Diagnostico(Base):
    def test_usa_so_as_chaves_permitidas_e_nao_repete(self):
        m = self.mundo(max_keys=1)
        m.grava_estado({"runs": [{"task": "NaoExiste"}]})
        m.roda("diagnose.py", MANUS_API_KEYS="chave-de-mentira,outra-chave")
        self.assertIn("Chave #1: 300 créditos", m.saida)
        self.assertIn("dono/projeto: público, o token pode enviar código", m.saida)
        self.assertNotIn("Chave #2", m.saida)
        self.assertEqual(m.manus.conta("GET", "/v2/task.detail"), 1)
        self.assertEqual(m.manus.conta("POST", "/v2/task.create"), 0)


class SalvarEstado(Base):
    def setUp(self):
        self.m = self.mundo()
        self.pasta = self.m.dir / "runner"
        self.m.publica({"state/history.json": "velho"})
        sh("git", "clone", "-q", "--depth", "1", f"file://{self.m.bare}", str(self.pasta))
        (self.pasta / "state" / "history.json").write_text("novo")

    def salva(self):
        r = subprocess.run(["bash", str(RAIZ / "agent" / "salvar_estado.sh"), f"file://{self.m.bare}"],
                           cwd=self.pasta, env=self.m.ambiente(ESPERA="0"), capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def test_vence_conflito_e_preserva_o_resto_da_main(self):
        self.m.publica({"state/history.json": "de outra execução", "config.json": "mudado pelo dono"})
        codigo, saida = self.salva()
        self.assertEqual(codigo, 0, saida)
        self.assertEqual(self.m.arquivo("state/history.json", "main"), b"novo")
        self.assertEqual(self.m.arquivo("config.json", "main"), b"mudado pelo dono")

    def test_commit_diz_o_que_aconteceu(self):
        (self.pasta / ".mensagem").write_text("Histórico: ciclo 7, entrou no PR: $(id) `x`\n")
        self.assertEqual(self.salva()[0], 0)
        self.assertEqual(self.m.commits("main")[0], "Histórico: ciclo 7, entrou no PR: $(id) `x`")

    def test_insiste_quando_o_envio_e_recusado(self):
        gancho = self.m.bare / "hooks" / "pre-receive"
        gancho.write_text("#!/bin/sh\n[ -e ja ] && exit 0\ntouch ja\nexit 1\n")
        gancho.chmod(0o755)
        codigo, saida = self.salva()
        self.assertEqual(codigo, 0, saida)
        self.assertEqual(self.m.arquivo("state/history.json", "main"), b"novo")

    def test_sem_mudanca_nao_cria_commit(self):
        (self.pasta / "state" / "history.json").write_text("velho")
        antes = self.m.commits("main")
        self.assertEqual(self.salva()[0], 0)
        self.assertEqual(self.m.commits("main"), antes)


if __name__ == "__main__":
    unittest.main()
