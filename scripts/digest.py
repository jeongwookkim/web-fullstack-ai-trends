"""Write today's backend / DevOps / web tech digest to digests/YYYY/MM/YYYY-MM-DD.md and refresh README.md.

Sources (no API keys needed):
- Top Hacker News stories of the last 24 hours
- Lobsters hottest stories
- New GitHub repositories in backend, DevOps and web topics from the last 7 days, by stars
- Notable GitHub releases of widely used backend / infra projects from the last 7 days

Set GITHUB_TOKEN for a higher GitHub API rate limit (GitHub Actions provides one).
"""
import datetime as dt
import json
import os
import pathlib
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
UA = {"User-Agent": "tech-trends-digest"}
BLOCK = ("jailbreak", "crack", "nsfw", "porn", "keygen", "bypass", "drugs")
TOPICS = ("backend", "devops", "kubernetes", "database", "self-hosted", "typescript", "golang", "rust")
RELEASE_REPOS = (
    "nodejs/node", "denoland/deno", "oven-sh/bun", "vercel/next.js", "facebook/react", "microsoft/TypeScript",
    "golang/go", "rust-lang/rust", "kubernetes/kubernetes", "docker/compose", "hashicorp/terraform",
    "opentofu/opentofu", "postgres/postgres", "redis/redis", "valkey-io/valkey", "grafana/grafana",
    "prometheus/prometheus", "drizzle-team/drizzle-orm", "prisma/prisma", "nestjs/nest", "honojs/hono",
)


def get(url, headers=None):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def gh(url):
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    return json.loads(get(url, headers))


def clean(s):
    return " ".join(str(s or "").split()).replace("|", "\\|")


def blocked(*texts):
    t = " ".join(texts).lower()
    return any(b in t for b in BLOCK)


def hacker_news(now):
    since = int((now - dt.timedelta(days=1)).timestamp())
    url = "https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode({
        "tags": "story", "hitsPerPage": 40, "numericFilters": f"points>150,created_at_i>{since}",
    })
    hits = [h for h in json.loads(get(url))["hits"] if not blocked(h.get("title", ""))]
    hits.sort(key=lambda h: h.get("points", 0), reverse=True)
    return [{
        "title": clean(h["title"]),
        "url": h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
        "hn": f"https://news.ycombinator.com/item?id={h['objectID']}",
        "points": h.get("points", 0), "comments": h.get("num_comments", 0),
    } for h in hits[:10]]


def lobsters():
    rows = [r for r in json.loads(get("https://lobste.rs/hottest.json")) if not blocked(r["title"])]
    return [{
        "title": clean(r["title"]), "url": r.get("url") or r["short_id_url"], "discuss": r["short_id_url"],
        "score": r["score"], "tags": ", ".join(r.get("tags", [])),
    } for r in rows[:10]]


def github_repos(now):
    since = (now - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    seen, out = set(), []
    for topic in TOPICS:
        url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode({
            "q": f"topic:{topic} created:>{since}", "sort": "stars", "order": "desc", "per_page": 10,
        })
        for r in gh(url)["items"]:
            if r["full_name"] in seen or blocked(r["full_name"], r.get("description") or ""):
                continue
            seen.add(r["full_name"])
            out.append(r)
    out.sort(key=lambda r: r["stargazers_count"], reverse=True)
    return [{
        "name": r["full_name"], "url": r["html_url"], "stars": r["stargazers_count"],
        "lang": r.get("language") or "", "desc": clean(r.get("description"))[:160],
    } for r in out[:10]]


def releases(now):
    since = now - dt.timedelta(days=7)
    out = []
    for repo in RELEASE_REPOS:
        try:
            rel = gh(f"https://api.github.com/repos/{repo}/releases?per_page=3")
        except Exception:
            continue
        for r in rel:
            if r.get("draft") or not r.get("published_at"):
                continue
            when = dt.datetime.fromisoformat(r["published_at"].replace("Z", "+00:00"))
            if when >= since:
                out.append({"repo": repo, "tag": r["tag_name"], "url": r["html_url"],
                            "pre": r.get("prerelease", False), "date": when.strftime("%Y-%m-%d")})
                break
    return out


def section(title, fn, render):
    try:
        rows = fn()
    except Exception as e:  # one source being down should not drop the whole digest
        return f"## {title}\n\n_Could not fetch this source today ({type(e).__name__})._\n"
    if not rows:
        return f"## {title}\n\n_Nothing new today._\n"
    return f"## {title}\n\n" + "\n".join(render(r) for r in rows) + "\n"


def main():
    now = dt.datetime.now(dt.timezone.utc)
    day = now.strftime("%Y-%m-%d")
    parts = [
        f"# Tech trends — {day}\n",
        "Daily snapshot of backend, DevOps and web engineering news, new projects and releases. Collected automatically from public APIs.\n",
        section("Hacker News", lambda: hacker_news(now),
                lambda r: f"- [{r['title']}]({r['url']}) — {r['points']} points, [{r['comments']} comments]({r['hn']})"),
        section("Lobsters", lobsters,
                lambda r: f"- [{r['title']}]({r['url']}) — {r['score']} points · {r['tags']} · [discuss]({r['discuss']})"),
        section("New GitHub repos (last 7 days)", lambda: github_repos(now),
                lambda r: f"- [{r['name']}]({r['url']}) ★{r['stars']}" + (f" · {r['lang']}" if r['lang'] else "") + (f" — {r['desc']}" if r['desc'] else "")),
        section("Releases this week", lambda: releases(now),
                lambda r: f"- [{r['repo']} {r['tag']}]({r['url']}) · {r['date']}" + (" · pre-release" if r['pre'] else "")),
    ]
    body = "\n".join(parts)

    path = ROOT / "digests" / now.strftime("%Y") / now.strftime("%m") / f"{day}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")

    recent = sorted((ROOT / "digests").glob("*/*/*.md"), reverse=True)[:30]
    index = "\n".join(f"- [{p.stem}]({p.relative_to(ROOT).as_posix()})" for p in recent)
    (ROOT / "README.md").write_text(
        "# Tech trends\n\n"
        "A daily digest of backend, DevOps and web engineering news, new open-source projects and releases, "
        "collected by a scheduled GitHub Action ([scripts/digest.py](scripts/digest.py)).\n\n"
        f"## Latest: {day}\n\n" + body.split("\n", 2)[2] + "\n## Archive\n\n" + index + "\n",
        encoding="utf-8",
    )
    print(path.relative_to(ROOT))


if __name__ == "__main__":
    main()
