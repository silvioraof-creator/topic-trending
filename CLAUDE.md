# Topic Trending: contexto para o Claude Code

Ranking diário de repositórios do GitHub por tópico, medido pelas estrelas ganhas numa janela (padrão 7 dias). Roda no GitHub Actions e publica em https://silvioraof-creator.github.io/topic-trending/

## Arquivos
- `trending.py`: coleta. Busca candidatos por tópico na GraphQL e conta as estrelas por dia em `GET /repos/{r}/stargazers/history` (REST, 6 em paralelo). Usa só a biblioteca padrão (Python 3.11+).
- `config.toml`: grupos de tópicos e parâmetros (janela, top_n, candidatos, `history_weeks`).
- `template.html`: página estática. O placeholder `/*__DATA__*/null` recebe o JSON, que é sempre renderizado via `textContent`. Os campos `status` (ok, message, attempted_at, run_url) e `mock` controlam os avisos no topo.
- `.github/workflows/trending.yml`: cron diário às 09:17 UTC, `workflow_dispatch` e push em `config.toml`, `trending.py` ou `template.html`. Deploy via `actions/deploy-pages`.

## Decisões e descobertas
- **Desde julho de 2026, o GitHub restringe a lista de stargazers a admins e colaboradores**, tanto na REST quanto na conexão `stargazers` da GraphQL. A causa citada foi scraping para spam e phishing. Confirmado no run 47430735287 com token classic: `stargazerCount=257451` e `stargazers.totalCount=0` no torvalds/linux, e HTTP 404 na REST `/stargazers`. Isso explica todas as falhas de 2026-12-04, inclusive as atribuídas a token. Fontes: changelog do GitHub de 2026-06-30 ("Upcoming access restrictions to public API endpoints and UI views"), community discussion #201209 e emanuelef/daily-stars-explorer#363.
- **Substituto: `GET /repos/{owner}/{repo}/stargazers/history`** (changelog de 2026-09-04). Resposta: `[{"week": <domingo 00:00 UTC em segundos Unix>, "total": N, "days": [7 contagens, de domingo a sábado]}]`, até cerca de 30 semanas por página. Exige só `metadata=read`, então o `GITHUB_TOKEN` também serve; o `GH_PAT` é preferido pelo limite maior. Estrela removida some da série; os totais podem diferir em uma ou duas estrelas do `stargazerCount`.
- A janela usa dias de calendário UTC, e o último dia é hoje, ainda incompleto.
- Paginação real (run 47431634160): a primeira página traz as semanas **mais antigas**. Para as recentes, o código sempre vai para o `rel="last"` quando ele existe e volta trocando o `page=` até cobrir `history_weeks`. Antes, só ia quando a primeira página terminava antes do período, e repositórios de 31 a ~56 semanas ficavam com as semanas recentes zeradas (corrigido no commit ac407ed).
- **Gráfico de histórico**, no estilo do star-history e feito do zero, sem copiar o código deles. Cada linha do ranking traz `weekly` (estrelas ganhas por semana) e `cumulative` (total no fim de cada semana, reconstruído para trás a partir do `stargazerCount`; `null` antes da criação). `data.weeks` guarda os domingos. Na página: até 5 repositórios comparados, os 3 primeiros marcados por padrão. A cor é presa ao repositório, e as 5 primeiras cores da paleta da skill dataviz foram validadas contra os fundos `#fff` e `#0d1117`. Há rótulos no fim das linhas (exceto em telas estreitas), legenda, tooltip com linha vertical e uma tabela recolhível.
- **Personalização ("Para você")**, 100% no navegador: o perfil fica em `localStorage['tt_profile_v1']` e nada é enviado a servidor. Sinais: abrir (+3), curtir (+5), comparar (+1,5), ocultar (−6, e o repositório sai das listas), repositório visto (≥60% na tela por 1s, no máximo uma vez a cada 6h) e tempo por grupo. Os pesos são distribuídos pelos tópicos (k/√n) e pela linguagem (metade), com decaimento de 3% ao dia. Pontuação: 0,45·popularidade (log das estrelas ganhas) + 0,45·afinidade normalizada + 0,10·novidade (penaliza o que já foi visto). Até 3 interações, vale só a popularidade (partida a frio). A cada 5 posições entra um item fora do perfil (exploração, sorteio estável por dia), e o feed evita 3 seguidos do mesmo grupo. Cada item mostra o motivo da recomendação. Um painel mostra o perfil, com opções de exportar e apagar. O "ID anônimo" é só local.
- **Ficha do repositório** (clique na linha ou no nome): abre um `<dialog>` na própria página com os dados já coletados (descrição completa, KPIs, tópicos, barras diárias, gráfico) e o **README completo**. O README é coletado no build por `GET /repos/{r}/readme` com `Accept: application/vnd.github.html` (HTML já sanitizado pelo GitHub), só para os repositórios exibidos, e gravado em `readme/owner__repo.html` (limite de 400 KB). Caminhos relativos viram absolutos (`raw.githubusercontent.com` para imagens, `github.com/.../blob/HEAD` para links). Exibido num iframe com `sandbox` sem `allow-scripts` e CSP `default-src 'none'`. A URL ganha `#grupo~owner/repo` (link direto; o botão voltar fecha a ficha). "Abrir no GitHub" fica dentro da ficha e conta como sinal `gh` (+2). A descrição na lista voltou a 2 linhas.
- **Tags de estado**: `Dados fictícios` (amarela, quando `mock`) e `Desatualizado` (vermelha, quando `status.ok` é falso ou os dados têm mais de 30 h). Aparecem ao lado do título, na ficha e em cada linha (uma só, a de fictício tem prioridade, na linha de metadados para não cortar o nome). A idade é calculada no navegador, então a tag aparece também se o workflow parar de rodar (cron desativado após 60 dias sem atividade); nesse caso surge ainda uma faixa vermelha explicando.
- Mobile: abas em uma linha com rolagem lateral (antes ocupavam ~6 linhas fixas no topo), status de sucesso compacto no `meta` (a faixa verde saiu), botões de ação com ≥34px de altura, gráfico com modos "Acumulado" e "Ganho por semana" (este compara projetos de tamanhos diferentes) e toque no gráfico para ver o tooltip.
- Se a coleta falhar (sem token, nenhum histórico de estrelas, resultado vazio, erro de rede ou da API), o script publica uma página de teste com **dados fictícios** (repositórios `exemplo/...`, sem links), com a faixa "DADOS NÃO REAIS" e um aviso vermelho com o motivo da falha e o link do run. Ele sai com código 3; o workflow publica a página e depois o job `status` deixa o run vermelho. Decisão do dono em 2026-12-04, que substitui a regra anterior de não publicar nada em caso de falha.
- `python trending.py --mock --out site` gera só a página de teste, sem chamar a API.
- O workflow confere o Pages (`configure-pages`) antes da coleta. O script usa o `GH_PAT` e, na falta dele, o `GITHUB_TOKEN`.
- As actions estão nas majors com Node 24 (checkout v7, setup-python v7, configure-pages v6, upload-pages-artifact v5, deploy-pages v5), porque o Node 20 foi descontinuado nos runners.
- Sessões do Claude Code na nuvem não alcançam a GraphQL do GitHub, repositórios de terceiros nem as rotas de Pages e secrets. Ali dá para testar com a API simulada e chamar `/stargazers/history` no próprio repositório; a execução real precisa do Actions ou de uma máquina local.
- As flags `novo`, `poucos forks` e `pico de 1 dia` são heurísticas e servem só de sinal para conferência manual.

## Status (2026-12-04)
- Pages ativo e secret `GH_PAT` (classic) configurado. Coleta migrada para `/stargazers/history`. Se ela falhar, o site mostra a página de teste com o motivo.

## Próximos passos possíveis
- Histórico: gravar o `data.json` diário numa branch `data` (exige `contents: write`) e mostrar a tendência entre dias.
- Feed RSS por grupo.
- Teste local: `GITHUB_TOKEN=$(gh auth token) python trending.py --out site`.
- O README está em inglês (pedido do dono em 2026-12-05); a interface da página continua em português.

## Commits
- Autor: `silvioraof-creator <silvioraof-creator@users.noreply.github.com>`. Não incluir `Co-Authored-By` nem `Claude-Session` do Claude: o dono pediu que o Claude não apareça em Contributors, e o histórico foi reescrito em 2026-12-04 para tirá-lo.

## Comunicação
- Sempre que abrir, atualizar ou mencionar um PR, inclua o link completo (ex.: https://github.com/silvioraof-creator/topic-trending/pull/N). Pedido do dono em 2026-12-05.
