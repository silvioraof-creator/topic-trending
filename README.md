# Topic Trending

Ranking diário de repositórios do GitHub **por assunto**, medido pelas **estrelas ganhas nos últimos N dias**, que é o mesmo critério do github.com/trending. A diferença é o filtro por tópico, que a página oficial não tem. Tudo roda no GitHub Actions e o resultado sai publicado no GitHub Pages.

## Como funciona

1. Para cada tag de tópico de cada grupo (`config.toml`), o script faz duas buscas: repositórios com push recente e repositórios criados recentemente, com um piso de estrelas.
2. Para cada candidato, a API GraphQL devolve os stargazers em ordem decrescente de data (`orderBy: STARRED_AT DESC`). O script pagina até chegar ao corte da janela, consultando 10 repositórios por chamada.
3. O ranking é feito por estrelas ganhas na janela. A página mostra um gráfico de barras por dia, o crescimento relativo e alguns alertas:
   - `novo`: criado há menos de 30 dias.
   - `poucos forks`: mais de 300 estrelas e menos de 1% de forks por estrela. É um sinal fraco de estrelas infladas, então vale conferir à mão.
   - `pico de 1 dia`: mais de 80% das estrelas da janela vieram em um único dia. Costuma indicar post viral ou campanha.
   - `+` depois do número: a contagem bateu no limite `max_pages_per_repo` e o valor real é maior.

## Instalação (5 minutos)

1. Crie um repositório (pode ser público ou privado; Pages em repositório privado exige plano pago) e envie estes arquivos para a branch `main`.
2. **Settings → Pages → Build and deployment → Source: GitHub Actions**.
3. Crie o secret `GH_PAT` (seção abaixo).
4. **Actions → topic-trending → Run workflow**. Ao terminar, a URL aparece no job `deploy` (`https://<usuario>.github.io/<repo>/`).

Depois disso, ele roda sozinho todo dia às 06:17 (Brasília) e também a cada push que mude `config.toml`, `trending.py` ou `template.html`.

## Personalização

Edite `config.toml`. Cada grupo junta várias tags porque o mesmo assunto aparece com nomes diferentes (por exemplo `llm`, `large-language-models` e `generative-ai`). Para descobrir as tags que existem, abra `https://github.com/topics/<tag>` e veja os tópicos relacionados dos repositórios principais.

## Token obrigatório (`GH_PAT`)

O `GITHUB_TOKEN` automático do Actions consegue fazer as buscas, mas o GitHub bloqueia esse token na leitura de stargazers de outros repositórios, tanto pela GraphQL quanto pela REST ("Resource not accessible by integration"). Por isso o projeto precisa de um token pessoal:

1. **Settings (do perfil) → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**, com **Repository access: Public repositories (read-only)**. Se a GraphQL recusar o fine-grained, use um token **classic** sem nenhum escopo marcado.
2. No repositório: **Settings → Secrets and variables → Actions → New repository secret**, nome `GH_PAT`.

Com o PAT, a cota é de 5.000 pontos/hora, muito acima do consumo padrão. Se a cota acabar no meio da execução, a página é publicada com o aviso "resultado parcial".

## Limitações conhecidas

- A busca do GitHub devolve no máximo 100 resultados por consulta. Um repositório antigo, com muitas estrelas, que não aparece nas buscas também não entra no ranking.
- Os tópicos são marcados pelos próprios mantenedores. Repositórios sem a tag ficam de fora.
- O GitHub desativa workflows agendados em repositórios públicos depois de 60 dias sem atividade no repositório. Para reativar, faça qualquer commit ou clique em "Enable workflow".
- O site é refeito a cada execução e não guarda histórico. Para ter série temporal, o próximo passo é gravar o `data.json` diário em uma branch `data` (exige `contents: write`).

## Execução local

```bash
GITHUB_TOKEN=$(gh auth token) python trending.py --out site
open site/index.html
```

Python 3.11+ e nenhuma dependência externa.
