#!/usr/bin/env python3
"""
Docs Opportunity Scout — Hugo Data Pipeline (scripts/fetch_signals.py)
Writes normalized leads with persistent historical tracking (data/seen.json),
encounter counts (seen_count), star velocity (star_delta), cross-signal deduplication,
docs platform classification, and score breakdown tooltips to data/signals.json.
"""

import argparse
import datetime
import json
import os
import re
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

try:
    import dns.resolver
    HAS_DNSPYTHON = True
except ImportError:
    HAS_DNSPYTHON = False

# ---------------------------------------------------------------------------
# Configuration & Filters
# ---------------------------------------------------------------------------

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
HEADERS = {
    "User-Agent": "DocsOpportunityScout/3.2",
    "Accept": "application/vnd.github+json",
}
if GITHUB_TOKEN:
    HEADERS["Authorization"] = f"Bearer {GITHUB_TOKEN}"

ORG_BLOCKLIST = {
    "datadog", "oracle", "pingcap", "mozilla", "vercel", "supabase",
    "netlify", "vuejs", "swagger-api", "microsoft", "google", "aws",
    "amazon", "meta", "facebook", "apple", "ibm", "redhat", "elastic",
    "hashicorp", "cloudflare", "stripe", "twilio", "auth0", "okta",
    "shopify", "gitlab", "github", "jetbrains", "atlassian", "grafana",
    "prometheus", "kubernetes", "cncf", "apache", "eclipse", "linux",
}

NOISE_PATTERNS = re.compile(
    r"(^awesome[-_]|[-_]awesome$|\bawesome\b|\binterview[-_ ]?qa\b|"
    r"\bpersonal[-_ ]?blog\b|\bvitepress-blog\b|\bmy[-_ ]?blog\b|"
    r"\bstudy[-_ ]?notes\b|\bbook[-_ ]?notes\b|\bcheat[-_ ]?sheet\b|"
    r"\btutorial[-_ ]?list\b|\bcurated[-_ ]?list\b)",
    re.IGNORECASE,
)

PARKING_CNAME_FRAGMENTS = (
    "porkbun.com",
    "namebright.com",
    "godaddy.com",
    "secureserver.net",
    "namecheap.com",
    "registrar-servers.com",
    "sedoparking.com",
    "bodis.com",
    "hugedomains.com",
    "dan.com",
    "afternic.com",
    "parkingcrew.net",
)

CNAME_PLATFORM_MAP = {
    "mintlify.app": "Mintlify",
    "mintlify.dev": "Mintlify",
    "redoc.ly": "Redocly",
    "redocly.app": "Redocly",
    "redocly.com": "Redocly",
    "gitbook.io": "GitBook",
    "readme.io": "ReadMe",
    "stoplight.io": "Stoplight",
    "fern.build": "Fern",
    "buildwithfern.com": "Fern",
    "docusaurus": "Docusaurus",
    "readthedocs.io": "Read the Docs",
    "readthedocs.org": "Read the Docs",
    "github.io": "GitHub Pages",
    "pages.dev": "Cloudflare Pages",
    "netlify.app": "Netlify",
    "vercel.app": "Vercel",
    "fly.dev": "Fly.io",
    "render.com": "Render",
    "railway.app": "Railway",
}

TEXT_PLATFORM_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\bmintlify\b|mint\.json|__mintlify|_mintlify", re.I), "Mintlify"),
    (re.compile(r"\bredocly\b|\bredoc\b|redocly\.ya?ml|redoc-wrap", re.I), "Redocly"),
    (re.compile(r"\bdocusaurus\b|__docusaurus", re.I), "Docusaurus"),
    (re.compile(r"\bstarlight\b|@astrojs/starlight", re.I), "Astro / Starlight"),
    (re.compile(r"\bvitepress\b|VPNav|VPDoc", re.I), "VitePress"),
    (re.compile(r"\bfumadocs\b|nd-docs-layout", re.I), "Fumadocs"),
    (re.compile(r"\bmkdocs\b|mkdocs-material", re.I), "MkDocs"),
    (re.compile(r"\bgitbook\b|__GITBOOK", re.I), "GitBook"),
    (re.compile(r"\breadme\.io\b|\breadme\.com\b|hub-reference", re.I), "ReadMe"),
    (re.compile(r"\bstoplight\b", re.I), "Stoplight"),
    (re.compile(r"\bbuildwithfern\b|\bfern\s+docs\b|fern-docs", re.I), "Fern"),
    (re.compile(r"\bhugo\b|hugo\.toml|gohugo\.io", re.I), "Hugo"),
    (re.compile(r"\bantora\b", re.I), "Antora"),
    (re.compile(r"\bsphinx\b|readthedocs|sphinxsidebar", re.I), "Read the Docs"),
    (re.compile(r"\bllms\.txt\b", re.I), "AI / llms.txt"),
    (re.compile(r"\b\.vale\.ini\b|\bvale\s+linter\b", re.I), "Vale Linter"),
]

CI_ISSUE_NOISE = re.compile(
    r"(cloudflare pages|netlify preview|vercel preview|github actions|"
    r"deploy preview|broken workflow|ci pipeline|exdoc together)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Domain, DNS & Platform Detection Helpers
# ---------------------------------------------------------------------------

HOSTED_SUFFIXES = (
    "github.io", "vercel.app", "netlify.app", "pages.dev", "fly.dev",
    "onrender.com", "railway.app", "herokuapp.com", "web.app",
    "firebaseapp.com", "webflow.io", "framer.website", "framer.app",
    "notion.site", "streamlit.app", "hf.space",
)

# These are signals, not docs platforms, so they must never be reported as "Docs Platform".
AUX_PLATFORMS = {"AI / llms.txt", "Vale Linter"}

PARKED_HTML = re.compile(
    r"(domain (is )?(for sale|parked)|buy this domain|this domain may be for sale|"
    r"parked (free|domain)|sedo\.com|hugedomains)",
    re.IGNORECASE,
)

# Commit-message filters for the docs setup / migration search
SETUP_VERBS = re.compile(
    r"\b(add(?:s|ed|ing)?|set\s?up|setup|init(?:ial\w*)?|creat(?:e|es|ed|ing)|"
    r"introduc(?:e|es|ed|ing)|migrat\w*|switch\w*|mov(?:e|es|ed|ing)|replac\w*|"
    r"convert\w*|port(?:s|ed|ing)?|launch\w*|scaffold\w*)\b",
    re.IGNORECASE,
)
MIGRATION_LANG = re.compile(
    r"\b(migrat\w*|switch\w*\s+(?:from|to)|mov\w+\s+(?:the\s+)?(?:docs?|documentation)\s+(?:to|from)|"
    r"replac\w+|convert\w*|port\w*\s+to)\b",
    re.IGNORECASE,
)
DEP_NOISE = re.compile(
    r"(^(chore|build|fix|ci)\(deps|^bump\b|^update dependency|^deps?:|dependabot|renovate)",
    re.IGNORECASE,
)

# Word-boundary matching (the old substring match let "ai" hit "email", "retail", "maintenance"...)
YC_DEV_TERMS = re.compile(
    r"\b(developers?|dev[- ]?tools?|apis?|sdks?|cli|infrastructure|infra|open[- ]source|"
    r"devops|observability|databases?|inference|llms?|mcp|agents?|sandbox(?:es)?|cloud)\b",
    re.IGNORECASE,
)
YC_EARLY_STAGE_BATCHES = 4   # newest N batches (~12 months)
YC_EARLY_STAGE_MAX_TEAM = 15


def hosted_subdomain_host(raw_url: str) -> Optional[str]:
    """Return the host if the URL lives on a free/hosted subdomain (github.io, vercel.app, ...)."""
    if not raw_url:
        return None
    if not raw_url.startswith(("http://", "https://")):
        raw_url = "https://" + raw_url
    try:
        host = urlparse(raw_url).netloc.lower().split(":")[0]
    except Exception:
        return None
    for suffix in HOSTED_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            return host
    return None


def _fetch(url: str, timeout: int = 3) -> Optional[requests.Response]:
    try:
        return requests.get(
            url, timeout=timeout, allow_redirects=True,
            headers={"User-Agent": HEADERS["User-Agent"]},
        )
    except Exception:
        return None


def _looks_parked(text: str) -> bool:
    return bool(PARKED_HTML.search((text or "")[:4000]))


def gh_get(url: str, params: Optional[dict] = None, timeout: int = 10, label: str = "") -> Optional[requests.Response]:
    """GitHub GET that logs failures (the old code swallowed them) and waits out rate limits once."""
    tag = label or url
    for attempt in range(2):
        try:
            r = requests.get(url, headers=HEADERS, params=params, timeout=timeout)
        except Exception as exc:
            print(f"[!] {tag}: request error: {exc}", file=sys.stderr)
            return None
        if r.status_code in (403, 429) and attempt == 0:
            wait = 30
            retry_after = r.headers.get("Retry-After", "")
            reset = r.headers.get("X-RateLimit-Reset", "")
            if retry_after.isdigit():
                wait = int(retry_after)
            elif reset.isdigit():
                wait = max(1, int(reset) - int(time.time()))
            wait = min(wait + 1, 90)
            print(f"[!] {tag}: HTTP {r.status_code}, sleeping {wait}s then retrying", file=sys.stderr)
            time.sleep(wait)
            continue
        if r.status_code != 200:
            if r.status_code != 404:
                print(f"[!] {tag}: HTTP {r.status_code} {r.text[:160]!r}", file=sys.stderr)
            return None
        return r
    return None


def infer_platform_from_text(text: str) -> Optional[str]:
    """Detect canonical docs platform from issue titles, descriptions, or HTML."""
    if not text:
        return None
    for pattern, platform in TEXT_PLATFORM_PATTERNS:
        if pattern.search(text):
            return platform
    return None


def extract_root_domain(raw_url: str) -> Optional[str]:
    """Normalize a URL and strip common subdomains to yield the apex domain."""
    if not raw_url:
        return None
    if not raw_url.startswith(("http://", "https://")):
        raw_url = "https://" + raw_url
    try:
        host = urlparse(raw_url).netloc.lower().split(":")[0]
    except Exception:
        return None

    if not host or "." not in host:
        return None

    ignored_roots = (
        "github.com", "gitlab.com", "bitbucket.org", "npmjs.com",
        "pypi.org", "crates.io", "x.com", "twitter.com", "linkedin.com",
        "youtube.com", "ycombinator.com", "discord.gg", "discord.com",
        "vercel.app", "netlify.app", "github.io", "pages.dev",
    )
    if hosted_subdomain_host(host) or any(host == d or host.endswith("." + d) for d in ignored_roots):
        return None

    prefixes = ("www.", "docs.", "doc.", "developer.", "developers.", "api.", "app.", "help.")
    changed = True
    while changed:
        changed = False
        for p in prefixes:
            if host.startswith(p) and host.count(".") >= 2:
                host = host[len(p):]
                changed = True

    return host


def extract_github_repo_from_url(raw_url: str) -> Optional[str]:
    """Extract 'owner/repo' if a URL points directly to a GitHub repository."""
    if not raw_url:
        return None
    try:
        parsed = urlparse(raw_url)
        if parsed.netloc.lower() not in ("github.com", "www.github.com"):
            return None
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        if len(parts) >= 2:
            owner, repo = parts[0].lower(), parts[1].lower()
            if owner not in ("topics", "explore", "marketplace", "orgs", "users", "search"):
                return f"{owner}/{repo}"
    except Exception:
        pass
    return None


def resolve_cname(hostname: str) -> Optional[str]:
    """Return CNAME target for hostname if one exists."""
    if HAS_DNSPYTHON:
        try:
            answers = dns.resolver.resolve(hostname, "CNAME", lifetime=2.5)
            for rdata in answers:
                return str(rdata.target).rstrip(".").lower()
        except Exception:
            return None
    else:
        try:
            canon, _, _ = socket.gethostbyname_ex(hostname)
            canon = canon.lower().rstrip(".")
            if canon and canon != hostname.lower():
                return canon
        except Exception:
            return None
    return None


def detect_platform_from_html(snippet: str, headers: Optional[dict] = None) -> str:
    """Infer doc generator from HTTP headers and HTML markers (aux signals are not platforms)."""
    if headers:
        hdrs = {str(k).lower(): str(v).lower() for k, v in headers.items()}
        if any(k.startswith("x-mintlify") for k in hdrs):
            return "Mintlify"
        if "x-gitbook-cache" in hdrs or "gitbook" in hdrs.get("server", ""):
            return "GitBook"
        if "readme" in hdrs.get("x-powered-by", "") or "readme" in hdrs.get("server", ""):
            return "ReadMe"

    inferred = infer_platform_from_text(snippet)
    if inferred and inferred not in AUX_PLATFORMS:
        return inferred
    if snippet and "/_next/static/" in snippet:
        return "Next.js Custom"
    return "Custom / Other"


def probe_docs_infrastructure(
    root_domain: Optional[str],
    site_url: Optional[str] = None,
) -> Tuple[str, str, Optional[bool]]:
    """
    Check docs-specific subdomains and /docs path on root_domain.
    Returns: (detected_platform, evidence_note, has_active_docs)
    has_active_docs is True (docs found), False (checked, none found) or
    None (could not verify: hosted subdomain, or an SPA that serves one shell for every route).
    """
    if not root_domain:
        host = hosted_subdomain_host(site_url or "")
        if host:
            return (
                "Unknown (hosted subdomain)",
                f"Hosted on {host}; no custom domain, docs not probed",
                None,
            )
        return ("Greenfield / None", "No custom domain listed", False)

    root_resp = _fetch(f"https://{root_domain}")
    root_snip = root_resp.text[:5000] if root_resp is not None and root_resp.status_code == 200 else ""

    subdomains = [
        f"docs.{root_domain}",
        f"developer.{root_domain}",
        f"developers.{root_domain}",
        f"help.{root_domain}",
    ]

    for sub in subdomains:
        cname = resolve_cname(sub)
        if not cname:
            # Docs hosted behind A records (no CNAME) were previously invisible.
            resp = _fetch(f"https://{sub}")
            if (
                resp is not None
                and resp.status_code == 200
                and not _looks_parked(resp.text)
                and resp.text[:5000] != root_snip  # wildcard DNS serving the marketing site
            ):
                plat = detect_platform_from_html(resp.text[:40000], dict(resp.headers))
                return (plat, f"Live {sub} (A-record hosting)", True)
            continue

        if any(park in cname for park in PARKING_CNAME_FRAGMENTS):
            return (
                "Greenfield / None",
                f"{sub} points to registrar parking ({cname}); no docs site yet",
                False,
            )

        for sig, plat in CNAME_PLATFORM_MAP.items():
            if sig in cname:
                return (plat, f"Active {sub} CNAME -> {cname}", True)

        get_resp = _fetch(f"https://{sub}")
        if get_resp is not None and get_resp.status_code == 200:
            plat = detect_platform_from_html(get_resp.text[:40000], dict(get_resp.headers))
            return (plat, f"Active {sub} CNAME -> {cname}", True)

        return ("Custom / Other", f"Active {sub} CNAME -> {cname}", True)

    docs_resp = _fetch(f"https://{root_domain}/docs")
    if docs_resp is not None and docs_resp.status_code == 200 and "/docs" in docs_resp.url:
        body = docs_resp.text[:5000]
        if root_snip and body == root_snip:
            return (
                "Custom / Other",
                f"/docs on {root_domain} returns the homepage shell (SPA or soft 404); docs unverified",
                None,
            )
        return (
            detect_platform_from_html(docs_resp.text[:40000], dict(docs_resp.headers)),
            f"Live /docs endpoint at {docs_resp.url}",
            True,
        )

    return ("Greenfield / None", f"No docs subdomain or /docs route detected on {root_domain}", False)


def probe_github_repo_platform(full_name: str) -> Optional[str]:
    """Inspect top-level files of a GitHub repo for docs framework configs."""
    try:
        r = requests.get(f"https://api.github.com/repos/{full_name}/contents", headers=HEADERS, timeout=5)
        if r.status_code != 200:
            return None
        names = " ".join(item.get("name", "") for item in r.json() if isinstance(item, dict))
        return infer_platform_from_text(names)
    except Exception:
        return None


def fetch_github_repo_meta(full_name: str) -> Optional[dict]:
    """Fetch repository metadata dict from GitHub API."""
    r = gh_get(f"https://api.github.com/repos/{full_name}", timeout=6, label=f"repo meta {full_name}")
    return r.json() if r is not None else None


# ---------------------------------------------------------------------------
# GitHub Filtering & Traction Gates
# ---------------------------------------------------------------------------

def is_early_stage_repo(repo_data: dict) -> bool:
    """Filter out enterprise giants, personal blogs, awesome lists, and stale repos."""
    full_name = repo_data.get("full_name", "")
    owner = full_name.split("/")[0].lower() if "/" in full_name else ""
    description = repo_data.get("description") or ""

    if owner in ORG_BLOCKLIST:
        return False
    if repo_data.get("fork") or repo_data.get("archived"):
        return False
    if NOISE_PATTERNS.search(full_name) or NOISE_PATTERNS.search(description):
        return False

    created_str = repo_data.get("created_at", "")
    if created_str:
        try:
            created_dt = datetime.datetime.fromisoformat(created_str.replace("Z", "+00:00"))
            age_days = (datetime.datetime.now(datetime.timezone.utc) - created_dt).days
            if age_days > 365 * 3:
                return False
        except Exception:
            pass

    return True

PERSONAL_PAGES_REPO = re.compile(r"^[^/]+/[^/]+\.github\.io$", re.IGNORECASE)

def is_personal_pages_repo(repo_data: dict) -> bool:
    """Detect user-owned <username>.github.io personal sites/experiments."""
    full_name = repo_data.get("full_name", "")
    owner_type = (repo_data.get("owner") or {}).get("type", "User")
    homepage = (repo_data.get("homepage") or "").lower()
    if owner_type != "Organization" and PERSONAL_PAGES_REPO.match(full_name):
        return True
    if owner_type != "Organization" and ".github.io" in homepage and not extract_root_domain(homepage):
        return True
    return False


def passes_traction_gate(repo_data: dict, min_user_stars: int = 15, min_org_stars: int = 5) -> bool:
    """
    Post-fetch traction gate to eliminate 0-star personal scratchpads:
    - Personal user repos require >= min_user_stars (default 15).
    - Personal *.github.io repos require >= 100 stars.
    - Organization repos require >= min_org_stars (default 5).
    """
    stars = repo_data.get("stargazers_count", 0)
    owner_type = repo_data.get("owner", {}).get("type", "User")
    if owner_type == "Organization":
        return stars >= min_org_stars
    if is_personal_pages_repo(repo_data):
        return stars >= 100
    return stars >= min_user_stars


def check_org_size_ok(owner_login: str, cache: dict) -> bool:
    """Exclude organizations with > 60 public repositories (mature enterprises)."""
    key = owner_login.lower()
    if key in cache:
        return cache[key]
    if key in ORG_BLOCKLIST:
        cache[key] = False
        return False

    try:
        r = requests.get(f"https://api.github.com/users/{owner_login}", headers=HEADERS, timeout=5)
        if r.status_code == 200:
            public_repos = r.json().get("public_repos", 0)
            ok = public_repos <= 60
            cache[key] = ok
            return ok
    except Exception:
        pass

    cache[key] = True
    return True


# ---------------------------------------------------------------------------
# Collectors (Rebalanced Scoring: Base + Traction + Docs Opportunity)
# ---------------------------------------------------------------------------

def platform_from_commit_message(first_line: str) -> Optional[str]:
    """For 'Migrate docs from X to Y' the target platform (Y) is the signal, so look after 'to/with/using' first."""
    m = re.search(r"\b(?:to|with|using)\s+(.+)$", first_line, re.IGNORECASE)
    if m:
        plat = infer_platform_from_text(m.group(1))
        if plat:
            return plat
    return infer_platform_from_text(first_line)


def collect_github_docs_configs(days_back: int = 14) -> List[dict]:
    """
    Find repos whose recent commits add or migrate docs tooling.

    GitHub code search has no date qualifiers, so the old `pushed:>date` queries
    could not work. Commit search does support dates, and messages like
    "Add Mintlify docs" or "Migrate docs to Docusaurus" are a direct setup /
    migration signal.
    """
    leads: List[dict] = []
    seen_repos = set()
    org_cache: Dict[str, bool] = {}
    since_date = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_back)).strftime("%Y-%m-%d")

    queries = [
        ("mintlify", "Mintlify", "core"),
        ("docusaurus", "Docusaurus", "core"),
        ("mkdocs", "MkDocs", "core"),
        ("vitepress", "VitePress", "core"),
        ("starlight docs", "Astro / Starlight", "core"),
        ("fumadocs", "Fumadocs", "core"),
        ("antora", "Antora", "core"),
        ("llms.txt", "AI / llms.txt", "aux"),
        ("vale linter", "Vale Linter", "aux"),
        ("migrate docs", "", "core"),
        ("migrate documentation", "", "core"),
        ("move docs to", "", "core"),
        ("switch docs to", "", "core"),
    ]

    for q_term, default_platform, tier in queries:
        resp = gh_get(
            "https://api.github.com/search/commits",
            params={
                "q": f"{q_term} committer-date:>{since_date}",
                "sort": "committer-date",
                "order": "desc",
                "per_page": 30,
            },
            label=f"commit search '{q_term}'",
        )
        time.sleep(2)  # commit search allows roughly 30 requests/minute
        if resp is None:
            continue

        for item in resp.json().get("items", []):
            commit = item.get("commit") or {}
            message = (commit.get("message") or "").strip()
            first_line = message.splitlines()[0] if message else ""
            author = item.get("author") or {}
            commit_author_name = (commit.get("author") or {}).get("name", "") or ""
            if author.get("type") == "Bot" or "[bot]" in commit_author_name.lower():
                continue
            if DEP_NOISE.search(first_line) or not SETUP_VERBS.search(first_line):
                continue

            repo = item.get("repository") or {}
            full_name = repo.get("full_name")
            if not full_name or full_name in seen_repos:
                continue
            seen_repos.add(full_name)

            meta = fetch_github_repo_meta(full_name)
            if not meta or not is_early_stage_repo(meta):
                continue
            if not passes_traction_gate(meta, min_user_stars=25, min_org_stars=10):
                continue

            owner_login = meta.get("owner", {}).get("login", "")
            if not check_org_size_ok(owner_login, org_cache):
                continue

            stars = meta.get("stargazers_count", 0)
            homepage = meta.get("homepage") or ""
            root_domain = extract_root_domain(homepage)

            platform = (
                platform_from_commit_message(first_line)
                or default_platform
                or probe_github_repo_platform(full_name)
                or "Custom / Other"
            )

            parts = []
            if tier == "core":
                score = 50
                parts.append(f"50 base ({platform} setup/migration commit)")
                if stars >= 1000:
                    score += 25
                    parts.append(f"+25 high traction ({stars}★)")
                elif stars >= 100:
                    score += 20
                    parts.append(f"+20 traction ({stars}★)")
                elif stars >= 25:
                    score += 10
                    parts.append(f"+10 early traction ({stars}★)")
                if root_domain:
                    score += 15
                    parts.append("+15 custom domain")
            else:
                score = 35
                parts.append(f"35 base ({platform} commit)")
                if stars >= 250:
                    score += 20
                    parts.append(f"+20 traction ({stars}★)")
                elif stars >= 25:
                    score += 10
                    parts.append(f"+10 early traction ({stars}★)")
                if root_domain:
                    score += 15
                    parts.append("+15 custom domain")

            if MIGRATION_LANG.search(first_line) and re.search(
                r"\b(docs?|documentation|mintlify|docusaurus|mkdocs|vitepress|starlight|fumadocs|antora|sphinx|gitbook|readme)\b",
                first_line,
                re.I,
            ):
                score += 10
                parts.append("+10 docs migration language in commit")

            desc = (meta.get("description") or "").strip()
            detail = f'Commit: "{first_line[:110]}" ({stars}★).'
            if desc:
                detail += f" {desc}"

            leads.append({
                "name": full_name,
                "domain": root_domain or "",
                "repo": full_name.lower(),
                "stars": stars,
                "url": item.get("html_url") or meta.get("html_url", f"https://github.com/{full_name}"),
                "signal_type": "DOCS_CONFIG_ADDED",
                "category": "tooling_trend",
                "platform": platform,
                "score": min(score, 115),
                "score_breakdown": " · ".join(parts),
                "detail": detail[:260],
            })
            time.sleep(0.2)

    return leads


def collect_github_doc_issues(days_back: int = 14) -> List[dict]:
    """
    Find open issues explicitly asking for docs help or flagging doc drift.
    Note: GitHub /search/issues ignores `stars:`, so we filter by labels / title
    at query time and enforce `passes_traction_gate()` after fetching repo metadata.
    """
    leads: List[dict] = []
    seen_repos = set()
    org_cache: Dict[str, bool] = {}
    since_date = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_back)).strftime("%Y-%m-%d")

    bot_exclusions = "-author:app/dependabot -author:app/renovate -author:app/github-actions"
    search_queries = [
        f'is:issue is:open label:documentation,docs created:>{since_date} {bot_exclusions}',
        f'is:issue is:open ("missing docs" OR "add documentation" OR "update docs" OR "doc drift" OR "getting started guide") in:title created:>{since_date} {bot_exclusions}',
    ]

    for q in search_queries:
        resp = gh_get(
            "https://api.github.com/search/issues",
            params={"q": q, "sort": "created", "order": "desc", "per_page": 40},
            label="issue search",
        )
        if resp is None:
            continue
        items = resp.json().get("items", [])

        for issue in items:
            title = issue.get("title", "")
            body = issue.get("body") or ""
            if CI_ISSUE_NOISE.search(title):
                continue

            repo_url = issue.get("repository_url", "")
            full_name = "/".join(repo_url.split("/")[-2:]) if repo_url else ""
            if not full_name or full_name in seen_repos:
                continue
            seen_repos.add(full_name)

            meta = fetch_github_repo_meta(full_name)
            if not meta or not is_early_stage_repo(meta):
                continue
            if not passes_traction_gate(meta, min_user_stars=15, min_org_stars=5):
                continue

            owner_login = meta.get("owner", {}).get("login", "")
            if not check_org_size_ok(owner_login, org_cache):
                continue

            stars = meta.get("stargazers_count", 0)
            issue_author = (issue.get("user") or {}).get("login", "").lower()
            # Drop self-filed TODO issues on low-traction personal repos
            if issue_author == owner_login.lower() and stars < 25:
                continue

            root_domain = extract_root_domain(meta.get("homepage") or "")
            platform, _, has_docs = probe_docs_infrastructure(root_domain) if root_domain else ("Greenfield / None", "", False)

            if platform in ("Greenfield / None", "Custom / Other"):
                text_plat = infer_platform_from_text(f"{title} {body[:1000]} {meta.get('description') or ''}")
                if text_plat:
                    platform = text_plat
                    has_docs = True
                else:
                    repo_plat = probe_github_repo_platform(full_name)
                    if repo_plat:
                        platform = repo_plat
                        has_docs = True

            # Rebalanced Issue Scoring: 40 base + traction + contributor/docs opportunity
            score = 40
            parts = ["40 base (open docs/drift issue)"]

            if stars >= 5000:
                score += 35
                parts.append(f"+35 major repo traction ({stars}★)")
            elif stars >= 1000:
                score += 28
                parts.append(f"+28 high traction ({stars}★)")
            elif stars >= 100:
                score += 18
                parts.append(f"+18 traction ({stars}★)")
            elif stars >= 15:
                score += 8
                parts.append(f"+8 early traction ({stars}★)")

            label_names = {lbl.get("name", "").lower() for lbl in issue.get("labels", []) if isinstance(lbl, dict)}
            if label_names & {"help wanted", "good first issue", "contributions welcome"}:
                score += 15
                parts.append("+15 help wanted")

            if has_docs or root_domain:
                score += 10
                parts.append(f"+10 live site / docs ({platform})")

            leads.append({
                "name": full_name,
                "domain": root_domain or "",
                "repo": full_name.lower(),
                "stars": stars,
                "url": issue.get("html_url", ""),
                "signal_type": "DOC_ISSUE_OPEN",
                "category": "outreach_lead",
                "platform": platform,
                "score": min(score, 115),
                "score_breakdown": " · ".join(parts),
                "detail": f"Open issue ({stars}★): {title}",
            })
            time.sleep(0.2)

    return leads


def collect_show_hn_devtools(days_back: int = 14) -> List[dict]:
    """Pull recent Show HN launches via Algolia HN API and inspect their docs."""
    leads: List[dict] = []
    cutoff_ts = int((datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_back)).timestamp())

    try:
        resp = requests.get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params={
                "tags": "show_hn",
                "numericFilters": f"created_at_i>{cutoff_ts},points>15",
                "hitsPerPage": 50,
            },
            timeout=10,
        )
        hits = resp.json().get("hits", []) if resp.status_code == 200 else []
    except Exception:
        hits = []

    dev_keywords = re.compile(
        r"\b(api|sdk|cli|open[- ]source|developer|devtools|database|kubernetes|"
        r"postgres|llm|agent|infrastructure|framework|compiler|runtime|cloud)\b",
        re.IGNORECASE,
    )

    for hit in hits:
        title = hit.get("title", "")
        story_url = hit.get("url") or ""
        if not story_url or not dev_keywords.search(title):
            continue

        repo_slug = extract_github_repo_from_url(story_url)
        root_domain = extract_root_domain(story_url)
        site_url = "" if repo_slug else story_url
        stars = 0

        if repo_slug:
            meta = fetch_github_repo_meta(repo_slug)
            if meta:
                stars = meta.get("stargazers_count", 0)
                homepage = meta.get("homepage") or ""
                if homepage:
                    site_url = homepage
                if not root_domain:
                    root_domain = extract_root_domain(homepage)

        platform, evidence, has_docs = probe_docs_infrastructure(root_domain, site_url=site_url)

# Rebalanced Show HN Scoring: 35 base + HN traction + repo/docs verification
        score = 35
        parts = ["35 base (Show HN devtool)"]

        points = hit.get("points", 0)
        if points >= 200:
            score += 25
            parts.append(f"+25 viral HN traction ({points} pts)")
        elif points >= 75:
            score += 18
            parts.append(f"+18 strong HN traction ({points} pts)")
        elif points >= 25:
            score += 10
            parts.append(f"+10 HN traction ({points} pts)")

        if stars >= 500:
            score += 10
            parts.append(f"+10 repo traction ({stars}★)")
        elif stars >= 100:
            score += 5
            parts.append(f"+5 repo traction ({stars}★)")

        hosted_host = hosted_subdomain_host(site_url)
        if has_docs is True:
            score += 8
            parts.append(f"+8 active {platform} docs")
        elif has_docs is False and root_domain:
            score += 12
            parts.append("+12 greenfield custom domain")
        elif hosted_host and hosted_host.endswith(".github.io") and stars < 100:
            score -= 10
            parts.append("-10 personal github.io page (<100★)")
        else:
            parts.append("+0 docs unverified (hosted subdomain / SPA)")

        clean_name = title.replace("Show HN:", "").strip()
        leads.append({
            "name": clean_name,
            "domain": root_domain or "",
            "repo": repo_slug or "",
            "stars": stars,
            "url": story_url,
            "signal_type": "SHOW_HN_DEVTOOL",
            "category": "outreach_lead",
            "platform": platform,
            "score": min(score, 115),
            "score_breakdown": " · ".join(parts),
            "detail": f"Show HN ({points} pts) — {evidence}",
        })

    return leads


def recent_yc_batches(n: int = 6, today: Optional[datetime.date] = None) -> List[Tuple[str, str]]:
    """Newest-first list of (label, url) for the last n YC batches, derived from today's date."""
    today = today or datetime.date.today()
    seasons = ["winter", "spring", "summer", "fall"]
    month = today.month
    idx = 0 if month <= 3 else 1 if month <= 5 else 2 if month <= 8 else 3
    year = today.year
    batches: List[Tuple[str, str]] = []
    for _ in range(n):
        batches.append((
            f"{seasons[idx].title()} {year}",
            f"https://yc-oss.github.io/api/batches/{seasons[idx]}-{year}.json",
        ))
        idx -= 1
        if idx < 0:
            idx, year = 3, year - 1
    return batches


def _as_int(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _domain_matches_github_profile(root_domain: Optional[str], profile: dict) -> bool:
    """Verify a GitHub org/user actually belongs to the YC company via blog URL or email domain."""
    if not root_domain:
        return False
    blog_domain = extract_root_domain(profile.get("blog") or "")
    if blog_domain and blog_domain == root_domain:
        return True
    email = (profile.get("email") or "").lower()
    if "@" in email and email.split("@", 1)[1].endswith(root_domain):
        return True
    return False


def discover_yc_github_repo(
    company_name: str,
    slug: str,
    root_domain: Optional[str],
) -> Tuple[Optional[str], int]:
    """
    Probe candidate GitHub org handles via core REST API (5,000/hr quota, not search quota).
    Returns (top_repo_full_name, top_repo_stars) if verified against root_domain.
    """
    if not root_domain or not GITHUB_TOKEN:
        return None, 0

    domain_stem = root_domain.split(".")[0].lower()
    slug_clean = re.sub(r"[^a-z0-9-]", "", (slug or "").lower())
    name_clean = re.sub(r"[^a-z0-9-]", "", company_name.lower().replace(" ", "-"))

    candidates = []
    for cand in (domain_stem, slug_clean, name_clean, f"{domain_stem}-ai", f"{domain_stem}hq", f"try{domain_stem}"):
        if cand and len(cand) >= 2 and cand not in candidates:
            candidates.append(cand)

    for login in candidates[:4]:
        r = gh_get(f"https://api.github.com/users/{login}", timeout=5, label=f"yc gh user {login}")
        if r is None:
            continue
        profile = r.json()
        if profile.get("type") != "Organization":
            continue
        if not _domain_matches_github_profile(root_domain, profile):
            continue

        repos_resp = gh_get(
            f"https://api.github.com/orgs/{login}/repos",
            params={"type": "public", "sort": "pushed", "per_page": 10},
            timeout=6,
            label=f"yc gh repos {login}",
        )
        if repos_resp is None:
            return None, 0

        best_repo: Optional[str] = None
        best_stars = -1
        for repo in repos_resp.json():
            if not isinstance(repo, dict) or repo.get("fork") or repo.get("archived"):
                continue
            stars = int(repo.get("stargazers_count") or 0)
            if stars > best_stars:
                best_stars = stars
                best_repo = (repo.get("full_name") or "").lower()
        return best_repo, max(0, best_stars)

    return None, 0


def collect_yc_companies(limit: int = 400) -> List[dict]:
    """Fetch recent YC companies from per-batch yc-oss endpoints and probe their docs setup."""
    companies: List[dict] = []
    for rank, (batch_label, url) in enumerate(recent_yc_batches()):
        try:
            resp = requests.get(url, timeout=12, headers={"User-Agent": HEADERS["User-Agent"]})
            if resp.status_code != 200:
                print(f"[!] YC batch fetch failed ({batch_label}): HTTP {resp.status_code}", file=sys.stderr)
                continue
            batch_items = resp.json()
            if isinstance(batch_items, list):
                for item in batch_items:
                    item.setdefault("_batch_label", batch_label)
                    item["_batch_rank"] = rank
                companies.extend(batch_items)
        except Exception as exc:
            print(f"[!] YC batch fetch error ({batch_label}): {exc}", file=sys.stderr)

    filtered: List[dict] = []
    for c in companies:
        if c.get("status") not in (None, "", "Active"):
            continue
        structured = " ".join([
            str(c.get("industry") or ""),
            str(c.get("subindustry") or ""),
            " ".join(str(t) for t in (c.get("tags") or [])),
        ])
        one_liner = str(c.get("one_liner") or "")
        strong = bool(YC_DEV_TERMS.search(structured))
        if not (strong or YC_DEV_TERMS.search(one_liner)):
            continue
        c["_dev_strong"] = strong
        filtered.append(c)

    # Newest batches first, dev-facing tags first, smallest teams first.
    filtered.sort(key=lambda c: (
        c.get("_batch_rank", 99),
        not c.get("_dev_strong"),
        _as_int(c.get("team_size")) if _as_int(c.get("team_size")) is not None else 999,
    ))
    selected = filtered[:limit]
    print(f"    -> Matched {len(filtered)} relevant YC companies (probing {len(selected)})")

    def build(comp: dict) -> Optional[dict]:
        try:
            name = comp.get("name", "Unknown")
            website = comp.get("website") or ""
            batch = comp.get("batch") or comp.get("_batch_label") or ""
            one_liner = (comp.get("one_liner") or "").strip()
            team_size = _as_int(comp.get("team_size"))
            root_domain = extract_root_domain(website)

            platform, evidence, has_docs = probe_docs_infrastructure(root_domain, site_url=website)

# Rebalanced YC Scoring (38–76 range) to differentiate doc maturity, team scale & batch age
            score = 38
            parts = [f"38 base (YC {batch})"]

            # 1. Documentation Opportunity (Greenfield > Unverified > Active Docs)
            if has_docs is False and root_domain:
                score += 16
                parts.append("+16 greenfield docs opportunity")
            elif has_docs is True:
                if platform in ("Custom / Other", "Next.js Custom", "GitHub Pages"):
                    score += 10
                    parts.append(f"+10 custom/early docs ({platform})")
                else:
                    score += 6
                    parts.append(f"+6 established {platform} docs")
            else:
                score += 4
                parts.append("+4 docs unverified (hosted subdomain / SPA)")

            # 2. Team Size & Hiring Readiness (4–25 is the sweet spot for solo doc contracts)
            if team_size is not None:
                if 4 <= team_size <= 25:
                    score += 10
                    parts.append(f"+10 scaling team ({team_size} people)")
                elif 2 <= team_size <= 3:
                    score += 5
                    parts.append(f"+5 lean founding team ({team_size} people)")
                elif team_size > 25:
                    score += 4
                    parts.append(f"+4 larger org ({team_size} people)")
            else:
                score += 4
                parts.append("+4 team size unlisted")

            # 3. Batch Recency Gradient (newest batch = +8, tapering down)
            batch_rank = comp.get("_batch_rank", 99)
            if batch_rank == 0:
                score += 8
                parts.append("+8 current batch")
            elif batch_rank in (1, 2):
                score += 5
                parts.append("+5 recent batch")
            elif batch_rank <= 4:
                score += 2
                parts.append("+2 older batch")

            # 4. Technical Product Alignment
            if comp.get("_dev_strong"):
                score += 4
                parts.append("+4 dev-facing category")

            repo_slug, repo_stars = discover_yc_github_repo(
                name, comp.get("slug") or "", root_domain
            )
            if repo_slug:
                if repo_stars >= 5000:
                    score += 20
                    parts.append(f"+20 breakout GitHub repo ({repo_slug}, {repo_stars}★)")
                elif repo_stars >= 1000:
                    score += 15
                    parts.append(f"+15 major GitHub repo ({repo_slug}, {repo_stars}★)")
                elif repo_stars >= 100:
                    score += 10
                    parts.append(f"+10 active GitHub repo ({repo_slug}, {repo_stars}★)")
                elif repo_stars >= 25:
                    score += 6
                    parts.append(f"+6 public GitHub repo ({repo_slug}, {repo_stars}★)")
                else:
                    score += 3
                    parts.append(f"+3 verified GitHub org ({repo_slug})")

            early = batch_rank < YC_EARLY_STAGE_BATCHES and (
                team_size is None or team_size <= YC_EARLY_STAGE_MAX_TEAM
            )

            detail = f"YC {batch}: {one_liner}" if one_liner else f"YC {batch}"
            if team_size:
                detail += f" · team of {team_size}"
            detail += f" ({evidence})"

            return {
                "name": f"{name} ({batch})",
                "domain": root_domain or "",
                "repo": repo_slug or "",
                "stars": repo_stars or 0,
                "url": website or f"https://www.ycombinator.com/companies/{comp.get('slug', '')}",
                "signal_type": "YC_BATCH",
                "category": "outreach_lead",
                "platform": platform,
                "batch": batch,
                "team_size": team_size or "",
                "early_stage": bool(early),
                "score": min(score, 115),
                "score_breakdown": " · ".join(parts),
                "detail": detail,
            }
        except Exception as exc:
            print(f"[!] YC probe failed for {comp.get('name')}: {exc}", file=sys.stderr)
            return None

    # Probes are I/O bound (DNS + HTTP), so run them concurrently.
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(build, selected))
    return [r for r in results if r]


# ---------------------------------------------------------------------------
# State Persistence, seen.json Tracking & Persistence Scoring
# ---------------------------------------------------------------------------

MIN_DAYS_BETWEEN_ENCOUNTERS = 5  # push-triggered and manual runs should not inflate seen_count


def _days_since(date_str: Optional[str]) -> int:
    try:
        return (datetime.date.today() - datetime.date.fromisoformat(date_str or "")).days
    except Exception:
        return 999


def canonical_lead_key(lead: dict) -> str:
    """
    Prefer repo:<owner/repo> when a repository is known so two projects sharing
    a parent domain don't collide; domain-only leads (e.g. YC companies) key by
    domain and still merge via secondary lookup in merge_with_existing_state.
    """
    repo = (lead.get("repo") or "").strip().lower()
    if repo:
        return f"repo:{repo}"
    domain = (lead.get("domain") or "").strip().lower()
    if domain:
        return f"domain:{domain}"
    url = (lead.get("url") or lead.get("name") or "").rstrip("/").lower()
    return f"url:{url}"


def load_seen_state(seen_path: Path, fallback_data_path: Path) -> Dict[str, dict]:
    """
    Load historical encounter state from data/seen.json.
    Falls back to bootstrapping from data/signals.json on first migration.
    """
    if seen_path.exists():
        try:
            raw = json.loads(seen_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and "items" in raw:
                return raw["items"]
            if isinstance(raw, dict):
                return raw
        except Exception:
            pass

    bootstrapped: Dict[str, dict] = {}
    if fallback_data_path.exists():
        try:
            existing = json.loads(fallback_data_path.read_text(encoding="utf-8"))
            for item in existing.get("leads", []):
                k = canonical_lead_key(item)
                if k:
                    bootstrapped[k] = {
                        "name": item.get("name", ""),
                        "url": item.get("url", ""),
                        "domain": (item.get("domain") or "").strip().lower(),
                        "repo": (item.get("repo") or "").strip().lower(),
                        "first_seen": item.get("first_seen") or datetime.date.today().isoformat(),
                        "last_seen": item.get("first_seen") or datetime.date.today().isoformat(),
                        "seen_count": int(item.get("seen_count") or 1),
                        "first_seen_stars": int(item.get("first_seen_stars") or item.get("stars") or 0),
                        "last_stars": int(item.get("stars") or 0),
                        "last_score": int(item.get("score") or 0),
                        "platform": item.get("platform") or "Greenfield / None",
                        "signal_types": [item.get("signal_type")] if item.get("signal_type") else [],
                    }
        except Exception:
            pass
    return bootstrapped


def save_seen_state(seen_items: Dict[str, dict], seen_path: Path, now_str: str) -> None:
    """Persist cumulative encounter history to data/seen.json."""
    seen_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": now_str,
        "total_tracked": len(seen_items),
        "items": seen_items,
    }
    seen_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")

EARLY_PLATFORMS = {"Custom / Other", "Next.js Custom", "GitHub Pages"}
ESTABLISHED_PLATFORMS = {
    "Mintlify", "Docusaurus", "Astro / Starlight", "VitePress",
    "Fumadocs", "MkDocs", "GitBook", "ReadMe", "Stoplight",
    "Fern", "Hugo", "Antora", "Read the Docs", "Redocly",
}


def classify_opportunity_track(lead: dict, all_signals: set) -> Tuple[str, str]:
    """
    Assign a primary actionable track for a technical writer:
      1. Portfolio PR       -> Open docs issue or active scaffold repo ready for a PR
      2. Full-Time Pitch    -> Scaling team (6+) or breakout OSS (1,000★+) needing dedicated ownership
      3. Docs Rescue        -> Traction (100★+ or 4+ people) on ad-hoc/custom docs or mid-migration
      4. 0→1 Contract       -> Lean/early team with greenfield or brand-new docs
    Returns (track_label, action_hint).
    """
    stars = int(lead.get("stars") or 0)
    team_size = _as_int(lead.get("team_size"))
    platform = lead.get("platform") or "Greenfield / None"
    has_repo = bool(lead.get("repo"))
    has_domain = bool(lead.get("domain"))
    detail = lead.get("detail") or ""

    # 1. Portfolio PR: concrete open documentation issue on a public repo
    if "DOC_ISSUE_OPEN" in all_signals and has_repo:
        return (
            "Portfolio PR",
            "Scoped open docs issue on a public repo—ideal for a visible pull request.",
        )

    # 2. Full-Time Pitch: org/repo scale where engineering can no longer own docs part-time
    if (
        (team_size is not None and team_size >= 6 and (has_repo or has_domain))
        or (stars >= 1000 and (team_size is None or team_size >= 4))
    ):
        scale_note = f"team of {team_size}" if team_size else f"{stars:,}★ repo"
        return (
            "Full-Time Pitch",
            f"Scaling org ({scale_note})—reach out to founders/eng leadership about a founding writer role.",
        )

    # 3. Docs Rescue / Migration: active migration commit OR growing project stuck on ad-hoc docs
    if "DOCS_CONFIG_ADDED" in all_signals and MIGRATION_LANG.search(detail):
        return (
            "Docs Rescue",
            "Active docs migration underway—offer architecture review or migration assistance.",
        )
    if platform in EARLY_PLATFORMS and (
        stars >= 100 or (team_size is not None and team_size >= 4)
    ):
        return (
            "Docs Rescue",
            f"Growing traction on {platform}—pitch restructuring into a maintainable docs-as-code pipeline.",
        )

    # 4. 0→1 Contract: lean team or new launch needing foundational docs setup
    if platform == "Greenfield / None" and (has_domain or has_repo):
        return (
            "0→1 Contract",
            "No public docs detected yet—pitch a fixed-scope quickstart, IA, and toolchain setup.",
        )
    if "DOCS_CONFIG_ADDED" in all_signals:
        return (
            "0→1 Contract",
            f"Fresh {platform} scaffold—offer a short contract to build out core guides and IA.",
        )

    # Fallback for established-platform lean teams or unverified hosted subdomains
    if platform in ESTABLISHED_PLATFORMS and (team_size is not None and team_size <= 5):
        return (
            "0→1 Contract",
            f"Lean team on early {platform} setup—offer fractional help scaling core user journeys.",
        )

    return (
        "0→1 Contract",
        "Early-stage developer product—reach out to offer foundational documentation help.",
    )


def merge_with_existing_state(
    new_leads: List[dict],
    data_path: Path,
    seen_path: Path,
) -> dict:
    today_str = datetime.date.today().isoformat()
    now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    seen_items = load_seen_state(seen_path, fallback_data_path=data_path)

    # Secondary indexes so a repo lead and a domain lead for the same company/project
    # resolve to the same historical state entry without losing first_seen/seen_count.
    domain_to_seen_key: Dict[str, str] = {}
    repo_to_seen_key: Dict[str, str] = {}
    for skey, srec in seen_items.items():
        srepo = (srec.get("repo") or "").strip().lower()
        sdom = (srec.get("domain") or "").strip().lower()
        if not sdom and skey.startswith("domain:"):
            sdom = skey.split(":", 1)[1]
        if not srepo and skey.startswith("repo:"):
            srepo = skey.split(":", 1)[1]
        if srepo:
            repo_to_seen_key[srepo] = skey
        if sdom:
            domain_to_seen_key[sdom] = skey

    deduped: Dict[str, dict] = {}
    signal_types_by_key: Dict[str, set] = {}

    for lead in new_leads:
        k = canonical_lead_key(lead)
        if not k or k == "url:":
            continue

        lead_dom = (lead.get("domain") or "").strip().lower()
        lead_repo = (lead.get("repo") or "").strip().lower()

        # Match existing in-run entry by canonical key, repo, or shared domain
        matched_k = None
        if k in deduped:
            matched_k = k
        elif lead_repo and f"repo:{lead_repo}" in deduped:
            matched_k = f"repo:{lead_repo}"
        elif lead_dom and f"domain:{lead_dom}" in deduped:
            matched_k = f"domain:{lead_dom}"
        elif lead_dom:
            for existing_k, existing_v in deduped.items():
                if (existing_v.get("domain") or "").strip().lower() == lead_dom:
                    matched_k = existing_k
                    break

        target_k = matched_k or k
        signal_types_by_key.setdefault(target_k, set()).add(lead.get("signal_type", ""))

        if not matched_k:
            deduped[target_k] = lead
        else:
            existing_lead = deduped[matched_k]
            if lead["score"] > existing_lead["score"]:
                primary, secondary = lead, existing_lead
            else:
                primary, secondary = existing_lead, lead

            if primary.get("platform") in ("", "Greenfield / None", "Custom / Other") and secondary.get("platform") not in ("", "Greenfield / None"):
                primary["platform"] = secondary["platform"]
            if secondary.get("stars", 0) > primary.get("stars", 0):
                primary["stars"] = secondary["stars"]
            if not primary.get("repo") and secondary.get("repo"):
                primary["repo"] = secondary["repo"]
            if not primary.get("domain") and secondary.get("domain"):
                primary["domain"] = secondary["domain"]
            for extra in ("batch", "team_size"):
                if not primary.get(extra) and secondary.get(extra):
                    primary[extra] = secondary[extra]
            if secondary.get("early_stage"):
                primary["early_stage"] = True

            # Upgrade key to repo:<owner/repo> if a domain-only YC lead merged with a GitHub repo
            new_canonical = canonical_lead_key(primary)
            if new_canonical != matched_k:
                del deduped[matched_k]
                deduped[new_canonical] = primary
                signal_types_by_key[new_canonical] = signal_types_by_key.pop(matched_k, set())
            else:
                deduped[matched_k] = primary

    merged_leads: List[dict] = []
    new_count = 0

    for k, lead in deduped.items():
        distinct_signals = {s for s in signal_types_by_key.get(k, set()) if s}
        if len(distinct_signals) > 1:
            lead["score"] = min(115, lead["score"] + 10)
            lead["score_breakdown"] += f" · +10 multi-signal ({', '.join(sorted(distinct_signals))})"

        if lead["platform"] == "Greenfield / None":
            inferred = infer_platform_from_text(lead.get("detail", ""))
            if inferred:
                lead["platform"] = inferred

        lead_repo = (lead.get("repo") or "").strip().lower()
        lead_dom = (lead.get("domain") or "").strip().lower()
        matched_seen_key = (
            k
            if k in seen_items
            else repo_to_seen_key.get(lead_repo)
            or domain_to_seen_key.get(lead_dom)
            or k
        )
        prev = seen_items.get(matched_seen_key)
        current_stars = int(lead.get("stars") or 0)

        if prev is None:
            seen_count = 1
            first_seen = today_str
            baseline_stars = current_stars
            star_delta = 0
            lead["is_new"] = True
            new_count += 1
        else:
            seen_count = int(prev.get("seen_count") or 1)
            if _days_since(prev.get("last_seen")) >= MIN_DAYS_BETWEEN_ENCOUNTERS:
                seen_count += 1
            first_seen = prev.get("first_seen") or today_str
            baseline_stars = int(prev.get("first_seen_stars") or prev.get("last_stars") or current_stars)
            star_delta = max(0, current_stars - baseline_stars) if current_stars > 0 else 0
            lead["is_new"] = False

            if lead["platform"] == "Greenfield / None" and prev.get("platform") not in (None, "", "Greenfield / None"):
                lead["platform"] = prev["platform"]

            # Merge historical signal types so multi-run cross-signals are remembered
            historical_signals = set(prev.get("signal_types") or [])
            combined_signals = distinct_signals | historical_signals
            if len(combined_signals) > len(distinct_signals) and len(combined_signals) > 1:
                lead["score"] = min(115, lead["score"] + 10)
                lead["score_breakdown"] += f" · +10 historical multi-signal ({', '.join(sorted(combined_signals))})"


        # Apply encounter-count influence to score
        if seen_count >= 10 and star_delta == 0:
            lead["score"] = max(20, lead["score"] - 10)
            lead["score_breakdown"] += f" · -10 stale ({seen_count}x seen, 0★ gained)"
        elif seen_count >= 5:
            lead["score"] = min(115, lead["score"] + 10)
            lead["score_breakdown"] += f" · +10 persistent ({seen_count}x seen)"
        elif seen_count >= 3:
            lead["score"] = min(115, lead["score"] + 5)
            lead["score_breakdown"] += f" · +5 recurring ({seen_count}x seen)"

        # Star velocity bonus when a repo is actively gaining stars across runs
        if star_delta >= 25:
            lead["score"] = min(115, lead["score"] + 10)
            lead["score_breakdown"] += f" · +10 fast star growth (+{star_delta}★)"
        elif star_delta >= 10:
            lead["score"] = min(115, lead["score"] + 5)
            lead["score_breakdown"] += f" · +5 rising stars (+{star_delta}★)"

        prev_score = int(prev.get("last_score", lead["score"])) if prev else lead["score"]
        lead["score_delta"] = max(0, lead["score"] - prev_score) if prev else 0
        lead["first_seen"] = first_seen
        lead["last_seen"] = today_str
        lead["seen_count"] = seen_count
        lead["first_seen_stars"] = baseline_stars
        lead["star_delta"] = star_delta

        # Migrate legacy key to canonical key if needed
        if matched_seen_key != k and matched_seen_key in seen_items:
            del seen_items[matched_seen_key]

        # Update cumulative seen.json record
        all_recorded_signals = sorted(
            distinct_signals | set((prev or {}).get("signal_types") or [])
        )
        track, track_hint = classify_opportunity_track(lead, set(all_recorded_signals))
        lead["opportunity_track"] = track
        lead["opportunity_hint"] = track_hint

        seen_items[k] = {
            "name": lead.get("name", ""),
            "url": lead.get("url", ""),
            "domain": lead_dom,
            "repo": lead_repo,
            "first_seen": first_seen,
            "last_seen": today_str,
            "seen_count": seen_count,
            "first_seen_stars": baseline_stars,
            "last_stars": current_stars,
            "last_score": lead["score"],
            "platform": lead.get("platform", "Greenfield / None"),
            "signal_types": all_recorded_signals,
            "opportunity_track": track,
        }

        merged_leads.append(lead)

    save_seen_state(seen_items, seen_path, now_str)

    # Deterministic tie-breaking: highest score, star velocity, newness, then alphabetical name
    merged_leads.sort(
        key=lambda x: (
            -x["score"],
            -x.get("star_delta", 0),
            -int(bool(x["is_new"])),
            (x.get("name") or "").lower(),
        )
    )

    return {
        "updated_at": now_str,
        "new_count": new_count,
        "total_seen_history": len(seen_items),
        "leads": merged_leads,
    }


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch documentation opportunity signals for Hugo.")
    parser.add_argument("--days", type=int, default=14, help="Lookback window in days (default: 14)")
    parser.add_argument("--yc-limit", type=int, default=400, help="Max recent YC companies to probe (default: 400)")
    parser.add_argument("--out", default="data/signals.json", help="Output JSON path (default: data/signals.json)")
    parser.add_argument("--seen", default="data/seen.json", help="Persistent seen state JSON path (default: data/seen.json)")
    args = parser.parse_args()

    if not GITHUB_TOKEN:
        print("[!] Warning: GITHUB_TOKEN not set. GitHub commit, issue and repo lookups may be rate-limited.", file=sys.stderr)

    collected: List[dict] = []
    counts: Dict[str, int] = {}
    steps = [
        ("DOCS_CONFIG_ADDED", "Scanning GitHub commits for docs setup / migration...",
         lambda: collect_github_docs_configs(days_back=args.days)),
        ("DOC_ISSUE_OPEN", "Scanning GitHub for open documentation & drift issues...",
         lambda: collect_github_doc_issues(days_back=args.days)),
        ("SHOW_HN_DEVTOOL", "Scanning Show HN devtool launches...",
         lambda: collect_show_hn_devtools(days_back=args.days)),
        ("YC_BATCH", "Probing recent YC companies for docs infrastructure...",
         lambda: collect_yc_companies(limit=args.yc_limit)),
    ]
    for i, (label, message, collector) in enumerate(steps, 1):
        print(f"[{i}/{len(steps)}] {message}")
        try:
            got = collector()
        except Exception as exc:
            print(f"::warning::{label} collector crashed: {exc}")
            got = []
        counts[label] = len(got)
        if not got:
            print(f"::warning::{label} collector returned 0 leads; check the logs above")
        collected.extend(got)
    print(f"    collector counts: {counts}")

    out_path = Path(args.out)
    seen_path = Path(args.seen)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = merge_with_existing_state(collected, out_path, seen_path)
    payload["collector_counts"] = counts

    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"[✓] Saved {len(payload['leads'])} leads ({payload['new_count']} new; {payload['total_seen_history']} total seen) to {out_path}")


if __name__ == "__main__":
    main()
