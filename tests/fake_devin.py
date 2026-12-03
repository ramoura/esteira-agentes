#!/usr/bin/env python3
"""Devin CLI de mentira para os testes: age pelo papel em ESTEIRA_PAPEL.

Cenários (FAKE_CENARIO, separados por vírgula):
  fora_escopo   a implementadora altera um arquivo fora do allowed_paths na 1ª tentativa
  pede_correcao a revisora pede correção na rodada 1 da TASK-001
  nunca_aprova  a revisora sempre pede correção
  revisora_suja a revisora altera um arquivo do produto
  parada        a implementadora escreve PARADA.md
  sem_saida     a planejadora não escreve nada
"""
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
if "--help" in args:
    print("--print --prompt-file --config --permission-mode --export --respect-workspace-trust")
    sys.exit(0)
if "--version" in args:
    print("devin fake 0.0")
    sys.exit(0)

prompt = Path(args[args.index("--prompt-file") + 1]).read_text(encoding="utf-8")
json.loads(Path(args[args.index("--config") + 1]).read_text(encoding="utf-8"))  # a config precisa ser JSON válido
papel = os.environ["ESTEIRA_PAPEL"]
cenario = set(filter(None, os.environ.get("FAKE_CENARIO", "").split(",")))
out = Path(".esteira/out")
entrada = Path(".esteira/in")
marca = Path(os.environ["FAKE_ESTADO"])  # pasta para lembrar entre chamadas
marca.mkdir(exist_ok=True)


def contar(nome):
    arq = marca / nome
    n = int(arq.read_text()) + 1 if arq.exists() else 1
    arq.write_text(str(n))
    return n


if papel == "planejadora":
    if "sem_saida" in cenario:
        sys.exit(0)
    assert (entrada / "historia.md").is_file()
    completa = "Rota: **completa**" in prompt
    expressa = "Rota: **expressa**" in prompt
    n = 6 if completa else (1 if expressa else 2)
    tasks = []
    (out / "tasks").mkdir(parents=True)
    for i in range(1, n + 1):
        tid = f"TASK-{i:03d}"
        tasks.append({"id": tid, "title": f"Parte {i}", "specification": f"tasks/{tid}.md",
                      "acceptance_criteria_ids": [f"AC-{i:03d}"],
                      "verification_ids": [] if expressa else [f"VER-{i:03d}"],
                      "depends_on": ["TASK-001"] if i == n and n > 1 else [],
                      "scope": {"allowed_paths": [f"src/p{i}/", f"tests/p{i}/"]}})
        (out / "tasks" / f"{tid}.md").write_text(f"# {tid}\nAC-{i:03d} VER-{i:03d}\n")
    import yaml
    (out / "tasks.yaml").write_text(yaml.safe_dump({"schema_version": 1, "story": {"slug": "x"}, "tasks": tasks}))
    if not expressa:
        ids = " ".join(f"AC-{i:03d} VER-{i:03d}" for i in range(1, n + 1))
        (out / "plan.md").write_text(f"# Plano\n{ids}\n")
        (out / "tests.md").write_text(f"# Testes\n{ids}\n")

elif papel == "implementadora":
    if "parada" in cenario:
        (out / "PARADA.md").write_text("Motivo 1: falta decisão de produto.\n")
        sys.exit(0)
    permitidos = json.loads(os.environ["ESTEIRA_PERMITIDOS"])
    i = int(permitidos[0].split("/p")[1].strip("/"))
    vez = contar(f"impl-{i}")
    Path(f"src/p{i}").mkdir(parents=True, exist_ok=True)
    Path(f"src/p{i}/codigo.txt").write_text(f"versão {vez}\n")
    intruso = Path("README.md")
    if "fora_escopo" in cenario and vez == 1:
        intruso.write_text("mexi onde não devia\n")
    elif "fora_escopo" in cenario and "Correção pedida pelo coordenador" in prompt:
        os.system("git checkout -q -- README.md")
    (out / "result.md").write_text(f"# Resultado\nAC-{i:03d} verificado\nVER-{i:03d} passou\n")

elif papel == "revisora":
    assert (entrada / "diff.patch").read_text().strip(), "diff vazio"
    arq = next(l.split("`")[1] for l in prompt.splitlines() if "Escreva o parecer em" in l).split("/")[-1]
    rodada = int(arq[6:8])
    eh_task1 = "Revise TASK-001" in prompt
    decisao = "approve"
    if "nunca_aprova" in cenario or ("pede_correcao" in cenario and eh_task1 and rodada == 1):
        decisao = "changes_requested"
    if "revisora_suja" in cenario:
        Path("README.md").write_text("a revisora mexeu\n")
    (out / arq).write_text(f"# Review\n\n- Decisão: `{decisao}`\n")

elif papel == "validadora":
    (out / "validacao.md").write_text("# Validação\n\n- Decisão: `accepted`\n")

print(f"fake devin: {papel} ok")
