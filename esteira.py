#!/usr/bin/env python3
"""Coordenador da esteira de agentes com o Devin CLI.

O coordenador é código: decide a ordem das etapas, abre um processo novo do
Devin CLI para cada papel, confere os artefatos, conta as rodadas de revisão e
para nas situações da lista fechada. Não grava nada no repositório do produto
além do código das tasks.

    esteira doctor
    esteira iniciar <produto> <issue> --rota expressa|curta|completa
    esteira retomar <produto> <slug>
    esteira status  <produto> <slug>
    esteira responder <produto> <slug> --aprovar | --decisao "texto"
    esteira entregar <produto> <slug> [--pr]
"""
import argparse
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

import verify_artifacts as va

RAIZ = Path(__file__).resolve().parent
REGISTROS = Path(os.environ.get("ESTEIRA_REGISTROS", RAIZ.parent / "esteira-registros")).expanduser()
WT_BASE = Path(os.environ.get("ESTEIRA_WT", "~/esteira-wt")).expanduser()
DEVIN = shlex.split(os.environ.get("ESTEIRA_DEVIN", "devin"))
PRAZO_MIN = int(os.environ.get("ESTEIRA_PRAZO_MIN", "60"))
MAX_RODADAS = 3
PASTA = ".esteira"  # pasta de troca dentro do worktree; nunca entra em commit
TRAVA = threading.RLock()

PARADAS = {
    "aprovacao_plano": "Rota completa: o plano espera a sua aprovação.",
    "agente": "O agente pediu uma decisão (lista fechada de paradas).",
    "etapa_falhou": "A etapa falhou duas vezes seguidas.",
    "fora_do_escopo": "A task alterou arquivos fora do allowed_paths.",
    "teste_apagado": "A task apagou arquivo de teste.",
    "quarta_rodada": "A revisão pediria uma 4ª rodada.",
    "review_blocked": "A revisora bloqueou a task.",
    "conflito_merge": "Conflito ao integrar a task no ramo da história.",
    "falha_onda": "Os testes da onda falharam.",
    "validacao_reprovada": "A validação de integração reprovou a história.",
}


class Parada(Exception):
    def __init__(self, motivo, detalhe=""):
        super().__init__(motivo)
        self.motivo, self.detalhe = motivo, detalhe


class EtapaFalhou(Exception):
    """Falha recuperável: a mesma etapa é repetida uma vez com a mensagem."""


def agora():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def sh(cmd, cwd=None, check=True, **kw):
    r = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, **kw)
    if check and r.returncode != 0:
        raise RuntimeError(f"comando falhou ({r.returncode}): {' '.join(map(str, cmd))}\n{r.stdout}{r.stderr}")
    return r


def git(cwd, *args, check=True):
    return sh(["git", *args], cwd=cwd, check=check).stdout.strip()


def sha256(caminho):
    return hashlib.sha256(Path(caminho).read_bytes()).hexdigest()


def slugificar(texto):
    s = re.sub(r"[^a-z0-9]+", "-", texto.lower().encode("ascii", "ignore").decode()).strip("-")
    return s[:40].strip("-") or "historia"


# ---------------------------------------------------------------- contexto

class Execucao:
    """Estado de uma execução: produto, registro, worktrees e estado.json."""

    def __init__(self, produto, slug):
        self.produto_nome, self.slug = produto, slug
        arq = RAIZ / "produtos" / f"{produto}.yaml"
        if not arq.is_file():
            sys.exit(f"Produto desconhecido: {produto}. Crie {arq} a partir de produtos/_modelo.yaml.")
        self.produto = yaml.safe_load(arq.read_text(encoding="utf-8"))
        self.clone = Path(self.produto["clone"]).expanduser()
        self.base = self.produto.get("base", "main")
        self.remoto = self.produto.get("remoto", "origin")
        self.reg = REGISTROS / produto / slug
        self.wt = WT_BASE / produto / slug
        self.wt_historia = self.wt / "historia"
        self.ramo = f"esteira/{slug}"
        self.arq_estado = self.reg / "estado.json"
        self.estado = json.loads(self.arq_estado.read_text(encoding="utf-8")) if self.arq_estado.is_file() else None

    def salvar(self):
        with TRAVA:
            self.reg.mkdir(parents=True, exist_ok=True)
            tmp = self.arq_estado.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.estado, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.arq_estado)

    def registrar(self, mensagem):
        """Commit no repositório de registros, se ele for um repositório Git."""
        with TRAVA:
            self.salvar()
            if not (REGISTROS / ".git").exists():
                return
            git(REGISTROS, "add", "-A", str(self.reg.relative_to(REGISTROS)))
            if git(REGISTROS, "status", "--porcelain"):
                git(REGISTROS, "commit", "-q", "-m", f"{self.produto_nome}/{self.slug}: {mensagem}")

    def passo(self, **dados):
        with TRAVA:
            self.estado["passos"].append(dados)
            self.salvar()

    def tasks(self):
        return va.carregar_tasks(self.reg)["tasks"]

    def task(self, tid):
        return next(t for t in self.tasks() if t["id"] == tid)

    def ramo_task(self, tid):
        return f"esteira/{self.slug}-{tid}"


# ---------------------------------------------------------------- sessões do Devin CLI

def montar_prompt(ex, papel, instrucoes):
    partes = [(RAIZ / "regras" / "esteira.md").read_text(encoding="utf-8")]
    regras_produto = RAIZ / "regras" / f"{ex.produto_nome}.md"
    if regras_produto.is_file():
        partes.append(regras_produto.read_text(encoding="utf-8"))
    partes.append((RAIZ / "papeis" / f"{papel}.md").read_text(encoding="utf-8"))
    partes.append("# Esta execução\n\n" + instrucoes.strip() + "\n")
    return "\n\n---\n\n".join(p.strip() for p in partes) + "\n"


def montar_config(ex, papel, destino):
    """Config do Devin CLI para uma sessão: permissões do papel e hooks da esteira."""
    bruto = (RAIZ / "devin" / "config.base.json").read_text(encoding="utf-8")
    base = json.loads(re.sub(r"^\s*//.*$", "", bruto, flags=re.M))  # o arquivo aceita linhas de comentário
    perm = base.setdefault("permissions", {})
    allow = list(perm.get("allow", [])) + [f"Write({PASTA}/out/**)"]
    allow += [f"Exec({c})" for c in ex.produto.get("exec_permitidos", [])]
    perm["allow"] = allow
    pre = f"{shlex.quote(sys.executable)} {shlex.quote(str(RAIZ / 'hooks' / 'pre_tool_use.py'))}"
    stop = f"{shlex.quote(sys.executable)} {shlex.quote(str(RAIZ / 'hooks' / 'stop.py'))}"
    base["hooks"] = {
        "PreToolUse": [{"matcher": "^(exec|write|edit|apply_patch|notebook_edit)$",
                        "hooks": [{"type": "command", "command": pre, "timeout": 15}]}],
        "Stop": [{"hooks": [{"type": "command", "command": stop, "timeout": 15}]}],
    }
    destino.write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding="utf-8")
    return destino


def preparar_troca(cwd, entradas):
    """Recria .esteira/in e .esteira/out no worktree e copia as entradas."""
    troca = Path(cwd) / PASTA
    for sub in ("in", "out"):
        shutil.rmtree(troca / sub, ignore_errors=True)
        (troca / sub).mkdir(parents=True)
    for nome, origem in entradas.items():
        destino = troca / "in" / nome
        destino.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(origem, Path):
            if origem.is_file():
                shutil.copy(origem, destino)
        else:
            destino.write_text(origem, encoding="utf-8")
    return troca


def sessao(ex, papel, cwd, etiqueta, instrucoes, entradas, saidas, permitidos=(), modo="auto"):
    """Roda um processo novo do Devin CLI e devolve a pasta .esteira/out."""
    troca = preparar_troca(cwd, entradas)
    trans = ex.reg / ".transcricoes"
    trans.mkdir(parents=True, exist_ok=True)
    arq_prompt = trans / f"{etiqueta}.prompt.md"
    arq_prompt.write_text(montar_prompt(ex, papel, instrucoes), encoding="utf-8")
    config = montar_config(ex, papel, trans / f"{etiqueta}.config.json")
    cmd = [*DEVIN, "-p", "--prompt-file", str(arq_prompt), "--config", str(config),
           "--permission-mode", modo, "--respect-workspace-trust", "false",
           "--export", str(trans / f"{etiqueta}.export.json")]
    if ex.produto.get("modelo"):
        cmd += ["--model", ex.produto["modelo"]]
    env = dict(os.environ, ESTEIRA_PAPEL=papel, ESTEIRA_WT=str(cwd),
               ESTEIRA_PERMITIDOS=json.dumps(list(permitidos)),
               ESTEIRA_SAIDAS=json.dumps(list(saidas)))
    inicio, t0 = agora(), time.monotonic()
    with open(trans / f"{etiqueta}.log", "w", encoding="utf-8") as log:
        try:
            rc = subprocess.run(cmd, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, timeout=PRAZO_MIN * 60).returncode
        except subprocess.TimeoutExpired:
            rc = 124
    ex.passo(etiqueta=etiqueta, papel=papel, inicio=inicio, duracao_s=round(time.monotonic() - t0, 1), rc=rc)
    saida = troca / "out"
    parada = saida / "PARADA.md"
    if parada.is_file():
        texto = parada.read_text(encoding="utf-8")
        (ex.reg / "paradas").mkdir(exist_ok=True)
        shutil.copy(parada, ex.reg / "paradas" / f"{etiqueta}.md")
        raise Parada("agente", texto)
    faltando = [s for s in saidas if not (saida / s).is_file() or not (saida / s).read_text(encoding="utf-8").strip()]
    if rc != 0 or faltando:
        raise EtapaFalhou(f"sessão {etiqueta}: saída {rc}" + (f"; faltou {', '.join(faltando)}" if faltando else "")
                          + f" (log: {trans / (etiqueta + '.log')})")
    return saida


def tentar(ex, etiqueta, fn):
    """Repete a mesma etapa uma vez, passando o erro; na segunda falha, para."""
    try:
        return fn("")
    except EtapaFalhou as e:
        print(f"  ! {e}\n  repetindo a etapa uma vez")
        try:
            return fn(f"\n\n## Correção pedida pelo coordenador\nA tentativa anterior foi recusada: {e}\nCorrija só isso.")
        except EtapaFalhou as e2:
            raise Parada("etapa_falhou", f"{etiqueta}: {e2}")


# ---------------------------------------------------------------- etapas

def entradas_comuns(ex):
    e = {"historia.md": ex.reg / "historia.md", "plan.md": ex.reg / "plan.md", "tests.md": ex.reg / "tests.md"}
    if (ex.reg / "decisoes.md").is_file():
        e["decisoes.md"] = ex.reg / "decisoes.md"
    return e


def etapa_plano(ex):
    rota = ex.estado["rota"]
    print(f"[plano] planejadora ({rota})")

    def rodar(nota):
        saida = sessao(
            ex, "planejadora", ex.wt_historia, "plano",
            f"Rota: **{rota}**. História: `{PASTA}/in/historia.md`.\n"
            f"Escreva em `{PASTA}/out/`: `tasks.yaml`, `tasks/TASK-NNN.md`"
            + ("" if rota == "expressa" else ", `plan.md` e `tests.md`") + "." + nota,
            {"historia.md": ex.reg / "historia.md", **({"decisoes.md": ex.reg / "decisoes.md"} if (ex.reg / "decisoes.md").is_file() else {})},
            ["tasks.yaml"])
        for nome in ("tasks.yaml", "plan.md", "tests.md"):
            if (saida / nome).is_file():
                shutil.copy(saida / nome, ex.reg / nome)
        shutil.rmtree(ex.reg / "tasks", ignore_errors=True)
        if (saida / "tasks").is_dir():
            shutil.copytree(saida / "tasks", ex.reg / "tasks")
        erros = va.verificar_plano(ex.reg, rota)
        if erros:
            raise EtapaFalhou("verify_artifacts plano: " + "; ".join(erros))

    tentar(ex, "plano", rodar)
    limpar_worktree(ex.wt_historia)
    ex.estado["tasks"] = {t["id"]: {"fase": "implementar", "rodadas": 0} for t in ex.tasks()}
    ex.estado["etapa"] = "aprovacao" if rota == "completa" else "tasks"
    ex.registrar("plano verificado")
    if rota == "completa":
        raise Parada("aprovacao_plano", f"Leia {ex.reg / 'plan.md'} e rode: esteira responder {ex.produto_nome} {ex.slug} --aprovar")


def limpar_worktree(wt):
    """Descarta qualquer alteração de produto feita por um papel que só lê."""
    if git(wt, "status", "--porcelain"):
        git(wt, "checkout", "--", ".")
        git(wt, "clean", "-fdq")
        return True
    return False


def dentro_do_escopo(caminho, permitidos):
    for p in permitidos:
        p = p.rstrip("/")
        if caminho == p or caminho.startswith(p + "/") or fnmatch.fnmatch(caminho, p):
            return True
    return False


def alteracoes(wt):
    """Lista (status, caminho) do que mudou no worktree, sem a pasta de troca."""
    linhas = sh(["git", "status", "--porcelain", "-uall"], cwd=wt).stdout.splitlines()  # sem strip: a 1ª coluna importa
    return [(linha[:2].strip(), linha[3:].split(" -> ")[-1].strip('"')) for linha in linhas if linha.strip()]


def implementar(ex, tid, wt, modo, rodada):
    t, est = ex.task(tid), ex.estado["tasks"][tid]
    permitidos = t["scope"]["allowed_paths"]
    etiqueta = f"{tid}-{'impl' if modo == 'implement' else f'fix{rodada:02d}'}"
    entradas = {**entradas_comuns(ex), "task.md": ex.reg / t["specification"]}
    extra = ""
    if modo == "fix":
        entradas["review.md"] = ex.reg / "reviews" / tid / f"round-{rodada:02d}.md"
        entradas["result-anterior.md"] = ex.reg / "results" / tid / "result.md"
        extra = f" Modo **fix**: corrija só os findings de `{PASTA}/in/review.md`."

    def rodar(nota):
        saida = sessao(
            ex, "implementadora", wt, etiqueta,
            f"Task: `{PASTA}/in/task.md` ({tid}).{extra}\nPaths permitidos: {', '.join(permitidos)}.\n"
            f"Escreva o resultado em `{PASTA}/out/result.md`. Não faça commit: o coordenador commita." + nota,
            entradas, ["result.md"], permitidos=permitidos, modo="accept-edits")
        mudou = alteracoes(wt)
        if not mudou:
            raise EtapaFalhou("nenhum arquivo do produto foi alterado")
        apagados = [c for s, c in mudou if s == "D" and re.search(r"test|spec", c, re.I)]
        if apagados:
            raise Parada("teste_apagado", f"{tid}: {', '.join(apagados)}")
        fora = [c for _, c in mudou if not dentro_do_escopo(c, permitidos)]
        if fora:
            raise EtapaFalhou("arquivos fora do allowed_paths (desfaça essas mudanças): " + ", ".join(fora))
        destino = ex.reg / "results" / tid
        destino.mkdir(parents=True, exist_ok=True)
        shutil.copy(saida / "result.md", destino / "result.md")
        erros = va.verificar_result(ex.reg, tid)
        if erros:
            raise EtapaFalhou("verify_artifacts result: " + "; ".join(erros))

    try:
        tentar(ex, etiqueta, rodar)
    except Parada as p:
        if p.motivo == "etapa_falhou" and "fora do allowed_paths" in p.detalhe:
            raise Parada("fora_do_escopo", p.detalhe)
        raise
    git(wt, "add", "-A")
    sufixo = "" if modo == "implement" else f" (correção da rodada {rodada})"
    git(wt, "commit", "-q", "-m", f"{ex.slug} {tid}: {t['title']}{sufixo}")
    est["commit"] = git(wt, "rev-parse", "HEAD")


def revisar(ex, tid, wt, rodada):
    t, est = ex.task(tid), ex.estado["tasks"][tid]
    etiqueta = f"{tid}-rev{rodada:02d}"
    diff = git(wt, "diff", f"{est['baseline']}..{est['commit']}")
    entradas = {**entradas_comuns(ex), "task.md": ex.reg / t["specification"],
                "result.md": ex.reg / "results" / tid / "result.md", "diff.patch": diff + "\n"}
    for n in range(1, rodada):
        entradas[f"round-{n:02d}.md"] = ex.reg / "reviews" / tid / f"round-{n:02d}.md"
    arq = f"round-{rodada:02d}.md"

    def rodar(nota):
        saida = sessao(
            ex, "revisora", wt, etiqueta,
            f"Revise {tid}, rodada {rodada}. Spec: `{PASTA}/in/task.md`. Diff: `{PASTA}/in/diff.patch` "
            f"(`git diff {est['baseline'][:12]}..{est['commit'][:12]}`).\n"
            f"Escreva o parecer em `{PASTA}/out/{arq}`, com a linha `Decisão: approve|changes_requested|blocked`." + nota,
            entradas, [arq])
        if va.decisao_review(saida / arq) is None:
            raise EtapaFalhou(f"{arq} sem linha 'Decisão: approve|changes_requested|blocked'")
        destino = ex.reg / "reviews" / tid
        destino.mkdir(parents=True, exist_ok=True)
        shutil.copy(saida / arq, destino / arq)

    try:
        tentar(ex, etiqueta, rodar)
    finally:
        if limpar_worktree(wt):
            ex.passo(etiqueta=etiqueta, aviso="a revisora alterou arquivos do produto; alterações descartadas")
    return va.decisao_review(ex.reg / "reviews" / tid / arq)


def ciclo_task(ex, tid):
    """Implementa e revisa uma task até aprovar. Retomável pela 'fase'."""
    est, wt = ex.estado["tasks"][tid], ex.wt / tid
    while est["fase"] != "aprovada":
        if est["fase"] in ("implementar", "corrigir"):
            modo = "implement" if est["fase"] == "implementar" else "fix"
            print(f"[{tid}] {'implementação' if modo == 'implement' else 'correção'}")
            implementar(ex, tid, wt, modo, est["rodadas"])
            est["fase"] = "revisar"
            ex.salvar()
        if est["fase"] == "revisar":
            rodada = est["rodadas"] + 1
            print(f"[{tid}] revisão, rodada {rodada}")
            decisao = revisar(ex, tid, wt, rodada)
            est["rodadas"] = rodada
            print(f"[{tid}] decisão: {decisao}")
            if decisao == "approve":
                est["fase"] = "aprovada"
            elif decisao == "blocked":
                ex.salvar()
                raise Parada("review_blocked", f"{tid}: veja reviews/{tid}/round-{rodada:02d}.md")
            elif rodada >= MAX_RODADAS:
                ex.salvar()
                raise Parada("quarta_rodada", f"{tid}: {MAX_RODADAS} rodadas sem aprovação")
            else:
                est["fase"] = "corrigir"
            ex.salvar()


def excluir_pasta_de_troca(clone):
    """Garante que .esteira/ nunca entre em commit, sem tocar no .gitignore do produto."""
    comum = Path(git(clone, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    arq = comum / "info" / "exclude"
    arq.parent.mkdir(parents=True, exist_ok=True)
    atual = arq.read_text(encoding="utf-8") if arq.is_file() else ""
    if f"{PASTA}/" not in atual.split():
        arq.write_text(atual.rstrip("\n") + f"\n{PASTA}/\n", encoding="utf-8")


def etapa_tasks(ex):
    tasks = ex.tasks()
    paralelo = int(ex.produto.get("max_paralelo", 2))
    for n, onda in enumerate(va.ondas(tasks), 1):
        if n in ex.estado["ondas_testadas"]:
            continue
        abertas = [tid for tid in onda if ex.estado["tasks"][tid]["fase"] != "integrada"]
        print(f"[onda {n}] {', '.join(onda)}")
        for tid in abertas:  # worktrees em série: o Git trava o repositório
            est, wt = ex.estado["tasks"][tid], ex.wt / tid
            if not wt.is_dir():
                git(ex.clone, "worktree", "add", "-q", "-B", ex.ramo_task(tid), str(wt), ex.ramo)
                est.update(baseline=git(wt, "rev-parse", "HEAD"), fase="implementar", rodadas=0)
                ex.salvar()
        paradas = []
        with ThreadPoolExecutor(max_workers=max(1, paralelo)) as pool:
            for tid, fut in [(tid, pool.submit(ciclo_task, ex, tid)) for tid in abertas]:
                try:
                    fut.result()
                except Parada as p:
                    paradas.append(p)
        for tid in abertas:  # integra o que foi aprovado, mesmo com parada em outra task
            est = ex.estado["tasks"][tid]
            if est["fase"] != "aprovada":
                continue
            titulo = ex.task(tid)["title"]
            r = sh(["git", "merge", "--no-ff", "-q", "-m", f"Merge {tid}: {titulo} ({ex.slug})", ex.ramo_task(tid)],
                   cwd=ex.wt_historia, check=False)
            if r.returncode != 0:
                git(ex.wt_historia, "merge", "--abort", check=False)
                paradas.append(Parada("conflito_merge", f"{tid}: {r.stdout}{r.stderr}"))
                continue
            est.update(fase="integrada", integration_commit=git(ex.wt_historia, "rev-parse", "HEAD"))
            git(ex.clone, "worktree", "remove", "--force", str(ex.wt / tid), check=False)
            ex.registrar(f"{tid} integrada")
        if paradas:
            raise paradas[0]
        testar_onda(ex, n)
        ex.estado["ondas_testadas"].append(n)
        ex.registrar(f"onda {n} verde")
    ex.estado["etapa"] = "validacao" if ex.estado["rota"] == "completa" else "recibo"
    ex.salvar()


def testar_onda(ex, n):
    comandos = (ex.produto.get("testes") or {}).get("onda") or []
    pasta = ex.reg / "validation"
    pasta.mkdir(exist_ok=True)
    resultados = []
    for i, comando in enumerate(comandos, 1):
        print(f"[onda {n}] teste: {comando}")
        t0 = time.monotonic()
        log = pasta / f"onda-{n}-{i}.log"
        with open(log, "w", encoding="utf-8") as f:
            rc = subprocess.run(comando, shell=True, cwd=ex.wt_historia, stdout=f, stderr=subprocess.STDOUT).returncode
        resultados.append({"comando": comando, "rc": rc, "duracao_s": round(time.monotonic() - t0, 1),
                           "log": log.name, "sha256": sha256(log)})
        if rc != 0:
            ex.estado["testes"][str(n)] = {"commit": git(ex.wt_historia, "rev-parse", "HEAD"), "checks": resultados}
            ex.salvar()
            raise Parada("falha_onda", f"onda {n}: `{comando}` saiu com {rc}. Log: {log}")
    ex.estado["testes"][str(n)] = {"commit": git(ex.wt_historia, "rev-parse", "HEAD"), "checks": resultados}


def etapa_validacao(ex):
    print("[validação] validadora")
    base, wt = ex.estado["base_commit"], ex.wt_historia
    entradas = {**entradas_comuns(ex), "tasks.yaml": ex.reg / "tasks.yaml",
                "diff.patch": git(wt, "diff", f"{base}..HEAD") + "\n",
                "testes.json": json.dumps(ex.estado["testes"], ensure_ascii=False, indent=2)}
    for tid in ex.estado["tasks"]:
        entradas[f"results/{tid}.md"] = ex.reg / "results" / tid / "result.md"

    def rodar(nota):
        saida = sessao(ex, "validadora", wt, "validacao",
                       f"Valide a história inteira. Escreva `{PASTA}/out/validacao.md` com a linha "
                       f"`Decisão: accepted|rejected`." + nota, entradas, ["validacao.md"])
        if va.decisao_validacao(saida / "validacao.md") is None:
            raise EtapaFalhou("validacao.md sem linha 'Decisão: accepted|rejected'")
        shutil.copy(saida / "validacao.md", ex.reg / "validation" / "validacao.md")

    try:
        tentar(ex, "validacao", rodar)
    finally:
        limpar_worktree(wt)
    if va.decisao_validacao(ex.reg / "validation" / "validacao.md") != "accepted":
        raise Parada("validacao_reprovada", f"veja {ex.reg / 'validation' / 'validacao.md'}")
    ex.estado["etapa"] = "recibo"
    ex.registrar("validação aceita")


def versao_da_esteira():
    arquivos = sorted(p for d in ("hooks", "papeis", "regras", "devin") for p in (RAIZ / d).glob("*") if p.is_file())
    arquivos += [RAIZ / "esteira.py", RAIZ / "verify_artifacts.py"]
    h = hashlib.sha256()
    for p in arquivos:
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    eh_git = (RAIZ / ".git").exists()
    return {"commit": git(RAIZ, "rev-parse", "HEAD", check=False) if eh_git else None,
            "alterada_localmente": bool(git(RAIZ, "status", "--porcelain", check=False)) if eh_git else None,
            "sha256_arquivos": h.hexdigest()}


def etapa_recibo(ex):
    wt, est = ex.wt_historia, ex.estado
    sujo = alteracoes(wt)
    if sujo:
        raise Parada("etapa_falhou", f"ramo da história com alterações sem commit: {sujo}")
    passos = [p for p in est["passos"] if "duracao_s" in p]
    recibo = {
        "schema": 1, "produto": ex.produto_nome, "slug": ex.slug, "rota": est["rota"], "issue": est["issue"],
        "ramo": ex.ramo, "base_commit": est["base_commit"], "commit": git(wt, "rev-parse", "HEAD"),
        "gerado_em": agora(), "esteira": versao_da_esteira(),
        "tasks": {tid: {k: t.get(k) for k in ("baseline", "commit", "integration_commit", "rodadas")}
                  for tid, t in est["tasks"].items()},
        "testes_por_onda": est["testes"],
        "verificacoes": {"plano": va.verificar_plano(ex.reg, est["rota"]),
                         **{tid: va.verificar_result(ex.reg, tid) for tid in est["tasks"]}},
        "duracao_agentes_s": round(sum(p["duracao_s"] for p in passos), 1),
        "sessoes": len(passos), "paradas": est["historico_paradas"], "avisos": [p for p in est["passos"] if "aviso" in p],
    }
    if any(recibo["verificacoes"].values()):
        raise Parada("etapa_falhou", f"verificação final com erros: {recibo['verificacoes']}")
    (ex.reg / "recibo.json").write_text(json.dumps(recibo, ensure_ascii=False, indent=2), encoding="utf-8")
    (ex.reg / "pr.md").write_text(corpo_do_pr(ex, recibo), encoding="utf-8")
    est["etapa"] = "pronto"
    ex.registrar("recibo emitido")
    print(f"\nPronto. Recibo: {ex.reg / 'recibo.json'}\nCorpo do PR: {ex.reg / 'pr.md'}\n"
          f"Para publicar o ramo: esteira entregar {ex.produto_nome} {ex.slug} --pr")


def corpo_do_pr(ex, recibo):
    modelo = (RAIZ / "modelos" / "pr.md").read_text(encoding="utf-8")
    linhas_tasks = "\n".join(
        f"| {tid} | {ex.task(tid)['title']} | {t['rodadas']} | `{(t['integration_commit'] or '')[:12]}` |"
        for tid, t in recibo["tasks"].items())
    linhas_testes = "\n".join(
        f"| {n} | `{c['comando']}` | {'verde' if c['rc'] == 0 else 'vermelho'} | {c['duracao_s']} s |"
        for n, onda in recibo["testes_por_onda"].items() for c in onda["checks"]) or "| — | nenhum comando configurado | — | — |"
    campos = {
        "ISSUE": str(recibo["issue"]), "ROTA": recibo["rota"], "COMMIT": recibo["commit"],
        "TASKS": linhas_tasks, "TESTES": linhas_testes, "SESSOES": str(recibo["sessoes"]),
        "MINUTOS": str(round(recibo["duracao_agentes_s"] / 60, 1)),
        "PARADAS": "\n".join(f"- {p['motivo']}: {p.get('resposta') or 'sem resposta registrada'}" for p in recibo["paradas"]) or "- nenhuma",
        "ESTEIRA_COMMIT": str(recibo["esteira"]["commit"]), "ESTEIRA_SHA": recibo["esteira"]["sha256_arquivos"],
        "ESTEIRA_SUJA": "sim" if recibo["esteira"]["alterada_localmente"] else "não",
        "RECIBO_SHA": sha256(ex.reg / "recibo.json"), "REGISTRO": f"{ex.produto_nome}/{ex.slug}",
    }
    for chave, valor in campos.items():
        modelo = modelo.replace("{{" + chave + "}}", valor)
    return modelo


ETAPAS = {"plano": etapa_plano, "tasks": etapa_tasks, "validacao": etapa_validacao, "recibo": etapa_recibo}


def executar(ex):
    est = ex.estado
    if est.get("parada"):
        p = est["parada"]
        print(f"Execução parada: {p['motivo']} — {PARADAS.get(p['motivo'], '')}\n{p['detalhe']}\n"
              f"Responda com: esteira responder {ex.produto_nome} {ex.slug} --decisao \"...\" (ou --aprovar)")
        return 3
    try:
        while est["etapa"] in ETAPAS:
            ETAPAS[est["etapa"]](ex)
    except Parada as p:
        est["parada"] = {"motivo": p.motivo, "detalhe": p.detalhe, "quando": agora(), "etapa": est["etapa"]}
        ex.registrar(f"parada: {p.motivo}")
        print(f"\nPARADA: {p.motivo} — {PARADAS.get(p.motivo, '')}\n{p.detalhe}")
        return 3
    return 0


# ---------------------------------------------------------------- comandos

def cmd_iniciar(a):
    arq = RAIZ / "produtos" / f"{a.produto}.yaml"
    if not arq.is_file():
        sys.exit(f"Produto desconhecido: {a.produto}. Crie {arq} a partir de produtos/_modelo.yaml.")
    clone = Path(yaml.safe_load(arq.read_text(encoding="utf-8"))["clone"]).expanduser()
    if a.historia:
        titulo = f"issue {a.issue}"
        corpo = Path(a.historia).read_text(encoding="utf-8")
        historia = f"# Issue {a.issue}\n\n- Coletada em: {agora()}\n- Fonte: arquivo informado pelo dev\n\n{corpo}\n"
    else:
        r = sh(["gh", "issue", "view", str(a.issue), "--json", "number,title,body,updatedAt,url"], cwd=clone, check=False)
        if r.returncode != 0:
            sys.exit(f"Não consegui ler a issue pelo gh:\n{r.stderr}\nUse --historia ARQUIVO com o texto da issue.")
        d = json.loads(r.stdout)
        titulo = d["title"]
        historia = (f"# Issue #{d['number']} — {d['title']}\n\n- URL: {d['url']}\n- Atualizada em: {d['updatedAt']}\n"
                    f"- Coletada em: {agora()}\n\n{d['body'] or ''}\n")
    slug = a.slug or f"{a.issue}-{slugificar(titulo)}"
    ex = Execucao(a.produto, slug)
    if ex.estado:
        sys.exit(f"Já existe execução {a.produto}/{slug}. Use: esteira retomar {a.produto} {slug}")
    if not (ex.clone / ".git").exists():
        sys.exit(f"{ex.clone} não é um repositório Git")
    if not a.sem_fetch:
        git(ex.clone, "fetch", "-q", ex.remoto, ex.base)
    origem = ex.base if a.sem_fetch else f"{ex.remoto}/{ex.base}"
    excluir_pasta_de_troca(ex.clone)
    ex.wt.mkdir(parents=True, exist_ok=True)
    git(ex.clone, "worktree", "add", "-q", "-b", ex.ramo, str(ex.wt_historia), origem)
    ex.reg.mkdir(parents=True, exist_ok=True)
    (ex.reg / "historia.md").write_text(historia, encoding="utf-8")
    ex.estado = {"schema": 1, "produto": a.produto, "slug": slug, "rota": a.rota, "issue": a.issue,
                 "ramo": ex.ramo, "base_commit": git(ex.wt_historia, "rev-parse", "HEAD"), "iniciada_em": agora(),
                 "etapa": "plano", "parada": None, "tasks": {}, "ondas_testadas": [], "testes": {},
                 "passos": [], "historico_paradas": []}
    ex.registrar("execução iniciada")
    print(f"Execução {a.produto}/{slug} (rota {a.rota})\n  registro: {ex.reg}\n  worktree: {ex.wt_historia}")
    return executar(ex)


def abrir(a):
    ex = Execucao(a.produto, a.slug)
    if not ex.estado:
        sys.exit(f"Não há execução {a.produto}/{a.slug} em {REGISTROS}")
    return ex


def cmd_retomar(a):
    return executar(abrir(a))


def cmd_status(a):
    ex = abrir(a)
    est = ex.estado
    print(f"{a.produto}/{a.slug} — rota {est['rota']}, issue {est['issue']}, etapa: {est['etapa']}")
    for tid, t in est["tasks"].items():
        print(f"  {tid}: {t['fase']}, {t['rodadas']} rodada(s)")
    passos = [p for p in est["passos"] if "duracao_s" in p]
    for p in passos:
        print(f"  {p['inicio']}  {p['etiqueta']:<18} {p['papel']:<15} {p['duracao_s']:>7.1f} s  rc={p['rc']}")
    print(f"  total em sessões do Devin: {sum(p['duracao_s'] for p in passos) / 60:.1f} min em {len(passos)} sessões")
    if est["parada"]:
        p = est["parada"]
        print(f"PARADA: {p['motivo']} — {PARADAS.get(p['motivo'], '')}\n{p['detalhe']}")
    elif est["etapa"] == "pronto":
        print(f"Pronto para: esteira entregar {a.produto} {a.slug} --pr")
    return 0


def cmd_responder(a):
    ex = abrir(a)
    est = ex.estado
    if not est["parada"]:
        sys.exit("Esta execução não está parada.")
    motivo = est["parada"]["motivo"]
    if a.aprovar and motivo != "aprovacao_plano":
        sys.exit(f"--aprovar só vale para a aprovação do plano; a parada atual é '{motivo}'. Use --decisao.")
    if not a.aprovar and not a.decisao:
        sys.exit("Informe --aprovar ou --decisao \"texto\".")
    resposta = "plano aprovado" if a.aprovar else a.decisao
    with open(ex.reg / "decisoes.md", "a", encoding="utf-8") as f:
        f.write(f"## {agora()} — {motivo}\n\n{est['parada']['detalhe'].strip()}\n\n**Decisão do dev:** {resposta}\n\n")
    est["historico_paradas"].append({**est["parada"], "resposta": resposta, "respondida_em": agora()})
    if motivo == "aprovacao_plano":
        est["etapa"] = "tasks"
    if motivo == "quarta_rodada" and a.decisao:  # o dev autoriza mais uma rodada de correção
        for t in est["tasks"].values():
            if t["fase"] == "revisar" and t["rodadas"] >= MAX_RODADAS:
                t["fase"] = "corrigir"
    est["parada"] = None
    ex.registrar(f"resposta à parada {motivo}")
    print("Resposta registrada.")
    return 0 if a.sem_retomar else executar(ex)


def cmd_entregar(a):
    ex = abrir(a)
    if ex.estado["etapa"] not in ("pronto", "entregue"):
        sys.exit(f"A execução ainda está na etapa '{ex.estado['etapa']}'.")
    recibo = json.loads((ex.reg / "recibo.json").read_text(encoding="utf-8"))
    head = git(ex.wt_historia, "rev-parse", "HEAD")
    if recibo["commit"] != head:
        sys.exit(f"O recibo é do commit {recibo['commit'][:12]}, mas o ramo está em {head[:12]}. Rode 'retomar' para refazer o recibo.")
    git(ex.clone, "push", "-u", ex.remoto, ex.ramo)
    print(f"Ramo {ex.ramo} publicado em {ex.remoto}.")
    titulo = (ex.reg / "historia.md").read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
    if a.pr:
        r = sh(["gh", "pr", "create", "--base", ex.base, "--head", ex.ramo, "--title", titulo,
                "--body-file", str(ex.reg / "pr.md")], cwd=ex.clone, check=False)
        print(r.stdout or r.stderr)
        if r.returncode != 0:
            return 1
    else:
        print(f"Abra o PR de {ex.ramo} para {ex.base} com o corpo de {ex.reg / 'pr.md'}")
    ex.estado["etapa"] = "entregue"
    ex.registrar("ramo publicado")
    return 0


def cmd_doctor(_):
    ok = True

    def item(nome, bom, detalhe=""):
        nonlocal ok
        ok = ok and bom
        print(f"  [{'ok' if bom else 'FALTA'}] {nome}{' — ' + detalhe if detalhe else ''}")

    ajuda = sh([*DEVIN, "--help"], check=False)
    item("Devin CLI", ajuda.returncode == 0, sh([*DEVIN, "--version"], check=False).stdout.strip())
    for flag in ("--print", "--prompt-file", "--config", "--permission-mode", "--export", "--respect-workspace-trust"):
        item(f"flag {flag}", flag in ajuda.stdout)
    item("git", shutil.which("git") is not None)
    item("gh (opcional: lê a issue e abre o PR)", True, "presente" if shutil.which("gh") else "ausente; use --historia e abra o PR à mão")
    item("PyYAML", True, yaml.__version__)
    item("repositório de registros", REGISTROS.is_dir(), str(REGISTROS))
    produtos = [p.stem for p in (RAIZ / "produtos").glob("*.yaml") if not p.stem.startswith("_")]
    item("produtos configurados", bool(produtos), ", ".join(produtos) or "crie produtos/<nome>.yaml")
    for p in produtos:
        clone = Path(yaml.safe_load((RAIZ / "produtos" / f"{p}.yaml").read_text(encoding="utf-8"))["clone"]).expanduser()
        item(f"clone de {p}", (clone / ".git").exists(), str(clone))
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="esteira", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    p = sub.add_parser("iniciar")
    p.add_argument("produto"); p.add_argument("issue")
    p.add_argument("--rota", choices=list(va.LIMITES), required=True)
    p.add_argument("--slug"); p.add_argument("--historia", help="arquivo com o texto da issue, quando não há gh")
    p.add_argument("--sem-fetch", action="store_true", help="parte do ramo base local, sem buscar o remoto")
    p.set_defaults(fn=cmd_iniciar)
    for nome, fn in (("retomar", cmd_retomar), ("status", cmd_status), ("responder", cmd_responder), ("entregar", cmd_entregar)):
        p = sub.add_parser(nome)
        p.add_argument("produto"); p.add_argument("slug")
        p.set_defaults(fn=fn)
        if nome == "responder":
            p.add_argument("--aprovar", action="store_true"); p.add_argument("--decisao")
            p.add_argument("--sem-retomar", action="store_true")
        if nome == "entregar":
            p.add_argument("--pr", action="store_true", help="abre o PR pelo gh")
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
