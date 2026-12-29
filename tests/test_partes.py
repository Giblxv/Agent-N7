"""Peças soltas: leitura da resposta, conferência de sintaxe, testes do repositório e erros da Manus."""
import os
import random
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import apoio  # põe agent/ no caminho de importação
import continuous
import manus
import resposta
import sintaxe
import workspace
from github import git, git_network
from registro import clean

DIFF_MD = """diff --git a/LEIA.md b/LEIA.md
--- a/LEIA.md
+++ b/LEIA.md
@@ -1,2 +1,6 @@
 # Título
+```bash
+rode isto
+```
 fim
+depois do bloco
"""


class Patch(unittest.TestCase):
    def test_reconhece_patch_cortado(self):
        cabeca = "diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1,5 +1,6 @@\n"
        inteiro = cabeca + " a\n b\n+novo\n \n c\n d\n"
        self.assertFalse(workspace.is_truncated(inteiro))
        self.assertFalse(workspace.is_truncated(inteiro.replace("\n \n", "\n\n")))  # espaço perdido na cópia
        self.assertFalse(workspace.is_truncated(DIFF_MD))
        self.assertTrue(workspace.is_truncated(cabeca + " a\n b\n"))
        self.assertFalse(workspace.is_truncated("diff --git a/a b/b\nrename from a\nrename to b\n"))

    def test_arquivo_reescrito_mantem_o_fim_de_linha(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "w.txt").write_bytes(b"a\r\nb\r\n")
            workspace.write_files(d, [{"path": "w.txt", "content": "a\nc\n"}, {"path": "n.txt", "content": "a\n"}])
            self.assertEqual((Path(d) / "w.txt").read_bytes(), b"a\r\nc\r\n")
            self.assertEqual((Path(d) / "n.txt").read_bytes(), b"a\n")


@unittest.skipUnless(shutil.which("node"), "sem node nesta máquina")
class Scripts(unittest.TestCase):
    def erros(self, antes, depois):
        with tempfile.TemporaryDirectory() as d:
            git(["init", "-q"], cwd=d)
            for nome, texto in antes.items():
                (Path(d) / nome).write_text(texto)
            git(["add", "-A"], cwd=d)
            git(["-c", "user.name=x", "-c", "user.email=x@x", "commit", "-q", "--allow-empty", "-m", "x"], cwd=d)
            for nome, texto in depois.items():
                (Path(d) / nome).write_text(texto)
            return sintaxe.check_syntax(d, list(depois))

    def test_erro_no_javascript_e_visto_sem_executar(self):
        self.assertEqual(self.erros({"a.js": "let x = 1;\n"}, {
            "a.js": "import x from './b.js';\nexport default x;\n", "b.js": "module.exports = () => { return 1; };\n",
            "c.js": "process.exit(9); throw 1;\n", "d.jsx.js": "const a = <div/>;\n",
            "p.html": '<script src="x.js"></script><script>let a = 1;</script><script type="text/template"><% %></script>',
            "modelo.html": "<script>let a = {{ dados|safe }}; {% if x %}f({% endif %}</script>",
            "s.sh": "if true; then echo a; fi\n"}), [])
        ruins = self.erros({"p.html": "<script>let a = 1;</script>"}, {
            "a.js": "let x = {;\n", "p.html": "<p>x</p><script>function f( { </script>", "s.sh": "if true; then\n"})
        self.assertEqual([r.split(":")[0] for r in ruins], ["a.js", "p.html", "s.sh"], ruins)
        self.assertIn("SyntaxError", ruins[0])

    def test_nome_que_ninguem_criou_nem_importou(self):
        certo = ("import os\nfrom a import b as c\ntry:\n    import json\nexcept ImportError:\n    json = None\n"
                 "def f(x, *y, **z):\n    global novo\n    novo = [w for w in y if (k := w)]\n    return os, c, json, x, z, k\n"
                 "def top(so_aqui):\n    itme = so_aqui\n    return itme\nclass A:\n    v = 1\n    u = v\n    def g(self):\n        return __class__, super().g(), novo, __file__\n"
                 "for i in range(3):\n    print(i)\nmatch i:\n    case {'a': q}:\n        print(q)\n")
        self.assertEqual(self.erros({}, {
            "a.py": certo, "b.py": "from x import *\nprint(veio_do_import)\n",
            "c.py": "try:\n    unicode\nexcept NameError:\n    print(_('oi'))\n",
            "d.py": "globals().update(x=1)\nprint(x)\n"}), [])
        ruins = self.erros({"velho.py": "print(sumido)\n"}, {
            "a.py": certo + "def h():\n    return Path('.'), itme\n", "velho.py": "print(sumido)\nprint(1)\n"})
        self.assertEqual(ruins, ["a.py: usa nomes que não existem no arquivo (Path, itme)"])

    def test_defeito_que_ja_existia_nao_e_culpa_do_ciclo(self):
        self.assertEqual(self.erros({"a.js": "let x = {;\n"}, {"a.js": "let x = {;\n// y\n"}), [])


class Branch(unittest.TestCase):
    def test_nome_novo_nunca_repete_um_branch_que_existe(self):
        with tempfile.TemporaryDirectory() as d:
            git(["init", "-q"], cwd=d)
            git(["-c", "user.name=x", "-c", "user.email=x@x", "commit", "-q", "--allow-empty", "-m", "x"], cwd=d)
            nomes = []
            for _ in range(3):
                nomes.append(continuous.new_branch_name({"repo": "a/b", "work_branch": "manus/evolucao"}, {}, d))
                git(["update-ref", f"refs/remotes/origin/{nomes[-1]}", "HEAD"], cwd=d)
            self.assertEqual(len(set(nomes)), 3, nomes)


class Resposta(unittest.TestCase):
    def test_patch_com_bloco_de_codigo_dentro_chega_inteiro(self):
        texto = "Pronto!\n```json\n{\"title\": \"x\"}\n```\n\n```diff\n" + DIFF_MD + "```\nAté mais."
        self.assertEqual(resposta._find_patch(texto), DIFF_MD)
        self.assertEqual(resposta._find_patch("Segue:\n" + DIFF_MD), DIFF_MD)

    def test_texto_sem_patch(self):
        self.assertIsNone(resposta._find_patch("não consegui rodar diff --git desta vez\n```\nls\n```"))

    def test_json_com_defeito_ainda_diz_o_que_foi_feito(self):
        bom = ('{"title": "Cache da prévia", "area": "desempenho", "plan": ["a", "b"], "summary": "linha 1", '
               '"tests": "ok", "next_ideas": ["x"]}')
        for nome, texto, resumo in (
                ("vírgula sobrando", bom.replace('"x"]}', '"x"],}').replace('"b"]', '"b",]'), "linha 1"),
                ("aspas dentro", bom.replace("linha 1", 'o botão "Imprimir" mudou'), 'o botão "Imprimir" mudou'),
                ("cortado", bom[:-30], "linha 1"), ("comentário", bom.replace('"area"', '// x\n"area"'), "linha 1"),
                ("aspas curvas", bom.replace('"', "”"), "linha 1"), ("embrulhado", f'{{"result": {bom}}}', "linha 1")):
            with self.subTest(nome):
                meta = resposta.clean_meta(resposta._find_meta(f"Pronto.\n```json\n{texto}\n```\nfim") or {})
                self.assertEqual((meta["title"], meta["plan"], meta["summary"]), ("Cache da prévia", ["a", "b"], resumo))
        self.assertIsNone(resposta._find_meta('o campo "title": está vazio'))

    def test_lista_de_arquivos_embrulhada(self):
        dados = workspace.find_json('{"resposta": {"title": "T", "files": [{"path": "a"}]}}',
                                    lambda d: isinstance(d.get("files"), list))
        self.assertEqual(dados["files"], [{"path": "a"}])

    def test_json_estragado_ao_acaso_nunca_derruba(self):
        r = random.Random(7)
        bom = '{"title": "T", "area": ["a"], "plan": ["1", "2"], "summary": "s\\n", "next_ideas": [], "files": [{"path": 1}]}'
        for _ in range(3000):
            texto = list(bom)
            for _ in range(r.randint(1, 6)):
                i = r.randrange(len(texto))
                texto[i:i + r.randint(0, 3)] = r.choice(["", '"', "{", "}", "]", "[", ",", "\\", "\n", "`", ":"])
            resposta.clean_meta(resposta._find_meta("".join(texto)) or {})

    def test_vale_o_ultimo_patch_entregue(self):
        arquivos = {"u1": b"diff --git a/a b/a\nrascunho\n", "u2": b"diff --git a/a b/a\nfinal\n", "u3": b"nada"}
        tarefa = {"messages": [{"type": "assistant_message", "assistant_message": {
            "content": "ok", "attachments": [{"filename": n, "url": "http://x/" + u}]}}
            for n, u in (("changes.patch", "u1"), ("changes.patch", "u2"), ("notas.md", "u3"))]}
        with mock.patch.object(resposta, "download", lambda url: arquivos[url.rsplit("/", 1)[1]]):
            _, patch = resposta.parse_cycle(tarefa)
        self.assertIn("final", patch)

    def test_campos_em_formato_inesperado(self):
        meta = resposta.clean_meta({"title": None, "area": ["a", "b"], "plan": "um\ndois", "tests": 3,
                                      "next_ideas": "só uma", "summary": {"x": 1}})
        self.assertEqual((meta["title"], meta["area"], meta["plan"], meta["next_ideas"], meta["tests"]),
                         ("", "a, b", ["um", "dois"], ["só uma"], "3"))
        self.assertEqual(resposta.clean_meta({"plan": 7, "next_ideas": None})["plan"], [])


    def test_json_solto_no_meio_do_texto(self):
        texto = ('Fiz {isto}. {"title": "T", "plan": ["a {x}"], "summary": "com ``` dentro"} e pronto.\n```diff\n'
                 '+{"title": "do projeto", "files": []}\n```')
        self.assertEqual(resposta._find_meta(texto)["title"], "T")
        self.assertEqual(resposta._find_meta('```diff\n{"files": []}\n```\n```json\n{"title": "V",\n"plan": []}\n```')
                         ["title"], "V")
        self.assertIsNone(resposta._find_meta("nada { aqui }"))


class CodigoEnviado(unittest.TestCase):
    def test_sem_senhas_e_com_lista_do_que_faltou(self):
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            for nome, texto in {".env": "S=1", "chaves.json": "{}", "minhas_senhas.txt": "x", "app.key": "x",
                                "tokenizer.py": "ok = 1", "conf.py": "K = 'ghp_" + "a1B2" * 9 + "'",
                                "grande.py": "x" * 500, "foto.png": "x"}.items():
                (raiz / nome).write_text(texto)
            os.symlink("/etc/hostname", raiz / "atalho.txt")
            saida = workspace.build_context(raiz, 10_000, 400)
        for fora in (".env", "chaves.json", "minhas_senhas", "app.key", "a1B2", "atalho"):
            self.assertNotIn(fora, saida)
        for dentro in ("ok = 1", "K = '***'", "grande.py  [conteúdo não enviado: não coube]", "foto.png"):
            self.assertIn(dentro, saida)


class ErrosDaManus(unittest.TestCase):
    def tipo(self, status, code, message):
        import json
        return type(manus._error(status, "/x", json.dumps({"ok": False, "error": {"code": code, "message": message}})))

    def test_cada_erro_no_seu_lugar(self):
        for args, esperado in {
            (429, "rate_limited", "Rate limit exceeded."): manus.ManusTransient,
            (0, "rate_limited", "Rate limit exceeded."): manus.ManusTransient,
            (500, "internal", "credit service down"): manus.ManusTransient,
            (402, "payment", "x"): manus.CreditsExhausted,
            (400, "failed_precondition", "Insufficient credits"): manus.CreditsExhausted,
            (429, "quota", "Daily quota reached"): manus.CreditsExhausted,
            (401, "unauthenticated", "Invalid API key"): manus.KeyRejected,
            (400, "invalid_argument", "credit_limit must be int"): manus.ManusError,
            (404, "not_found", "task not found"): manus.ManusError,
        }.items():
            self.assertIs(self.tipo(*args), esperado, args)
        self.assertIs(type(manus._error(503, "/x", "<html>")), manus.ManusTransient)
        self.assertIs(type(manus._error(400, "/x", "[]")), manus.ManusError)


class Conferencia(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        git(["init", "-q"], cwd=self.dir)
        for nome, texto in {"bom.py": "a = 1\n", "ruim.py": "a = (\n", "dado.json": "{}", "solto.json": "// x\n{}",
                            "t.md": "x\n", "p.toml": "a = 1\n", "cheio.txt": "x\n"}.items():
            (self.dir / nome).write_text(texto)
        git(["add", "-A"], cwd=self.dir)
        git(["-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "x"], cwd=self.dir)

    def confere(self, **arquivos):
        nomes = []
        for nome, texto in arquivos.items():
            nome = nome.replace("__", ".")
            (self.dir / nome).write_text(texto)
            nomes.append(nome)
        return sintaxe.check_syntax(self.dir, nomes)

    def test_acusa_so_o_que_a_mudanca_estragou(self):
        self.assertEqual(self.confere(bom__py="a = 2\n", ruim__py="b = (\n", solto__json="// y\n{}", dado__json="[]"),
                         [])
        self.assertEqual(len(self.confere(bom__py="a = (\n", novo__py="def\n", dado__json="{",
                                          t__md="<<<<<<< a\n=======\n>>>>>>> b\n")), 4)

    @unittest.skipIf(sintaxe.tomllib is None, "Python sem tomllib")
    def test_toml_e_arquivo_vazio(self):
        self.assertEqual(self.confere(p__toml="a = 2\n", cheio__txt="y\n"), [])
        self.assertEqual(len(self.confere(p__toml="a = = 2\n", cheio__txt="")), 2)

    def test_nao_executa_o_codigo(self):
        alvo = self.dir / "prova"
        self.confere(novo__py=f"open({str(alvo)!r}, 'w')\n")
        self.assertFalse(alvo.exists())


class TestesDoRepositorio(unittest.TestCase):
    def test_nao_veem_segredos(self):
        ambiente = {"PATH": os.environ["PATH"], "GH_TOKEN": "t0", "MANUS_API_KEYS": "k0", "GITHUB_ENV": "/x",
                    "MINHA_SENHA_TOKEN": "s0", "GH_PAT": "p0", "LANG_X": "fica"}
        with mock.patch.dict(os.environ, ambiente, clear=True):
            ok, saida = workspace.run_tests("env", ".")
        self.assertTrue(ok)
        self.assertIn("LANG_X=fica", saida)
        for nome in ("GH_TOKEN", "MANUS_API_KEYS", "GITHUB_ENV", "MINHA_SENHA_TOKEN", "GH_PAT"):
            self.assertNotIn(nome, saida)

    def test_processo_esquecido_nao_prende(self):
        inicio = time.time()
        ok, _ = workspace.run_tests("sleep 60 & echo fim", ".")
        self.assertTrue(ok)
        self.assertLess(time.time() - inicio, 10)

    def test_tempo_limite(self):
        ok, saida = workspace.run_tests("sleep 60", ".", timeout_s=1)
        self.assertFalse(ok)
        self.assertIn("tempo limite", saida)

    def test_sem_comando_nao_e_aprovacao(self):
        self.assertIsNone(workspace.run_tests("", ".")[0])


class Terminal(unittest.TestCase):
    def test_simbolo_desconhecido_nao_derruba(self):
        import subprocess
        r = subprocess.run([sys.executable, "-c", "import registro; registro.log('∞ ação ✅')"],
                           cwd=apoio.RAIZ / "agent", env={**os.environ, "PYTHONIOENCODING": "cp1252"},
                           capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("? ação ?".encode("cp1252"), r.stdout)


class Git(unittest.TestCase):
    def test_repete_so_quando_a_culpa_e_da_rede(self):
        import github
        chamadas = []

        def falso(args, cwd=None, check=True):
            chamadas.append(args)
            erro = erros[min(len(chamadas), len(erros)) - 1]
            return mock.Mock(returncode=1 if erro else 0, stderr=erro)

        with mock.patch.object(github, "git", falso), mock.patch.object(github, "RETRY_S", 0):
            erros = ["fatal: Could not resolve host: github.com", "The requested URL returned error: 503", ""]
            self.assertEqual(git_network(["push"]).returncode, 0)
            self.assertEqual(len(chamadas), 3)
            chamadas.clear()
            erros = ["! [rejected] (fetch first)"]
            self.assertEqual(git_network(["push"]).returncode, 1)
            self.assertEqual(len(chamadas), 1)

    def test_token_nao_aparece_no_erro(self):
        with self.assertRaises(RuntimeError) as e:
            git(["clone", "https://x-access-token:segredo@127.0.0.1:1/a/b.git", "/tmp/nao-existe-n7"])
        self.assertNotIn("segredo", str(e.exception))
        self.assertIn("***", clean("https://x-access-token:segredo@github.com"))


if __name__ == "__main__":
    sys.exit(unittest.main())
