#!/usr/bin/env python3
"""Conferência determinística dos artefatos da esteira.

Uso pelo coordenador (import) ou pela linha de comando:
    verify_artifacts.py plano   REG --rota curta
    verify_artifacts.py result  REG TASK-001
    verify_artifacts.py review  REG TASK-001 1
Imprime JSON {"ok": bool, "errors": [...]} e sai com 1 quando há erro.
Só lê arquivos; nunca altera nada.
"""
import json
import re
import sys
from pathlib import Path

import yaml

ID_TASK = re.compile(r"^TASK-\d{3}$")
LIMITES = {"expressa": (1, 1), "curta": (1, 4), "completa": (6, 10)}
DECISOES_REVIEW = ("approve", "changes_requested", "blocked")
DECISOES_VALIDACAO = ("accepted", "rejected")


def carregar_tasks(reg):
    caminho = Path(reg) / "tasks.yaml"
    dados = yaml.safe_load(caminho.read_text(encoding="utf-8"))
    if not isinstance(dados, dict):
        raise ValueError("tasks.yaml não é um objeto YAML")
    return dados


def _caminho_relativo_seguro(p):
    return isinstance(p, str) and p.strip() and not p.startswith(("/", "~")) and ".." not in Path(p).parts


def ondas(tasks):
    """Agrupa as tasks em ondas pela ordem das dependências. Erro se houver ciclo."""
    pendentes = {t["id"]: set(t.get("depends_on") or []) for t in tasks}
    feitas, resultado = set(), []
    while pendentes:
        onda = sorted(i for i, deps in pendentes.items() if deps <= feitas)
        if not onda:
            raise ValueError("ciclo de dependências entre: " + ", ".join(sorted(pendentes)))
        resultado.append(onda)
        feitas.update(onda)
        for i in onda:
            del pendentes[i]
    return resultado


def verificar_plano(reg, rota):
    reg, erros = Path(reg), []
    if rota not in LIMITES:
        return [f"rota desconhecida: {rota}"]
    try:
        dados = carregar_tasks(reg)
    except Exception as e:  # arquivo ausente, YAML inválido
        return [f"tasks.yaml ilegível: {e}"]
    tasks = dados.get("tasks")
    if dados.get("schema_version") != 1:
        erros.append("tasks.yaml: schema_version deve ser 1")
    if not isinstance(tasks, list) or not tasks:
        return erros + ["tasks.yaml: lista 'tasks' ausente ou vazia"]
    minimo, maximo = LIMITES[rota]
    if not minimo <= len(tasks) <= maximo:
        erros.append(f"rota {rota}: esperado de {minimo} a {maximo} tasks, veio {len(tasks)}")
    com_plano = rota != "expressa"
    textos = {}
    for nome in ("plan.md", "tests.md"):
        arq = reg / nome
        textos[nome] = arq.read_text(encoding="utf-8") if arq.is_file() else ""
        if com_plano and not textos[nome].strip():
            erros.append(f"{nome} ausente ou vazio")
    ids = [t.get("id") for t in tasks if isinstance(t, dict)]
    if len(ids) != len(tasks):
        return erros + ["tasks.yaml: toda task precisa ser um objeto"]
    if len(set(ids)) != len(ids):
        erros.append("tasks.yaml: IDs de task repetidos")
    for t in tasks:
        tid = t.get("id")
        if not isinstance(tid, str) or not ID_TASK.match(tid):
            erros.append(f"ID inválido: {tid!r} (use TASK-001)")
            continue
        if not str(t.get("title") or "").strip():
            erros.append(f"{tid}: title vazio")
        spec = t.get("specification")
        if not _caminho_relativo_seguro(spec) or not (reg / spec).is_file() or not (reg / spec).read_text(encoding="utf-8").strip():
            erros.append(f"{tid}: specification ausente ou vazia ({spec!r})")
        for dep in t.get("depends_on") or []:
            if dep not in ids:
                erros.append(f"{tid}: depende de {dep}, que não existe")
            if dep == tid:
                erros.append(f"{tid}: depende de si mesma")
        permitidos = (t.get("scope") or {}).get("allowed_paths")
        if not isinstance(permitidos, list) or not permitidos:
            erros.append(f"{tid}: scope.allowed_paths vazio")
        elif not all(_caminho_relativo_seguro(p) for p in permitidos):
            erros.append(f"{tid}: allowed_paths precisa ser relativo ao repositório, sem '..'")
        acs = t.get("acceptance_criteria_ids") or []
        vers = t.get("verification_ids") or []
        if not acs:
            erros.append(f"{tid}: sem acceptance_criteria_ids")
        if com_plano:
            if not vers:
                erros.append(f"{tid}: sem verification_ids")
            for ac in acs:
                if ac not in textos["plan.md"] and ac not in textos["tests.md"]:
                    erros.append(f"{tid}: {ac} não aparece em plan.md nem em tests.md")
            for ver in vers:
                if ver not in textos["tests.md"]:
                    erros.append(f"{tid}: {ver} não aparece em tests.md")
    if not erros:
        try:
            ondas(tasks)
        except ValueError as e:
            erros.append(str(e))
    return erros


def _task(reg, tid):
    for t in carregar_tasks(reg).get("tasks") or []:
        if t.get("id") == tid:
            return t
    raise ValueError(f"{tid} não está em tasks.yaml")


def verificar_result(reg, tid):
    reg, erros = Path(reg), []
    arq = reg / "results" / tid / "result.md"
    if not arq.is_file() or not arq.read_text(encoding="utf-8").strip():
        return [f"{tid}: result.md ausente ou vazio"]
    texto = arq.read_text(encoding="utf-8")
    t = _task(reg, tid)
    for i in (t.get("acceptance_criteria_ids") or []) + (t.get("verification_ids") or []):
        if i not in texto:
            erros.append(f"{tid}: result.md não traz evidência de {i}")
    return erros


def _decisao(arq, validas):
    arq = Path(arq)
    if not arq.is_file():
        return None
    m = re.search(r"^[-*\s]*Decis[ãa]o:\s*`?([a-z_]+)`?", arq.read_text(encoding="utf-8"), re.M | re.I)
    return m.group(1).lower() if m and m.group(1).lower() in validas else None


def decisao_review(arq):
    return _decisao(arq, DECISOES_REVIEW)


def decisao_validacao(arq):
    return _decisao(arq, DECISOES_VALIDACAO)


def verificar_review(reg, tid, rodada):
    arq = Path(reg) / "reviews" / tid / f"round-{int(rodada):02d}.md"
    if decisao_review(arq) is None:
        return [f"{tid}: {arq.name} sem linha 'Decisão: approve|changes_requested|blocked'"]
    return []


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    etapa, reg = argv[1], argv[2]
    if etapa == "plano":
        rota = argv[argv.index("--rota") + 1] if "--rota" in argv else "curta"
        erros = verificar_plano(reg, rota)
    elif etapa == "result":
        erros = verificar_result(reg, argv[3])
    elif etapa == "review":
        erros = verificar_review(reg, argv[3], argv[4])
    else:
        erros = [f"etapa desconhecida: {etapa}"]
    print(json.dumps({"ok": not erros, "errors": erros}, ensure_ascii=False, indent=2))
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
