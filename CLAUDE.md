# Topic Trending: contexto para o Claude Code

Ranking diário de repositórios do GitHub por tópico, medido pelas estrelas ganhas numa janela (padrão 7 dias). Roda no GitHub Actions e publica em https://silvioraof-creator.github.io/topic-trending/

## Arquivos
- `trending.py`: coleta. Faz busca GraphQL por tópico e conta os stargazers em ordem `STARRED_AT ASC` lidos de trás para frente (`last`/`before`), consultando 10 repositórios por chamada com aliases. Usa só a biblioteca padrão (Python 3.11+).
- `config.toml`: grupos de tópicos e parâmetros (janela, top_n, candidatos, limite de páginas).
- `template.html`: página estática. O placeholder `/*__DATA__*/null` recebe o JSON, que é sempre renderizado via `textContent`. Os campos `status` (ok, message, attempted_at, run_url) e `mock` controlam os avisos no topo.
- `.github/workflows/trending.yml`: cron diário às 09:17 UTC, `workflow_dispatch` e push em `config.toml`, `trending.py` ou `template.html`. Deploy via `actions/deploy-pages`.

## Decisões e descobertas
- O `GITHUB_TOKEN` do Actions faz as buscas, mas recebe FORBIDDEN ("Resource not accessible by integration") ao ler stargazers de terceiros, tanto na GraphQL quanto na REST. Por isso o secret `GH_PAT` é obrigatório. Um caminho de fallback via REST foi tentado e removido (commit 760236c).
- Se a coleta falhar (sem token, FORBIDDEN em tudo, stargazers vazios, resultado vazio, erro de rede ou da API), o script publica uma página de teste com **dados fictícios** (repositórios `exemplo/...`, sem links), com a faixa "DADOS NÃO REAIS" e um aviso vermelho com o motivo da falha e o link do run. Ele sai com código 3; o workflow publica a página e depois o job `status` deixa o run vermelho. Decisão do dono em 2026-12-04, que substitui a regra anterior de não publicar nada em caso de falha.
- `python trending.py --mock --out site` gera só a página de teste, sem chamar a API.
- FORBIDDEN em um repositório só tira esse repositório do ranking e aparece no log. Organizações podem bloquear tokens fine-grained; antes, um único caso derrubava o run inteiro, e isso aconteceu no primeiro run com `GH_PAT` (2026-12-04).
- O workflow confere o Pages (`configure-pages`) antes da coleta. A falta do `GH_PAT` é tratada pelo script, que publica a página de falha. O script recebe só o `GH_PAT`.
- Se o rate limit acabar no meio, entram só os repositórios com contagem completa (nunca números subcontados) e a página mostra "resultado parcial".
- As actions estão nas majors com Node 24 (checkout v7, setup-python v7, configure-pages v6, upload-pages-artifact v5, deploy-pages v5), porque o Node 20 foi descontinuado nos runners.
- Sessões do Claude Code na nuvem não alcançam a GraphQL do GitHub nem as rotas de Pages e secrets. Ali só dá para testar com a API simulada; a execução real precisa do Actions ou de uma máquina local.
- Run de 2026-12-04 com o `GH_PAT` fine-grained ("Public repositories" + "Starring: Read-only"): sem erro, mas `stargazers.totalCount = 0` em todos os 228 repositórios, que têm 20 estrelas ou mais. O token passa pela permissão e não enxerga os dados. A hipótese anterior, de que a API ignorava o `orderBy`, foi descartada pelo `diag`. O script agora para com erro claro nesse caso. Token recomendado: classic sem escopos.
- A leitura usa ASC + `last`/`before`, que traz as estrelas mais recentes primeiro mesmo se o `orderBy` for ignorado. O log mostra um `diag` com `totalCount` e o intervalo de datas dos 5 primeiros repositórios.
- Os baldes diários são períodos de 24h contados a partir do corte da janela; datas de calendário ficaram de fora.
- As flags `novo`, `poucos forks` e `pico de 1 dia` são heurísticas e servem só de sinal para conferência manual.

## Status (2026-12-04)
- O código está na `main`. As quatro primeiras execuções falharam por falta do `GH_PAT` (o log mostra `GH_PAT:` vazio), sem bug no código. Robustez e workflow revisados no branch `bot/zen-mccarthy-m7rbb5`.
- Pages ativado e secret `GH_PAT` criado pelo dono em 2026-12-04. O primeiro token, fine-grained só com "Public repositories", recebeu FORBIDDEN em todos os 228 repositórios ("Resource not accessible by personal access token"). A causa provável é a falta da permissão de conta Starring. Recomendado: token classic sem escopos, ou fine-grained com "Starring: Read-only".

## Próximos passos possíveis
- Histórico: gravar o `data.json` diário numa branch `data` (exige `contents: write`) e mostrar a tendência entre dias.
- Feed RSS por grupo.
- Teste local: `GITHUB_TOKEN=$(gh auth token) python trending.py --out site`.

## Commits
- Autor: `silvioraof-creator <silvioraof-creator@users.noreply.github.com>`. Não incluir `Co-Authored-By` nem `Claude-Session` do Claude: o dono pediu que o Claude não apareça em Contributors, e o histórico foi reescrito em 2026-12-04 para tirá-lo.
