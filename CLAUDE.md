# Topic Trending: contexto para o Claude Code

Ranking diário de repositórios do GitHub por tópico, medido pelas estrelas ganhas numa janela (padrão 7 dias). Roda no GitHub Actions e publica em https://silvioraof-creator.github.io/topic-trending/

## Arquivos
- `trending.py`: coleta. Faz busca GraphQL por tópico e conta os stargazers ordenados por `STARRED_AT DESC`, consultando 10 repositórios por chamada com aliases. Usa só a biblioteca padrão (Python 3.11+).
- `config.toml`: grupos de tópicos e parâmetros (janela, top_n, candidatos, limite de páginas).
- `template.html`: página estática. O placeholder `/*__DATA__*/null` recebe o JSON, que é sempre renderizado via `textContent`.
- `.github/workflows/trending.yml`: cron diário às 09:17 UTC, `workflow_dispatch` e push em `config.toml`, `trending.py` ou `template.html`. Deploy via `actions/deploy-pages`.

## Decisões e descobertas
- O `GITHUB_TOKEN` do Actions faz as buscas, mas recebe FORBIDDEN ("Resource not accessible by integration") ao ler stargazers de terceiros, tanto na GraphQL quanto na REST. Por isso o secret `GH_PAT` é obrigatório. Um caminho de fallback via REST foi tentado e removido (commit 760236c).
- O script para com erro claro se o token não ler stargazers e também se o resultado vier vazio, para nunca publicar uma página em branco.
- Os baldes diários são períodos de 24h contados a partir do corte da janela; datas de calendário ficaram de fora.
- As flags `novo`, `poucos forks` e `pico de 1 dia` são heurísticas e servem só de sinal para conferência manual.

## Status (2026-12-04)
- O código está na `main`. As três primeiras execuções falharam por pendências de configuração, sem bug no código.
- Pendências do dono do repositório:
  1. Settings → Pages → Source: GitHub Actions.
  2. Criar o secret `GH_PAT` com um token fine-grained somente leitura de repositórios públicos (ou um classic sem escopos).

## Próximos passos possíveis
- Histórico: gravar o `data.json` diário numa branch `data` (exige `contents: write`) e mostrar a tendência entre dias.
- Feed RSS por grupo.
- Teste local: `GITHUB_TOKEN=$(gh auth token) python trending.py --out site`.
