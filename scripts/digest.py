"""Write today's trend digest to digests/YYYY/MM/YYYY-MM-DD.md and refresh README.md.

What goes in is set by scripts/config.json (title, keywords, topics, repos to watch).
Sources, all public and keyless:
- Hacker News stories of the last 24 hours that match the config's keywords (Algolia API)
- Lobsters hottest stories with one of the config's tags
- New GitHub repositories in the config's topics from the last 7 days, by stars
- Releases from the last 7 days of the repositories the config watches
- Trending models on Hugging Face, latest arXiv papers (each optional)

Set GITHUB_TOKEN for a higher GitHub API rate limit (GitHub Actions provides one).
"""
import datetime as dt
import json
import os
import pathlib
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "scripts" / "config.json").read_text(encoding="utf-8"))
UA = {"User-Agent": "trends-digest"}
BLOCK = ("jailbreak", "crack", "nsfw", "porn", "keygen", "bypass", "drugs")
# Algolia matches substrings ("ai" in "said"), so a title must name a keyword as a whole word.
KEYWORDS = re.compile(r"\b(" + "|".join(CFG["keywords"]) + r")\b", re.I)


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
        "tags": "story", "hitsPerPage": 200, "numericFilters": f"points>40,created_at_i>{since}",
    })
    hits = [h for h in json.loads(get(url))["hits"]
            if KEYWORDS.search(h.get("title", "")) and not blocked(h.get("title", ""))]
    hits.sort(key=lambda h: h.get("points", 0), reverse=True)
    return [{
        "title": clean(h["title"]),
        "url": h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
        "hn": f"https://news.ycombinator.com/item?id={h['objectID']}",
        "points": h.get("points", 0), "comments": h.get("num_comments", 0),
    } for h in hits[:10]]


def lobsters():
    tags = set(CFG["lobsters_tags"])
    rows = [r for r in json.loads(get("https://lobste.rs/hottest.json"))
            if tags & set(r.get("tags", [])) and not blocked(r["title"])]
    return [{
        "title": clean(r["title"]), "url": r.get("url") or r["short_id_url"], "discuss": r["short_id_url"],
        "score": r["score"], "tags": ", ".join(r.get("tags", [])),
    } for r in rows[:10]]


_owner_age = {}


def trusted_owner(login, now):
    """Skip repos from accounts younger than 180 days: fresh accounts pushing "free Windows tool" repos are a common malware lure."""
    if login not in _owner_age:
        try:
            created = gh(f"https://api.github.com/users/{login}")["created_at"]
            _owner_age[login] = now - dt.datetime.fromisoformat(created.replace("Z", "+00:00"))
        except Exception:
            _owner_age[login] = dt.timedelta(0)
    return _owner_age[login] >= dt.timedelta(days=180)


def github_repos(now):
    since = (now - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    seen, out = set(), []
    for topic in CFG["github_topics"]:
        url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode({
            "q": f"topic:{topic} created:>{since}", "sort": "stars", "order": "desc", "per_page": 10,
        })
        taken = 0
        for r in gh(url)["items"]:
            if r["full_name"] in seen or blocked(r["full_name"], r.get("description") or ""):
                continue
            seen.add(r["full_name"])
            if not trusted_owner(r["owner"]["login"], now):
                continue
            out.append(r)
            taken += 1
            if taken == 2:  # two per topic, so AI repos (far more stars) don't crowd out the rest
                break
    out.sort(key=lambda r: r["stargazers_count"], reverse=True)
    return [{
        "name": r["full_name"], "url": r["html_url"], "stars": r["stargazers_count"],
        "lang": r.get("language") or "", "desc": clean(r.get("description"))[:160],
    } for r in out[:12]]


def releases(now):
    since = now - dt.timedelta(days=7)
    out = []
    for repo in CFG["release_repos"]:
        try:
            rel = gh(f"https://api.github.com/repos/{repo}/releases?per_page=5")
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


def hf_models():
    rows = json.loads(get("https://huggingface.co/api/models?sort=trendingScore&limit=8"))
    return [{
        "id": m["id"], "url": f"https://huggingface.co/{m['id']}",
        "task": m.get("pipeline_tag") or "", "likes": m.get("likes", 0),
    } for m in rows]


def arxiv():
    ns = {"a": "http://www.w3.org/2005/Atom"}
    url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode({
        "search_query": CFG["arxiv_query"], "sortBy": "submittedDate", "sortOrder": "descending", "max_results": 6,
    })
    feed = ET.fromstring(get(url))
    return [{
        "title": clean(e.findtext("a:title", "", ns)),
        "url": e.findtext("a:id", "", ns).replace("http://", "https://"),
        "summary": clean(e.findtext("a:summary", "", ns))[:220],
    } for e in feed.findall("a:entry", ns)]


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
        f"# {CFG['title']} — {day}\n",
        CFG["tagline"] + " Collected automatically from public APIs.\n",
        section("Hacker News", lambda: hacker_news(now),
                lambda r: f"- [{r['title']}]({r['url']}) — {r['points']} points, [{r['comments']} comments]({r['hn']})"),
        section("Lobsters", lobsters,
                lambda r: f"- [{r['title']}]({r['url']}) — {r['score']} points · {r['tags']} · [discuss]({r['discuss']})"),
        section("New GitHub repos (last 7 days)", lambda: github_repos(now),
                lambda r: f"- [{r['name']}]({r['url']}) ★{r['stars']}" + (f" · {r['lang']}" if r['lang'] else "") + (f" — {r['desc']}" if r['desc'] else "")),
        section("Releases this week", lambda: releases(now),
                lambda r: f"- [{r['repo']} {r['tag']}]({r['url']}) · {r['date']}" + (" · pre-release" if r['pre'] else "")),
    ]
    if CFG.get("huggingface"):
        parts.append(section("Trending on Hugging Face", hf_models,
                             lambda r: f"- [{r['id']}]({r['url']})" + (f" · {r['task']}" if r['task'] else "") + f" · ♥{r['likes']}"))
    if CFG.get("arxiv_query"):
        parts.append(section("New on arXiv", arxiv, lambda r: f"- [{r['title']}]({r['url']})\n  {r['summary']}…"))
    body = "\n".join(parts)

    path = ROOT / "digests" / now.strftime("%Y") / now.strftime("%m") / f"{day}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")

    recent = sorted((ROOT / "digests").glob("*/*/*.md"), reverse=True)[:30]
    index = "\n".join(f"- [{p.stem}]({p.relative_to(ROOT).as_posix()})" for p in recent)
    (ROOT / "README.md").write_text(
        f"# {CFG['title']}\n\n{CFG['tagline']} Collected daily by a scheduled GitHub Action "
        "([scripts/digest.py](scripts/digest.py), sources in [scripts/config.json](scripts/config.json)).\n\n"
        f"## Latest: {day}\n\n" + body.split("\n", 2)[2] + "\n## Archive\n\n" + index + "\n",
        encoding="utf-8",
    )
    print(path.relative_to(ROOT))


if __name__ == "__main__":
    main()
