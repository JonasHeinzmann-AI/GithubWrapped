#!/usr/bin/env python3
"""Year-in-review card from GitHub contributions plus local git history.

Private repositories are counted but never named: only aggregates are written
to out/, so everything in it is safe to publish.

    python3 wrapped.py --login octocat --scan ~/code --email me@example.com
"""
import argparse
import collections
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"

QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    login
    name
    databaseId
    avatarUrl(size: 480)
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount } }
      }
      commitContributionsByRepository(maxRepositories: 100) {
        repository { isPrivate }
        contributions(first: 100) { nodes { occurredAt commitCount } }
      }
      issueContributions(first: 100) { nodes { occurredAt issue { repository { isPrivate } } } }
      pullRequestContributions(first: 100) { nodes { occurredAt pullRequest { repository { isPrivate } } } }
      pullRequestReviewContributions(first: 100) { nodes { occurredAt pullRequestReview { repository { isPrivate } } } }
      repositoryContributions(first: 100) { nodes { occurredAt repository { isPrivate } } }
    }
  }
}
"""

SKIP_DIRS = {"node_modules", ".venv", "venv", "dist", "build", ".next", "vendor", "site-packages", "__pycache__"}
GENERATED = re.compile(
    r"(^|/)(node_modules|dist|build|vendor|\.next|site-packages|\.venv|venv|migrations|__snapshots__)/"
    r"|\.min\.|\.map$|\.lock$|(^|/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock)$"
)
# A single file changing by more than this many lines in one commit is almost
# always generated or vendored, and would swamp the language shares.
MAX_FILE_LINES = 1000
# A commit adding more code than this is an import or a scaffold, not code
# written that year, so it is left out of the line counts.
MAX_COMMIT_LINES = 5000
LANGUAGES = {
    ".py": "Python", ".ipynb": "Python", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".swift": "Swift", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
    ".php": "PHP", ".rb": "Ruby", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++",
    ".cs": "C#", ".dart": "Dart", ".lua": "Lua", ".r": "R", ".sh": "Shell", ".zsh": "Shell",
    ".sql": "SQL", ".html": "HTML", ".css": "CSS", ".scss": "CSS", ".vue": "Vue",
    ".svelte": "Svelte", ".tex": "TeX", ".tf": "HCL",
}
FIELD, RECORD = "\x1f", "\x1e"


def gh_graphql(query, variables):
    cmd = ["gh", "api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        cmd += ["-F", f"{key}={value}"]
    return json.loads(subprocess.run(cmd, check=True, capture_output=True, text=True).stdout)["data"]


def github_year(login, year, today):
    data = gh_graphql(QUERY, {"login": login, "from": f"{year}-01-01T00:00:00Z", "to": f"{year}-12-31T23:59:59Z"})
    user = data["user"]
    coll = user["contributionsCollection"]

    public = collections.Counter()
    for repo in coll["commitContributionsByRepository"]:
        if not repo["repository"]["isPrivate"]:
            for node in repo["contributions"]["nodes"]:
                public[node["occurredAt"][:10]] += node["commitCount"]
    for key, inner in (("issueContributions", "issue"), ("pullRequestContributions", "pullRequest"),
                       ("pullRequestReviewContributions", "pullRequestReview"), ("repositoryContributions", None)):
        for node in coll[key]["nodes"]:
            repo = node[inner]["repository"] if inner else node["repository"]
            if not repo["isPrivate"]:
                public[node["occurredAt"][:10]] += 1

    days = []
    for week in coll["contributionCalendar"]["weeks"]:
        for day in week["contributionDays"]:
            total = day["contributionCount"]
            # occurredAt is UTC and the calendar is not, so a late commit can land on a neighbouring day.
            days.append({"date": day["date"], "total": total, "public": min(public[day["date"]], total)})

    past = [d for d in days if d["date"] <= today]
    streak = best = None
    run_start, run = None, 0
    for d in past:
        if d["total"]:
            run_start = d["date"] if run == 0 else run_start
            run += 1
            if not streak or run > streak["days"]:
                streak = {"days": run, "start": run_start, "end": d["date"]}
        else:
            run = 0
        if not best or d["total"] > best["count"]:
            best = {"date": d["date"], "count": d["total"]}

    months = [0] * 12
    weekdays = [0] * 7
    for d in past:
        date = dt.date.fromisoformat(d["date"])
        months[date.month - 1] += d["total"]
        weekdays[date.weekday()] += d["total"]

    total = sum(d["total"] for d in days)
    public_total = sum(d["public"] for d in days)
    return {
        "login": user["login"],
        "name": user["name"] or user["login"],
        "avatar": user["avatarUrl"],
        "user_id": user["databaseId"],
        "days": days,
        "total": total,
        "public": public_total,
        "private": total - public_total,
        "active_days": sum(1 for d in past if d["total"]),
        "elapsed_days": len(past),
        "streak": streak,
        "best_day": best,
        "months": months,
        "weekdays": weekdays,
    }


def git(repo, *args):
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                              errors="replace", timeout=300).stdout
    except subprocess.TimeoutExpired:
        return ""


def find_repos(root, max_depth):
    root = Path(root).expanduser().resolve()
    found = []
    for dirpath, dirnames, _ in os.walk(root):
        if ".git" in dirnames:
            found.append(Path(dirpath))
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = [d for d in dirnames if d != ".git" and d not in SKIP_DIRS and depth < max_depth]
    return found


def local_commits(repos, emails, year):
    emails = {e.lower() for e in emails}
    seen_sha, seen_key = set(), set()
    commits, repo_sizes = [], {}
    for repo in repos:
        roots = git(repo, "rev-list", "--max-parents=0", "HEAD").split()
        repo_id = min(roots) if roots else str(repo)
        # --branches/--remotes/--tags rather than --all, so stash entries are not counted as commits.
        log = git(repo, "log", "--branches", "--remotes", "--tags", "--no-merges", f"--since={year - 1}-12-25",
                  f"--format={RECORD}%H{FIELD}%ae{FIELD}%aI{FIELD}%s", "--numstat")
        mine = 0
        for block in log.split(RECORD)[1:]:
            head, *stat = block.strip("\n").split("\n")
            sha, email, when, subject = head.split(FIELD, 3)
            if email.lower() not in emails or not when.startswith(str(year)):
                continue
            if sha in seen_sha or (when, subject) in seen_key:
                continue
            seen_sha.add(sha)
            seen_key.add((when, subject))
            files = []
            for line in stat:
                parts = line.split("\t")
                if len(parts) == 3 and parts[0] != "-":
                    files.append((int(parts[0]), int(parts[1]), parts[2]))
            commits.append({"repo": repo_id, "when": when, "subject": subject, "files": files})
            mine += 1
        if mine and repo_id not in repo_sizes:
            repo_sizes[repo_id] = int(git(repo, "rev-list", "--count", "--branches", "--remotes", "--tags").strip() or 0)
    return commits, repo_sizes


def local_year(commits, repo_sizes):
    hours = [0] * 24
    languages = collections.Counter()
    latest = None
    lines_added = lines_deleted = bulk = 0
    for c in commits:
        when = dt.datetime.fromisoformat(c["when"])
        hours[when.hour] += 1
        # The working day is taken to end at 05:00, so 04:17 counts as later than 23:50.
        lateness = ((when.hour - 5) % 24, when.minute)
        if not latest or lateness > latest[0]:
            latest = (lateness, when.strftime("%H:%M"))
        lines = collections.Counter()
        added = deleted = 0
        for a, d, path in c["files"]:
            lang = LANGUAGES.get(os.path.splitext(path)[1].lower())
            if lang and a + d <= MAX_FILE_LINES and not GENERATED.search("/" + path):
                lines[lang] += a + d
                added += a
                deleted += d
        if added > MAX_COMMIT_LINES:
            bulk += 1
        else:
            lines_added += added
            lines_deleted += deleted
        size = sum(lines.values())
        for lang, n in lines.items() if size else ():
            languages[lang] += n / size

    weight = sum(languages.values())
    top = [{"name": k, "share": v / weight} for k, v in languages.most_common(5)]
    other = 1 - sum(t["share"] for t in top)
    per_repo = collections.Counter(c["repo"] for c in commits)
    return {
        "commits": len(commits),
        "repos": len(per_repo),
        "single_commit_repos": sum(1 for r in per_repo if repo_sizes.get(r) == 1),
        "initial_commits": sum(1 for c in commits if re.fullmatch(r"(initial|first) commit\.?|init", c["subject"].strip(), re.I)),
        "hours": hours,
        "after_midnight": sum(hours[0:5]),
        "latest": latest[1] if latest else None,
        "lines_added": lines_added,
        "lines_deleted": lines_deleted,
        "bulk_commits": bulk,
        "languages": top + ([{"name": "Other", "share": other}] if other > 0.005 else []),
    }


def render(year):
    from playwright.sync_api import Error, sync_playwright

    template = (HERE / "template.html").as_uri()
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Error:
            browser = p.chromium.launch(channel="chrome")
        for view, scale, name in (("poster", 2, f"wrapped-{year}.png"), ("social", 1, f"social-{year}.png")):
            page = browser.new_page(viewport={"width": 1280, "height": 640}, device_scale_factor=scale)
            page.goto(f"{template}?view={view}")
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(300)
            page.locator(f"#{view}").screenshot(path=str(OUT / name))
            print("wrote", OUT / name)
        browser.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--login", help="GitHub login (default: the account gh is logged in as)")
    ap.add_argument("--year", type=int, default=dt.date.today().year)
    ap.add_argument("--scan", help="folder whose git repositories hold your private work")
    ap.add_argument("--depth", type=int, default=5, help="how deep to look for repositories under --scan")
    ap.add_argument("--email", action="append", default=[], help="commit email to count as yours, repeatable")
    ap.add_argument("--no-render", action="store_true", help="write out/data.json only")
    ap.add_argument("--video", action="store_true", help="also render the story video (runs video.py)")
    args = ap.parse_args()

    login = args.login or subprocess.run(["gh", "api", "user", "--jq", ".login"], check=True,
                                         capture_output=True, text=True).stdout.strip()
    today = min(dt.date.today(), dt.date(args.year, 12, 31)).isoformat()
    data = {"year": args.year, "as_of": today, **github_year(login, args.year, today)}

    if args.scan:
        emails = set(args.email)
        emails.add(f"{data['user_id']}+{login}@users.noreply.github.com")
        configured = subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True).stdout.strip()
        if configured:
            emails.add(configured)
        repos = find_repos(args.scan, args.depth)
        commits, sizes = local_commits(repos, emails, args.year)
        data["local"] = local_year(commits, sizes)
        print(f"scanned {len(repos)} repositories, {len(commits)} commits are yours")
    del data["user_id"]

    OUT.mkdir(exist_ok=True)
    (OUT / "data.json").write_text(json.dumps(data, indent=1))
    (OUT / "data.js").write_text(f"window.DATA = {json.dumps(data)};\n")
    print(f"{data['total']} contributions, {data['public']} in public repos")
    if not args.no_render:
        render(args.year)
    if args.video:
        subprocess.run([sys.executable, str(HERE / "video.py")], check=True)


if __name__ == "__main__":
    main()
