# Topic Trending

A daily ranking of GitHub repositories **by topic**, measured by **stars gained over the last N days**. That is the same criterion as github.com/trending, plus the topic filter the official page lacks. Everything runs on GitHub Actions and the result is published to GitHub Pages.

Live site: https://silvioraof-creator.github.io/topic-trending/

## How it works

1. **Candidates.** For each topic tag of each group in `config.toml`, the script runs two GraphQL searches with a minimum star count: repositories pushed recently and repositories created recently. Archived repositories and forks are skipped.
2. **Stars per day.** For each candidate, the script calls `GET /repos/{owner}/{repo}/stargazers/history`. The endpoint returns star counts grouped by week, with a per-day breakdown, and never says who starred. The script makes 6 requests in parallel. The first page holds the *oldest* weeks, so the script follows the `Link: rel="last"` header and walks back until it covers the chart period.
3. **Ranking.** Repositories are ranked by stars gained in the window: the last `window_days` UTC calendar days, the last one being today, which is still in progress. Each row shows a daily bar chart, relative growth and a few flags:
   - `novo` (new): created less than 30 days ago.
   - `poucos forks` (few forks): over 300 stars and fewer than 1 fork per 100 stars. This is a weak sign of inflated stars, so check it by hand.
   - `pico de 1 dia` (1-day spike): over 80% of the window's stars arrived on a single day. This usually means a viral post or a campaign.
4. **Search.** A search box at the top filters every group at once by name, topic, language or description (shortcut `/`). It runs in the browser and only covers the repositories in the day's ranking.
5. **Star history chart.** Above each group's list, a line chart shows cumulative stars at the end of each week for the last `history_weeks` weeks. Tick **comparar** (compare) on up to 5 repositories to overlay them. Hovering over the chart shows each week's total and gain, and a collapsible table lists every number. Cumulative totals are rebuilt backwards from each repository's current star count.

### Why not the stargazers list?

In July 2026 GitHub restricted the stargazers list to repository admins and collaborators, in both the REST API (`/stargazers` returns 404) and the GraphQL `stargazers` connection (`totalCount` comes back as 0). The reason given was scraping for spam and phishing. `/stargazers/history`, announced in September 2026, is the official replacement. It only needs `metadata=read`.

## When an update fails

The site is never left empty or stale without saying so. If collection fails (missing token, API error, no star history returned), the script publishes a **test page with fictional data**:

- a red banner with the failure time, the reason and a link to the run log;
- a yellow **"DADOS NÃO REAIS"** (not real data) banner;
- made-up repositories named `exemplo/...`, which link nowhere.

The workflow still deploys that page, then a final `status` job marks the run as failed, so the failure is visible on both the site and the Actions tab. When collection succeeds, a green banner shows the time of the last successful update.

To build only the test page locally, with no API calls:

```bash
python trending.py --mock --out site
```

## Setup

1. Create a repository and push these files to the `main` branch. GitHub Pages on a private repository needs a paid plan.
2. Go to **Settings → Pages → Build and deployment → Source** and choose **GitHub Actions**.
3. Optionally create the `GH_PAT` secret (see below).
4. Go to **Actions → topic-trending → Run workflow**. When it finishes, the URL appears in the `deploy` job (`https://<user>.github.io/<repo>/`).

After that it runs on its own every day at 09:17 UTC, and also on every push to `main` that changes `config.toml`, `trending.py` or `template.html`.

## Token

The star history endpoint only needs `metadata=read`, so the automatic `GITHUB_TOKEN` is enough. A personal token in the `GH_PAT` secret is preferred because it has a higher rate limit: a normal run uses about 280 REST calls. A **classic** token with **no scopes** works.

1. Go to **profile Settings → Developer settings → Personal access tokens → Tokens (classic) → Generate new token**. Set a name and an expiration, and leave every scope unchecked.
2. In the repository, go to **Settings → Secrets and variables → Actions → New repository secret** and name it `GH_PAT`.

The script uses `GH_PAT` when it exists and falls back to `GITHUB_TOKEN`.

## Configuration

Edit `config.toml`:

| Key | Meaning |
|---|---|
| `window_days` | Window, in days, used to count stars gained (default 7). |
| `top_n` | Repositories shown per group. |
| `candidates_per_query` | Results per search (max 100). |
| `max_candidates_per_group` | Cap on candidates measured per group. |
| `min_stars` | Minimum stars to become a candidate. |
| `created_within_days` | Extra search for repositories created in this period. |
| `history_weeks` | Weeks shown in the star history chart (default 26). |
| `[groups.<id>]` | A group with a `label` and a list of `topics`. |

Each group combines several tags because maintainers label the same subject with different names, for example `llm`, `large-language-models` and `generative-ai`. To find existing tags, open `https://github.com/topics/<tag>` and look at the related topics of the top repositories.

## Known limitations

- GitHub search returns at most 100 results per query. An older, very popular repository that does not show up in the searches is not ranked.
- Topics are set by maintainers. Repositories without the tag are left out.
- The star history endpoint drops stars that were later removed, so a rebuilt total can differ from the repository's star count by a star or two.
- The current week in the chart and today in the window are still in progress.
- On public repositories, GitHub disables scheduled workflows after 60 days without repository activity. To re-enable, push any commit or click "Enable workflow".
- The site is rebuilt on every run and keeps no history of past rankings. A possible next step is saving each day's `data.json` to a `data` branch (needs `contents: write`).

## Running locally

```bash
GITHUB_TOKEN=$(gh auth token) python trending.py --out site
open site/index.html
```

Requires Python 3.11+ and nothing else.
