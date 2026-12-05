#!/usr/bin/env python3
"""Topic Trending: ranking de repositórios por estrelas ganhas numa janela, agrupado por tópico.

Busca candidatos por tópico na GraphQL e conta as estrelas por dia em GET /repos/{r}/stargazers/history.
A lista de stargazers (REST e GraphQL) foi restrita a admins e colaboradores pelo GitHub em julho de 2026.
Isso reproduz o critério do github.com/trending (estrelas ganhas no período) com o filtro por tópico que
a página oficial não oferece.

Uso:  GITHUB_TOKEN=... python trending.py [--config config.toml] [--out site]
Sem dependências externas (Python 3.11+).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import tomllib
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

API = "https://api.github.com/graphql"
ROOT = Path(__file__).resolve().parent


# ---------------------------------------------------------------- API
class RateLimited(Exception):
    pass


STATE = {"remaining": None, "calls": 0}


def gql(query: str, variables: dict | None, token: str, retries: int = 4) -> dict:
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    for attempt in range(retries):
        req = urllib.request.Request(
            API,
            data=body,
            headers={
                "Authorization": f"bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "topic-trending",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                data = json.load(r)
                rem = r.headers.get("x-ratelimit-remaining")
                if rem is not None:
                    STATE["remaining"] = int(rem)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 502, 503, 504) and attempt < retries - 1:
                wait = int(e.headers.get("retry-after") or 15 * (attempt + 1))
                print(f"  HTTP {e.code}, aguardando {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        STATE["calls"] += 1
        if data.get("errors"):
            msg = json.dumps(data["errors"], ensure_ascii=False)[:800]
            if not data.get("data"):
                raise RuntimeError(msg)
            print(f"  aviso GraphQL: {msg}", file=sys.stderr)
        if STATE["remaining"] is not None and STATE["remaining"] < 30:
            raise RateLimited(f"rate limit quase esgotado ({STATE['remaining']})")
        return data["data"]
    raise RuntimeError("GraphQL falhou após várias tentativas")


SEARCH_Q = """
query($q: String!, $n: Int!) {
  search(query: $q, type: REPOSITORY, first: $n) {
    nodes {
      ... on Repository {
        nameWithOwner url description stargazerCount forkCount createdAt pushedAt
        isArchived isFork
        primaryLanguage { name }
        issues(states: OPEN) { totalCount }
        repositoryTopics(first: 8) { nodes { topic { name } } }
      }
    }
  }
}
"""

def search(q: str, n: int, token: str) -> list[dict]:
    data = gql(SEARCH_Q, {"q": q, "n": n}, token)
    return [x for x in data["search"]["nodes"] if x and not x["isArchived"] and not x["isFork"]]


REST = "https://api.github.com"


def rest_get(path: str, token: str, retries: int = 4, accept: str = "application/vnd.github+json") -> tuple[object, str]:
    """GET na REST. Devolve (json, cabeçalho Link), ou (texto, Link) se `accept` não for JSON.
    HTTPError 403/404 sobe para quem chamou."""
    for attempt in range(retries):
        req = urllib.request.Request(
            path if path.startswith("http") else REST + path,
            headers={
                "Authorization": f"bearer {token}",
                "Accept": accept,
                "User-Agent": "topic-trending",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                STATE["calls"] += 1
                rem = r.headers.get("x-ratelimit-remaining")
                if rem is not None:
                    STATE["remaining"] = int(rem)
                body = json.load(r) if accept.endswith("json") else r.read().decode("utf-8", errors="replace")
                return body, r.headers.get("link") or ""
        except urllib.error.HTTPError as e:
            limited = e.code == 429 or (e.code == 403 and e.headers.get("x-ratelimit-remaining") == "0")
            if (limited or e.code in (502, 503, 504)) and attempt < retries - 1:
                wait = int(e.headers.get("retry-after") or 15 * (attempt + 1))
                print(f"  HTTP {e.code} em {path}, aguardando {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
    raise RuntimeError(f"REST falhou após várias tentativas: {path}")


def _link(header: str, rel: str) -> str | None:
    for part in header.split(","):
        m = re.search(r'<([^>]+)>\s*;\s*rel="([^"]+)"', part)
        if m and m.group(2) == rel:
            return m.group(1)
    return None


def star_history(repo: str, token: str, since: datetime) -> dict:
    """Estrelas por dia (UTC) desde `since`, via GET /repos/{repo}/stargazers/history.

    Esse endpoint substituiu a lista de stargazers, que o GitHub restringiu a admins e colaboradores em
    julho de 2026. A resposta é uma lista de semanas, cada uma com `week` (domingo 00:00 UTC, em segundos
    Unix), `total` e `days` (7 contagens, de domingo a sábado). Cada página traz até ~30 semanas. Como não
    sabemos se a primeira página é a das semanas mais antigas ou a das mais recentes, quando ela não alcança
    `since` seguimos o Link rel="last".
    """
    data, link = rest_get(f"/repos/{repo}/stargazers/history", token)
    weeks = list(data)
    need = since.timestamp() - 7 * 86400
    last = _link(link, "last")
    if last:
        # Há mais de uma página e a primeira traz as semanas mais antigas: as recentes estão na última e nas
        # anteriores a ela. Ir à última sempre, e não só quando a primeira termina antes de `since`: um repositório
        # de 40 semanas tem a primeira página terminando há ~10 semanas, e a janela recente ficaria zerada.
        m = re.search(r"([?&]page=)(\d+)", last)
        page = int(m.group(2)) if m else None
        url = last
        while url:
            more, _ = rest_get(url, token)
            more = list(more)
            weeks += more
            page = page - 1 if page else None
            oldest = min((w["week"] for w in more), default=0)
            url = (last[: m.start(2)] + str(page) + last[m.end(2):]) if (m and page and page > 1 and oldest > need) else None
    by_day: dict[str, int] = {}
    for w in weeks:
        start = datetime.fromtimestamp(w["week"], timezone.utc)
        for i, n in enumerate(w.get("days") or []):
            d = (start + timedelta(days=i)).date().isoformat()
            by_day[d] = by_day.get(d, 0) + int(n or 0)
    return by_day


def fetch_history(repos: list[str], since: datetime, token: str, workers: int = 6) -> tuple[dict[str, dict[str, int]], bool]:
    """Retorna ({repo: {dia ISO: estrelas}} desde `since`, parcial). Repositórios que falharem ficam de fora."""
    from concurrent.futures import ThreadPoolExecutor

    out: dict[str, dict[str, int]] = {}
    failed: dict[str, str] = {}
    partial = False

    def one(repo: str):
        try:
            return repo, star_history(repo, token, since), None
        except urllib.error.HTTPError as e:
            return repo, None, f"HTTP {e.code}: {e.read()[:150].decode(errors='replace')}"
        except Exception as e:
            return repo, None, f"{type(e).__name__}: {str(e)[:150]}"

    with ThreadPoolExecutor(workers) as ex:
        for repo, daily, err in ex.map(one, repos):
            if err:
                failed[repo] = err
            else:
                out[repo] = daily
    for repo in repos[:3]:
        if repo in out:
            print(f"  diag {repo}: {sorted(out[repo].items())[-7:]}", file=sys.stderr)
    if failed:
        partial = True
        print(f"AVISO: {len(failed)} de {len(repos)} repositórios sem histórico de estrelas:", file=sys.stderr)
        for r, m in list(failed.items())[:10]:
            print(f"  {r}: {m}", file=sys.stderr)
        if not out:
            raise SystemExit(
                f"ERRO: nenhum repositório devolveu histórico de estrelas. Exemplo: {next(iter(failed.items()))}"
            )
    return out, partial


README_MAX = 400_000  # bytes de HTML por README; acima disso corta e avisa


def readme_file(repo: str) -> str:
    return "readme/" + repo.replace("/", "__") + ".html"


def _absolutize(html_body: str, repo: str) -> str:
    """Torna absolutos os caminhos relativos de imagens e links; âncoras (#x) continuam na própria página."""
    raw = f"https://raw.githubusercontent.com/{repo}/HEAD/"
    blob = f"https://github.com/{repo}/blob/HEAD/"

    def fix(m: re.Match) -> str:
        attr, q, url = m.group(1), m.group(2), m.group(3)
        if re.match(r"^(?:[a-z][a-z0-9+.-]*:|//)", url, re.I):
            return m.group(0)
        if url.startswith("#"):
            return f'{attr}={q}{url}{q} target="_self"' if attr == "href" else m.group(0)
        base = raw if attr == "src" else blob
        return f"{attr}={q}{base}{re.sub(r'^(?:\./)+|^/', '', url)}{q}"

    return re.sub(r"\b(src|href)=([\"'])([^\"']*)\2", fix, html_body)


README_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src https: data:; media-src https:; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<base target="_blank">
<title>README: __REPO__</title>
<style>
:root{color-scheme:light dark;--fg:#1f2328;--mut:#656d76;--bd:#d0d7de;--code:#f6f8fa;--acc:#0969da}
@media (prefers-color-scheme:dark){:root{--fg:#e6edf3;--mut:#8d96a0;--bd:#30363d;--code:#161b22;--acc:#4493f8}}
body{margin:0;padding:16px;font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;color:var(--fg);background:transparent;word-wrap:break-word}
a{color:var(--acc)}img,video{max-width:100%;height:auto}h1,h2{border-bottom:1px solid var(--bd);padding-bottom:.3em}
h1{font-size:1.6em}h2{font-size:1.3em}pre,code{font:13px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--code);border-radius:6px}
code{padding:.15em .35em}pre{padding:12px;overflow:auto}pre code{padding:0;background:none}
table{border-collapse:collapse;display:block;overflow:auto;max-width:100%}th,td{border:1px solid var(--bd);padding:4px 10px}
blockquote{margin:0;padding:0 1em;color:var(--mut);border-left:.25em solid var(--bd)}.anchor,.octicon{display:none}
details summary{cursor:pointer}hr{border:0;border-top:1px solid var(--bd)}.cut{color:var(--mut);font-style:italic}
</style></head><body>
__BODY__
</body></html>
"""


def fetch_readmes(repos: list[str], token: str, workers: int = 6) -> dict[str, str]:
    """README renderizado pelo GitHub (já sanitizado) de cada repositório, como página HTML independente."""
    from concurrent.futures import ThreadPoolExecutor
    import html as _html

    def one(repo: str):
        try:
            body, _ = rest_get(f"/repos/{repo}/readme", token, accept="application/vnd.github.html")
        except urllib.error.HTTPError as e:
            return repo, None, e.code
        except Exception as e:
            return repo, None, type(e).__name__
        if len(body) > README_MAX:
            body = body[:README_MAX] + '<p class="cut">README cortado: muito longo. Veja a versão completa no GitHub.</p>'
        page = README_PAGE.replace("__REPO__", _html.escape(repo)).replace("__BODY__", _absolutize(body, repo))
        return repo, page, None

    out, errs = {}, {}
    with ThreadPoolExecutor(workers) as ex:
        for repo, page, err in ex.map(one, repos):
            if page:
                out[repo] = page
            else:
                errs[repo] = err
    missing = sum(1 for e in errs.values() if e == 404)
    print(f"READMEs: {len(out)} coletados, {missing} sem README, {len(errs) - missing} com erro", file=sys.stderr)
    return out


# ---------------------------------------------------------------- lógica
def collect(cfg: dict, token: str, now: datetime) -> dict:
    window = cfg["window_days"]
    pushed_since = (now - timedelta(days=window)).date().isoformat()
    created_since = (now - timedelta(days=cfg["created_within_days"])).date().isoformat()
    n = min(cfg["candidates_per_query"], 100)

    groups_out, repo_meta, group_members = {}, {}, {}
    for gid, g in cfg["groups"].items():
        print(f"[{gid}] buscando candidatos", file=sys.stderr)
        found: dict[str, dict] = {}
        for topic in g["topics"]:
            queries = [
                f"topic:{topic} pushed:>={pushed_since} stars:>={cfg['min_stars']} sort:stars-desc",
                f"topic:{topic} created:>={created_since} stars:>={cfg['min_stars']} sort:stars-desc",
            ]
            for q in queries:
                for r in search(q, n, token):
                    found.setdefault(r["nameWithOwner"], r)
        # prioriza repositórios recém-criados e ativos para caber no limite de candidatos
        ranked = sorted(found.values(), key=lambda r: (r["createdAt"] < created_since, -r["stargazerCount"]))
        members = [r["nameWithOwner"] for r in ranked[: cfg["max_candidates_per_group"]]]
        for r in ranked:
            repo_meta.setdefault(r["nameWithOwner"], r)
        group_members[gid] = members

    all_repos = sorted({r for m in group_members.values() for r in m})
    print(f"medindo estrelas de {len(all_repos)} repositórios", file=sys.stderr)
    # dias de calendário UTC; o último é hoje, ainda incompleto
    days = [(now - timedelta(days=window - 1 - i)).date().isoformat() for i in range(window)]
    hw = cfg.get("history_weeks", 26)
    today = now.date()
    this_sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    weeks = [this_sunday - timedelta(weeks=hw - 1 - i) for i in range(hw)]
    since = datetime.combine(min(weeks[0], date.fromisoformat(days[0])), datetime.min.time(), timezone.utc)
    history, partial = fetch_history(all_repos, since, token)

    def build(full: str) -> dict | None:
        by_day = history.get(full)
        daily = [by_day.get(d, 0) for d in days] if by_day else None
        if not daily or not sum(daily):
            return None
        m = repo_meta[full]
        gained = sum(daily)
        # estrelas acumuladas ao fim de cada semana, reconstruídas para trás a partir do total atual
        wgain = [sum(by_day.get((w + timedelta(days=k)).isoformat(), 0) for k in range(7)) for w in weeks]
        cum, acc = [0] * hw, m["stargazerCount"]
        for i in range(hw - 1, -1, -1):
            cum[i] = max(acc, 0)
            acc -= wgain[i]
        created = date.fromisoformat(m["createdAt"][:10])
        cum = [None if w + timedelta(days=6) < created else c for w, c in zip(weeks, cum)]
        total = m["stargazerCount"]
        flags = []
        if m["createdAt"][:10] >= (now - timedelta(days=30)).date().isoformat():
            flags.append("novo")
        if total >= 300 and m["forkCount"] / total < 0.01:
            flags.append("poucos forks")  # sinal fraco de estrelas infladas: verificar manualmente
        if gained >= 50 and max(daily) / gained > 0.8:
            flags.append("pico de 1 dia")
        return {
            "repo": full,
            "url": m["url"],
            "description": m["description"] or "",
            "language": (m["primaryLanguage"] or {}).get("name") or "",
            "topics": [t["topic"]["name"] for t in m["repositoryTopics"]["nodes"]],
            "stars": total,
            "forks": m["forkCount"],
            "issues": m["issues"]["totalCount"],
            "created": m["createdAt"][:10],
            "gained": gained,
            "capped": False,
            "growth_pct": round(100 * gained / max(total - gained, 1), 1),
            "daily": daily,
            "weekly": wgain,
            "cumulative": cum,
            "flags": flags,
        }

    for gid, members in group_members.items():
        rows = [x for x in (build(r) for r in members) if x]
        rows.sort(key=lambda x: (-x["gained"], -x["stars"]))
        groups_out[gid] = {
            "label": cfg["groups"][gid]["label"],
            "topics": cfg["groups"][gid]["topics"],
            "candidates": len(members),
            "repos": rows[: cfg["top_n"]],
        }

    shown = sorted({r["repo"] for g in groups_out.values() for r in g["repos"]})
    readmes = fetch_readmes(shown, token) if shown else {}
    for g in groups_out.values():
        for r in g["repos"]:
            r["readme"] = readme_file(r["repo"]) if r["repo"] in readmes else None

    return {
        "_readmes": readmes,
        "generated_at": now.isoformat(timespec="minutes"),
        "window_days": window,
        "days": days,
        "weeks": [w.isoformat() for w in weeks],
        "partial": partial,
        "api_calls": STATE["calls"],
        "rate_remaining": STATE["remaining"],
        "groups": groups_out,
    }


# ---------------------------------------------------------------- saída
def render(data: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    readmes = data.pop("_readmes", None) or {}
    if readmes:
        (out / "readme").mkdir(exist_ok=True)
        for repo, page in readmes.items():
            (out / readme_file(repo)).write_text(page, encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False)
    (out / "data.json").write_text(payload, encoding="utf-8")
    tpl = (ROOT / "template.html").read_text(encoding="utf-8")
    safe = payload.replace("</", "<\\/")  # impede fechar o <script> por conteúdo de descrição
    (out / "index.html").write_text(tpl.replace("/*__DATA__*/null", safe), encoding="utf-8")


def mock_data(cfg: dict, now: datetime) -> dict:
    """Dados fictícios para a página de teste. Nomes 'exemplo/...' e sem links: nada aqui é real."""
    import random

    rnd = random.Random(now.date().isoformat())
    window = cfg["window_days"]
    langs = ["Python", "TypeScript", "Rust", "Go", "C++", ""]
    hw = cfg.get("history_weeks", 26)
    today = now.date()
    this_sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    weeks = [this_sunday - timedelta(weeks=hw - 1 - i) for i in range(hw)]
    groups = {}
    for gid, g in cfg["groups"].items():
        rows = []
        for i in range(8):
            daily = [rnd.randint(0, 60) for _ in range(window)]
            gained = sum(daily)
            stars = gained + rnd.randint(50, 20000)
            topic = g["topics"][i % len(g["topics"])]
            start = rnd.randint(0, hw // 2) if i % 3 == 0 else 0  # alguns "nascem" no meio da série
            weekly = [0 if k < start else rnd.randint(5, 150) * (1 + k // 8) for k in range(hw)]
            weekly[-1] = gained
            stars = max(stars, sum(weekly) + rnd.randint(10, 3000))
            cum, acc = [0] * hw, stars
            for k in range(hw - 1, -1, -1):
                cum[k] = max(acc, 0)
                acc -= weekly[k]
            cum = [None if k < start else c for k, c in enumerate(cum)]
            rows.append({
                "repo": f"exemplo/{topic}-demo-{i + 1}",
                "url": None,
                "description": "Repositório fictício, gerado só para testar a página.",
                "language": rnd.choice(langs),
                "topics": [topic],
                "stars": stars,
                "forks": rnd.randint(0, stars // 5),
                "issues": rnd.randint(0, 300),
                "created": (now - timedelta(days=rnd.randint(3, 900))).date().isoformat(),
                "gained": gained,
                "capped": False,
                "growth_pct": round(100 * gained / max(stars - gained, 1), 1),
                "daily": daily,
                "weekly": weekly,
                "cumulative": cum,
                "flags": ["exemplo"],
                "readme": readme_file("exemplo/readme"),
            })
        rows.sort(key=lambda x: -x["gained"])
        groups[gid] = {"label": g["label"], "topics": g["topics"], "candidates": len(rows), "repos": rows}
    fake = ("<h1>README fictício</h1><p><strong>DADOS NÃO REAIS.</strong> Este README é um exemplo gerado para testar a "
            "página. Nenhum repositório real tem este conteúdo.</p><h2 id=\"instalacao\">Instalação</h2><pre><code>pip install exemplo</code></pre>"
            "<ul><li>Item de lista</li><li>Outro item</li></ul><p><a href=\"#instalacao\" target=\"_self\">Âncora interna</a></p>")
    return {
        "_readmes": {"exemplo/readme": README_PAGE.replace("__REPO__", "exemplo").replace("__BODY__", fake)},
        "generated_at": now.isoformat(timespec="minutes"),
        "window_days": window,
        "days": [(now - timedelta(days=window - 1 - i)).date().isoformat() for i in range(window)],
        "weeks": [w.isoformat() for w in weeks],
        "partial": False,
        "api_calls": STATE["calls"],
        "rate_remaining": STATE["remaining"],
        "groups": groups,
    }


def run_url() -> str | None:
    e = os.environ
    if e.get("GITHUB_RUN_ID") and e.get("GITHUB_REPOSITORY"):
        return f"{e.get('GITHUB_SERVER_URL', 'https://github.com')}/{e['GITHUB_REPOSITORY']}/actions/runs/{e['GITHUB_RUN_ID']}"
    return None


def main() -> int:
    """Sempre gera uma página. Se a coleta falhar, publica dados fictícios com o motivo da falha
    e devolve 3, para o workflow publicar a página e ainda marcar o run como falho."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--out", default=str(ROOT / "site"))
    ap.add_argument("--mock", action="store_true", help="gera só a página de teste com dados fictícios")
    args = ap.parse_args()
    cfg = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    status = {"ok": True, "attempted_at": now.isoformat(timespec="minutes"), "message": "", "run_url": run_url()}
    data = None
    if args.mock:
        status.update(ok=False, message="Página de teste gerada com --mock; nenhuma coleta foi feita.")
    else:
        token = os.environ.get("GH_PAT") or os.environ.get("GITHUB_TOKEN")
        try:
            if not token:
                raise SystemExit("ERRO: nenhum token. Defina GH_PAT ou GITHUB_TOKEN.")
            data = collect(cfg, token, now)
            if not sum(len(g["repos"]) for g in data["groups"].values()):
                raise SystemExit("ERRO: nenhum repositório com estrelas na janela.")
        except SystemExit as e:
            if isinstance(e.code, int):
                raise
            status.update(ok=False, message=str(e.code).removeprefix("ERRO: "))
            data = None
        except Exception as e:  # rede, API fora do ar, resposta inesperada
            status.update(ok=False, message=f"{type(e).__name__}: {str(e)[:500]}")
            data = None
    if data is None:
        data = mock_data(cfg, now)
        data["mock"] = True
    else:
        data["mock"] = False
    data["status"] = status
    render(data, Path(args.out))
    if not status["ok"]:
        print(f"FALHA (página de teste publicada com dados fictícios): {status['message']}", file=sys.stderr)
        return 0 if args.mock else 3
    total = sum(len(g["repos"]) for g in data["groups"].values())
    print(f"ok: {total} linhas, {data['api_calls']} chamadas, rate restante {data['rate_remaining']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
