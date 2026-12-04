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
            "estrelas. O token passa pela permissão e não enxerga os dados; isso aconteceu com um fine-grained "
            "com 'Starring'. Use no secret GH_PAT um token classic sem escopos."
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--out", default=str(ROOT / "site"))
    args = ap.parse_args()
    token = os.environ.get("GH_PAT") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("Defina GITHUB_TOKEN (ou GH_PAT).", file=sys.stderr)
        return 2
    cfg = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
    data = collect(cfg, token, datetime.now(timezone.utc))
    render(data, Path(args.out))
    total = sum(len(g["repos"]) for g in data["groups"].values())
    if total == 0:
        print("ERRO: nenhum repositório com estrelas na janela; página não publicada.", file=sys.stderr)
        return 1
    print(f"ok: {total} linhas, {data['api_calls']} chamadas, rate restante {data['rate_remaining']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
