"""Teste de ponta a ponta do coordenador, com um Devin CLI de mentira.

    python3 -m unittest discover -s tests -v
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PRODUTO = "_teste"


def sh(*cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, check=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.clone, self.reg, self.wt = t / "produto", t / "registros", t / "wt"
        self.clone.mkdir(); self.reg.mkdir()
        sh("git", "init", "-q", "-b", "main", cwd=self.clone)
        sh("git", "config", "user.email", "t@t", cwd=self.clone); sh("git", "config", "user.name", "t", cwd=self.clone)
        (self.clone / "README.md").write_text("produto\n")
        sh("git", "add", "-A", cwd=self.clone); sh("git", "commit", "-q", "-m", "base", cwd=self.clone)
        self.cfg = RAIZ / "produtos" / f"{PRODUTO}.yaml"
        self.cfg.write_text(f"clone: {self.clone}\nbase: main\nmax_paralelo: 2\ntestes:\n  onda: ['test -f README.md']\n")
        (t / "historia.txt").write_text("Fazer a coisa.\n")
        self.historia = t / "historia.txt"
        self.env = dict(os.environ, ESTEIRA_REGISTROS=str(self.reg), ESTEIRA_WT=str(self.wt),
                        ESTEIRA_DEVIN=f"{sys.executable} {RAIZ / 'tests' / 'fake_devin.py'}",
                        FAKE_ESTADO=str(t / "fake"), FAKE_CENARIO="")

    def tearDown(self):
        self.cfg.unlink(missing_ok=True)
        self.tmp.cleanup()

    def esteira(self, *args, cenario=""):
        env = dict(self.env, FAKE_CENARIO=cenario)
        return subprocess.run([sys.executable, str(RAIZ / "esteira.py"), *args], env=env, text=True, capture_output=True)

    def iniciar(self, rota, cenario=""):
        return self.esteira("iniciar", PRODUTO, "7", "--rota", rota, "--slug", "s", "--historia", str(self.historia),
                            "--sem-fetch", cenario=cenario)

    def estado(self):
        return json.loads((self.reg / PRODUTO / "s" / "estado.json").read_text())

    def arquivos_no_ramo(self):
        return sh("git", "ls-tree", "-r", "--name-only", "esteira/s", cwd=self.clone).splitlines()


class Fluxos(Base):
    def test_curta_chega_ao_recibo_sem_sujar_o_produto(self):
        r = self.iniciar("curta")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        e = self.estado()
        self.assertEqual(e["etapa"], "pronto")
        self.assertEqual({t["fase"] for t in e["tasks"].values()}, {"integrada"})
        arquivos = self.arquivos_no_ramo()
        self.assertEqual(sorted(arquivos), ["README.md", "src/p1/codigo.txt", "src/p2/codigo.txt"])
        self.assertFalse([a for a in arquivos if ".esteira" in a or a.startswith("tasks/")])
        reg = self.reg / PRODUTO / "s"
        recibo = json.loads((reg / "recibo.json").read_text())
        self.assertEqual(recibo["commit"], sh("git", "rev-parse", "esteira/s", cwd=self.clone))
        self.assertTrue((reg / "reviews" / "TASK-001" / "round-01.md").is_file())
        self.assertIn("TASK-002", (reg / "pr.md").read_text())
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.clone), "")  # o clone do dev fica intacto

    def test_expressa_tem_uma_task_e_nenhum_plano(self):
        r = self.iniciar("expressa")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(list(self.estado()["tasks"]), ["TASK-001"])
        self.assertFalse((self.reg / PRODUTO / "s" / "plan.md").exists())

    def test_completa_para_no_plano_e_segue_apos_aprovar(self):
        r = self.iniciar("completa")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(self.estado()["parada"]["motivo"], "aprovacao_plano")
        self.assertEqual(self.esteira("retomar", PRODUTO, "s").returncode, 3)  # não anda sem resposta
        r = self.esteira("responder", PRODUTO, "s", "--aprovar")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        e = self.estado()
        self.assertEqual(e["etapa"], "pronto")
        self.assertEqual(len(e["tasks"]), 6)
        self.assertTrue((self.reg / PRODUTO / "s" / "validation" / "validacao.md").is_file())

    def test_correcao_gera_segunda_rodada(self):
        r = self.iniciar("curta", cenario="pede_correcao")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.estado()["tasks"]["TASK-001"]["rodadas"], 2)
        self.assertEqual(self.estado()["tasks"]["TASK-002"]["rodadas"], 1)
        log = sh("git", "log", "--format=%s", "esteira/s", cwd=self.clone)
        self.assertIn("correção da rodada 1", log)

    def test_quarta_rodada_para(self):
        r = self.iniciar("expressa", cenario="nunca_aprova")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        e = self.estado()
        self.assertEqual(e["parada"]["motivo"], "quarta_rodada")
        self.assertEqual(e["tasks"]["TASK-001"]["rodadas"], 3)
        self.assertNotIn("src/p1/codigo.txt", self.arquivos_no_ramo())  # nada integrado sem aprovação

    def test_fora_do_escopo_volta_para_a_implementadora(self):
        r = self.iniciar("expressa", cenario="fora_escopo")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sh("git", "show", "esteira/s:README.md", cwd=self.clone), "produto")

    def test_alteracao_da_revisora_e_descartada(self):
        r = self.iniciar("expressa", cenario="revisora_suja")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sh("git", "show", "esteira/s:README.md", cwd=self.clone), "produto")
        self.assertTrue([p for p in self.estado()["passos"] if "aviso" in p])

    def test_parada_do_agente_e_retomada_com_decisao(self):
        r = self.iniciar("expressa", cenario="parada")
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.estado()["parada"]["motivo"], "agente")
        r = self.esteira("responder", PRODUTO, "s", "--decisao", "use a opção A")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.estado()["etapa"], "pronto")
        self.assertIn("use a opção A", (self.reg / PRODUTO / "s" / "decisoes.md").read_text())

    def test_etapa_sem_saida_para_depois_de_duas_tentativas(self):
        r = self.iniciar("curta", cenario="sem_saida")
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.estado()["parada"]["motivo"], "etapa_falhou")
        self.assertEqual(len([p for p in self.estado()["passos"] if p.get("papel") == "planejadora"]), 2)

    def test_falha_na_onda_para_e_retomar_refaz_so_os_testes(self):
        self.cfg.write_text(self.cfg.read_text().replace("test -f README.md", "test -f LIBERADO"))
        r = self.iniciar("expressa")
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.estado()["parada"]["motivo"], "falha_onda")
        sessoes = len(self.estado()["passos"])
        self.cfg.write_text(self.cfg.read_text().replace("test -f LIBERADO", "test -f README.md"))
        r = self.esteira("responder", PRODUTO, "s", "--decisao", "ambiente corrigido")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.estado()["passos"]), sessoes)  # nenhuma sessão refeita


class Hooks(unittest.TestCase):
    def rodar(self, hook, entrada, **env):
        base = {"ESTEIRA_PAPEL": "implementadora", "ESTEIRA_WT": "/wt", "ESTEIRA_PERMITIDOS": '["src/a/"]', "ESTEIRA_SAIDAS": "[]"}
        return subprocess.run([sys.executable, str(RAIZ / "hooks" / hook)], input=json.dumps(entrada), text=True,
                              capture_output=True, env={**os.environ, **base, **env}).returncode

    def test_pre_tool_use(self):
        ex = lambda c: self.rodar("pre_tool_use.py", {"tool_name": "exec", "tool_input": {"command": c}})
        wr = lambda p, **e: self.rodar("pre_tool_use.py", {"tool_name": "write", "tool_input": {"file_path": p, "content": "x"}}, **e)
        self.assertEqual(ex("npm test -- a.test.ts"), 0)
        self.assertEqual(ex("git status && git push origin main"), 2)
        self.assertEqual(ex("git -C . commit -m x"), 2)
        self.assertEqual(ex("curl https://exemplo"), 2)
        self.assertEqual(wr("src/a/x.ts"), 0)
        self.assertEqual(wr("/wt/src/a/x.ts"), 0)
        self.assertEqual(wr(".esteira/out/result.md"), 0)
        self.assertEqual(wr("src/b/x.ts"), 2)
        self.assertEqual(wr("../fora.txt"), 2)
        self.assertEqual(wr("src/a/x.ts", ESTEIRA_PAPEL="revisora", ESTEIRA_PERMITIDOS="[]"), 2)
        segredo = {"tool_name": "write", "tool_input": {"file_path": "src/a/k.ts", "content": "-----BEGIN PRIVATE KEY-----"}}
        self.assertEqual(self.rodar("pre_tool_use.py", segredo), 2)
        self.assertEqual(self.rodar("pre_tool_use.py", {"tool_name": "exec", "tool_input": {"command": "git push"}}, ESTEIRA_PAPEL=""), 0)

    def test_stop(self):
        with tempfile.TemporaryDirectory() as wt:
            env = {"ESTEIRA_WT": wt, "ESTEIRA_SAIDAS": '["result.md"]'}
            self.assertEqual(self.rodar("stop.py", {}, **env), 2)
            self.assertEqual(self.rodar("stop.py", {"stop_hook_active": True}, **env), 0)
            saida = Path(wt, ".esteira", "out"); saida.mkdir(parents=True)
            (saida / "result.md").write_text("ok")
            self.assertEqual(self.rodar("stop.py", {}, **env), 0)


if __name__ == "__main__":
    unittest.main()
