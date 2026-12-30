#!/usr/bin/env python3
"""
Docs Opportunity Scout — Hugo Data Pipeline (scripts/fetch_signals.py)
Writes normalized leads with persistent historical tracking (data/seen.json),
encounter counts (seen_count), star velocity (star_delta), cross-signal deduplication,
docs platform classification, and score breakdown tooltips to data/signals.json.
"""

import argparse
import datetime
import html
import json
import os
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urljoin, urlparse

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
    "googleapis", "googlecloudplatform", "google-gemini", "google-deepmind", "googlechrome", "azure",
    "azure-samples", "awslabs", "aws-samples", "facebookresearch", "facebookincubator", "nvidia",
    "nvlabs", "intel", "amd", "alibaba", "aliyun", "bytedance", "web-infra-dev", "tencent",
    "tencentcloud", "baidu", "huawei", "salesforce", "sap", "adobe", "netflix", "uber", "airbnb",
    "spotify", "openai", "anthropics", "huggingface", "databricks", "snowflakedb", "clickhouse", "mongodb",
}
# Sub-organizations of large companies, such as google-labs-code.
ORG_BLOCK_PREFIXES = ("google-", "microsoft-", "azure-", "aws-", "nvidia-", "alibaba-", "tencent-", "bytedance-")


def is_blocked_org(owner: str) -> bool:
    owner = owner.lower()
    return owner in ORG_BLOCKLIST or owner.startswith(ORG_BLOCK_PREFIXES)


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
COMMIT_DOCS_SUBJECT = re.compile(
    r"\b(docs?|documentation|mintlify|docusaurus|mkdocs|vitepress|starlight|fumadocs|antora|sphinx|"
    r"gitbook|llms\.txt|vale)\b",
    re.IGNORECASE,
)
# A docs move must name a docs tool, or a new home such as a site or repo. "Move docs to a separate PR"
# and "switch docs to British English" are not migrations.
DOCS_TOOLS = (
    r"mintlify|docusaurus|mkdocs|zensical|vitepress|vuepress|starlight|astro|fumadocs|nextra|antora|sphinx|"
    r"gitbook|readme\.(?:io|com)|readthedocs|read the docs|hugo|jekyll|docsify|mdbook|rspress|vocs|blume|"
    r"docfx|zudoku|scalar|redocly|stoplight|fern|confluence|notion|markdoc|mdx|asciidoc|docs-as-code"
)
DOCS_MOVE_RE = re.compile(
    r"\b(?:migrat\w*|mov(?:e|es|ed|ing)|switch\w*|convert\w*)\s+(?:[\w.-]+\s+){0,3}(?:docs|documentation)\b"
    r"(?=.*(?:\b(?:" + DOCS_TOOLS + r")\b|"
    r"\b(?:to|into)\s+(?:(?:a|an|the|its|our|own|new|separate|dedicated|standalone)\s+)*"
    r"(?:docs?\s+)?(?:site|website|repo|repository|portal|subdomain|domain|platform)\b))",
    re.IGNORECASE,
)
# Setup words that are about removing or repairing docs tooling, or about something else.
COMMIT_NOT_SETUP = re.compile(
    r"(^(?:\w+(?:\([^)]*\))?!?:\s*)?(?:remov|delet|revert|fix|clean|drop)\w*\b|^fix\b|\bdead code\b|\bsponsor)",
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


SECONDARY_LIMIT_WAIT = 65        # seconds to back off when GitHub does not say how long
SEARCH_PAUSE = 6.5               # seconds between searches; faster runs trip GitHub's secondary limit
SEARCH_COOLDOWN = 30             # extra seconds after a search that GitHub timed out on; a block often follows one
SEARCH_MAX_WAITS = 2             # rate-limit waits per search kind; the next block ends that search
SEARCH_MAX_FAILURES = 2          # other failed pages before that search ends
SEARCH_TIME_BUDGET = 540         # seconds of searching per kind
GH_MAX_WAITS = 12                # rate-limit waits per run; then remaining GitHub lookups are skipped

_rate_limit_lock = threading.Lock()
_rate_limit_waits = 0


def gh_get(url: str, params: Optional[dict] = None, timeout: int = 10, label: str = "", retry: bool = True) -> Optional[requests.Response]:
    """
    GitHub GET that logs failures and waits out a rate limit once. Waits are capped per run
    (GH_MAX_WAITS): a block that outlasts its wait would otherwise cost a minute per request.
    """
    global _rate_limit_waits
    tag = label or url
    if _rate_limit_waits >= GH_MAX_WAITS:
        return None
    for attempt in range(2):
        try:
            r = requests.get(url, headers=HEADERS, params=params, timeout=timeout)
        except Exception as exc:
            print(f"[!] {tag}: request error: {exc}", file=sys.stderr)
            return None
        if r.status_code in (403, 429) and attempt == 0 and retry:
            with _rate_limit_lock:
                _rate_limit_waits += 1
                last_wait = _rate_limit_waits == GH_MAX_WAITS
            if last_wait:
                print(f"::warning::GitHub rate-limited this run {GH_MAX_WAITS} times; skipping remaining GitHub lookups")
            retry_after = r.headers.get("Retry-After", "")
            reset = r.headers.get("X-RateLimit-Reset", "")
            if retry_after.isdigit():
                wait = int(retry_after)
            elif r.headers.get("X-RateLimit-Remaining", "") == "0" and reset.isdigit():
                wait = max(1, int(reset) - int(time.time()))
            else:
                # Secondary limit: the reset header belongs to the primary quota, so it is too short
                # here, and retrying early extends the block. GitHub asks for at least a minute.
                wait = SECONDARY_LIMIT_WAIT
            wait = min(wait + 1, 120)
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
        # Docs, package, store and blog hosts: a project's page there is not a company site.
        "readthedocs.io", "readthedocs.org", "gitbook.io", "mintlify.app", "mintlify.site", "docs.rs",
        "rubygems.org", "pkg.go.dev", "packagist.org", "nuget.org", "sourceforge.net", "huggingface.co",
        "medium.com", "substack.com", "wordpress.com", "blogspot.com", "dev.to", "arxiv.org", "doi.org",
        "google.com", "google.dev", "apple.com", "microsoft.com", "t.me",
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


def docs_status(has_docs: Optional[bool], checked: bool = True) -> str:
    """Page wording for a docs probe: "found", "none_found" or "unverified" (never probed or inconclusive)."""
    if has_docs:
        return "found"
    return "none_found" if has_docs is False and checked else "unverified"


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


_last_search_at = 0.0
_search_state: Dict[str, dict] = {}  # per search kind: started, waits, failures, stopped


def _search_page(kind: str, query: str, sort: str, page: int, label: str) -> Optional[dict]:
    """One page of GitHub search, or None. Ends the whole search kind when it is blocked or out of time."""
    global _last_search_at
    state = _search_state.setdefault(
        kind, {"started": time.monotonic(), "waits": 0, "failures": 0, "stopped": False}
    )
    if state["stopped"]:
        return None

    def stop(reason: str) -> None:
        state["stopped"] = True
        print(f"::warning::{kind} search stopped early ({reason}); using the results so far")

    if time.monotonic() - state["started"] > SEARCH_TIME_BUDGET:
        stop("time budget used")
        return None
    wait = _last_search_at + SEARCH_PAUSE - time.monotonic()
    if _last_search_at and wait > 0:
        time.sleep(wait)
    waits_before = _rate_limit_waits
    resp = gh_get(
        f"https://api.github.com/search/{kind}",
        params={"q": query, "sort": sort, "order": "desc", "per_page": 100, "page": page},
        timeout=20,
        label=label,
        retry=state["waits"] < SEARCH_MAX_WAITS,
    )
    _last_search_at = time.monotonic()
    waits_left = state["waits"] < SEARCH_MAX_WAITS
    state["waits"] += _rate_limit_waits - waits_before
    if resp is None:
        state["failures"] += 1
        if not waits_left or state["waits"] >= SEARCH_MAX_WAITS:
            stop("GitHub kept blocking it")
        elif state["failures"] >= SEARCH_MAX_FAILURES:
            stop("repeated failures")
        return None
    data = resp.json()
    if data.get("incomplete_results"):
        print(f"[!] {label}: GitHub returned incomplete results", file=sys.stderr)
        _last_search_at += SEARCH_COOLDOWN  # makes the next search wait longer
    return data


def gh_search_window(
    kind: str, terms: str, date_field: str, sort: str, days_back: int, max_pages: int, label: str,
) -> List[dict]:
    """
    Search the lookback window instead of only its newest page.

    The range has an upper bound because commit dates are author-controlled and future-dated
    commits (up to 2099) otherwise fill the newest-first results. Windows above GitHub's
    1,000-result cap are split, and pages are read round-robin so that a short page budget
    still samples every slice. When sorting by something other than the date, the best pages of
    the whole window are read instead. Coverage is logged.
    """
    end = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    start = end - datetime.timedelta(days=days_back)

    def stamp(moment: datetime.datetime) -> str:
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    def query(lo: datetime.datetime, hi: datetime.datetime) -> str:
        return f"{terms} {date_field}:{stamp(lo)}..{stamp(hi)}"

    first = _search_page(kind, query(start, end), sort, 1, label)
    pages_used = 1
    if first is None:
        return []
    total = int(first.get("total_count") or 0)
    found: Dict[str, dict] = {}

    def keep(items: List[dict]) -> None:
        for item in items:
            found[str(item.get("html_url") or item.get("url") or id(item))] = item

    keep(first.get("items") or [])
    if total <= 100:
        return list(found.values())
    if first.get("incomplete_results"):
        # GitHub timed out on this query. More pages of it are slow and bring on the secondary limit.
        print(f"    {label}: read {len(found)} of {total} results (1 page; GitHub timed out)")
        return list(found.values())

    if total <= 1000 or sort != date_field:
        slices = [[query(start, end), 2, total]]
    else:
        n = min(max_pages - 1, -(-total // 600))  # 600 leaves headroom for busier slices
        n = max(1, n)
        step = (end - start) / n
        slices = []
        for i in range(n):
            hi = end - step * i
            lo = end - step * (i + 1) + datetime.timedelta(seconds=1)
            slices.append([query(lo, hi), 1, None])

    while slices and pages_used < max_pages:
        remaining = []
        for q, page, slice_total in slices:
            if pages_used >= max_pages:
                break
            data = _search_page(kind, q, sort, page, label)
            pages_used += 1
            if data is None:
                if _search_state.get(kind, {}).get("stopped"):
                    remaining = []
                    break
                continue
            items = data.get("items") or []
            keep(items)
            slice_total = int(data.get("total_count") or 0) if slice_total is None else slice_total
            if items and not data.get("incomplete_results") and page < 10 and page * 100 < slice_total:
                remaining.append([q, page + 1, slice_total])
        slices = remaining

    print(f"    {label}: read {len(found)} of {total} results ({pages_used} pages)")
    return list(found.values())


GRAPHQL_REPO_FIELDS = """
  nameWithOwner stargazerCount isFork isArchived createdAt pushedAt homepageUrl description url
  owner {
    __typename login
    ... on Organization { orgRepos: repositories(privacy: PUBLIC) { totalCount } }
    ... on User { userRepos: repositories(privacy: PUBLIC, ownerAffiliations: OWNER) { totalCount } }
  }
"""


def _repo_meta_from_graphql(node: dict) -> dict:
    """Convert a GraphQL repository to the REST field names used by the filters."""
    owner = node.get("owner") or {}
    counts = owner.get("orgRepos") or owner.get("userRepos") or {}
    return {
        "full_name": node.get("nameWithOwner") or "",
        "stargazers_count": node.get("stargazerCount") or 0,
        "fork": node.get("isFork"),
        "archived": node.get("isArchived"),
        "created_at": node.get("createdAt") or "",
        "pushed_at": node.get("pushedAt") or "",
        "homepage": node.get("homepageUrl") or "",
        "description": node.get("description") or "",
        "html_url": node.get("url") or "",
        "owner": {"login": owner.get("login") or "", "type": owner.get("__typename") or "User"},
        "_owner_public_repos": counts.get("totalCount"),
    }


def fetch_github_repo_metas(full_names: List[str], org_cache: Dict[str, bool]) -> Dict[str, dict]:
    """
    Metadata for many repos, keyed by lowercase owner/repo. Uses GraphQL batches (about one
    quota point per batch) and fills org_cache, so the org-size check costs no extra request.
    Falls back to a capped number of REST calls when GraphQL is unavailable.
    """
    metas: Dict[str, dict] = {}
    names = list(dict.fromkeys(n for n in full_names if re.fullmatch(r"[\w.-]+/[\w.-]+", n)))
    fallback: List[str] = [] if GITHUB_TOKEN else list(names)

    failed_batches = 0
    for i in range(0, len(names) if GITHUB_TOKEN else 0, GRAPHQL_BATCH):
        batch = names[i:i + GRAPHQL_BATCH]
        if failed_batches >= GRAPHQL_MAX_FAILED:
            fallback.extend(batch)
            continue
        body = " ".join(
            f'r{n}: repository(owner: {json.dumps(full.split("/")[0])}, name: {json.dumps(full.split("/")[1])}) '
            f"{{ {GRAPHQL_REPO_FIELDS} }}"
            for n, full in enumerate(batch)
        )
        data = None
        for attempt in range(2):
            try:
                resp = requests.post(
                    "https://api.github.com/graphql", headers=HEADERS, json={"query": f"query {{ {body} }}"}, timeout=30,
                )
                if resp.status_code == 200:
                    reply = resp.json()
                    data = reply.get("data")  # deleted repos come back as null next to an errors list
                    if data:
                        break
                    problem = str(reply.get("errors"))[:200]
                else:
                    problem = f"HTTP {resp.status_code} {resp.text[:160]!r}"
            except (requests.RequestException, ValueError) as exc:
                problem = f"request error: {exc}"
            print(f"[!] GraphQL repo batch: {problem}", file=sys.stderr)
            if attempt == 0:
                time.sleep(10)
        if not data:
            failed_batches += 1
            fallback.extend(batch)
            continue
        for node in data.values():
            if not node:
                continue
            meta = _repo_meta_from_graphql(node)
            metas[meta["full_name"].lower()] = meta
            count = meta["_owner_public_repos"]
            if count is not None:
                login = meta["owner"]["login"].lower()
                org_cache[login] = count <= ORG_MAX_PUBLIC_REPOS and not is_blocked_org(login)

    if len(fallback) > REST_META_FALLBACK_MAX:
        print(
            f"[!] repo metadata: REST fallback covers {REST_META_FALLBACK_MAX} of {len(fallback)} repos",
            file=sys.stderr,
        )
    for full in fallback[:REST_META_FALLBACK_MAX]:
        meta = fetch_github_repo_meta(full)
        if meta:
            metas[full.lower()] = meta
    return metas


# ---------------------------------------------------------------------------
# GitHub Filtering & Traction Gates
# ---------------------------------------------------------------------------

def is_early_stage_repo(repo_data: dict) -> bool:
    """Filter out enterprise giants, personal blogs, awesome lists, and stale repos."""
    full_name = repo_data.get("full_name", "")
    owner = full_name.split("/")[0].lower() if "/" in full_name else ""
    description = repo_data.get("description") or ""

    if is_blocked_org(owner):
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
    """Exclude organizations with > ORG_MAX_PUBLIC_REPOS public repositories (mature enterprises)."""
    key = owner_login.lower()
    if key in cache:
        return cache[key]
    if is_blocked_org(key):
        cache[key] = False
        return False

    try:
        r = requests.get(f"https://api.github.com/users/{owner_login}", headers=HEADERS, timeout=5)
        if r.status_code == 200:
            public_repos = r.json().get("public_repos", 0)
            ok = public_repos <= ORG_MAX_PUBLIC_REPOS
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
    org_cache: Dict[str, bool] = {}

    # Strongest signals first: a blocked or slow run stops partway.
    moves = [
        ('"migrate docs"', "", "core"),
        ('"migrate documentation"', "", "core"),
        ('"move docs to"', "", "core"),
        ('"switch docs to"', "", "core"),
    ]
    platforms = [
        ("add mintlify", "Mintlify", "core"),
        ("migrate mintlify", "Mintlify", "core"),
        ("add docusaurus", "Docusaurus", "core"),
        ("migrate docusaurus", "Docusaurus", "core"),
        ("add mkdocs", "MkDocs", "core"),
        ("add vitepress docs", "VitePress", "core"),
        ("add starlight docs", "Astro / Starlight", "core"),
        ("add fumadocs", "Fumadocs", "core"),
        ("migrate fumadocs", "Fumadocs", "core"),
        ("antora", "Antora", "core"),
    ]
    # Start at a different platform each week, so a block does not always skip the same ones.
    turn = datetime.date.today().isocalendar()[1] * 3 % len(platforms)
    queries = moves + platforms[turn:] + platforms[:turn] + [
        ('"add llms.txt"', "AI / llms.txt", "aux"),
        ('"vale linter"', "Vale Linter", "aux"),
    ]

    # Best commit per repo: a docs-platform commit beats an llms.txt / Vale one, migration beats setup.
    best: Dict[str, Tuple[Tuple[int, int], dict, str, str, str]] = {}
    for q_term, default_platform, tier in queries:
        # Platform queries must name that platform in the first line; the rest must read as a migration.
        keyword = next((w for w in q_term.replace('"', "").split() if w not in ("add", "migrate")), "") if default_platform else ""
        items = gh_search_window(
            "commits", f"{q_term} merge:false", "committer-date", "committer-date",
            days_back, COMMIT_MAX_PAGES if tier == "core" else COMMIT_AUX_MAX_PAGES, f"commit search '{q_term}'",
        )
        for item in items:
            message = ((item.get("commit") or {}).get("message") or "").strip()
            first_line = message.splitlines()[0] if message else ""
            author = item.get("author") or {}
            author_name = ((item.get("commit") or {}).get("author") or {}).get("name", "") or ""
            if author.get("type") == "Bot" or "[bot]" in author_name.lower():
                continue
            if DEP_NOISE.search(first_line) or not SETUP_VERBS.search(first_line):
                continue
            # Commit search also matches the body, so require the docs subject in the first line.
            if not COMMIT_DOCS_SUBJECT.search(first_line):
                continue
            if COMMIT_NOT_SETUP.search(first_line):
                continue
            if keyword and keyword not in first_line.lower():
                continue
            if not keyword and not DOCS_MOVE_RE.search(first_line):
                continue
            repo = item.get("repository") or {}
            full_name = repo.get("full_name") or ""
            if not full_name or repo.get("fork"):
                continue
            rank = (int(tier == "core"), int(bool(MIGRATION_LANG.search(first_line))))
            key = full_name.lower()
            if key not in best or rank > best[key][0]:
                best[key] = (rank, item, first_line, default_platform, tier)

    metas = fetch_github_repo_metas([b[1]["repository"]["full_name"] for b in best.values()], org_cache)
    print(f"    {len(best)} repos with docs setup/migration commits; metadata for {len(metas)}")

    for key, (_rank, item, first_line, default_platform, tier) in best.items():
        meta = metas.get(key)
        if not meta or not is_early_stage_repo(meta):
            continue
        if not passes_traction_gate(meta, min_user_stars=COMMIT_MIN_STARS_USER, min_org_stars=COMMIT_MIN_STARS_ORG):
            continue
        owner_login = meta.get("owner", {}).get("login", "")
        if not check_org_size_ok(owner_login, org_cache):
            continue

        full_name = meta["full_name"]
        stars = meta.get("stargazers_count", 0)
        homepage = meta.get("homepage") or ""
        root_domain = extract_root_domain(homepage)

        platform = (
            platform_from_commit_message(first_line)
            or default_platform
            or probe_github_repo_platform(full_name)
            or "Custom / Other"
        )

        score = 50 if tier == "core" else 35
        parts = [f"{score} base ({platform} {'setup/migration ' if tier == 'core' else ''}commit)"]
        ladder = COMMIT_STAR_BONUS if tier == "core" else COMMIT_AUX_STAR_BONUS
        star_bonus = next((pts for minimum, pts in ladder if stars >= minimum), 0)
        if star_bonus:
            score += star_bonus
            parts.append(f"+{star_bonus} repo traction ({stars}★)")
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
            "_star_bonus": star_bonus,
            "category": "tooling_trend",
            "platform": platform,
            "score": min(score, 115),
            "score_breakdown": " · ".join(parts),
            "detail": detail[:260],
            "docs_status": "found" if platform not in AUX_PLATFORMS else "unverified",
        })

    leads.sort(key=lambda x: (-x["score"], -x["stars"], x["name"]))
    # One org often migrates all its repos at once; that is one opportunity.
    by_owner: Dict[str, dict] = {}
    for lead in leads:
        by_owner.setdefault(lead["repo"].split("/")[0], lead)
    leads = list(by_owner.values())
    if len(leads) > COMMIT_MAX_LEADS:
        print(f"    keeping the best {COMMIT_MAX_LEADS} of {len(leads)} commit leads")
    return leads[:COMMIT_MAX_LEADS]


HELP_WANTED_LABELS = {"help wanted", "good first issue", "contributions welcome"}


def issue_label_names(issue: dict) -> set:
    return {(lbl.get("name") or "").lower() for lbl in issue.get("labels") or [] if isinstance(lbl, dict)}


def collect_github_doc_issues(days_back: int = 14) -> List[dict]:
    """
    Find open issues explicitly asking for docs help or flagging doc drift.
    Note: GitHub /search/issues ignores `stars:`, so we filter by labels / title
    at query time and enforce `passes_traction_gate()` after fetching repo metadata.
    """
    leads: List[dict] = []
    org_cache: Dict[str, bool] = {}
    bots = "-author:app/dependabot -author:app/renovate -author:app/github-actions"
    search_queries = [
        ("writer requests",
         '("looking for a technical writer" OR "need a technical writer" OR "hiring a technical writer" '
         'OR "technical writer wanted" OR "need help with docs") in:title'),
        ("docs + help wanted", 'label:documentation,docs label:"help wanted","good first issue"'),
        ("docs titles",
         '("missing docs" OR "add documentation" OR "update docs" OR "doc drift" OR "getting started guide") in:title'),
        ("discussed docs issues", "label:documentation,docs comments:>0"),
    ]

    # Best issue per repo: writer request, then help wanted, then newest.
    best: Dict[str, Tuple[Tuple[int, int, str], dict]] = {}
    for label, terms in search_queries:
        for issue in gh_search_window(
            "issues", f"is:issue is:open {terms} {bots}", "created", "interactions",
            days_back, ISSUE_MAX_PAGES, f"issue search '{label}'",
        ):
            title = issue.get("title") or ""
            if CI_ISSUE_NOISE.search(title) or ISSUE_NON_DOCS_NOISE.search(title):
                continue
            if (issue.get("user") or {}).get("type") == "Bot":
                continue
            if not ISSUE_DOCS_TITLE.search(title):
                continue  # label said docs but the title is something else (e.g. bot upgrade PRs)
            full_name = "/".join((issue.get("repository_url") or "").split("/")[-2:])
            if "/" not in full_name:
                continue
            rank = (
                int(bool(WRITER_REQUEST_RE.search(title))),
                int(bool(issue_label_names(issue) & HELP_WANTED_LABELS)),
                issue.get("created_at") or "",
            )
            key = full_name.lower()
            if key not in best or rank > best[key][0]:
                best[key] = (rank, issue)

    metas = fetch_github_repo_metas(list(best), org_cache)
    print(f"    {len(best)} repos with open docs issues; metadata for {len(metas)}")

    picked: List[Tuple[Tuple[int, int, int], dict, dict]] = []
    for key, (rank, issue) in best.items():
        meta = metas.get(key)
        if not meta or not is_early_stage_repo(meta):
            continue
        if not passes_traction_gate(meta, min_user_stars=ISSUE_MIN_STARS_USER, min_org_stars=ISSUE_MIN_STARS_ORG):
            continue
        if not repo_recently_active(meta, ISSUE_MAX_REPO_IDLE_DAYS):
            continue
        owner_login = meta.get("owner", {}).get("login", "")
        if not check_org_size_ok(owner_login, org_cache):
            continue
        stars = meta.get("stargazers_count", 0)
        issue_author = (issue.get("user") or {}).get("login", "").lower()
        # Drop self-filed TODO issues on low-traction personal repos
        if issue_author == owner_login.lower() and stars < 25:
            continue
        picked.append(((rank[0], rank[1], stars), issue, meta))

    # Docs probes are slow, so cap before probing.
    picked.sort(key=lambda p: p[0], reverse=True)
    by_owner: Dict[str, Tuple[Tuple[int, int, int], dict, dict]] = {}
    for entry in picked:
        by_owner.setdefault(entry[2]["full_name"].split("/")[0].lower(), entry)
    picked = list(by_owner.values())
    if len(picked) > ISSUE_MAX_LEADS:
        print(f"    keeping the best {ISSUE_MAX_LEADS} of {len(picked)} issue leads")

    def build(entry: Tuple[Tuple[int, int, int], dict, dict]) -> dict:
        _rank, issue, meta = entry
        title = issue.get("title") or ""
        body = issue.get("body") or ""
        full_name = meta["full_name"]
        stars = meta.get("stargazers_count", 0)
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

        # Stars show attention, not a budget, so they matter less than the request itself.
        star_bonus = next((pts for minimum, pts in ISSUE_STAR_BONUS if stars >= minimum), 0)
        if star_bonus:
            score += star_bonus
            parts.append(f"+{star_bonus} repo traction ({stars}★)")

        label_names = issue_label_names(issue)
        if label_names & HELP_WANTED_LABELS:
            score += 15
            parts.append("+15 help wanted")

        if WRITER_REQUEST_RE.search(title):
            score += 15
            parts.append("+15 explicitly asks for a technical writer / docs help")

        if has_docs or root_domain:
            score += 10
            parts.append(f"+10 live site / docs ({platform})")

        return {
            "name": full_name,
            "domain": root_domain or "",
            "repo": full_name.lower(),
            "stars": stars,
            "url": issue.get("html_url", ""),
            "signal_type": "DOC_ISSUE_OPEN",
            "_star_bonus": star_bonus,
            "category": "outreach_lead",
            "platform": platform,
            "score": min(score, 115),
            "score_breakdown": " · ".join(parts),
            "detail": f"Open issue ({stars}★): {title}",
            "docs_status": docs_status(has_docs, checked=bool(root_domain)),
            "description": (meta.get("description") or "")[:200],
        }

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(build, picked[:ISSUE_MAX_LEADS]))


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
            "hn_points": points,
            "hn_url": f"https://news.ycombinator.com/item?id={hit.get('objectID')}" if hit.get("objectID") else "",
            "docs_status": docs_status(has_docs, checked=bool(root_domain)),
            "docs_evidence": evidence,
        })

    return leads


# ---------------------------------------------------------------------------
# Tunables for lead quality (adjust here instead of hunting through collectors)
# ---------------------------------------------------------------------------

ISSUE_MIN_STARS_USER = 30        # personal repos: docs issues below this are rarely worth a portfolio PR
ISSUE_MIN_STARS_ORG = 10
ISSUE_MAX_REPO_IDLE_DAYS = 90    # skip repos nobody has pushed to recently (PRs would sit unreviewed)
COMMIT_MIN_STARS_USER = 15       # docs-setup commits: startups' repos are young, so keep this low
COMMIT_MIN_STARS_ORG = 3

ISSUE_STAR_BONUS = ((5000, 15), (1000, 12), (100, 8), (15, 4))      # (minimum stars, points)
COMMIT_STAR_BONUS = ((1000, 25), (100, 20), (25, 10))
COMMIT_AUX_STAR_BONUS = ((250, 20), (25, 10))
NO_BUSINESS_PENALTY = 20         # GitHub and Show HN leads with no pricing, demo, careers page or job board
BUSINESS_CHECKED_SIGNALS = {"DOC_ISSUE_OPEN", "DOCS_CONFIG_ADDED", "SHOW_HN_DEVTOOL", "SDK_RELEASED", "HN_HIRING_COMPANY"}

ORG_MAX_PUBLIC_REPOS = 60        # owners with more than this are treated as mature enterprises

COMMIT_MAX_PAGES = 3             # search pages (100 results each) per commit query
COMMIT_AUX_MAX_PAGES = 1         # ...for the lower-scoring llms.txt and Vale queries
ISSUE_MAX_PAGES = 3              # search pages per issue query, most-discussed issues first
COMMIT_MAX_LEADS = 60            # best leads kept per collector, so fuller coverage does not flood the page
ISSUE_MAX_LEADS = 60
GRAPHQL_BATCH = 50               # repos per GraphQL metadata request
GRAPHQL_MAX_FAILED = 3           # failed batches before GraphQL is abandoned for that collector
REST_META_FALLBACK_MAX = 40      # REST lookups allowed when GraphQL is unavailable

YC_HIRING_MIN_TEAM = 10          # YC companies marked as hiring: big enough to pay a writer...
YC_HIRING_MAX_TEAM = 200         # ...small enough to lack a docs team
YC_HIRING_MIN_ENG = 3            # open engineering roles that qualify a developer product without a docs role
YC_HIRING_MAX_LEADS = 80

SDK_LOOKBACK_DAYS = 45           # a new SDK stays a reason to reach out for longer than one run
SDK_MIN_STARS = 2                # drops most empty and test repos
SDK_MAX_ORGS = 80                # organization profiles read per run
SDK_STAR_BONUS = ((100, 8), (25, 5))
HN_COMPANY_THREADS = 2           # monthly "Who is hiring?" threads read for companies
HN_COMPANY_MAX_ENG = 40          # more open engineering roles than this suggests a docs team already exists
ENG_JUMP = (3, 1.5)              # new engineering openings since the last run: count and ratio

STAR_RISING = (10, 0.02)         # new stars since the previous weekly run: count and share of the total
STAR_FAST = (25, 0.05)
SIGNAL_MEMORY_DAYS = 28          # how long an earlier run's signal can count as a second source
# States, not events: these count only while the current run still sees them.
CURRENT_ONLY_SIGNALS = {"DOC_ISSUE_OPEN", "HN_HIRING_DOCS", "HIRING_DOCS_ROLE"}

CARRY_OVER_DAYS = 15             # how long a failed collector's earlier leads stay on the site
CARRY_OVER_MIN_PREVIOUS = 8      # a smaller collector is only "failed" at zero
CARRY_OVER_MIN_RATIO = 0.25      # below this share of the previous run, a collector counts as failed

FULLTIME_MIN_TEAM = 10           # team size where a dedicated/founding writer becomes plausible
FULLTIME_MIN_STARS = 1000        # ...or a breakout repo (with a team of at least 6, or unknown)
FULLTIME_MIN_ENG_HIRES = 5       # ...or this many open engineering roles on their job board

ISSUE_DOCS_TITLE = re.compile(
    r"\b(docs?|documentation|documented|readme|guide|tutorial|quickstart|getting started|"
    r"api reference|reference|typos?|technical writer|writer|changelog|examples?)\b",
    re.IGNORECASE,
)
ISSUE_NON_DOCS_NOISE = re.compile(r"(dependenc|dependabot|renovate|\bbot\b|upgrade prs?|\bbump\b)", re.IGNORECASE)
# People asking for a writer. Bare "docs writer" / "technical-writer" titles are mostly AI-agent
# role names and job-scraper bots.
WRITER_REQUEST_RE = re.compile(
    r"((?:looking for|need(?:s|ed)?|hir(?:e|ing)|seeking|wanted:?)\s+(?:an?\s+)?(?:\w+\s+)?"
    r"(?:technical|tech|docs?|documentation)\s+writers?\b|"
    r"(?:technical|tech|docs?|documentation)\s+writers?\s+(?:wanted|needed)|"
    r"\b(?:need(?:s|ed)?|want(?:ed)?)\s+help\s+with\s+(?:the\s+)?(?:docs|documentation))",
    re.IGNORECASE,
)

# YC leads: greenfield only matters if the product has developer-facing surface area
YC_SOFTWARE_HINT = re.compile(
    r"\b(api|apis|sdk|sdks|cli|software|developers?|open[- ]source|agents?|llms?|saas|platform|mcp|code|coding)\b",
    re.IGNORECASE,
)
YC_HARDWARE_TERMS = re.compile(
    r"\b(air(?:plane|craft|line|port)s?|satellites?|drones?|data\s?cent(?:er|re)s?|wind|solar|"
    r"batter(?:y|ies)|manufactur\w*|robots?|robotics|chips?|semiconductors?|silicon|biotech|clinical|"
    r"therapeutic\w*|real\s+estate|insurance|trucking|freight|cargo|energy|fusion|nuclear|rockets?|"
    r"vehicles?|medical)\b",
    re.IGNORECASE,
)


def repo_recently_active(repo_data: dict, max_idle_days: int) -> bool:
    pushed = repo_data.get("pushed_at") or ""
    if not pushed:
        return True
    try:
        pushed_dt = datetime.datetime.fromisoformat(pushed.replace("Z", "+00:00"))
        return (datetime.datetime.now(datetime.timezone.utc) - pushed_dt).days <= max_idle_days
    except Exception:
        return True


# ---------------------------------------------------------------------------
# Hiring + commercial signals (free sources only: HN, company sites, public ATS feeds)
# ---------------------------------------------------------------------------

# Job titles only. Every alternative needs a role noun, so activities and nav links
# ("technical writing", "API documentation", "technical content") never count as a role.
DOCS_ROLE_RE = re.compile(
    r"(\btech(?:nical)?\s+writers?\b|\btechnical\s+communicators?\b|"
    r"\b(?:documentation|docs?)\s+(?:engineer|writer|editor|lead|manager|architect|specialist|owner|developer)s?\b|"
    r"\b(?:head|director|manager)\s+of\s+(?:docs|documentation)\b|"
    r"\b(?:api|developer|product|software)\s+documentation\s+\w*(?:writer|engineer|lead|manager|specialist)s?\b|"
    r"\btechnical\s+content\s+(?:\w+\s+)?(?:writer|engineer|editor|developer|strategist|lead|manager|marketer)s?\b|"
    r"\b(?:head|director)\s+of\s+technical\s+content\b)",
    re.IGNORECASE,
)
# "Documentation specialist" also exists outside software.
NON_TECH_DOCS_ROLE = re.compile(
    r"\b(clinical|medical|patient|coding documentation|loan|mortgage|trade|export|import|shipping|"
    r"customs|nurse|billing|quality document)\b",
    re.IGNORECASE,
)
# HN posts: a line that introduces openings, followed by the role itself.
HIRING_INTENT_RE = re.compile(
    r"\b(hiring|looking for|seeking|searching for|in need of|need(?:s|ed|ing)?|recruiting|"
    r"(?:open\s+)?(?:roles?|positions?|openings?)\s*(?::|include))",
    re.IGNORECASE,
)
# "SEEKING FREELANCER" posts often describe the work instead of naming a role.
DOCS_WORK_RE = re.compile(
    r"\b(technical\s+writing|(?:write|writing|rewrite|improve|create|creating|update|for|with)\s+(?:\w+\s+){0,3}"
    r"(?:docs|documentation))\b",
    re.IGNORECASE,
)
MAX_ROLE_TITLE_CHARS = 80
ADJACENT_ROLE_RE = re.compile(r"(developer\s+(?:advocate|relations|education|experience|evangelist)|devrel)", re.IGNORECASE)
ENG_ROLE_RE = re.compile(r"\b(engineer|developer|programmer|sre)\b", re.IGNORECASE)
CONTRACT_RE = re.compile(r"\b(contract(?:or)?|freelanc\w+|part[- ]time|temporary)\b", re.IGNORECASE)
REMOTE_RE = re.compile(r"\bremote\b", re.IGNORECASE)
EARLY_TEXT_RE = re.compile(
    r"\b(pre-?seed|seed|series\s+a|YC\s?[WSF]\d{2}|y\s?combinator|founding|early[- ]stage|small\s+team)\b",
    re.IGNORECASE,
)
COMMERCIAL_HINT_RE = re.compile(
    r"(book a demo|request a demo|get a demo|contact sales|start (?:your )?free trial)",
    re.IGNORECASE,
)
# The word "pricing" in running text says nothing. A link to a pricing page does.
PRICING_LINK_RE = re.compile(r"href=[\"'][^\"']*\bpricing\b", re.IGNORECASE)

ATS_PATTERNS = [
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_board(?:/js)?\?for=([A-Za-z0-9_-]+)", re.IGNORECASE)),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9_-]+)", re.IGNORECASE)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)", re.IGNORECASE)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)", re.IGNORECASE)),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9_-]+)", re.IGNORECASE)),
]
ATS_TOKEN_SKIP = {"embed", "jobs", "v1", "api", "js", "static", "assets", "www", "job_board", "widget"}
ATS_BOARD_URLS = {
    "greenhouse": "https://boards.greenhouse.io/{t}",
    "lever": "https://jobs.lever.co/{t}",
    "ashby": "https://jobs.ashbyhq.com/{t}",
    "workable": "https://apply.workable.com/{t}",
}
ATS_FEEDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{t}/jobs",
    "lever": "https://api.lever.co/v0/postings/{t}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{t}",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{t}",
}

COMPANY_URL_SKIP = (
    "news.ycombinator.com", "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com",
    "linkedin.com", "wellfound.com", "angel.co", "notion.site", "docs.google.com",
    "forms.gle", "calendly.com", "bit.ly", "t.co", "dover.com", "rippling.com", "bamboohr.com",
    "breezy.hr", "recruitee.com", "teamtailor.com", "personio.com", "personio.de",
    "smartrecruiters.com", "myworkdayjobs.com", "jobvite.com", "pinpointhq.com", "gem.com",
    "workatastartup.com", "join.com", "welcometothejungle.com", "typeform.com", "tally.so",
    "airtable.com", "medium.com", "substack.com", "techcrunch.com", "wikipedia.org",
    "grnh.se", "indeed.com", "lnkd.in", "glassdoor.com", "crunchbase.com",
)

HN_THREAD_KINDS = (
    ("hiring", "who is hiring"),
    ("freelancer", "freelancer? seeking freelancer"),
)
HN_DOCS_QUERIES = (
    "technical writer", "technical writing", "documentation engineer",
    "docs engineer", "technical communicator", "technical content", "documentation",
)
GENERIC_HN_SEGMENTS = re.compile(
    r"^(seeking freelancer|hiring|remote|onsite|on-?site|hybrid|full[- ]?time|part[- ]?time|"
    r"contract|freelance|us only|worldwide|visa)\b",
    re.IGNORECASE,
)


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", unquote(text or "").lower())


def page_identity(page_html: str) -> dict:
    """The site's own words about itself: {"names": [...], "summary": title and description}."""
    def meta(key: str) -> str:
        for tag in re.findall(r"<meta\b[^>]*>", page_html, re.IGNORECASE):
            if re.search(rf"(?:name|property)=[\"']{re.escape(key)}[\"']", tag, re.IGNORECASE):
                m = re.search(r"content=(\"[^\"]*\"|'[^']*')", tag, re.IGNORECASE)
                if m:
                    return html.unescape(m.group(1)[1:-1]).strip()
        return ""

    m = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.IGNORECASE | re.DOTALL)
    title = _strip_tags(m.group(1)) if m else ""
    description = meta("description") or meta("og:description")
    names = [meta("og:site_name")] + re.split(r"\s*[|:\u2013\u2014\u00b7]\s*|\s+-\s+", title)
    return {
        "names": [n for n in names if n and len(n) <= 30],
        "description": re.sub(r"\s+", " ", description or title)[:200],
        "summary": f"{title} {description}",
    }


def owns_board(token: str, domain: str, names: Iterable[str] = ()) -> bool:
    """
    True when a job board's ID looks like this company. Pages also link to the boards of customers,
    investors and partners, and those jobs must not be credited to the company.
    """
    board = _plain(token)
    labels = [_plain(x) for x in domain.lower().split(".")[:-1]] + [_plain(domain)]
    for own in labels + [_plain(n) for n in names]:
        if own and board == own:
            return True
        if min(len(own), len(board)) >= 4 and (own in board or board in own):
            return True
    return False


def find_ats(*blobs: str, domain: str = "", names: Iterable[str] = ()) -> Tuple[str, str]:
    """
    Find a public ATS board (Greenhouse, Lever, Ashby, Workable) referenced in page HTML or a URL.
    With a domain, boards that belong to someone else are skipped.
    """
    for blob in blobs:
        if not blob:
            continue
        for ats, pattern in ATS_PATTERNS:
            for m in pattern.finditer(blob):
                token = m.group(1)
                if token.lower() in ATS_TOKEN_SKIP or (domain and not owns_board(token, domain, names)):
                    continue
                return ats, token
    return "", ""


def list_ats_jobs(ats: str, token: str) -> Optional[List[dict]]:
    """List open roles from a public ATS feed. Returns None if the feed could not be read."""
    resp = _fetch(ATS_FEEDS[ats].format(t=token), timeout=8)
    if resp is None or resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None

    jobs: List[dict] = []
    if ats == "greenhouse" and isinstance(data, dict):
        for j in data.get("jobs", []):
            jobs.append({"title": j.get("title") or "", "url": j.get("absolute_url") or "", "commitment": ""})
    elif ats == "lever" and isinstance(data, list):
        for j in data:
            jobs.append({
                "title": j.get("text") or "",
                "url": j.get("hostedUrl") or "",
                "commitment": (j.get("categories") or {}).get("commitment") or "",
            })
    elif ats == "ashby" and isinstance(data, dict):
        for j in data.get("jobs", []):
            jobs.append({
                "title": j.get("title") or "",
                "url": j.get("jobUrl") or "",
                "commitment": j.get("employmentType") or "",
            })
    elif ats == "workable" and isinstance(data, dict):
        for j in data.get("jobs", []):
            jobs.append({"title": j.get("title") or "", "url": j.get("url") or j.get("shortlink") or "", "commitment": ""})
    else:
        return None
    return [j for j in jobs if j["title"]]


def is_docs_role_title(title: str) -> bool:
    return bool(DOCS_ROLE_RE.search(title)) and not NON_TECH_DOCS_ROLE.search(title)


def _strip_tags(markup: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", markup))).strip()


def json_ld_jobs(page_html: str) -> List[dict]:
    """Unexpired schema.org JobPosting entries: [{title, url, org, commitment}]."""
    jobs: List[dict] = []

    def walk(node) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        kind = node.get("@type")
        if "JobPosting" in (kind if isinstance(kind, list) else [kind]):
            expires = str(node.get("validThrough") or "")[:10]
            if not expires or expires >= datetime.date.today().isoformat():
                org = node.get("hiringOrganization") or ""
                if isinstance(org, list):
                    org = org[0] if org else ""
                commitment = node.get("employmentType") or ""
                jobs.append({
                    "title": _strip_tags(str(node.get("title") or node.get("name") or "")),
                    "url": node["url"] if isinstance(node.get("url"), str) else "",
                    "org": str((org.get("name") if isinstance(org, dict) else org) or ""),
                    "commitment": " ".join(map(str, commitment)) if isinstance(commitment, list) else str(commitment),
                })
            return
        for value in node.values():
            if isinstance(value, (list, dict)):
                walk(value)

    for m in re.finditer(
        r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", page_html, re.IGNORECASE | re.DOTALL
    ):
        try:
            walk(json.loads(m.group(1)))
        except ValueError:
            continue
    return [j for j in jobs if j["title"]]


def _org_matches_domain(org: str, domain: str) -> bool:
    """False when a page lists another employer's jobs (for example, the company runs a job board)."""
    name = re.sub(r"[^a-z0-9]", "", org.lower())
    stem = re.sub(r"[^a-z0-9]", "", domain.lower().split(".")[0])
    return not name or name in stem or stem in name


def visible_role_titles(page_html: str) -> List[str]:
    """
    Docs-role titles that stand alone in an element (a job-list heading, not a phrase in a paragraph).
    Unstructured, so callers must treat these as possible roles only.
    """
    visible = re.sub(
        r"<!--.*?-->|<(script|style|noscript|template)\b.*?</\1\s*>", " ", page_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    found: List[str] = []
    for segment in re.split(r"<[^>]+>", visible):
        title = re.sub(r"\s+", " ", html.unescape(segment)).strip()
        if (
            title and len(title) <= MAX_ROLE_TITLE_CHARS and not title.endswith((".", "!", "?", ","))
            and len(title.split()) <= 9 and is_docs_role_title(title) and title not in found
        ):
            found.append(title)
    return found


def classify_roles(titles: List[str]) -> Tuple[List[str], List[str], int]:
    docs = [t for t in titles if is_docs_role_title(t)]
    adjacent = [t for t in titles if ADJACENT_ROLE_RE.search(t) and t not in docs]
    eng = [
        t for t in titles
        if ENG_ROLE_RE.search(t) and not ADJACENT_ROLE_RE.search(t) and not DOCS_ROLE_RE.search(t)
    ]
    return docs, adjacent, len(eng)


def _apply_jobs(out: dict, jobs: List[dict], source: str) -> None:
    docs, adjacent, eng = classify_roles([j["title"] for j in jobs])
    docs = list(dict.fromkeys(docs))
    docs_jobs = [j for j in jobs if j["title"] in docs]
    out["docs_roles"] = docs[:5]
    out["adjacent_roles"] = adjacent[:5]
    out["devrel_url"] = next((j["url"] for j in jobs if adjacent and j["title"] == adjacent[0]), "")
    out["eng_roles"] = eng
    # Contract terms count only on the docs roles; a contract recruiter says nothing about writers.
    out["contract_roles"] = sum(
        1 for j in docs_jobs if CONTRACT_RE.search(f"{j.get('commitment') or ''} {j['title']}")
    )
    out["role_urls"] = {j["title"]: j["url"] for j in docs_jobs if j["url"]}
    out["role_source"] = source if docs else ""


def probe_company_site(root_domain: Optional[str]) -> dict:
    """
    Cheap commercial + hiring probe of a company's own site.
    Looks for pricing/demo language, a careers page, a public ATS board, and open docs/writer roles.
    """
    out: dict = {
        "commercial": False, "has_pricing": False, "careers_url": "", "ats": "", "ats_token": "",
        "docs_roles": [], "adjacent_roles": [], "eng_roles": 0, "contract_roles": 0, "role_urls": {},
        "possible_roles": [], "role_source": "", "reachable": False, "has_cta": False, "devrel_url": "",
        "description": "", "summary": "", "names": [],
    }
    if not root_domain:
        return out

    home = _fetch(f"https://{root_domain}", timeout=4)
    home_html = home.text[:300000] if home is not None and home.status_code == 200 else ""
    home_snip = home_html[:5000]
    out["reachable"] = bool(home_html)
    identity = page_identity(home_html)
    out.update(identity)
    if COMMERCIAL_HINT_RE.search(home_html):
        out["has_cta"] = out["commercial"] = True
    if PRICING_LINK_RE.search(home_html):
        out["has_pricing"] = out["commercial"] = True

    pricing = _fetch(f"https://{root_domain}/pricing", timeout=4)
    if (
        pricing is not None and pricing.status_code == 200
        and "/pricing" in pricing.url and pricing.text[:5000] != home_snip
    ):
        out["has_pricing"] = True
        out["commercial"] = True

    candidates: List[str] = []
    m = re.search(
        r"href=[\"']([^\"']*(?:careers|/jobs|join-us|work-with-us)[^\"']*)[\"']", home_html, re.IGNORECASE
    )
    if m:
        candidates.append(urljoin(f"https://{root_domain}/", html.unescape(m.group(1))))
    candidates += [
        f"https://{root_domain}/careers",
        f"https://{root_domain}/jobs",
        f"https://careers.{root_domain}",
        f"https://jobs.{root_domain}",
    ]

    careers_html = ""
    redirected = ("", "")  # the company's own careers address leads to this board, so it is theirs
    tried = set()
    for url in candidates:
        if url in tried:
            continue
        tried.add(url)
        host = urlparse(url).netloc.lower()
        is_ats_host = any(k in host for k in ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com"))
        if is_ats_host and not find_ats(url, domain=root_domain, names=identity["names"])[0]:
            continue  # someone else's board
        resp = _fetch(url, timeout=4)
        if resp is None or resp.status_code != 200:
            continue
        if resp.text[:5000] == home_snip and not is_ats_host:
            continue  # soft 404 / SPA shell
        out["careers_url"] = resp.url
        careers_html = resp.text[:300000]
        if not is_ats_host:
            redirected = find_ats(resp.url)
        break

    ats, token = redirected if redirected[0] else find_ats(
        out["careers_url"], careers_html, home_html, domain=root_domain, names=identity["names"]
    )
    if ats:
        out["ats"], out["ats_token"] = ats, token
        if not out["careers_url"]:
            out["careers_url"] = ATS_BOARD_URLS[ats].format(t=token)
        out["commercial"] = True
        jobs = list_ats_jobs(ats, token)
        if jobs is not None:
            _apply_jobs(out, jobs, ats.title())
            return out

    if careers_html:
        out["commercial"] = True
        jobs = [j for j in json_ld_jobs(careers_html) if _org_matches_domain(j["org"], root_domain)]
        _apply_jobs(out, jobs, "JobPosting data")
        if not out["docs_roles"]:
            # No structured listing: show it as "possible", never as hiring evidence.
            out["possible_roles"] = visible_role_titles(careers_html)[:3]
    return out


_site_cache: Dict[str, dict] = {}


def cached_company_site(domain: str) -> dict:
    """probe_company_site once per run, so a collector and the enrichment step can share the result."""
    if domain not in _site_cache:
        _site_cache[domain] = probe_company_site(domain)
    return _site_cache[domain]


def apply_business_check(lead: dict, commercial: bool, known: bool = True) -> None:
    """
    Reward signs of a business. Without any, GitHub and Show HN leads are probably unpaid work.
    known is False when the site could not be read, which says nothing either way.
    """
    parts = [lead["score_breakdown"]] if lead.get("score_breakdown") else []
    star_bonus = lead.pop("_star_bonus", 0)
    lead["commercial"] = commercial
    if commercial:
        lead["score"] = min(115, lead["score"] + 5)
        parts.append("+5 commercial signals (pricing / careers / ATS)")
    elif known and lead.get("signal_type") in BUSINESS_CHECKED_SIGNALS:
        cut = star_bonus - star_bonus // 2
        if cut:
            parts.append(f"-{cut} star points halved (no signs of a business)")
        lead["score"] = max(20, lead["score"] - cut - NO_BUSINESS_PENALTY)
        parts.append(f"-{NO_BUSINESS_PENALTY} no signs of a business (hobby / OSS?)")
    lead["score_breakdown"] = " · ".join(parts)


def pay_signs(info: dict) -> List[str]:
    """What on the company's own site suggests that it has money to spend."""
    signs = []
    if info.get("has_pricing"):
        signs.append("pricing page")
    if info.get("has_cta"):
        signs.append("sells through demos or trials")
    n = int(info.get("eng_roles") or 0)
    if n:
        signs.append(f"{n} open engineering role{'' if n == 1 else 's'}")
    elif info.get("careers_url"):
        signs.append("careers page")
    return signs


def enrich_with_site_signals(leads: List[dict], max_domains: int = 600) -> List[dict]:
    """
    Probe each lead's domain for commercial + hiring signals. Adjusts scores in place and
    returns extra HIRING_DOCS_ROLE leads for companies with an open docs/writer role.
    """
    by_domain: Dict[str, List[dict]] = {}
    for lead in leads:
        d = (lead.get("domain") or "").strip().lower()
        if d:
            by_domain.setdefault(d, []).append(lead)
        else:
            apply_business_check(lead, False)
    domains = list(by_domain)[:max_domains]
    print(f"    -> probing {len(domains)} company domains for careers / ATS / pricing signals")

    def work(domain: str) -> Tuple[str, Optional[dict]]:
        try:
            return domain, cached_company_site(domain)
        except Exception as exc:
            print(f"[!] site probe failed for {domain}: {exc}", file=sys.stderr)
            return domain, None

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(work, domains))

    extra: List[dict] = []
    for domain, info in results:
        if not info:
            continue
        group = by_domain[domain]
        for lead in group:
            if info["careers_url"] and not lead.get("careers_url"):
                lead["careers_url"] = info["careers_url"]
            lead["hiring_engineers"] = info["eng_roles"]
            if info["possible_roles"]:
                lead["possible_roles"] = info["possible_roles"]
            apply_business_check(lead, bool(info["commercial"]), known=info.get("reachable", True))
            lead["pay_signs"] = pay_signs(info)
            if info.get("adjacent_roles"):
                lead["devrel_roles"] = info["adjacent_roles"][:3]
                lead["devrel_url"] = info.get("devrel_url", "")
                if lead.get("signal_type") != "YC_HIRING":  # that collector already counts it
                    lead["score"] = min(115, lead["score"] + 5)
                    lead["score_breakdown"] += f" · +5 hiring in developer relations ({info['adjacent_roles'][0]})"
            if info["eng_roles"] >= 3:
                lead["score"] = min(115, lead["score"] + 5)
                lead["score_breakdown"] += f" · +5 hiring {info['eng_roles']} engineers"

        titles = info["docs_roles"]
        if titles:
            base = group[0]
            score = 85
            parts = [f"85 base (open docs role: {titles[0]})"]
            if base.get("early_stage"):
                score += 5
                parts.append("+5 early-stage")
            if info["has_pricing"]:
                score += 5
                parts.append("+5 pricing page (real product)")
            if info["contract_roles"]:
                score += 5
                parts.append("+5 docs role is contract / part-time")
            extra.append({
                "name": base["name"],
                "domain": domain,
                "repo": base.get("repo", ""),
                "stars": base.get("stars", 0),
                "url": info["role_urls"].get(titles[0]) or info["careers_url"] or base["url"],
                "signal_type": "HIRING_DOCS_ROLE",
                "category": "outreach_lead",
                "platform": base.get("platform", "Greenfield / None"),
                "score": min(score, 115),
                "score_breakdown": " · ".join(parts),
                "detail": f"Hiring: {', '.join(titles[:3])} (via {info['role_source']})",
                "careers_url": info["careers_url"],
                "hiring_roles": titles[:5],
                "role_url": info["role_urls"].get(titles[0]) or info["careers_url"],
                "docs_status": base.get("docs_status", ""),
                "docs_evidence": base.get("docs_evidence", ""),
                "commercial": True,
                "pay_signs": pay_signs(info),
                "hiring_engineers": info["eng_roles"],
                "early_stage": bool(base.get("early_stage")),
                "batch": base.get("batch", ""),
                "team_size": base.get("team_size", ""),
                "yc_url": base.get("yc_url", ""),
            })
    for lead in leads:  # leads that were never probed
        lead.pop("_star_bonus", None)
    return extra


def _hn_search(endpoint: str, params: dict) -> List[dict]:
    try:
        resp = requests.get(
            f"https://hn.algolia.com/api/v1/{endpoint}", params=params, timeout=15,
            headers={"User-Agent": HEADERS["User-Agent"]},
        )
        if resp.status_code != 200:
            print(f"[!] HN search HTTP {resp.status_code} for {params.get('query') or params.get('tags')}", file=sys.stderr)
            return []
        return resp.json().get("hits", [])
    except Exception as exc:
        print(f"[!] HN search error: {exc}", file=sys.stderr)
        return []


def _first_company_domain(hrefs: List[str]) -> Tuple[Optional[str], str]:
    for raw in hrefs:
        url = html.unescape(raw)
        if url.lower().startswith("mailto:"):
            continue
        host = urlparse(url).netloc.lower()
        if any(host == s or host.endswith("." + s) for s in COMPANY_URL_SKIP):
            continue
        domain = extract_root_domain(url)
        if domain:
            return domain, url
    return None, ""


def hn_role_line(text: str, kind: str) -> Optional[str]:
    """
    The line of an HN post that names a docs role as an opening, or None.
    Accepts the header line, a short line that starts with the role, or explicit hiring language
    before the role in the same sentence. A passing mention in a requirements list does not count.
    """
    lines = text.splitlines()
    if kind == "freelancer" and DOCS_WORK_RE.search(lines[0]):
        return lines[0]
    for idx, line in enumerate(lines):
        for m in DOCS_ROLE_RE.finditer(line):
            if NON_TECH_DOCS_ROLE.search(line[max(0, m.start() - 40):m.end() + 40]):
                continue
            if idx == 0:
                return line
            before = line[:m.start()]
            # The role must end its phrase ("Technical Writer | Remote"), not start a sentence about writers.
            ends_phrase = re.match(r"\s*(?:$|[|,;:(/&@.\-\u2013\u2014])", line[m.end():])
            if ends_phrase and len(line) <= 140 and len(re.sub(r"^[\s\-*\u2022\u2013\u2014\d.)(]+", "", before).split()) <= 3 and not re.search(
                r"\b(with|our|and|or|as|to|for|by|from|like)\s*$", before, re.IGNORECASE
            ):
                return line
            sentence = re.split(r"[.!?]\s", before)[-1]
            intent = HIRING_INTENT_RE.search(sentence)
            if intent and not re.search(r"\b(with|work\w*|alongside|partner\w*|collaborat\w*)\b", sentence[intent.end():], re.IGNORECASE):
                return line
        if kind == "freelancer" and HIRING_INTENT_RE.search(line) and DOCS_WORK_RE.search(line):
            return line
    return None


def _hn_text(raw: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw.replace("<p>", "\n")))
    return "\n".join(re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines() if ln.strip())


def _hn_company_name(text: str) -> str:
    """The employer's name from a post's header line ("Acme (https://acme.com) | Engineer | Remote")."""
    first = re.sub(r"\(?\s*(?:https?://|www\.)\S+", " | ", text.splitlines()[0])
    segments = [seg.strip(" -\u2013\u2014,:()") for seg in re.split(r"\s*[|•]\s*|\s+(?:--|\u2013|\u2014)\s+", first)]
    segments = [seg for seg in segments if seg and not GENERIC_HN_SEGMENTS.match(seg)]
    name = re.sub(r"\s*\([^)]*\)?\s*$", "", segments[0]).strip() if segments else ""
    return (name or "HN employer")[:60]


def _matching_name(header: str, domain: str, site_names: List[str]) -> str:
    """Headers do not always start with the employer, so prefer whichever name resembles the domain."""
    for name in [header] + site_names:
        if owns_board(name, domain):
            return name
    return domain


def _hn_comment_to_lead(hit: dict, kind: str, month: str) -> Optional[dict]:
    raw = hit.get("comment_text") or ""
    hrefs = re.findall(r"href=\"([^\"]+)\"", raw)
    text = _hn_text(raw)
    if not text:
        return None
    if kind == "freelancer" and "seeking freelancer" not in text[:120].lower():
        return None  # "SEEKING WORK" posts are writers, not employers
    role_line = hn_role_line(text, kind)
    if role_line is None:
        return None

    name = _hn_company_name(text)

    domain, _site = _first_company_domain(hrefs)
    role_line = role_line[:160]
    oid = str(hit.get("objectID"))
    hn_url = f"https://news.ycombinator.com/item?id={oid}"
    posted = (hit.get("created_at") or "")[:10]

    if kind == "freelancer":
        score, parts = 80, ["80 base (HN: company seeking a freelancer, docs-related)"]
        label = "Freelancer thread"
    else:
        score, parts = 70, ["70 base (HN Who is hiring: docs/writer role)"]
        label = "Who is hiring"
        if CONTRACT_RE.search(text):
            score += 10
            parts.append("+10 contract / freelance / part-time language")
    if REMOTE_RE.search(text):
        score += 5
        parts.append("+5 remote-friendly")
    early = bool(EARLY_TEXT_RE.search(text))
    if early:
        score += 5
        parts.append("+5 early-stage language (seed / YC / founding)")
    if domain:
        score += 5
        parts.append("+5 company site listed")

    return {
        "name": name,
        "domain": domain or "",
        "repo": "",
        "stars": 0,
        "url": hn_url,
        "hn_url": hn_url,
        "signal_type": "HN_HIRING_DOCS",
        "category": "outreach_lead",
        "platform": "Unknown (no domain)",
        "docs_status": "unverified",
        "early_stage": early,
        "score": min(score, 115),
        "score_breakdown": " · ".join(parts),
        "detail": f"HN {label} ({month or posted}, posted {posted}): {role_line}",
    }


def collect_hn_hiring_threads(threads_per_kind: int = 2) -> List[dict]:
    """
    Docs/writer roles in HN's monthly 'Who is hiring?' and 'Freelancer? Seeking freelancer?' threads.
    Free Algolia API; contact details stay on the HN post (no emails are copied here).
    """
    stories = _hn_search("search_by_date", {"tags": "story,author_whoishiring", "hitsPerPage": 30})
    picked: List[Tuple[str, dict]] = []
    for kind, needle in HN_THREAD_KINDS:
        n = 0
        for story in stories:
            if needle in (story.get("title") or "").lower():
                picked.append((kind, story))
                n += 1
                if n >= threads_per_kind:
                    break

    leads: List[dict] = []
    seen_ids = set()
    for kind, story in picked:
        sid = str(story.get("objectID"))
        m = re.search(r"\(([^)]+)\)", story.get("title") or "")
        month = m.group(1) if m else ""
        for query in HN_DOCS_QUERIES:
            hits = _hn_search(
                "search_by_date",
                {"tags": f"comment,story_{sid}", "query": query, "hitsPerPage": 100},
            )
            for hit in hits:
                oid = str(hit.get("objectID"))
                if oid in seen_ids or str(hit.get("parent_id")) != sid:
                    continue  # top-level posts only
                lead = _hn_comment_to_lead(hit, kind, month)
                if lead:
                    seen_ids.add(oid)
                    leads.append(lead)

    def probe(lead: dict) -> None:
        if not lead.get("domain"):
            return
        try:
            platform, evidence, has_docs = probe_docs_infrastructure(lead["domain"])
            lead["platform"] = platform
            lead["docs_status"] = docs_status(has_docs)
            lead["docs_evidence"] = evidence
            lead["detail"] += f" ({evidence})"
        except Exception as exc:
            print(f"[!] HN lead probe failed for {lead['domain']}: {exc}", file=sys.stderr)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(probe, leads))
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


def collect_yc_companies(limit: int = 200) -> List[dict]:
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

    # Companies that are hiring first, then developer products, then teams that could pay for help.
    def team_rank(c: dict) -> int:
        team = _as_int(c.get("team_size"))
        if team is None:
            return 2
        return 0 if team >= 4 else 1 if team >= 2 else 3

    filtered.sort(key=lambda c: (
        not c.get("isHiring"), not c.get("_dev_strong"), team_rank(c), c.get("_batch_rank", 99),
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
            repo_slug, repo_stars = discover_yc_github_repo(name, comp.get("slug") or "", root_domain)
            software_hint = bool(comp.get("_dev_strong")) or bool(repo_slug) or bool(YC_SOFTWARE_HINT.search(one_liner))
            hardware = bool(YC_HARDWARE_TERMS.search(one_liner)) and not repo_slug and not YC_SOFTWARE_HINT.search(one_liner)

            if has_docs is False and root_domain:
                if hardware:
                    score += 2
                    parts.append("+2 no docs, but looks like a hardware / non-software product")
                elif software_hint:
                    score += 16
                    parts.append("+16 greenfield docs opportunity (developer-facing)")
                else:
                    score += 8
                    parts.append("+8 greenfield docs (developer-facing not confirmed)")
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

            # Stars measure attention, not docs need, so the ladder is gentler and is halved
            # when the company already runs an established docs platform.
            if repo_slug:
                if repo_stars >= 5000:
                    bonus, tag = 12, "breakout"
                elif repo_stars >= 1000:
                    bonus, tag = 9, "major"
                elif repo_stars >= 100:
                    bonus, tag = 6, "active"
                elif repo_stars >= 25:
                    bonus, tag = 4, "public"
                else:
                    bonus, tag = 2, "verified org,"
                note = ""
                if has_docs is True and platform in ESTABLISHED_PLATFORMS:
                    bonus = max(1, bonus // 2)
                    note = " (halved: docs already established)"
                score += bonus
                parts.append(f"+{bonus} {tag} GitHub repo ({repo_slug}, {repo_stars}★){note}")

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
                "new_batch": batch_rank == 0,
                "yc_url": f"https://www.ycombinator.com/companies/{comp['slug']}" if comp.get("slug") else "",
                "score": min(score, 115),
                "score_breakdown": " · ".join(parts),
                "detail": detail,
                "description": one_liner[:200],
                "docs_status": docs_status(has_docs, checked=bool(root_domain)),
                "docs_evidence": evidence,
            }
        except Exception as exc:
            print(f"[!] YC probe failed for {comp.get('name')}: {exc}", file=sys.stderr)
            return None

    # Probes are I/O bound (DNS + HTTP), so run them concurrently.
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(build, selected))
    return [r for r in results if r]


YC_HIRING_URL = "https://yc-oss.github.io/api/companies/hiring.json"
# Products whose users read docs. Narrower than YC_DEV_TERMS, which also matches most AI companies.
YC_DOCS_PRODUCT = re.compile(
    r"\b(developers?|dev[- ]?tools?|apis?|sdks?|cli|(?:cloud|data|ai|software)\s+infrastructure|open[- ]source|devops|"
    r"observability|databases?)\b",
    re.IGNORECASE,
)


def collect_yc_hiring() -> List[dict]:
    """
    YC companies of any batch that YC marks as hiring, with YC_HIRING_MIN_TEAM-YC_HIRING_MAX_TEAM people.
    Kept when their site shows a docs role (or possible one), or when they build a developer product and
    are hiring engineers or developer-relations people. No GitHub lookups.
    """
    try:
        resp = requests.get(YC_HIRING_URL, timeout=20, headers={"User-Agent": HEADERS["User-Agent"]})
        if resp.status_code != 200:
            print(f"[!] YC hiring list: HTTP {resp.status_code}", file=sys.stderr)
            return []
        companies = resp.json()
    except (requests.RequestException, ValueError) as exc:
        print(f"[!] YC hiring list: {exc}", file=sys.stderr)
        return []

    by_domain: Dict[str, dict] = {}
    for c in companies:
        team = _as_int(c.get("team_size"))
        domain = extract_root_domain(c.get("website") or "")
        if (
            domain and c.get("status") in (None, "", "Active")
            and team is not None and YC_HIRING_MIN_TEAM <= team <= YC_HIRING_MAX_TEAM
        ):
            by_domain.setdefault(domain, c)

    def inspect(domain: str) -> Optional[Tuple[tuple, str, dict, bool]]:
        c = by_domain[domain]
        try:
            info = cached_company_site(domain)
        except Exception as exc:
            print(f"[!] YC hiring site probe failed for {domain}: {exc}", file=sys.stderr)
            return None
        text = " ".join([
            str(c.get("subindustry") or ""), " ".join(map(str, c.get("tags") or [])), str(c.get("one_liner") or ""),
        ])
        hardware = YC_HARDWARE_TERMS.search(str(c.get("one_liner") or ""))
        dev = bool(YC_DOCS_PRODUCT.search(text)) and not hardware
        has_role = bool(info["docs_roles"] or info["possible_roles"])
        staffing = info["eng_roles"] >= YC_HIRING_MIN_ENG or bool(info["adjacent_roles"])
        if not (has_role or (dev and staffing)):
            return None
        rank = (
            bool(info["docs_roles"]), bool(info["possible_roles"]), bool(info["adjacent_roles"]),
            min(info["eng_roles"], 10), domain,
        )
        return rank, domain, info, dev

    with ThreadPoolExecutor(max_workers=16) as pool:
        kept = [x for x in pool.map(inspect, by_domain) if x]
    kept.sort(key=lambda x: x[0], reverse=True)
    print(f"    -> {len(by_domain)} hiring YC companies checked, {len(kept)} relevant, keeping {min(len(kept), YC_HIRING_MAX_LEADS)}")

    def build(entry: Tuple[tuple, str, dict, bool]) -> dict:
        _rank, domain, info, dev = entry
        c = by_domain[domain]
        team = _as_int(c.get("team_size"))
        batch = c.get("batch") or ""
        platform, evidence, has_docs = probe_docs_infrastructure(domain, site_url=c.get("website") or "")
        score, parts = 45, ["45 base (YC company marked as hiring)"]

        def add(points: int, why: str) -> None:
            nonlocal score
            score += points
            parts.append(f"+{points} {why}")

        if team <= 50:
            add(10, f"team of {team}")
        else:
            add(6, f"larger team ({team})")
        if dev:
            add(8, "developer-facing product")
        if info["adjacent_roles"]:
            add(5, f"hiring in developer relations ({info['adjacent_roles'][0]})")
        if info["eng_roles"] >= FULLTIME_MIN_ENG_HIRES:
            add(5, f"hiring {FULLTIME_MIN_ENG_HIRES} or more engineers")
        if has_docs is False and dev:
            add(10, "no docs site found on a developer product")
        elif has_docs is True and platform not in ESTABLISHED_PLATFORMS:
            add(6, "custom or early docs")
        one_liner = (c.get("one_liner") or "").strip()
        return {
            "name": f"{c.get('name') or domain} ({batch})" if batch else (c.get("name") or domain),
            "domain": domain,
            "repo": "",
            "stars": 0,
            "url": c.get("website") or f"https://{domain}",
            "signal_type": "YC_HIRING",
            "category": "outreach_lead",
            "platform": platform,
            "batch": batch,
            "team_size": team,
            "early_stage": False,
            "yc_url": c.get("url") or "",
            "score": min(score, 115),
            "score_breakdown": " · ".join(parts),
            "detail": f"YC {batch}: {one_liner} · team of {team} ({evidence})",
            "description": one_liner[:200],
            "docs_status": docs_status(has_docs),
            "docs_evidence": evidence,
        }

    with ThreadPoolExecutor(max_workers=12) as pool:
        return list(pool.map(build, kept[:YC_HIRING_MAX_LEADS]))


def docs_need_points(status: Optional[bool], platform: str) -> Tuple[int, str]:
    """Shared by the two collectors below: how much room the docs check suggests there is."""
    if status is False:
        return 12, "no docs site found"
    if status is None:
        return 4, "docs not verified"
    if platform in ESTABLISHED_PLATFORMS:
        return 2, f"docs already on {platform}"
    return 8, "custom or early docs"


def collect_hn_companies(threads: int = HN_COMPANY_THREADS) -> List[dict]:
    """
    Companies with a developer product that are hiring for anything in HN's "Who is hiring?" threads.
    The post shows money and growth. Whether users need docs is judged from the company's own homepage,
    because most posts mention APIs or databases only as part of the job.
    """
    stories = _hn_search("search_by_date", {"tags": "story,author_whoishiring", "hitsPerPage": 30})
    stories = [s for s in stories if "who is hiring" in (s.get("title") or "").lower()][:threads]
    posts: Dict[str, dict] = {}
    read = 0
    for story in stories:
        sid = str(story.get("objectID"))
        m = re.search(r"\(([^)]+)\)", story.get("title") or "")
        for hit in _hn_search("search", {"tags": f"comment,story_{sid}", "hitsPerPage": 1000}):
            raw = hit.get("comment_text") or ""
            text = _hn_text(raw)
            if str(hit.get("parent_id")) != sid or not text:
                continue
            read += 1
            if not YC_DOCS_PRODUCT.search(text) or hn_role_line(text, "hiring"):
                continue  # posts that name a docs role belong to collect_hn_hiring_threads
            domain, _url = _first_company_domain(re.findall(r"href=\"([^\"]+)\"", raw))
            domain = re.sub(r"^(?:careers|jobs)\.", "", domain or "")
            if domain and not domain.endswith((".gov", ".edu", ".mil")):
                posts.setdefault(domain, {"text": text, "id": str(hit.get("objectID")), "month": m.group(1) if m else ""})

    def build(item: Tuple[str, dict]) -> Optional[dict]:
        domain, post = item
        try:
            info = cached_company_site(domain)
            if (
                not YC_DOCS_PRODUCT.search(info["summary"]) or YC_HARDWARE_TERMS.search(info["description"])
                or info["eng_roles"] > HN_COMPANY_MAX_ENG or is_blocked_org(domain.split(".")[0])
            ):
                return None
            platform, evidence, has_docs = probe_docs_infrastructure(domain)
        except Exception as exc:
            print(f"[!] HN company probe failed for {domain}: {exc}", file=sys.stderr)
            return None
        points, why = docs_need_points(has_docs, platform)
        score, parts = 45 + points, ["45 base (developer product, hiring on HN)", f"+{points} {why}"]
        early = bool(EARLY_TEXT_RE.search(post["text"]))
        if early:
            score += 5
            parts.append("+5 early-stage language (seed / YC / founding)")
        hn_url = f"https://news.ycombinator.com/item?id={post['id']}"
        return {
            "name": _matching_name(_hn_company_name(post["text"]), domain, info.get("names") or []), "domain": domain, "repo": "", "stars": 0,
            "url": hn_url, "hn_url": hn_url, "hn_month": post["month"],
            "signal_type": "HN_HIRING_COMPANY", "category": "outreach_lead",
            "platform": platform, "docs_status": docs_status(has_docs), "docs_evidence": evidence,
            "early_stage": early, "score": score, "score_breakdown": " · ".join(parts),
            "detail": f"Hiring on Hacker News ({post['month']})", "description": info["description"],
        }

    with ThreadPoolExecutor(max_workers=12) as pool:
        leads = [x for x in pool.map(build, posts.items()) if x]
    print(f"    -> {read} HN posts, {len(posts)} company sites checked, {len(leads)} with a developer product")
    return leads


SDK_QUERIES = (
    ("new SDKs", f"sdk in:name fork:false stars:>={SDK_MIN_STARS}"),
    ("official clients", f'"official" client in:description fork:false stars:>={SDK_MIN_STARS}'),
)
SDK_NAME_RE = re.compile(r"(?:^|[-_.])sdks?(?:$|[-_.])|[a-z]SDK", re.UNICODE)
SDK_OFFICIAL_RE = re.compile(r"\bofficial\b.*\b(?:sdk|client|library|cli)\b", re.IGNORECASE)
SDK_NOT_THEIRS = re.compile(
    r"\b(unofficial|not affiliated|community[- ]maintained|reverse[- ]engineer\w*|decomp\w*|firmware|mods?|"
    r"wrapper (?:for|around)|betting|odds|casino|gambling|vpn|client downloads?)\b", re.IGNORECASE,
)
# Only in the repo name: a real SDK's description may well mention its examples.
SDK_NAME_NOISE = re.compile(r"(?:^|[-_.])(examples?|samples?|templates?|boilerplate|demos?)(?:$|[-_.])", re.IGNORECASE)


def collect_new_sdks(days_back: int = SDK_LOOKBACK_DAYS) -> List[dict]:
    """Organizations that just published an SDK or official API client: outside developers will need docs."""
    best: Dict[str, dict] = {}
    for label, terms in SDK_QUERIES:
        for repo in gh_search_window("repositories", terms, "created", "stars", days_back, 2, f"repo search '{label}'"):
            owner = repo.get("owner") or {}
            description = repo.get("description") or ""
            if (
                owner.get("type") != "Organization" or not is_early_stage_repo(repo)
                or not (SDK_NAME_RE.search(repo.get("name") or "") or SDK_OFFICIAL_RE.search(description))
                or SDK_NAME_NOISE.search(repo.get("name") or "")
                or SDK_NOT_THEIRS.search(f"{repo.get('name')} {description}".replace("-", " "))
            ):
                continue
            login = owner["login"]
            if login not in best or repo.get("stargazers_count", 0) > best[login].get("stargazers_count", 0):
                best[login] = repo
    ranked = sorted(best.items(), key=lambda x: -x[1].get("stargazers_count", 0))[:SDK_MAX_ORGS]

    def build(item: Tuple[str, dict]) -> Optional[dict]:
        login, repo = item
        resp = gh_get(f"https://api.github.com/orgs/{login}", label=f"org {login}", retry=False)
        org = resp.json() if resp is not None else {}
        if int(org.get("public_repos") or 0) > ORG_MAX_PUBLIC_REPOS:
            return None
        domain = extract_root_domain(org.get("blog") or "") or extract_root_domain(repo.get("homepage") or "")
        if not domain:
            return None
        try:
            platform, evidence, has_docs = probe_docs_infrastructure(domain)
        except Exception as exc:
            print(f"[!] SDK lead probe failed for {domain}: {exc}", file=sys.stderr)
            return None
        stars = int(repo.get("stargazers_count") or 0)
        points, why = docs_need_points(has_docs, platform)
        score, parts = 50 + points, ["50 base (new SDK or API client)", f"+{points} {why}"]
        star_bonus = next((pts for minimum, pts in SDK_STAR_BONUS if stars >= minimum), 0)
        if star_bonus:
            score += star_bonus
            parts.append(f"+{star_bonus} repo traction ({stars}★)")
        description = (repo.get("description") or "")[:200]
        return {
            "name": (org.get("name") or login)[:60], "domain": domain, "repo": repo["full_name"].lower(),
            "stars": stars, "url": repo.get("html_url") or "", "signal_type": "SDK_RELEASED", "_star_bonus": star_bonus,
            "sdk_repo": repo["full_name"], "category": "outreach_lead", "platform": platform,
            "docs_status": docs_status(has_docs), "docs_evidence": evidence,
            "score": score, "score_breakdown": " · ".join(parts),
            "detail": f"New SDK or API client: {repo['full_name']} (created {(repo.get('created_at') or '')[:10]})",
            "description": description,
        }

    with ThreadPoolExecutor(max_workers=8) as pool:
        leads = [x for x in pool.map(build, ranked) if x]
    print(f"    -> {len(best)} organizations with a new SDK, {len(leads)} with a company site")
    return leads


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
      2. Full-Time Pitch    -> Open docs role, team of FULLTIME_MIN_TEAM+, breakout OSS, or a big engineering hiring push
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

    # 0. Direct hiring evidence beats everything else (current run only, not historical signals)
    if lead.get("hiring_now"):
        if "freelancer thread" in detail.lower():
            return (
                "0→1 Contract",
                "They asked for a freelancer on HN—reply to the post with two relevant samples.",
            )
        return (
            "Full-Time Pitch",
            "Open docs/writer role—apply directly, or offer contract coverage while they hire.",
        )

    # 1. Portfolio PR: concrete open documentation issue on a public repo
    if "DOC_ISSUE_OPEN" in all_signals and has_repo:
        return (
            "Portfolio PR",
            "Scoped open docs issue on a public repo—ideal for a visible pull request.",
        )

    # 2. Full-Time Pitch: org/repo scale where engineering can no longer own docs part-time
    by_team = team_size is not None and team_size >= FULLTIME_MIN_TEAM and (has_repo or has_domain)
    by_stars = stars >= FULLTIME_MIN_STARS and (team_size is None or team_size >= 6)
    by_hiring = int(lead.get("hiring_engineers") or 0) >= FULLTIME_MIN_ENG_HIRES
    if by_team or by_stars or by_hiring:
        if by_hiring:
            scale_note = f"{lead['hiring_engineers']} open engineering roles"
        elif by_team:
            scale_note = f"team of {team_size}"
        else:
            scale_note = f"{stars:,}★ repo"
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


def reasons_now(lead: dict) -> List[Tuple[str, str]]:
    """Recent events that give a writer an opening line: [(kind, plain wording)], strongest first."""
    types = set(lead.get("signal_types") or [lead.get("signal_type")])
    changes = lead.get("changes") or {}
    out: List[Tuple[str, str]] = []
    if types & {"HIRING_DOCS_ROLE", "HN_HIRING_DOCS"} and lead.get("hiring_now"):
        out.append(("docs_role", "has an open docs role"))
    if "SDK_RELEASED" in types:
        out.append(("sdk", f"published a new SDK or API client ({lead.get('sdk_repo') or lead.get('repo')})"))
    if "DOCS_CONFIG_ADDED" in types:
        out.append(("docs_commit", "worked on its docs site in the last two weeks"))
    if changes.get("docs_appeared"):
        out.append(("docs_appeared", "a docs site appeared where we had found none"))
    if lead.get("devrel_roles"):
        out.append(("devrel", f"hiring in developer relations ({lead['devrel_roles'][0].strip()})"))
    if "SHOW_HN_DEVTOOL" in types:
        out.append(("launch", "launched on Hacker News in the last two weeks"))
    if changes.get("eng_jump"):
        out.append(("growth", changes["eng_jump"]["text"]))
    about = lead.get("description") or ""
    hardware = YC_HARDWARE_TERMS.search(about) and not YC_DEV_TERMS.search(about)
    if lead.get("new_batch") and not hardware:  # funding alone is no docs reason for a cargo plane
        out.append(("funded", "just funded, in Y Combinator's newest batch"))
    if "HN_HIRING_COMPANY" in types:
        out.append(("hiring", f"hiring on Hacker News ({lead.get('hn_month') or 'recent thread'})"))
    if "DOC_ISSUE_OPEN" in types:
        out.append(("docs_issue", "users or maintainers opened a docs issue in the last two weeks"))
    return out


# The case a writer can make. These companies may not know that they need one: (no docs found, otherwise).
PITCHES = {
    "sdk": ("Developers can't adopt an SDK they can't get started with, and we found no docs site. Offer to write the quickstart.",
            "A new SDK needs its own quickstart and reference. Check whether their docs cover it yet, and offer to fill the gap."),
    "docs_appeared": ("", "They have just started on docs, so it is on their minds. Offer to review the structure before it sets."),
    "devrel": ("They are about to pay someone to bring developers in, and we found no docs to send them to. Offer to build the first guides.",
               "They are investing in developers. Better docs make that hire more effective. Bring one page you would improve."),
    "launch": ("New users are trying it now, and we found no docs site. Go through setup yourself, and show them where a newcomer gets stuck.",
               "New users are trying it now. Go through setup yourself, and show them where the docs lose a newcomer."),
    "growth": ("The team is growing faster than its written knowledge. Offer docs that answer repeat questions once.",
               "The team is growing. Check whether the docs have kept up, and bring one gap you found."),
    "funded": ("Founders are probably answering setup questions themselves. Offer one small, fixed-price guide that takes that off them.",
               "They have docs but probably no one who owns them. Bring one specific fix and offer a small, fixed-price project."),
    "hiring": ("They are paying to grow a developer product, and we found no docs site. Show what a first guide would save their engineers.",
               "They are paying to grow a developer product. Bring one gap in their docs and what it costs new users."),
}


def apply_outreach_rule(lead: dict) -> bool:
    """
    A lead is listed only with both a sign that it can pay and a recent reason to reach out.
    Fills pay_signs, now_signs and, for cold leads, the pitch. Returns whether the lead qualifies.
    """
    reasons = reasons_now(lead)
    pays = list(lead.get("pay_signs") or [])
    if lead.get("hiring_now"):
        pays = ["open docs role"] + [p for p in pays if p != "open docs role"]
    elif not pays and lead.get("commercial"):
        pays = ["signs of a business on its site"]  # data from before pay_signs existed
    lead["pay_signs"], lead["now_signs"] = pays, [text for _kind, text in reasons]
    lead["now_kinds"] = [kind for kind, _text in reasons]
    if not lead.get("hiring_now") and lead.get("opportunity_track") != "Portfolio PR":
        pitch = next((PITCHES[k] for k, _text in reasons if k in PITCHES), None)
        if pitch and not (reasons[0][0] == "docs_commit"):  # those tracks already have a specific hint
            lead["opportunity_hint"] = (lead.get("docs_status") == "none_found" and pitch[0]) or pitch[1]
    return bool(pays and reasons)


def keep_qualified(payload: dict) -> None:
    """Drop leads that fail the outreach rule from the published list. seen.json still remembers them."""
    kept = [lead for lead in payload["leads"] if apply_outreach_rule(lead)]
    payload["checked_count"] = len(payload["leads"])
    payload["leads"] = kept
    payload["new_count"] = sum(1 for lead in kept if lead.get("is_new"))
    print(f"    {len(kept)} of {payload['checked_count']} leads have both a sign they can pay and a recent reason to reach out")


def detect_changes(prev: Optional[dict], lead: dict, today: datetime.date) -> dict:
    """Changes since earlier runs, kept for SIGNAL_MEMORY_DAYS: {kind: {"date", "text"}}."""
    if not prev:
        return {}
    cutoff = (today - datetime.timedelta(days=SIGNAL_MEMORY_DAYS)).isoformat()
    changes = {k: v for k, v in (prev.get("changes") or {}).items() if v.get("date", "") >= cutoff}
    if prev.get("platform") == "Greenfield / None" and prev.get("domain") and lead.get("docs_status") == "found" \
            and lead.get("platform") != "Greenfield / None":
        changes["docs_appeared"] = {"date": today.isoformat(), "text": "docs site appeared"}
    before, now = int(prev.get("eng_roles") or 0), int(lead.get("hiring_engineers") or 0)
    if before and now >= before + ENG_JUMP[0] and now >= before * ENG_JUMP[1]:
        changes["eng_jump"] = {"date": today.isoformat(), "text": f"engineering openings rose from {before} to {now}"}
    return changes


def source_groups(signals: set) -> set:
    """The two YC lists are one source, so matching both is not a second signal."""
    return {"YC" if s.startswith("YC_") else s for s in signals if s}


def remembered_signals(prev: Optional[dict], today: datetime.date) -> Dict[str, str]:
    """Earlier runs' event signals that are still recent: {signal type: date last seen}."""
    if not prev:
        return {}
    # Records from before signal_dates existed only have a list; their last_seen is the best date.
    dates = prev.get("signal_dates") or {t: prev.get("last_seen") for t in prev.get("signal_types") or []}
    cutoff = (today - datetime.timedelta(days=SIGNAL_MEMORY_DAYS)).isoformat()
    return {t: d for t, d in dates.items() if t and d and d >= cutoff and t not in CURRENT_ONLY_SIGNALS}


def star_growth(prev: Optional[dict], current: int, today: datetime.date) -> Tuple[int, dict]:
    """
    Stars gained since the previous weekly run, and the baselines to store. The baseline moves at most
    every MIN_DAYS_BETWEEN_ENCOUNTERS days so a manual rerun does not erase the week's growth.
    """
    prev = prev or {}
    base = int(prev.get("star_base") or prev.get("last_stars") or 0)
    base_date = prev.get("star_base_date") or prev.get("last_seen") or ""
    before = int(prev.get("star_prev") or 0)
    if current <= 0:  # no repo, or its lookup failed: keep what we knew
        return 0, {"star_base": base, "star_base_date": base_date, "star_prev": before}
    if not base:
        return 0, {"star_base": current, "star_base_date": today.isoformat(), "star_prev": 0}
    if _days_since(base_date) >= MIN_DAYS_BETWEEN_ENCOUNTERS:
        before, base, base_date = base, current, today.isoformat()
    delta = max(0, current - before) if before else 0
    return delta, {"star_base": base, "star_base_date": base_date, "star_prev": before}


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
                if secondary.get("docs_status"):
                    primary["docs_status"] = secondary["docs_status"]
                    primary["docs_evidence"] = secondary.get("docs_evidence", "")
            if secondary.get("stars", 0) > primary.get("stars", 0):
                primary["stars"] = secondary["stars"]
            if not primary.get("repo") and secondary.get("repo"):
                primary["repo"] = secondary["repo"]
            if not primary.get("domain") and secondary.get("domain"):
                primary["domain"] = secondary["domain"]
            for extra in ("batch", "team_size", "careers_url", "hn_url", "yc_url", "hiring_roles", "role_url", "docs_status", "docs_evidence", "description", "possible_roles", "commercial", "hiring_engineers",
                          "pay_signs", "devrel_roles", "devrel_url", "sdk_repo", "new_batch", "hn_month"):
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
            lead["is_new"] = True
            new_count += 1
        else:
            seen_count = int(prev.get("seen_count") or 1)
            if _days_since(prev.get("last_seen")) >= MIN_DAYS_BETWEEN_ENCOUNTERS:
                seen_count += 1
            first_seen = prev.get("first_seen") or today_str
            baseline_stars = int(prev.get("first_seen_stars") or prev.get("last_stars") or current_stars)
            lead["is_new"] = False

            if lead["platform"] == "Greenfield / None" and prev.get("platform") not in (None, "", "Greenfield / None"):
                lead["platform"] = prev["platform"]

        today = datetime.date.today()
        memory = remembered_signals(prev, today)
        groups = source_groups(distinct_signals | set(memory))
        if len(groups) > 1:
            lead["score"] = min(115, lead["score"] + 10)
            lead["score_breakdown"] += f" · +10 more than one source ({', '.join(sorted(groups))})"

        star_delta, star_state = star_growth(prev, current_stars, today)
        for (count, share), points, label in ((STAR_FAST, 10, "fast star growth"), (STAR_RISING, 5, "rising stars")):
            if star_delta >= count and star_delta >= share * (current_stars - star_delta):
                lead["score"] = min(115, lead["score"] + points)
                lead["score_breakdown"] += f" · +{points} {label} (+{star_delta}★ since the previous weekly run)"
                break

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
        signal_dates = {**memory, **{t: today_str for t in distinct_signals}}
        # A platform remembered from earlier runs contradicts "none found".
        if lead.get("docs_status") == "none_found" and lead["platform"] != "Greenfield / None":
            lead["docs_status"] = "unverified"
        lead["signal_types"] = sorted(distinct_signals)
        lead["hiring_now"] = bool(distinct_signals & {"HIRING_DOCS_ROLE", "HN_HIRING_DOCS"})
        track, track_hint = classify_opportunity_track(lead, distinct_signals)
        lead["opportunity_track"] = track
        lead["opportunity_hint"] = track_hint
        lead["changes"] = detect_changes(prev, lead, today)
        # "New" on the site means newly listed. Records from before the outreach rule were all listed.
        listed_since = (prev.get("listed_since", first_seen) if prev else "") or ""
        if not listed_since and apply_outreach_rule(lead):
            listed_since = today_str
        lead["listed_since"] = listed_since

        seen_items[k] = {
            "listed_since": listed_since,
            "changes": lead["changes"],
            "eng_roles": int(lead.get("hiring_engineers") or 0) or int((prev or {}).get("eng_roles") or 0),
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
            "signal_types": sorted(signal_dates),
            "signal_dates": signal_dates,
            **star_state,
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
# Failed collectors
# ---------------------------------------------------------------------------

# Collectors that always have results when they work. The two hiring collectors can honestly be empty.
CORE_COLLECTORS = (
    "DOC_ISSUE_OPEN", "DOCS_CONFIG_ADDED", "SHOW_HN_DEVTOOL", "YC_BATCH", "YC_HIRING", "SDK_RELEASED", "HN_HIRING_COMPANY",
)


def _lead_types(lead: dict) -> set:
    return set(lead.get("signal_types") or [lead.get("signal_type")])


def load_previous_leads(out_path: Path) -> List[dict]:
    if not out_path.exists():
        return []
    try:
        return json.loads(out_path.read_text(encoding="utf-8")).get("leads") or []
    except (ValueError, AttributeError) as exc:
        print(f"::warning::{out_path} is unreadable, so failed collectors cannot be detected: {exc}")
        return []


def failed_collectors(counts: Dict[str, int], previous: List[dict]) -> List[str]:
    """Core collectors that returned nothing, or far less than the leads now on the site."""
    failed = []
    for name in CORE_COLLECTORS:
        now = counts.get(name, 0)
        before = sum(1 for lead in previous if name in _lead_types(lead))
        if now == 0 or (before >= CARRY_OVER_MIN_PREVIOUS and now < before * CARRY_OVER_MIN_RATIO):
            failed.append(name)
    return failed


def carry_over_leads(payload: dict, previous: List[dict], failed: List[str]) -> int:
    """Keep a failed collector's earlier leads for up to CARRY_OVER_DAYS, without hiring claims."""
    known = {canonical_lead_key(lead) for lead in payload["leads"]}
    domains = {lead.get("domain") for lead in payload["leads"] if lead.get("domain")}
    kept = 0
    for old in previous:
        if (
            not _lead_types(old) & set(failed) or canonical_lead_key(old) in known
            or old.get("domain") in domains or _days_since(old.get("last_seen")) > CARRY_OVER_DAYS
        ):
            continue
        lead = {k: v for k, v in old.items() if k not in ("hiring_roles", "role_url", "possible_roles")}
        lead.update(is_new=False, hiring_now=False, carried_over=True)
        # Roles were not rechecked, so a lead listed only because of one has nothing current to show.
        if lead.get("signal_type") in ("HIRING_DOCS_ROLE", "HN_HIRING_DOCS"):
            continue
        lead["opportunity_track"], lead["opportunity_hint"] = classify_opportunity_track(
            lead, _lead_types(lead) - {"HIRING_DOCS_ROLE", "HN_HIRING_DOCS"}
        )
        payload["leads"].append(lead)
        kept += 1
    payload["leads"].sort(key=lambda x: (-x["score"], (x.get("name") or "").lower()))
    return kept


# ---------------------------------------------------------------------------
# Weekly snapshots
# ---------------------------------------------------------------------------

SNAPSHOT_FIELDS = (
    "name", "domain", "repo", "url", "role_url", "signal_type", "signal_types", "opportunity_track",
    "score", "hiring_now", "hiring_roles", "first_seen", "docs_status", "platform", "stars", "team_size",
    "pay_signs", "now_kinds", "listed_since",
)


def save_snapshot(payload: dict, snapshot_dir: Path, today: Optional[datetime.date] = None) -> Optional[Path]:
    """
    Keep one compact copy of the leads per ISO week (snapshots/2026-W49.json), because signals.json is
    overwritten. A rerun in the same week replaces that week's file, unless a collector that worked
    earlier in the week now returned nothing.
    """
    today = today or datetime.date.today()
    year, week, _ = today.isocalendar()
    label = f"{year}-W{week:02d}"
    path = snapshot_dir / f"{label}.json"
    counts = payload.get("collector_counts") or {}

    if path.exists():
        try:
            earlier = json.loads(path.read_text(encoding="utf-8")).get("collector_counts") or {}
        except (ValueError, AttributeError) as exc:
            print(f"[!] snapshot {path} is unreadable and will be replaced: {exc}", file=sys.stderr)
            earlier = {}
        failed = sorted(k for k, n in earlier.items() if n and not counts.get(k) and k != "HIRING_DOCS_ROLE")
        if failed:
            print(f"::warning::kept the earlier {label} snapshot; now empty: {', '.join(failed)}")
            return None

    leads = [
        {"key": canonical_lead_key(lead), **{f: lead[f] for f in SNAPSHOT_FIELDS if lead.get(f) not in (None, "", [], False)}}
        for lead in payload.get("leads", [])
    ]
    leads.sort(key=lambda x: x["key"])  # stable order keeps week-to-week diffs readable
    snapshot = {
        "week": label,
        "date": today.isoformat(),
        "updated_at": payload.get("updated_at", ""),
        "collector_counts": counts,
        "leads": leads,
    }
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    rows = ",\n".join(json.dumps(lead, ensure_ascii=False) for lead in leads)
    head = json.dumps({k: v for k, v in snapshot.items() if k != "leads"}, ensure_ascii=False)[:-1]
    path.write_text(f'{head}, "leads": [\n{rows}\n]}}\n', encoding="utf-8")
    print(f"    snapshot saved to {path}")
    return path


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch documentation opportunity signals for Hugo.")
    parser.add_argument("--days", type=int, default=14, help="Lookback window in days (default: 14)")
    parser.add_argument("--yc-limit", type=int, default=200, help="Max recent YC companies to probe (default: 200)")
    parser.add_argument("--snapshots", default=None,
                        help="Weekly snapshot directory (default: snapshots/ for a normal run; none when --out is changed)")
    parser.add_argument("--out", default="data/signals.json", help="Output JSON path (default: data/signals.json)")
    parser.add_argument("--seen", default="data/seen.json", help="Persistent seen state JSON path (default: data/seen.json)")
    args = parser.parse_args()

    if not GITHUB_TOKEN:
        print("[!] Warning: GITHUB_TOKEN not set. GitHub commit, issue and repo lookups may be rate-limited.", file=sys.stderr)

    collected: List[dict] = []
    counts: Dict[str, int] = {}
    steps = [
        ("DOC_ISSUE_OPEN", "Scanning GitHub for open documentation & drift issues...",
         lambda: collect_github_doc_issues(days_back=args.days)),
        ("DOCS_CONFIG_ADDED", "Scanning GitHub commits for docs setup / migration...",
         lambda: collect_github_docs_configs(days_back=args.days)),
        ("SHOW_HN_DEVTOOL", "Scanning Show HN devtool launches...",
         lambda: collect_show_hn_devtools(days_back=args.days)),
        ("YC_BATCH", "Probing recent YC companies for docs infrastructure...",
         lambda: collect_yc_companies(limit=args.yc_limit)),
        ("YC_HIRING", "Checking larger YC companies that are hiring...", collect_yc_hiring),
        ("HN_HIRING_DOCS", "Scanning HN hiring + freelancer threads for docs/writer roles...",
         lambda: collect_hn_hiring_threads()),
        ("SDK_RELEASED", "Looking for new SDKs and API clients on GitHub...", collect_new_sdks),
        ("HN_HIRING_COMPANY", "Finding developer companies that are hiring on HN...", collect_hn_companies),
    ]
    total_steps = len(steps) + 1
    for i, (label, message, collector) in enumerate(steps, 1):
        print(f"[{i}/{total_steps}] {message}")
        try:
            got = collector()
        except Exception as exc:
            print(f"::warning::{label} collector crashed: {exc}")
            got = []
        counts[label] = len(got)
        if not got and label in CORE_COLLECTORS:
            print(f"::warning::{label} collector returned 0 leads; check the logs above")
        collected.extend(got)

    print(f"[{total_steps}/{total_steps}] Probing careers pages and ATS boards for hiring + commercial signals...")
    try:
        hiring_extra = enrich_with_site_signals(collected)
    except Exception as exc:
        print(f"::warning::site-signal enrichment crashed: {exc}")
        hiring_extra = []
    counts["HIRING_DOCS_ROLE"] = len(hiring_extra)
    collected.extend(hiring_extra)
    print(f"    collector counts: {counts}")

    out_path = Path(args.out)
    seen_path = Path(args.seen)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    previous = load_previous_leads(out_path)
    failed = failed_collectors(counts, previous)
    if len(failed) == len(CORE_COLLECTORS):
        print("::error::every core collector failed; keeping the existing data")
        sys.exit(1)
    payload = merge_with_existing_state(collected, out_path, seen_path)
    payload["collector_counts"] = counts
    payload["failed_collectors"] = failed
    if failed:
        kept = carry_over_leads(payload, previous, failed)
        print(f"::warning::failed collectors: {', '.join(failed)}; kept {kept} of their earlier leads")
    keep_qualified(payload)

    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    snapshot_dir = args.snapshots or ("snapshots" if args.out == parser.get_default("out") else None)
    if snapshot_dir:
        save_snapshot(payload, Path(snapshot_dir))
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"failed={','.join(failed)}\n")
    print(f"[✓] Saved {len(payload['leads'])} leads ({payload['new_count']} new; {payload['total_seen_history']} total seen) to {out_path}")


if __name__ == "__main__":
    main()
