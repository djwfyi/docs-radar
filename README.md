# docs-radar

docs-radar helps technical writers find companies that may need docs help, including ones that don't know it yet. It is a cold sales list, not a job board. Once a week it checks public sources, scores what it finds, and publishes the results:

**https://radar.djw.fyi/**

A company is listed only if it shows a sign that it can pay and a recent reason to reach out. The site's [Guide](https://radar.djw.fyi/guide/) explains the labels, scores, and known limits.

## Sources

- **GitHub:** commits that add or migrate docs, open docs issues, and newly published SDKs
- **Hacker News:** Show HN launches, "Who is hiring?", and "Freelancer? Seeking freelancer?"
- **Y Combinator:** recent batches, and larger companies that are hiring, from the [yc-oss API](https://github.com/yc-oss/api)
- **Company sites:** docs, pricing, and careers pages
- **Public job boards:** Greenhouse, Lever, Ashby, and Workable

The collector does not save personal contact details.

## Run it locally

You need Python 3.12 or later and Hugo 0.156 or later. The published site is built with Python 3.12 and Hugo 0.170.1.

1. Clone the repo and install the dependencies.

   ```bash
   git clone https://github.com/djwfyi/docs-radar.git
   cd docs-radar
   python3 -m venv .venv
   .venv/bin/pip install requests dnspython
   ```

2. View the site with the data already in the repo, at http://localhost:1313/.

   ```bash
   hugo server
   ```

3. To collect new data, set a GitHub token. It needs only read access to public repositories. This prompt keeps the token out of your shell history:

   ```bash
   read -rs GITHUB_TOKEN && export GITHUB_TOKEN
   ```

4. Try a run without changing the repo's data. Expect it to take several minutes.

   ```bash
   .venv/bin/python scripts/fetch_signals.py --out /tmp/signals.json --seen /tmp/seen.json
   ```

   Without `--out` and `--seen`, a run updates `data/signals.json`, `data/seen.json`, and the current week's file in `snapshots/`.

At the end of the log, check `collector counts` and any `[!]` or `::warning::` lines. Waiting out a GitHub rate limit is normal. "Search stopped" means the GitHub results are partial.

## Run the tests

The tests don't use the network.

```bash
.venv/bin/python -m unittest discover tests
```

## Choose what the site features

Edit [`data/curation.yaml`](data/curation.yaml) to feature a lead, hide it, or add a public note. The instructions are in the file. Pushing the change to `main` rebuilds the site without collecting new data.

## Where things are

| Path | Contents |
|---|---|
| `scripts/fetch_signals.py` | Collector, scoring, and settings |
| `data/` | Current leads, history, and curation choices |
| `snapshots/` | One copy of the leads per week, created by the first full run |
| `content/guide.md` | Label definitions and scoring rules |
| `layouts/`, `assets/` | Site templates, styles, and filters |
| `static/` | Site icons, the social sharing image, and the font |
| `tests/` | Offline tests |
| `.github/workflows/` | Weekly collection and site deployment |

The weekly workflow runs on Mondays at 06:00 UTC. It uses a `SEARCH_PAT` repository secret if there is one, or the default GitHub Actions token.

## License

Copyright 2026 Daryl White.

The code is under the [Apache License 2.0](LICENSE). The written content, curation, and lead data are not: all rights are reserved, and third-party text belongs to its owners. See [LICENSE-CONTENT.md](LICENSE-CONTENT.md).
