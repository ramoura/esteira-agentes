#!/usr/bin/env python3
"""Hook PreToolUse da esteira: recusa (saída 2) o que o papel não pode fazer.

Defesa em profundidade: o coordenador confere o escopo de novo depois da sessão,
pelo Git. Este hook só evita que o erro aconteça. Se o formato da entrada for
diferente do esperado, ele deixa passar e o coordenador decide.

Variáveis postas pelo coordenador: ESTEIRA_PAPEL, ESTEIRA_WT, ESTEIRA_PERMITIDOS.
Fora de uma sessão da esteira (sem ESTEIRA_PAPEL) o hook não faz nada.
"""
import fnmatch
import json
import os
import re
import sys

PASTA_SAIDA = ".esteira/out"
COMANDOS_PROIBIDOS = [
    (r"\bgit\s+(?:-\S+(?:\s+\S+)?\s+)*?push\b", "push é do coordenador (esteira entregar)"),
    (r"\bgit\s+(?:-\S+(?:\s+\S+)?\s+)*?(commit|merge|rebase|tag|reset\s+--hard|worktree|checkout\s+-[bB]|switch\s+-[cC])\b",
     "commits, merges e ramos são do coordenador"),
    (r"\bgh\s+(pr|issue|release|repo|api)\b", "o GitHub é operado pelo coordenador e pelo dev"),
    (r"\bsudo\b", "sudo não é permitido"),
    (r"\b(curl|wget)\b|\b(npm|pnpm|yarn)\s+(install|add|i)\b|\bpip3?\s+install\b|\bmvn\b.*\bdependency:get\b",
     "download ou dependência nova é parada: escreva .esteira/out/PARADA.md"),
]
SEGREDOS = [
    r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\bgh[pousr]_[A-Za-z0-9]{36,}\b",
    r"(?i)\b(password|senha|secret|api[_-]?key|token)\b\s*[:=]\s*['\"][^'\"\s]{12,}['\"]",
]


def recusar(motivo):
    print(f"Esteira: ação recusada. {motivo}", file=sys.stderr)
    sys.exit(2)


def relativo(caminho, wt):
    caminho = os.path.normpath(caminho if os.path.isabs(caminho) else os.path.join(wt, caminho))
    return os.path.relpath(caminho, wt)


def permitido(rel, permitidos):
    if rel == PASTA_SAIDA or rel.startswith(PASTA_SAIDA + "/"):
        return True
    for p in permitidos:
        p = p.rstrip("/")
        if rel == p or rel.startswith(p + "/") or fnmatch.fnmatch(rel, p):
            return True
    return False


def caminhos_da_entrada(tool_input):
    achados = [tool_input[k] for k in ("file_path", "path", "filepath", "filename", "target_file", "notebook_path")
               if isinstance(tool_input.get(k), str)]
    for k in ("patch", "input", "content"):
        v = tool_input.get(k)
        if isinstance(v, str) and "*** " in v:
            achados += re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", v, re.M)
    return achados


def main():
    papel = os.environ.get("ESTEIRA_PAPEL")
    if not papel:
        return 0
    try:
        dados = json.load(sys.stdin)
    except Exception:
        return 0
    ferramenta = str(dados.get("tool_name") or "")
    entrada = dados.get("tool_input") if isinstance(dados.get("tool_input"), dict) else {}
    wt = os.environ.get("ESTEIRA_WT") or os.environ.get("DEVIN_PROJECT_DIR") or os.getcwd()
    permitidos = json.loads(os.environ.get("ESTEIRA_PERMITIDOS") or "[]")

    if ferramenta == "exec":
        comando = str(entrada.get("command") or "")
        for padrao, motivo in COMANDOS_PROIBIDOS:
            if re.search(padrao, comando):
                recusar(motivo)
        return 0

    if ferramenta in ("write", "edit", "apply_patch", "notebook_edit"):
        for caminho in caminhos_da_entrada(entrada):
            rel = relativo(caminho, wt)
            if rel.startswith(".."):
                recusar(f"escrita fora do worktree: {caminho}")
            if not permitido(rel, permitidos):
                dono = "allowed_paths da task" if papel == "implementadora" else f"{PASTA_SAIDA}/ (o papel {papel} não altera o produto)"
                recusar(f"{rel} está fora de {dono}. Se a mudança for necessária, escreva {PASTA_SAIDA}/PARADA.md.")
        texto = "\n".join(str(v) for v in entrada.values() if isinstance(v, str))
        for padrao in SEGREDOS:
            if re.search(padrao, texto):
                recusar("o conteúdo parece trazer um segredo; segredos não vão para arquivo")
    return 0


if __name__ == "__main__":
    sys.exit(main())
