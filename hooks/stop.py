#!/usr/bin/env python3
"""Hook Stop da esteira: não deixa a sessão encerrar sem a saída do papel.

Aceita o encerramento quando todas as saídas de ESTEIRA_SAIDAS existem em
.esteira/out/ ou quando há .esteira/out/PARADA.md. Bloqueia uma vez só
(stop_hook_active), para não prender a sessão em laço; o coordenador confere
as saídas de novo depois.
"""
import json
import os
import sys


def main():
    if not os.environ.get("ESTEIRA_PAPEL"):
        return 0
    try:
        dados = json.load(sys.stdin)
    except Exception:
        dados = {}
    if dados.get("stop_hook_active"):
        return 0
    wt = os.environ.get("ESTEIRA_WT") or os.environ.get("DEVIN_PROJECT_DIR") or os.getcwd()
    saida = os.path.join(wt, ".esteira", "out")
    if os.path.isfile(os.path.join(saida, "PARADA.md")):
        return 0
    faltando = [s for s in json.loads(os.environ.get("ESTEIRA_SAIDAS") or "[]")
                if not os.path.isfile(os.path.join(saida, s)) or os.path.getsize(os.path.join(saida, s)) == 0]
    if faltando:
        print("Esteira: falta escrever em .esteira/out/: " + ", ".join(faltando)
              + ". Escreva os arquivos ou, se não for possível, .esteira/out/PARADA.md com o motivo.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
