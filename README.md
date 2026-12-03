# esteira-agentes

Esteira de desenvolvimento por agentes usando só o Devin CLI. Um coordenador em código (`esteira`) lê uma issue, abre um processo novo do Devin CLI para cada papel (planejar, implementar, revisar, validar), confere os artefatos e entrega um ramo com recibo, pronto para PR.

O repositório do produto recebe só o código das tasks. Regras, papéis, hooks e o histórico das execuções ficam fora dele.

## Onde fica cada coisa

| O quê | Onde |
|---|---|
| Coordenador, regras, papéis, hooks | este repositório |
| Plano, tasks, pareceres, recibo de cada execução | `../esteira-registros/<produto>/<slug>/` (ou `ESTEIRA_REGISTROS`) |
| Worktrees do produto | `~/esteira-wt/<produto>/<slug>/` (ou `ESTEIRA_WT`) |
| Troca com o agente | `.esteira/in` e `.esteira/out` dentro do worktree, fora dos commits (`.git/info/exclude`) |

## Preparar

Precisa de Python 3 com PyYAML, Git e o Devin CLI autenticado. O `gh` é opcional.

```sh
cp produtos/_modelo.yaml produtos/meu-servico.yaml          # aponte para o seu clone e liste os comandos de teste
cp regras/_modelo-produto.md regras/meu-servico.md          # o que seria o AGENTS.md do produto
./esteira doctor
```

## Usar

```sh
./esteira iniciar meu-servico 123 --rota curta              # lê a issue 123 pelo gh
./esteira iniciar meu-servico 123 --rota curta --historia issue.md   # sem gh: texto da issue num arquivo
./esteira status meu-servico <slug>
./esteira responder meu-servico <slug> --aprovar            # aprova o plano (rota completa)
./esteira responder meu-servico <slug> --decisao "texto"    # responde a uma parada e segue
./esteira retomar meu-servico <slug>                        # continua de onde parou, sem refazer o aprovado
./esteira entregar meu-servico <slug> --pr                  # push do ramo e PR (único comando que publica)
```

| Rota | Quando | Tasks | Paradas previstas |
|---|---|---|---|
| expressa | poucas linhas, teste, documentação | 1, sem plano | só a entrega |
| curta | correção localizada | 1 a 3 (+ lançamento) | só a entrega |
| completa | história maior | 6 a 10 | aprovação do plano e a entrega |

## O que o coordenador garante

Estas regras estão no código e nos testes, não num prompt:

- **Revisão independente:** cada revisão é um processo novo do Devin CLI, que recebe só a spec, o diff e o resultado.
- **Escopo:** depois de cada implementação, os arquivos alterados são conferidos pelo Git contra o `allowed_paths` da task. Fora do escopo, a etapa volta; na segunda vez, para.
- **Quem só lê não altera:** qualquer mudança feita pela planejadora, pela revisora ou pela validadora no produto é descartada e registrada.
- **Commits e merges são do coordenador:** um commit por entrega e por correção, merge `--no-ff` por task aprovada.
- **No máximo 3 rodadas de revisão.** A 4ª só com decisão do dev.
- **Testes da onda** rodam uma vez, no ramo da história, depois dos merges da onda.
- **Nada é publicado sem `entregar`**, e ele recusa se o recibo não for do último commit.
- **Recibo** com commits, rodadas, testes, durações e o hash da versão da esteira usada.

Paradas (o coordenador grava o motivo e espera `responder`): aprovação do plano, pedido do agente (`PARADA.md`), etapa que falhou duas vezes, arquivo fora do escopo, teste apagado, 4ª rodada, review bloqueado, conflito de merge, falha na onda, validação reprovada.

## Hooks

`hooks/pre_tool_use.py` e `hooks/stop.py` entram em toda sessão pela configuração gerada (`--config`). Eles recusam, na hora, push, commit, download, escrita fora do escopo, segredo em arquivo e encerramento sem a saída do papel. São a segunda barreira: o coordenador confere tudo de novo pelo Git depois da sessão.

## Testes

```sh
python3 -m unittest discover -s tests -v
```

Rodam o coordenador de ponta a ponta contra um Devin CLI de mentira (`tests/fake_devin.py`) e um repositório temporário. Não gastam créditos.

## O que ainda não foi provado

Os testes provam o coordenador e os hooks isolados. Com o Devin CLI de verdade, falta conferir (roteiro em `docs/SMOKE.md`):

1. Se `--config` carrega os hooks e as permissões do arquivo gerado.
2. Se as variáveis `ESTEIRA_*` chegam aos hooks.
3. Os nomes dos campos de `tool_input` para `write`, `edit` e `apply_patch` (o hook aceita vários e deixa passar o que não reconhece).
4. Se `-p` com `--permission-mode accept-edits` roda os comandos liberados em `exec_permitidos` sem perguntar.
