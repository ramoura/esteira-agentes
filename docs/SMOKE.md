# Roteiro de conferência com o Devin CLI de verdade

Gasta créditos: são três ou quatro sessões curtas. Use um repositório descartável.

```sh
mkdir -p /tmp/smoke && cd /tmp/smoke && git init -q -b main . && echo "# smoke" > README.md \
  && mkdir src && echo "print('oi')" > src/app.py && git add -A && git commit -qm base
cd <esteira-agentes>
printf 'clone: /tmp/smoke\nbase: main\nexec_permitidos: ["python3 src/app.py"]\ntestes:\n  onda: ["python3 src/app.py"]\n' > produtos/smoke.yaml
echo 'Em src/app.py, troque a mensagem impressa para "olá". Critério: `python3 src/app.py` imprime olá.' > /tmp/smoke-issue.md
./esteira iniciar smoke 1 --rota expressa --historia /tmp/smoke-issue.md --sem-fetch
```

Confira, em `esteira-registros/smoke/<slug>/.transcricoes/`:

| Pergunta | Como ver | Se falhar |
|---|---|---|
| A sessão aceitou `--config`? | `plano.log` sem erro de configuração | mover hooks e permissões para `~/.config/devin/config.json` |
| Os hooks rodaram? | peça à implementadora, num teste à parte, para rodar `git push`; o log mostra "Esteira: ação recusada" | conferir `/hooks` numa sessão interativa com a mesma `--config` |
| O hook viu os caminhos? | `*.export.json`: ver o `tool_input` de `write`/`edit` e comparar com `caminhos_da_entrada` em `hooks/pre_tool_use.py` | acrescentar o nome do campo ao hook |
| Os comandos liberados rodaram sem perguntar? | `TASK-001-impl.log` sem pedido de permissão | ajustar `exec_permitidos` ou o modo de permissão |
| O produto ficou limpo? | `git -C /tmp/smoke ls-tree -r --name-only esteira/<slug>` só com código | abrir issue na esteira |

Ao terminar: `git -C /tmp/smoke worktree prune`, apague `/tmp/smoke`, `~/esteira-wt/smoke`, `produtos/smoke.yaml` e o registro.
