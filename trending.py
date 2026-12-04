#!/usr/bin/env python3
"""Topic Trending: ranking de repositórios por estrelas ganhas numa janela, agrupado por tópico.

Usa a API GraphQL do GitHub (stargazers ordenados por STARRED_AT), que devolve a data de cada
estrela. Isso reproduz o critério do github.com/trending (estrelas ganhas no período) com o
filtro por tópico que a página oficial não oferece.

Uso:  GITHUB_TOKEN=... python trending.py [--config config.toml] [--out site]
Sem dependências externas (Python 3.11+).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import tomllib
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://api.github.com/graphql"
ROOT = Path(__file__).resolve().parent


# ---------------------------------------------------------------- API
class RateLimited(Exception):
    pass


STATE = {"remaining": None, "calls": 0, "errors": []}


def gql(query: str, variables: dict | None, token: str, retries: int = 4) -> dict:
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    STATE["errors"] = []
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
            STATE["errors"] = data["errors"]
            other = [e for e in data["errors"] if e.get("type") != "FORBIDDEN"]
            if other:
                print(f"  aviso GraphQL: {json.dumps(other, ensure_ascii=False)[:800]}", file=sys.stderr)
        if STATE["remaining"] is not None and STATE["remaining"] < 30:
            raise RateLimited(f"rate limit quase esgotado ({STATE['remaining']})")
        return data["data"]
    raise RuntimeError("GraphQL falhou após várias tentativas")


def probe_token(token: str, sample: str) -> str:
    """Resumo para diagnosticar um token que não enxerga stargazers. Nunca inclui o valor do token."""
    kind = ("classic" if token.startswith("ghp_") else "fine-grained" if token.startswith("github_pat_")
            else "GITHUB_TOKEN/app" if token.startswith(("ghs_", "ghu_")) else "desconhecido")
    parts = [f"tipo do token={kind}"]
    for repo in ("torvalds/linux", sample):
        try:
            req = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/stargazers?per_page=3",
                headers={"Authorization": f"bearer {token}", "Accept": "application/vnd.github.star+json",
                         "User-Agent": "topic-trending"})
            with urllib.request.urlopen(req, timeout=30) as r:
                items = json.load(r)
                scopes = r.headers.get("x-oauth-scopes")
            parts.append(f"REST {repo}: {len(items)} itens" + (f", último em {items[-1].get('starred_at')}" if items else ""))
            if scopes is not None:
                parts.append(f"escopos={scopes or 'nenhum'}")
        except urllib.error.HTTPError as e:
            parts.append(f"REST {repo}: HTTP {e.code} {e.read()[:150].decode(errors='replace')}")
        except Exception as e:
            parts.append(f"REST {repo}: {type(e).__name__}")
    try:
        d = gql('{ viewer { login } repository(owner: "torvalds", name: "linux") { stargazerCount '
                'stargazers(last: 1) { totalCount } } }', None, token)
        r = d.get("repository") or {}
        parts.append(f"GraphQL torvalds/linux: stargazerCount={r.get('stargazerCount')}, "
                     f"stargazers.totalCount={(r.get('stargazers') or {}).get('totalCount')}, "
                     f"viewer={'ok' if (d.get('viewer') or {}).get('login') else 'sem login'}")
    except Exception as e:
        parts.append(f"GraphQL: {type(e).__name__}: {str(e)[:150]}")
    return "; ".join(parts)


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

# Ordem ASC (a padrão da conexão) lida de trás para frente com last/before: as estrelas mais recentes
# vêm primeiro mesmo se a API ignorar o orderBy. Com DESC + first, se a ordem fosse ignorada, a primeira
# página traria as estrelas mais antigas e nenhuma cairia na janela.
STAR_FIELDS = "stargazers(last: 100%s, orderBy: {field: STARRED_AT, direction: ASC}) { totalCount edges { starredAt } pageInfo { hasPreviousPage startCursor } }"


def search(q: str, n: int, token: str) -> list[dict]:
    data = gql(SEARCH_Q, {"q": q, "n": n}, token)
    return [x for x in data["search"]["nodes"] if x and not x["isArchived"] and not x["isFork"]]


def _repo_block(alias: str, full: str, after: str | None) -> str:
    owner, name = full.split("/", 1)
    cursor = f", before: {json.dumps(after)}" if after else ""
    return f"{alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ {STAR_FIELDS % cursor} }}"


def fetch_stars(repos: list[str], cutoff: datetime, max_pages: int, token: str, batch: int = 10) -> tuple[dict[str, dict], bool]:
    """Retorna ({repo: {"times": [...], "capped": bool}}, parcial).

    Só entram repositórios com a contagem concluída: se o rate limit acabar no meio, os que
    ainda tinham páginas pendentes ficam de fora em vez de aparecerem com número subcontado.
    """
    out = {r: {"times": [], "capped": False} for r in repos}
    pending = {r: None for r in repos}  # repo -> cursor
    pages = {r: 0 for r in repos}
    forbidden: dict[str, str] = {}  # repo -> mensagem (ex.: organização que bloqueia tokens fine-grained)
    readable = 0  # repositórios cuja primeira página de stargazers veio
    unordered = 0  # páginas que vieram fora de ordem (reordenadas localmente)
    empty = 0  # repositórios lidos com totalCount 0 (todos os candidatos têm >= min_stars)
    diag = 0
    while pending:
        items = list(pending.items())[:batch]
        query = "query {\n" + "\n".join(_repo_block(f"r{i}", r, c) for i, (r, c) in enumerate(items)) + "\n}"
        try:
            data = gql(query, None, token)
        except RateLimited as e:
            print(f"AVISO: {e}; {len(pending)} repositórios sem contagem completa ficam de fora", file=sys.stderr)
            for r in pending:
                out.pop(r, None)
            return out, True
        for e in STATE["errors"]:
            path = e.get("path") or []
            if e.get("type") == "FORBIDDEN" and path and path[0].startswith("r") and path[0][1:].isdigit():
                repo = items[int(path[0][1:])][0]
                if repo not in forbidden:
                    forbidden[repo] = e.get("message", "")
        for i, (repo, _) in enumerate(items):
            node = (data or {}).get(f"r{i}")
            pages[repo] += 1
            del pending[repo]
            if repo in forbidden:
                out.pop(repo, None)
                continue
            conn = (node or {}).get("stargazers")
            if not conn:  # repositório removido/renomeado ou erro parcial nesse alias
                continue
            if pages[repo] == 1:
                readable += 1
                if not conn.get("totalCount"):
                    empty += 1
            times = [datetime.fromisoformat(e["starredAt"].replace("Z", "+00:00")) for e in conn["edges"]]
            times.reverse()  # página em ordem ASC: inverte para começar pela estrela mais recente
            if any(a < b for a, b in zip(times, times[1:])):
                unordered += 1
                times.sort(reverse=True)
            if pages[repo] == 1 and diag < 5:
                diag += 1
                span = f"{times[0]:%Y-%m-%d %H:%M} .. {times[-1]:%Y-%m-%d %H:%M}" if times else "vazia"
                print(f"  diag {repo}: total={conn.get('totalCount')} página={len(times)} recente..antiga={span}", file=sys.stderr)
            reached_cutoff = False
            for t in times:
                if t < cutoff:
                    reached_cutoff = True
                    break
                out[repo]["times"].append(t)
            more = conn["pageInfo"]["hasPreviousPage"] and not reached_cutoff
            if more and pages[repo] < max_pages:
                pending[repo] = conn["pageInfo"]["startCursor"]
            elif more:
                out[repo]["capped"] = True
    if readable and empty == readable:
        raise SystemExit(
            f"ERRO: o token leu {readable} repositórios, mas todos vieram com 0 stargazers, embora tenham "
            f"estrelas. Diagnóstico: {probe_token(token, repos[0])}"
        )
    if unordered:
        print(f"AVISO: {unordered} páginas de stargazers vieram fora de ordem e foram reordenadas", file=sys.stderr)
    if forbidden:
        print(f"AVISO: {len(forbidden)} de {len(repos)} repositórios negaram leitura de stargazers e ficam de fora:", file=sys.stderr)
        for r, m in list(forbidden.items())[:15]:
            print(f"  {r}: {m}", file=sys.stderr)
        if readable == 0:
            raise SystemExit(
                "ERRO: o token não leu stargazers de nenhum repositório. O GITHUB_TOKEN do Actions tem esse "
                "bloqueio. No secret GH_PAT use um token classic sem escopos ou um fine-grained com "
                "'Public repositories' e a permissão de conta 'Starring: Read-only'. "
                f"Mensagem da API: {next(iter(forbidden.values()))}"
            )
    return out, False


# ---------------------------------------------------------------- lógica
def collect(cfg: dict, token: str, now: datetime) -> dict:
    window = cfg["window_days"]
    cutoff = now - timedelta(days=window)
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
    stars, partial = fetch_stars(all_repos, cutoff, cfg["max_pages_per_repo"], token)

    # baldes de 24h contados a partir do corte; o rótulo é a data de fim de cada período
    days = [(cutoff + timedelta(days=i + 1)).date() for i in range(window)]

    def build(full: str) -> dict | None:
        s = stars.get(full)
        if not s or not s["times"]:
            return None
        m = repo_meta[full]
        daily = [0] * window
        for t in s["times"]:
            idx = min(int((t - cutoff).total_seconds() // 86400), window - 1)
            daily[idx] += 1
        gained = len(s["times"])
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
            "capped": s["capped"],
            "growth_pct": round(100 * gained / max(total - gained, 1), 1),
            "daily": daily,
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

    return {
        "generated_at": now.isoformat(timespec="minutes"),
        "window_days": window,
        "days": [d.isoformat() for d in days],
        "partial": partial,
        "api_calls": STATE["calls"],
        "rate_remaining": STATE["remaining"],
        "groups": groups_out,
    }


# ---------------------------------------------------------------- saída
def render(data: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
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
    cutoff = now - timedelta(days=window)
    langs = ["Python", "TypeScript", "Rust", "Go", "C++", ""]
    groups = {}
    for gid, g in cfg["groups"].items():
        rows = []
        for i in range(8):
            daily = [rnd.randint(0, 60) for _ in range(window)]
            gained = sum(daily)
            stars = gained + rnd.randint(50, 20000)
            topic = g["topics"][i % len(g["topics"])]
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
                "flags": ["exemplo"],
            })
        rows.sort(key=lambda x: -x["gained"])
        groups[gid] = {"label": g["label"], "topics": g["topics"], "candidates": len(rows), "repos": rows}
    return {
        "generated_at": now.isoformat(timespec="minutes"),
        "window_days": window,
        "days": [(cutoff + timedelta(days=i + 1)).date().isoformat() for i in range(window)],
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
                raise SystemExit("ERRO: secret GH_PAT ausente. Crie um token classic sem escopos e salve como GH_PAT.")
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
