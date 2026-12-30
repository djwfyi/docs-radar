# docs-radar

## Purpose
Find orgs and small startups that might hire or contract technical writers, to help a large software tech-writing community that is struggling to find paid work because of generative AI. "Someone is setting up or migrating docs" is only one signal toward that goal. A commercial product and a recent reason to reach out matter more than "has no docs."

It is a cold sales list, not a job board: it surfaces companies that may not know they need a writer, and the writer still has to convince them. Judge a new source by the outreach reason it gives, not by how many openings it finds. For open roles, the site links to https://findmyrole.dev/. "Hiring now" stays as one signal.

Results are published at https://radar.djw.fyi/. The repo (github.com/djwfyi/docs-radar) and the results are public today, and the owner plans to make both private once the project proves worth keeping. Private GitHub Pages needs GitHub Enterprise Cloud, so plan another host before going private. Do not copy personal contact details (emails) into the data.

## Layout (confirm paths against the repo)
- `scripts/fetch_signals.py`: the collector. It writes `data/signals.json`, `data/seen.json` and a weekly file in `snapshots/`.
- `data/seen.json`: cross-run memory (first_seen, seen_count, star baselines, signal types). Committed by the workflow.
- `layouts/_default/`: `baseof.html` (page shell), `home.html` (This week), `leads.html` (All leads, with search and filters), `single.html` (Guide).
- `layouts/partials/`: `card.html` renders one lead on every page, `lead.html` prepares its wording and links, `track.html` maps track names to plain language, `reasons.html` lists the "why now" filter options (its `kind` values must match `reasons_now`), `scoring.html` is the short scoring overview on the home page. Reuse these for a newsletter or other pages.
- `data/curation.yaml`: the owner's picks, hides and public notes, keyed by domain or owner/repo. `layouts/partials/curated.html` applies it when the site builds, so pages must get leads from that partial, not from `hugo.Data.signals` directly. The collector never reads or writes it.
- `snapshots/YYYY-Www.json`: one compact copy of the leads per ISO week, written by `save_snapshot` on normal runs and committed by the workflow. It is outside `data/` so Hugo does not load it. Runs with a changed `--out` write none unless `--snapshots` is given.
- `content/guide.md`: label definitions, scoring rules and known limits.
- `LICENSE` (Apache 2.0) covers code only. `LICENSE-CONTENT.md` reserves content, curation and lead data. It is separate because an Apache `NOTICE` file cannot change the license. Update it when folders move.
- `README.md`: public setup and usage. Update it when sources, commands or paths change.
- `tests/test_signals.py`: offline tests.
- `assets/css/main.css`, `assets/js/leads.js`: styles, and filters plus the per-browser Hide list. Each color in `main.css` is `light-dark(light, dark)`, and `assets/js/theme.js` runs the header button that overrides the system theme. All leads must stay readable without JavaScript.
- `static/`: the site font (`fonts/`, self-hosted, under the SIL Open Font License), site icons and `social-card.png`, the image social posts show. Its source is `social-card.svg`, which repeats the `favicon.svg` drawing. Social sites ignore SVG, so export the PNG again (1200x630) after an edit. The tags are in `baseof.html` and use `baseURL` for full links.
- Track names in the data (`Full-Time Pitch` and so on) are stable keys used in filter links. Change their display wording in `track.html` and `guide.md`, not in the data.
- `.github/workflows/weekly-radar.yml`: runs Mondays 06:00 UTC, on manual dispatch, and on pushes that touch `scripts/fetch_signals.py`. It tests, collects, commits the data and snapshots, then calls `deploy-site.yml`. A final job turns the run red if a collector failed. `deploy-site.yml` also runs on other pushes, and always builds the newest `main` so a late deploy cannot publish old data.

## Constraints
- Free sources only. Reddit, X/Twitter and LinkedIn are deliberately out of scope for now (cost, terms, or speed).
- Sources in use: GitHub commit and issue search, REST and GraphQL APIs, HN Algolia (Show HN, "Who is hiring?", "Freelancer? Seeking freelancer?"), GitHub repository search and organization profiles (new SDKs), the yc-oss YC batch JSON, DNS/HTTP probes of company sites, and public job-board feeds (Greenhouse, Lever, Ashby, Workable).
- Python 3.12 in CI (keep the code compatible with it); dependencies are `requests` and `dnspython` only. Keep it that way.
- `GITHUB_TOKEN` (from the `SEARCH_PAT` secret, else the default token) matters: commit and issue search are tightly rate-limited, GraphQL needs a token, and the YC GitHub-org discovery is skipped without one. Never read `.user/` (it holds the owner's token).

## Signal types and tracks
Signal types: `DOCS_CONFIG_ADDED` (commit search, not code search), `DOC_ISSUE_OPEN`, `SHOW_HN_DEVTOOL`, `YC_BATCH` (recent batches), `YC_HIRING` (any batch, marked as hiring, 10-200 people), `HN_HIRING_DOCS`, `HIRING_DOCS_ROLE`, `SDK_RELEASED` (new SDK or official client from an organization), `HN_HIRING_COMPANY` (developer product hiring for any role on HN).

`apply_outreach_rule` decides what is published: a lead needs `pay_signs` and `now_signs`. `keep_qualified` drops the rest from `signals.json`, but `seen.json` keeps them, and `listed_since` records when a company first qualified. `reasons_now` lists the reasons and `PITCHES` holds the case to make for each. `detect_changes` finds a docs site that appeared or a jump in engineering openings.

`classify_opportunity_track` assigns one track per lead:
- Current-run hiring evidence wins: an HN freelancer post goes to 0→1 Contract, an open docs role goes to Full-Time Pitch.
- Portfolio PR: a docs issue on an active public repo.
- Full-Time Pitch: team of `FULLTIME_MIN_TEAM`+, a breakout repo (`FULLTIME_MIN_STARS`+) with a team of 6+ or unknown, or `FULLTIME_MIN_ENG_HIRES` open engineering roles.
- Docs Rescue: migration commit, or traction on an ad-hoc docs platform.
- 0→1 Contract: the fallback.

Only evidence from the current run sets `hiring_now` and the track. Earlier signals never set a track. Recent event signals (`SIGNAL_MEMORY_DAYS`) can only add the one-time +10 for more than one source, and `CURRENT_ONLY_SIGNALS` cannot even do that. The two YC types are one source.

## Scoring
Scores are capped at 115. Being seen in more runs must not change a score. Star growth is measured since the previous weekly run (`star_growth`), by count and share. Each collector builds a human-readable `score_breakdown` that shows under Details on each card. Tunables are named constants: lead quality, page budgets, lead caps and Full-Time Pitch thresholds are in the "Tunables for lead quality" block, and search pacing is just above `gh_get`. Change those, not the collector bodies. When you change scoring, update the scoring rules in `content/guide.md` and the overview in `layouts/partials/scoring.html` so the site stays honest.

## Pitfalls already found
- GitHub code search has no date qualifiers, so `pushed:>date` queries never worked. Use commit search.
- Commit dates are author-controlled. Future-dated commits (up to 2099) fill newest-first results unless the range has an upper bound. Use `gh_search_window`, which bounds and slices the range, and read its coverage lines ("read X of Y").
- GitHub's secondary limit blocks long search runs even below the 30/minute quota. Its 403s carry the primary quota's reset time, which is too short to wait. It can also let one request through per wait, so every wait must be capped: `SEARCH_MAX_WAITS` and `SEARCH_TIME_BUDGET` per search kind, `GH_MAX_WAITS` per run. Queries that return `incomplete_results` (a GitHub timeout) bring the limit on, so they are not paged further and the next search waits `SEARCH_COOLDOWN` longer (on 2026-12-29, two of three blocks came right after one). Platform commit queries start at a different platform each week, because a block skips the rest of the list. Keep `SEARCH_PAUSE` at 6.5: 2.1 and 3.5 were blocked.
- One newest-first page covers minutes of docs issues, not the lookback window. Issue search reads the most-discussed issues of the window instead.
- Repo metadata for search results comes from GraphQL batches (`fetch_github_repo_metas`), because thousands of REST lookups exceed the quota. Without a token it falls back to `REST_META_FALLBACK_MAX` REST calls.
- Job-feed shapes are verified: Lever live on 2026-11-29, Ashby through live hits, Greenhouse against its docs. Workable is not.
- Only job titles count as hiring evidence: ATS feeds, `JobPosting` JSON-LD, or an HN line that names the role as an opening. Phrases in page text ("technical writing", "API documentation" nav links, JavaScript comments) were mostly false. Standalone careers-page headings become `possible_roles`, with no score and no `hiring_now`.
- "docs writer" / "technical-writer" in issue titles is mostly AI-agent role names and job-scraper bots.
- Hosted subdomains (`github.io`, `vercel.app` and similar) are not company domains. They get "Unknown (hosted subdomain)", not the greenfield bonus.
- SPAs that return the homepage for any route and wildcard DNS can fake "live docs". The probe compares against the homepage and reports unverified.
- A failed core collector (zero, or under a quarter of its earlier leads) keeps its earlier leads for `CARRY_OVER_DAYS`, marked `carried_over` and without hiring claims. If every core collector fails, nothing is written and the run fails.
- `deploy-pages` can fail with "No artifacts named github-pages" when it runs in the same second as the upload (seen 2026-11-30). `deploy-site.yml` waits and retries once.
- Tests run with `-b` in CI, because output from simulated failures (`::error::`) otherwise shows up as real annotations.
- Never swallow non-200 responses silently. `gh_get` logs failures and waits out rate limits once.
- `is_new` means "not in an earlier run", so a manual rerun clears it. Pages use `listed_since` (else `first_seen`) within seven days of the latest run.
- Pages link to other companies' job boards (customers, investors). `owns_board` must accept a board before its jobs count: Spur was credited with 44 roles from its investor's board.
- "Pricing" as a word on a page is not a sign of a business. A link to a pricing page is.
- Most HN hiring posts mention APIs or databases as part of the job, so `collect_hn_companies` judges the product from the company's homepage. Post headers do not always start with the company name (`_matching_name`).
- Tried on 2026-12-29 and rejected: job boards linked from HN (no docs roles in 75), YC companies outside 10-200 people, HN complaints about docs, SEC Form D (noisy). The MCP registry is large but noisy. CNCF landscape funding data is promising, but check its reuse terms first.
- `docs_status` is `found`, `none_found` or `unverified`. Never show an unverified probe as active docs.
- GitHub leads are mostly unpaid projects (13 of 63 showed signs of a business on 2026-11-29). `apply_business_check` must run on every lead, including those with no website. Home groups cold leads by reason and excludes Portfolio PR.
- A docs-move commit must name a docs tool or a new site or repo ("switch docs to British English" is not a move).
- Stars measure attention, not docs need. The greenfield bonus applies only to developer-facing products. Hardware or non-software YC companies get +2.
- Dedup keys: repo, else domain. `seen_count` increments at most every `MIN_DAYS_BETWEEN_ENCOUNTERS` days so manual reruns do not inflate it.

## Verification
- Run the offline tests with `python -m unittest discover tests`. They cover hiring-role detection, GitHub search slicing and rate limits, repo metadata batches, the two GitHub collectors, docs status, merging, scoring over time, failed collectors, YC hiring, board ownership, the outreach rule, the new-SDK and HN company collectors, and snapshots. Mock `requests` and GitHub calls in new tests rather than hitting the network.
- After script changes, run `python -m py_compile scripts/fetch_signals.py`, then a local run with `--out /tmp/signals.json --seen /tmp/seen.json` and a token (or a manual `workflow_dispatch`), and read the end of the log: `collector counts: {...}` and any `[!]` or `::warning::` lines. A collector returning 0 leads usually means it failed. The exceptions are `HN_HIRING_DOCS` and `HIRING_DOCS_ROLE`, where 0 is normal: a 12-month check of HN found four real posts.
- Render the site (`hugo server`) before committing layout changes. Do not commit a rendered `public/` that includes the livereload script.

## Open items
- GraphQL metadata worked in a live run on 2026-11-29 (2,989 of 2,989 repos, after one retried 502). It has not run with the default Actions token.
- A company site that times out or blocks the probe counts as greenfield, and docs linked only from the homepage are missed.
- Merging collapses two repos on one domain into a single row, and an HN freelancer post merged with a job-board role moves to Full-Time Pitch.
- All leads was about 650 KB (50 KB gzipped) at 415 leads, before the outreach rule cut the list to about a third. The page shows 25 at a time but downloads everything, so paginate if size becomes a problem.
- A newsletter can build on the snapshots and curation file. A paywall would need a host that blocks the All leads path on the server, and a private data store.
- Ideas not built: docs-role detection on Work at a Startup, platform-change detection from `seen.json`, and migration language in issues and discussions.
