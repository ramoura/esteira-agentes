## O que muda

<!-- resumo em até 10 linhas, escrito pelo dev -->

Issue: #{{ISSUE}} · Rota: {{ROTA}}

## Tasks

| Task | Título | Rodadas de revisão | Commit de integração |
|---|---|---|---|
{{TASKS}}

## Testes por onda

| Onda | Comando | Resultado | Duração |
|---|---|---|---|
{{TESTES}}

## Paradas e decisões

{{PARADAS}}

## Recibo da esteira

- Commit do recibo: `{{COMMIT}}`
- Registro completo: `esteira-registros/{{REGISTRO}}/` (sha256 do `recibo.json`: `{{RECIBO_SHA}}`)
- Sessões do Devin CLI: {{SESSOES}}, {{MINUTOS}} min no total
- Esteira: commit `{{ESTEIRA_COMMIT}}`, arquivos `{{ESTEIRA_SHA}}`, alterada localmente: {{ESTEIRA_SUJA}}

## Para quem revisa

- [ ] O commit do recibo é o último commit deste ramo.
- [ ] "Alterada localmente" está como "não" (a esteira usada é a versão revisada).
- [ ] O diff não traz arquivo de processo (`.esteira/`, planos, pareceres).
- [ ] As paradas e decisões acima fazem sentido para a issue.
