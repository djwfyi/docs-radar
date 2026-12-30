"""Offline tests: no network. Run with `python -m unittest discover tests`."""

import datetime
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_signals as fs  # noqa: E402


class Resp:
    def __init__(self, text="", data=None, status=200, url="https://acme.com/careers"):
        self.text, self._data, self.status_code, self.url, self.headers = text, data, status, url, {}

    def json(self):
        return self._data


def probe(careers_html, feed=None):
    def fake(url, timeout=3):
        if url == "https://acme.com":
            return Resp("<html>home</html>", url=url)
        if url == "https://acme.com/careers":
            return Resp(careers_html)
        if "api.ashbyhq.com" in url and feed is not None:
            return Resp(data=feed)
        return None

    with mock.patch.object(fs, "_fetch", fake):
        return fs.probe_company_site("acme.com")


def posting(title, **extra):
    return '<script type="application/ld+json">' + json.dumps([{"@type": "JobPosting", "title": title, **extra}]) + "</script>"


class RoleTitles(unittest.TestCase):
    def test_titles(self):
        for t in ("Senior Technical Writer", "Documentation Engineer", "Docs Lead", "Technical Content Engineer",
                  "Technical Content Writer (Contract)", "Technical Writer & Content Strategist", "Head of Documentation"):
            self.assertTrue(fs.is_docs_role_title(t), t)
        for t in ("API Documentation", "Technical writing", "Technical content: demos and talks", "Developer Documentation",
                  "Clinical Documentation Specialist", "strong technical communication skills", "Software Engineer"):
            self.assertFalse(fs.is_docs_role_title(t), t)


class CareersProbe(unittest.TestCase):
    def test_page_text_is_not_evidence(self):
        out = probe("<p>Public technical writing is a plus.</p><a>API Documentation</a><script>// docs writers: x</script>")
        self.assertEqual((out["docs_roles"], out["possible_roles"]), ([], []))

    def test_standalone_heading_is_only_possible(self):
        out = probe("<h3>Technical Writer</h3><p>Work with our technical writers.</p>")
        self.assertEqual((out["docs_roles"], out["possible_roles"]), ([], ["Technical Writer"]))

    def test_json_ld(self):
        out = probe(posting("Technical Writer", hiringOrganization={"name": "Acme Inc"}, employmentType="CONTRACTOR"))
        self.assertEqual((out["docs_roles"], out["contract_roles"]), (["Technical Writer"], 1))
        self.assertEqual(out["role_source"], "JobPosting data")

    def test_json_ld_rejects_expired_and_other_employers(self):
        self.assertEqual(probe(posting("Technical Writer", validThrough="2020-01-01"))["docs_roles"], [])
        self.assertEqual(probe(posting("Technical Writer", hiringOrganization={"name": "Globex"}))["docs_roles"], [])

    def test_ats(self):
        out = probe('<a href="https://jobs.ashbyhq.com/acme">Jobs</a>',
                    {"jobs": [{"title": "Docs Engineer", "jobUrl": "u", "employmentType": "FullTime"},
                              {"title": "Recruiter", "jobUrl": "r", "employmentType": "Contract"}]})
        self.assertEqual((out["docs_roles"], out["contract_roles"], out["role_urls"]), (["Docs Engineer"], 0, {"Docs Engineer": "u"}))

    def test_possible_role_adds_no_hiring_lead(self):
        lead = {"domain": "acme.com", "name": "Acme", "score": 60, "signal_type": "YC_BATCH", "url": "u"}
        info = {"commercial": False, "careers_url": "", "eng_roles": 0, "docs_roles": [], "possible_roles": ["Technical Writer"]}
        with mock.patch.object(fs, "probe_company_site", return_value=info):
            self.assertEqual(fs.enrich_with_site_signals([lead]), [])
        self.assertEqual((lead["score"], lead["possible_roles"]), (60, ["Technical Writer"]))


class HNPosts(unittest.TestCase):
    def test_openings(self):
        for text in ("Acme | Technical Writer | REMOTE", "Acme | Remote\nRoles: Engineer; Staff Technical Writer",
                     "Acme | Remote\n- Lead Technical Writer - https://x.co", "Acme | Remote\nWe are looking for a documentation engineer."):
            self.assertIsNotNone(fs.hn_role_line(text, "hiring"), text)

    def test_mentions(self):
        for text in ("Acme | Engineer\nYou have technical communication skills",
                     "Acme | Engineer\nWe are hiring an engineer to work with technical writers on tools.",
                     "Acme | Engineer\nOur tooling helps technical writers and product teams stay on top of the product every day, across many teams and repos."):
            self.assertIsNone(fs.hn_role_line(text, "hiring"), text)

    def test_freelancer_docs_work(self):
        self.assertIsNotNone(fs.hn_role_line("SEEKING FREELANCER | Remote\nWe need someone to write API documentation", "freelancer"))
        self.assertIsNone(fs.hn_role_line("SEEKING FREELANCER | Rust developer\nGood habits matter", "freelancer"))

    def test_ats_host_is_not_company_domain(self):
        self.assertIsNone(fs._first_company_domain(["https://app.dover.com/apply/x"])[0])


class SearchWindow(unittest.TestCase):
    def run_search(self, total, max_pages):
        calls = []

        def page(kind, query, sort, n, label):
            calls.append((query, n))
            if len(calls) == 1 or total <= 1000:
                size = total
            else:
                size = 500
            count = max(0, min(100, size - (n - 1) * 100))
            return {"total_count": size, "items": [{"html_url": f"{query}-{n}-{i}"} for i in range(count)]}

        with mock.patch.object(fs, "_search_page", page):
            return fs.gh_search_window("commits", "x", "committer-date", "committer-date", 14, max_pages, "t"), calls

    def test_bounded_and_fully_paged(self):
        items, calls = self.run_search(250, 10)
        self.assertEqual((len(items), len(calls)), (250, 3))
        hi = re.search(r"\.\.(\S+)Z", calls[0][0]).group(1)
        self.assertLessEqual(datetime.datetime.fromisoformat(hi), datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))

    def test_budget_samples_every_slice(self):
        _, calls = self.run_search(3000, 8)
        self.assertEqual(len(calls), 8)
        self.assertEqual(len({q for q, _ in calls[1:]}), 5)

    def test_failed_first_page(self):
        with mock.patch.object(fs, "_search_page", return_value=None):
            self.assertEqual(fs.gh_search_window("issues", "x", "created", "created", 14, 5, "t"), [])


def node(name, stars=100, repos=5):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return {"nameWithOwner": name, "stargazerCount": stars, "isFork": False, "isArchived": False, "createdAt": now,
            "pushedAt": now, "homepageUrl": "", "description": "", "url": f"https://github.com/{name}",
            "owner": {"__typename": "Organization", "login": name.split("/")[0], "orgRepos": {"totalCount": repos}}}


class RateLimits(unittest.TestCase):
    def setUp(self):
        self.reset()
        self.addCleanup(self.reset)

    @staticmethod
    def reset():
        fs._search_state.clear()
        fs._rate_limit_waits = 0
        fs._last_search_at = 0.0

    def wait_for(self, headers):
        blocked, ok = Resp("secondary rate limit", status=403), Resp(data={})
        blocked.headers = headers
        with mock.patch.object(fs.requests, "get", side_effect=[blocked, ok]), mock.patch.object(fs.time, "sleep") as sleep:
            self.assertIs(fs.gh_get("u"), ok)
        return sleep.call_args[0][0]

    def test_waits(self):
        soon = str(int(fs.time.time()) + 20)
        self.assertEqual(self.wait_for({"X-RateLimit-Remaining": "12", "X-RateLimit-Reset": soon}), fs.SECONDARY_LIMIT_WAIT + 1)
        self.assertLessEqual(self.wait_for({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": soon}), 21)
        self.assertEqual(self.wait_for({"Retry-After": "40"}), 41)

    def run_blocked(self, responses):
        """Run both GitHub collectors on a fake clock. Returns (seconds slept, requests made)."""
        clock, calls = [1000.0], []

        def get(url, **kw):
            calls.append(url)
            clock[0] += 1
            return responses(len(calls))

        with mock.patch.object(fs.requests, "get", get), mock.patch.object(
            fs.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s)
        ), mock.patch.object(fs.time, "monotonic", lambda: clock[0]), mock.patch.object(
            fs, "fetch_github_repo_metas", return_value={}
        ):
            fs.collect_github_doc_issues()
            fs.collect_github_docs_configs()
        return clock[0] - 1000, calls

    @staticmethod
    def reply(status, total=5000):
        r = Resp("limit", {"total_count": total, "items": [{"html_url": object()}] * 100}, status)
        return r

    def test_always_blocked_ends_quickly(self):
        seconds, calls = self.run_blocked(lambda n: self.reply(403))
        self.assertLess(seconds, 300)
        self.assertLessEqual(len(calls), 8)

    def test_block_on_every_page_that_clears_after_waiting_ends_quickly(self):
        # What GitHub did on 2026-11-29: 403, wait, success, then 403 again on the next page.
        seconds, calls = self.run_blocked(lambda n: self.reply(200 if n % 2 == 0 else 403))
        self.assertLess(seconds, 360)

    def test_slow_search_respects_time_budget(self):
        with mock.patch.object(fs, "SEARCH_PAUSE", 60):
            seconds, _ = self.run_blocked(lambda n: self.reply(200))
        self.assertLess(seconds, 2 * (fs.SEARCH_TIME_BUDGET + 70))

    def test_normal_run_fits_budget(self):
        seconds, calls = self.run_blocked(lambda n: self.reply(200))
        self.assertLess(len(calls), 65)
        self.assertFalse(any(x["stopped"] for x in fs._search_state.values()))

    def test_timed_out_search_slows_the_next_one(self):
        with mock.patch.object(fs, "gh_get", side_effect=[Resp(data={"incomplete_results": True}), Resp(data={}), Resp(data={})]), \
                mock.patch.object(fs.time, "monotonic", lambda: 1000.0), mock.patch.object(fs.time, "sleep") as sleep:
            for _ in range(3):
                fs._search_page("commits", "q", "s", 1, "t")
        self.assertEqual([c[0][0] for c in sleep.call_args_list], [fs.SEARCH_PAUSE + fs.SEARCH_COOLDOWN, fs.SEARCH_PAUSE])

    def test_platform_queries_rotate_and_moves_stay_first(self):
        orders = []
        for week in (1, 2):
            class Day(datetime.date):
                @classmethod
                def today(cls):
                    return datetime.date.fromisocalendar(2026, week, 1)
            with mock.patch.object(fs.datetime, "date", Day), mock.patch.object(fs, "gh_search_window", return_value=[]) as search, \
                    mock.patch.object(fs, "fetch_github_repo_metas", return_value={}):
                fs.collect_github_docs_configs()
            orders.append([c[0][1] for c in search.call_args_list])
        self.assertEqual(orders[0][:4], orders[1][:4])
        self.assertNotEqual(orders[0][4], orders[1][4])
        self.assertEqual(sorted(orders[0]), sorted(orders[1]))

    def test_run_wide_wait_cap(self):
        with mock.patch.object(fs.requests, "get", return_value=self.reply(403)) as get, mock.patch.object(fs.time, "sleep") as sleep:
            for _ in range(100):
                self.assertIsNone(fs.gh_get("u"))
        self.assertEqual(sleep.call_count, fs.GH_MAX_WAITS)
        self.assertEqual(get.call_count, 2 * fs.GH_MAX_WAITS)


class ScoringOverTime(unittest.TestCase):
    def weeks(self, makers, step=7):
        """Run merge once per maker, `step` days apart. Returns the lead from each run."""
        out, real = [], datetime.date
        with tempfile.TemporaryDirectory() as tmp:
            for n, make in enumerate(makers):
                class Day(real):
                    @classmethod
                    def today(cls):
                        return real(2026, 12, 1) + datetime.timedelta(days=step * n)
                with mock.patch.object(fs.datetime, "date", Day):
                    out.append(fs.merge_with_existing_state([dict(x) for x in make], Path(tmp) / "a.json", Path(tmp) / "b.json")["leads"][0])
        return out

    @staticmethod
    def lead(**kw):
        return dict({"name": "X", "domain": "x.com", "repo": "a/b", "stars": 0, "url": "u", "signal_type": "YC_BATCH",
                     "platform": "Greenfield / None", "score": 60, "score_breakdown": "b", "detail": "d", "team_size": 2}, **kw)

    def test_age_does_not_change_score(self):
        self.assertEqual({x["score"] for x in self.weeks([[self.lead()] for _ in range(12)])}, {60})

    def test_closed_issue_and_role_leave_no_trace(self):
        for kind in ("DOC_ISSUE_OPEN", "HIRING_DOCS_ROLE"):
            first, later = self.weeks([[self.lead(), self.lead(signal_type=kind, score=61)], [self.lead()]])
            self.assertEqual(first["score"], 71)
            self.assertEqual((later["score"], later["opportunity_track"], later["hiring_now"]), (60, "0→1 Contract", False))

    def test_event_signal_expires(self):
        runs = [[self.lead(signal_type="SHOW_HN_DEVTOOL")]] + [[self.lead()] for _ in range(6)]
        self.assertEqual([x["score"] for x in self.weeks(runs)], [60, 70, 70, 70, 70, 60, 60])

    def test_one_bonus_and_yc_lists_are_one_source(self):
        both = self.weeks([[self.lead(), self.lead(signal_type="YC_HIRING")]])[0]
        self.assertEqual(both["score"], 60)
        runs = [[self.lead(signal_type="SHOW_HN_DEVTOOL")], [self.lead(), self.lead(signal_type="DOC_ISSUE_OPEN")]]
        self.assertEqual(self.weeks(runs)[1]["score"], 70)

    def test_star_growth_is_weekly_and_relative(self):
        runs = [[self.lead(stars=n)] for n in (100, 140, 140, 152)]
        self.assertEqual([x["star_delta"] for x in self.weeks(runs)], [0, 40, 0, 12])
        self.assertEqual([x["score"] for x in self.weeks(runs)], [60, 70, 60, 65])
        self.assertEqual(self.weeks([[self.lead(stars=20000)], [self.lead(stars=20050)]])[1]["score"], 60)

    def test_rerun_and_failed_lookup_keep_growth_baseline(self):
        runs = [[self.lead(stars=n)] for n in (100, 100, 100, 100, 100, 140, 140)]
        self.assertEqual([x["star_delta"] for x in self.weeks(runs, step=1)][-2:], [40, 40])
        runs = [[self.lead(stars=n)] for n in (100, 0, 105)]
        self.assertEqual([x["star_delta"] for x in self.weeks(runs)], [0, 0, 5])


class FailedCollectors(unittest.TestCase):
    @staticmethod
    def old(i, kind="DOC_ISSUE_OPEN", **kw):
        return dict({"name": f"n{i}", "domain": "", "repo": f"a/{i}", "url": "u", "score": 50, "signal_type": kind,
                     "platform": "x", "last_seen": datetime.date.today().isoformat()}, **kw)

    def test_detects_zero_and_sharp_drop(self):
        good = {name: 50 for name in fs.CORE_COLLECTORS}
        previous = [self.old(i) for i in range(40)]
        self.assertEqual(fs.failed_collectors(good, previous), [])
        self.assertEqual(fs.failed_collectors({**good, "DOC_ISSUE_OPEN": 9}, previous), ["DOC_ISSUE_OPEN"])
        self.assertEqual(fs.failed_collectors({**good, "DOC_ISSUE_OPEN": 10}, previous), [])
        self.assertEqual(fs.failed_collectors({**good, "YC_HIRING": 0}, previous), ["YC_HIRING"])

    def test_carry_over(self):
        stale = (datetime.date.today() - datetime.timedelta(days=fs.CARRY_OVER_DAYS + 1)).isoformat()
        previous = [
            self.old(1), self.old(2, last_seen=stale), self.old(3, kind="SHOW_HN_DEVTOOL"), self.old(4),
            self.old(5, hiring_now=True, hiring_roles=["Technical Writer"], opportunity_track="Full-Time Pitch",
                     signal_types=["DOC_ISSUE_OPEN", "HIRING_DOCS_ROLE"]),
            self.old(6, kind="HIRING_DOCS_ROLE", signal_types=["DOC_ISSUE_OPEN", "HIRING_DOCS_ROLE"]),
        ]
        payload = {"leads": [self.old(4)]}
        self.assertEqual(fs.carry_over_leads(payload, previous, ["DOC_ISSUE_OPEN"]), 2)
        carried = {x["repo"]: x for x in payload["leads"] if x.get("carried_over")}
        self.assertEqual(set(carried), {"a/1", "a/5"})
        self.assertEqual((carried["a/5"]["hiring_now"], carried["a/5"]["opportunity_track"]), (False, "Portfolio PR"))
        self.assertNotIn("hiring_roles", carried["a/5"])

    def run_main(self, results, previous):
        with tempfile.TemporaryDirectory() as tmp:
            out, gh = Path(tmp) / "signals.json", Path(tmp) / "gh"
            out.write_text(json.dumps({"leads": previous}))
            before = out.read_text()
            names = {"collect_github_doc_issues": "DOC_ISSUE_OPEN", "collect_github_docs_configs": "DOCS_CONFIG_ADDED",
                     "collect_show_hn_devtools": "SHOW_HN_DEVTOOL", "collect_yc_companies": "YC_BATCH",
                     "collect_yc_hiring": "YC_HIRING", "collect_hn_hiring_threads": "HN_HIRING_DOCS",
                     "collect_new_sdks": "SDK_RELEASED", "collect_hn_companies": "HN_HIRING_COMPANY"}
            patches = [mock.patch.object(fs, fn, return_value=results.get(kind, [])) for fn, kind in names.items()]
            patches += [mock.patch.object(fs, "enrich_with_site_signals", return_value=[]),
                        mock.patch.object(sys, "argv", ["x", "--out", str(out), "--seen", str(Path(tmp) / "seen.json")]),
                        mock.patch.dict(fs.os.environ, {"GITHUB_OUTPUT": str(gh)})]
            for p in patches:
                p.start()
            code = 0
            try:
                fs.main()
            except SystemExit as exc:
                code = exc.code
            finally:
                for p in patches:
                    p.stop()
            return code, out.read_text() != before, gh.read_text() if gh.exists() else "", json.loads(out.read_text())["leads"]

    def test_main(self):
        ok = {"pay_signs": ["pricing page"], "devrel_roles": ["Developer Advocate"]}
        fresh = {k: [self.old(f"{k}{i}".lower(), kind=k, stars=0, score_breakdown="", detail="", **ok) for i in range(3)]
                 for k in fs.CORE_COLLECTORS}
        code, changed, output, leads = self.run_main(fresh, [])
        self.assertEqual((code, changed, output, len(leads)), (0, True, "failed=\n", 21))
        code, changed, output, leads = self.run_main({**fresh, "DOC_ISSUE_OPEN": []}, [self.old(1, **ok), self.old(2)])
        self.assertEqual((code, output, len(leads)), (0, "failed=DOC_ISSUE_OPEN\n", 19))  # 18 and the one carried lead that can pay
        code, changed, _, _ = self.run_main({}, [self.old(1)])
        self.assertEqual((code, changed), (1, False))


class BoardOwnership(unittest.TestCase):
    def test_owns_board(self):
        for token, domain in (("usekernel", "kernel.sh"), ("sieve", "sievedata.com"), ("apollo-graphql", "apollographql.com"),
                              ("sauna.ai", "sauna.ai"), ("pulse", "runpulse.com"), ("bem", "bem.ai"), ("avent-industrial-inc", "aventindustrial.com")):
            self.assertTrue(fs.owns_board(token, domain), token)
        for token, domain in (("Pear-VC", "spurtest.com"), ("sigmacomputing", "getcargo.io"), ("Antares", "artifact.engineer"), ("arcteryx", "arc.dev")):
            self.assertFalse(fs.owns_board(token, domain), token)
        self.assertTrue(fs.owns_board("bigbrand", "xyz.io", ["Big Brand"]))

    def test_other_company_jobs_are_not_credited(self):
        feed = {"jobs": [{"title": "Technical Writer", "jobUrl": "u"}]}
        out = probe('<a href="https://jobs.ashbyhq.com/globex">Our customer is hiring</a>', feed)
        self.assertEqual((out["ats"], out["docs_roles"]), ("", []))
        both = '<a href="https://jobs.ashbyhq.com/globex">x</a><a href="https://jobs.ashbyhq.com/acme">y</a>'
        self.assertEqual(probe(both, feed)["ats_token"], "acme")

    def test_own_careers_address_that_redirects_to_a_board_counts(self):
        def fake(url, timeout=3):
            if url == "https://acme.com":
                return Resp("home", url=url)
            if url == "https://acme.com/careers":
                return Resp("board", url="https://jobs.ashbyhq.com/oldname")
            return Resp(data={"jobs": [{"title": "Docs Lead", "jobUrl": "u"}]}) if "api.ashbyhq.com" in url else None
        with mock.patch.object(fs, "_fetch", fake):
            self.assertEqual(fs.probe_company_site("acme.com")["docs_roles"], ["Docs Lead"])

    def test_pricing_needs_a_link(self):
        for page, expected in (("<p>We compare pricing models.</p>", False), ('<a href="/pricing">Plans</a>', True)):
            with mock.patch.object(fs, "_fetch", lambda url, timeout=3: Resp(page, url=url) if url == "https://acme.com" else None):
                self.assertEqual(fs.probe_company_site("acme.com")["commercial"], expected, page)


class OutreachRule(unittest.TestCase):
    @staticmethod
    def lead(kind="YC_BATCH", **kw):
        return dict({"signal_type": kind, "signal_types": [kind], "docs_status": "none_found", "opportunity_track": "0→1 Contract"}, **kw)

    def test_needs_money_and_a_reason(self):
        pay = {"pay_signs": ["pricing page"]}
        for lead, expected in (
            (self.lead(**pay), False), (self.lead(new_batch=True), False), (self.lead(new_batch=True, **pay), True),
            (self.lead(new_batch=True, description="Unmanned cargo airplanes", **pay), False),
            (self.lead(new_batch=True, description="Cloud inference for robotics", **pay), True),
            (self.lead(devrel_roles=["DevRel"], **pay), True), (self.lead("SDK_RELEASED"), False), (self.lead("SDK_RELEASED", **pay), True),
            (self.lead("HN_HIRING_COMPANY", commercial=True), True), (self.lead("HN_HIRING_DOCS", hiring_now=True), True),
        ):
            self.assertEqual(fs.apply_outreach_rule(lead), expected, lead)

    def test_pitch_matches_docs_status(self):
        for status, words in (("none_found", "found no docs site"), ("found", "own quickstart"), ("unverified", "own quickstart")):
            lead = self.lead("SDK_RELEASED", pay_signs=["x"], docs_status=status)
            fs.apply_outreach_rule(lead)
            self.assertIn(words, lead["opportunity_hint"])

    def test_changes_and_listing_date(self):
        week = ScoringOverTime()
        base = {"signal_type": "YC_HIRING", "docs_status": "none_found", "pay_signs": ["x"], "hiring_engineers": 4, "score_breakdown": ""}
        later = {**base, "docs_status": "found", "platform": "Mintlify", "hiring_engineers": 8}
        runs = week.weeks([[week.lead(**base)], [week.lead(**later)]] + [[week.lead(**later)] for _ in range(5)])
        self.assertEqual([sorted(x["changes"]) for x in runs], [[]] + [["docs_appeared", "eng_jump"]] * 5 + [[]])
        self.assertEqual([x["listed_since"] for x in runs], [""] + ["2026-12-08"] * 6)


class NewSources(unittest.TestCase):
    def test_hn_names(self):
        for line, name in (("Zoo -- https://zoo.dev/ -- Los Angeles (hybrid) or US remote", "Zoo"), ("Acme (https://acme.com) | Engineer | Remote", "Acme"),
                           ("Acme (YC S24) | Remote", "Acme"), ("REMOTE | Acme-Corp | Engineer", "Acme-Corp"), ("https://x.co", "HN employer")):
            self.assertEqual(fs._hn_company_name(line), name)

    def test_name_resembles_domain(self):
        self.assertEqual(fs._matching_name("Acme Inc", "acme.com", []), "Acme Inc")
        self.assertEqual(fs._matching_name("Cologne, Germany", "umh.app", ["Home", "UMH"]), "UMH")
        self.assertEqual(fs._matching_name("Sales Manager", "acme.com", ["Home"]), "acme.com")

    def test_hn_companies(self):
        def post(n, text, url, parent="1"):
            return {"objectID": n, "parent_id": parent, "comment_text": f'{text} | Remote<p>Our API. <a href="{url}">x</a>'}
        posts = [post(1, "Dev | Engineer", "https://dev.com"), post(2, "Golf | Engineer", "https://golf.com"), post(3, "Reply", "https://r.com", "9"),
                 post(4, "Docs | Technical Writer", "https://docsrole.com"), post(5, "City | Engineer", "https://careers.sf.gov"),
                 post(6, "Big | Engineer", "https://big.com"), post(7, "Board | Engineer", "https://grnh.se/abc")]
        def hn(endpoint, params):
            return posts if endpoint == "search" else [{"objectID": "1", "title": "Ask HN: Who is hiring? (December 2026)"}]
        def site(domain):
            return {"summary": "Golf simulators" if domain == "golf.com" else "The API for x", "description": "d", "eng_roles": 99 if domain == "big.com" else 2}
        with mock.patch.object(fs, "_hn_search", hn), mock.patch.object(fs, "cached_company_site", site), \
                mock.patch.object(fs, "probe_docs_infrastructure", return_value=("Greenfield / None", "e", False)):
            leads = fs.collect_hn_companies()
        self.assertEqual([(x["name"], x["domain"], x["score"], x["hn_month"]) for x in leads], [("Dev", "dev.com", 57, "December 2026")])

    def test_new_sdks(self):
        def repo(login, name="acme-sdk", kind="Organization", description="Python SDK", stars=30):
            return {"full_name": f"{login}/{name}", "name": name, "owner": {"login": login, "type": kind}, "description": description,
                    "stargazers_count": stars, "html_url": "u", "homepage": "", "created_at": ""}
        found = [repo("acme", description="Python SDK with examples"), repo("acme", "acme-sdk-go", stars=5), repo("person", kind="User"), repo("nvidia"), repo("fan", description="Unofficial SDK"),
                 repo("other", "website"), repo("audio", "audio-sdk-examples"), repo("bets", description="Official client: live odds"),
                 repo("cat", "cat", description="Official address directory and client downloads"), repo("nosite"), repo("huge")]
        orgs = {"acme": {"name": "Acme", "blog": "https://acme.com", "public_repos": 5}, "nosite": {"public_repos": 1},
                "huge": {"blog": "https://huge.com", "public_repos": 500}}
        with mock.patch.object(fs, "gh_search_window", return_value=found), \
                mock.patch.object(fs, "gh_get", lambda url, **kw: Resp(data=orgs[url.rsplit("/", 1)[1]])), \
                mock.patch.object(fs, "probe_docs_infrastructure", return_value=("Mintlify", "e", True)):
            leads = fs.collect_new_sdks()
        self.assertEqual([(x["name"], x["sdk_repo"], x["score"]) for x in leads], [("Acme", "acme/acme-sdk", 57)])


class YCHiring(unittest.TestCase):
    def test_selection(self):
        def company(name, team, one_liner="Developer API", status="Active"):
            return {"name": name, "website": f"https://{name}.com", "team_size": team, "one_liner": one_liner, "status": status,
                    "batch": "Winter 2020", "url": "yc"}
        blank = {"docs_roles": [], "possible_roles": [], "adjacent_roles": [], "eng_roles": 0}
        sites = {"role.com": dict(blank, docs_roles=["Technical Writer"]), "dev.com": dict(blank, eng_roles=6),
                 "nondev.com": dict(blank, eng_roles=20), "quiet.com": blank, "maybe.com": dict(blank, possible_roles=["Docs Lead"])}
        data = [company("dev", 30), company("role", 100, "Payroll"), company("nondev", 30, "Payroll"), company("quiet", 30),
                company("maybe", 30, "Payroll"), company("tiny", 9), company("huge", 201), company("gone", 30, status="Inactive")]
        with mock.patch.object(fs.requests, "get", return_value=Resp(data=data)), mock.patch.object(
            fs, "cached_company_site", lambda d: sites[d]
        ), mock.patch.object(fs, "probe_docs_infrastructure", return_value=("Greenfield / None", "e", False)):
            leads = fs.collect_yc_hiring()
        self.assertEqual([x["domain"] for x in leads], ["role.com", "maybe.com", "dev.com"])
        self.assertEqual(leads[2]["score"], 45 + 10 + 8 + 5 + 10)

    def test_bad_response(self):
        with mock.patch.object(fs.requests, "get", return_value=Resp(status=500)):
            self.assertEqual(fs.collect_yc_hiring(), [])


class Ranking(unittest.TestCase):
    def test_docs_moves(self):
        for msg in ("Migrate docs from MkDocs to Mintlify", "docs: migrate documentation from MkDocs to Zensical and fix tables",
                    "Move the docs from Mintlify to Astro Starlight (#6)", "docs: migrate Hermes documentation to Docusaurus",
                    "Move docs to a separate repo", "Move docs to new docs site"):
            self.assertTrue(fs.DOCS_MOVE_RE.search(msg), msg)
        for msg in ("keep STREAMING_AVAILABLE and move docs to a separate PR", "docs: switch docs to British English",
                    "docs: rewrite the documentation and switch docs/ to it (#48)", "Migrate docs to fastship-docs, update CI",
                    "align migrated doc and role check", "migrate documentation to Midscene and refresh READMEs"):
            self.assertFalse(fs.DOCS_MOVE_RE.search(msg), msg)

    def test_not_setup(self):
        for msg in ("chore: remove dead code left from the Docusaurus migration", "feat(web): add Mintlify sponsorship", "fix(docs): mkdocs add nav"):
            self.assertTrue(fs.COMMIT_NOT_SETUP.search(msg), msg)
        for msg in ("Migrate to Mintlify and remove Docusaurus", "feat(docs): add Fumadocs documentation site"):
            self.assertFalse(fs.COMMIT_NOT_SETUP.search(msg), msg)

    def test_blocklist_and_domains(self):
        self.assertTrue(all(map(fs.is_blocked_org, ("Google-Gemini", "google-labs-code", "NVIDIA", "web-infra-dev"))))
        self.assertFalse(any(map(fs.is_blocked_org, ("googol", "opencoredev", "awsome"))))
        for url in ("https://x.readthedocs.io/en", "https://ai.google.dev", "https://huggingface.co/a", "https://medium.com/@a"):
            self.assertIsNone(fs.extract_root_domain(url), url)
        self.assertEqual(fs.extract_root_domain("https://docs.acme.com"), "acme.com")

    def test_business_check(self):
        def lead(kind="DOC_ISSUE_OPEN", **kw):
            return dict({"name": "x", "url": "u", "domain": "", "score": 70, "score_breakdown": "b", "signal_type": kind, "_star_bonus": 15}, **kw)
        leads = [lead(), lead(domain="biz.com"), lead("DOCS_CONFIG_ADDED", domain="hobby.com"), lead(domain="down.com"),
                 lead("YC_BATCH", domain="hobby.com", _star_bonus=0)]
        blank = {"commercial": False, "careers_url": "", "eng_roles": 0, "docs_roles": [], "possible_roles": [], "reachable": True}
        sites = {"biz.com": dict(blank, commercial=True), "hobby.com": blank, "down.com": dict(blank, reachable=False)}
        with mock.patch.object(fs, "cached_company_site", lambda d: sites[d]):
            fs.enrich_with_site_signals(leads)
        self.assertEqual([x["score"] for x in leads], [70 - 8 - 20, 75, 70 - 8 - 20, 70, 70])
        self.assertFalse(any("_star_bonus" in x for x in leads))
        self.assertEqual(leads[0]["score_breakdown"], "b · -8 star points halved (no signs of a business) · -20 no signs of a business (hobby / OSS?)")


class Snapshots(unittest.TestCase):
    def payload(self, score=50, **counts):
        return {"updated_at": "x", "collector_counts": counts, "leads": [
            {"name": "B", "domain": "b.com", "score": score, "hiring_now": False, "detail": "long"},
            {"name": "A", "domain": "a.com", "score": 1, "hiring_now": True}]}

    def test_one_file_per_week_and_failed_rerun_keeps_earlier(self):
        day = datetime.date(2027, 1, 1)  # ISO week 53 of 2026
        with tempfile.TemporaryDirectory() as tmp:
            path = fs.save_snapshot(self.payload(YC_BATCH=2, HN_HIRING_DOCS=0), Path(tmp), day)
            self.assertEqual(path.name, "2026-W53.json")
            data = json.loads(path.read_text())
            self.assertEqual([x["key"] for x in data["leads"]], ["domain:a.com", "domain:b.com"])
            self.assertNotIn("detail", data["leads"][1])
            self.assertIsNone(fs.save_snapshot(self.payload(99, YC_BATCH=0), Path(tmp), day))
            self.assertEqual(json.loads(path.read_text())["leads"][1]["score"], 50)
            fs.save_snapshot(self.payload(77, YC_BATCH=3), Path(tmp), day)
            self.assertEqual(json.loads(path.read_text())["leads"][1]["score"], 77)
            fs.save_snapshot(self.payload(YC_BATCH=3), Path(tmp), day + datetime.timedelta(days=7))
            self.assertEqual(len(list(Path(tmp).iterdir())), 2)


class RepoMeta(unittest.TestCase):
    def test_graphql_batches_and_missing_repo(self):
        cache = {}
        with mock.patch.object(fs, "GITHUB_TOKEN", "t"), mock.patch.object(
            fs.requests, "post", return_value=Resp(data={"data": {"r0": node("Acme/One", repos=99), "r1": None}, "errors": [1]})
        ) as post:
            metas = fs.fetch_github_repo_metas(["acme/one", "acme/gone"], cache)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(list(metas), ["acme/one"])
        self.assertEqual(metas["acme/one"]["owner"]["type"], "Organization")
        self.assertFalse(cache["acme"])  # more repos than ORG_MAX_PUBLIC_REPOS

    def test_rest_fallback_is_capped(self):
        with mock.patch.object(fs, "GITHUB_TOKEN", ""), mock.patch.object(
            fs, "fetch_github_repo_meta", return_value={"full_name": "a/b"}
        ) as rest:
            fs.fetch_github_repo_metas([f"a/{i}" for i in range(100)], {})
        self.assertEqual(rest.call_count, fs.REST_META_FALLBACK_MAX)


class DocsStatusAndLinks(unittest.TestCase):
    def test_status(self):
        self.assertEqual([fs.docs_status(True), fs.docs_status(False), fs.docs_status(None), fs.docs_status(False, checked=False)],
                         ["found", "none_found", "unverified", "unverified"])

    def test_merge_keeps_job_link_and_types(self):
        base = {"name": "Acme", "domain": "acme.com", "repo": "acme/x", "stars": 1, "platform": "Greenfield / None",
                "score_breakdown": "b", "detail": "d", "docs_status": "none_found"}
        issue = dict(base, url="issue", signal_type="DOC_ISSUE_OPEN", score=110)
        role = dict(base, url="job", role_url="job", hiring_roles=["Technical Writer"], signal_type="HIRING_DOCS_ROLE", score=85)
        with tempfile.TemporaryDirectory() as tmp:
            lead = fs.merge_with_existing_state([issue, role], Path(tmp) / "a.json", Path(tmp) / "b.json")["leads"][0]
        self.assertEqual((lead["url"], lead["role_url"]), ("issue", "job"))
        self.assertEqual(lead["signal_types"], ["DOC_ISSUE_OPEN", "HIRING_DOCS_ROLE"])


class Collectors(unittest.TestCase):
    def collect(self, fn, results, metas):
        def search(kind, terms, *rest):
            return results
        with mock.patch.object(fs, "gh_search_window", search), mock.patch.object(
            fs, "fetch_github_repo_metas", return_value=metas
        ), mock.patch.object(fs, "check_org_size_ok", return_value=True), mock.patch.object(
            fs, "probe_github_repo_platform", return_value=None
        ):
            return fn()

    def test_commits(self):
        def commit(repo, msg):
            return {"commit": {"message": msg, "author": {"name": "x"}}, "repository": {"full_name": repo}, "html_url": repo}
        metas = {r: fs._repo_meta_from_graphql(node(r)) for r in ("a/migrate", "b/unrelated", "c/bump")}
        leads = self.collect(fs.collect_github_docs_configs, [
            commit("a/migrate", "Migrate docs from MkDocs to Mintlify"),
            commit("b/unrelated", "Add login page\n\nmentions mintlify docs"),
            commit("c/bump", "Bump docusaurus to 4"),
        ], metas)
        self.assertEqual([(x["repo"], x["platform"]) for x in leads], [("a/migrate", "Mintlify")])

    def test_issues_prefer_help_wanted_and_drop_bots(self):
        def issue(repo, title, labels=(), kind="User"):
            return {"title": title, "repository_url": f"https://api.github.com/repos/{repo}", "html_url": title,
                    "user": {"login": "u", "type": kind}, "labels": [{"name": n} for n in labels], "created_at": "2026-01-01"}
        metas = {r: fs._repo_meta_from_graphql(node(r)) for r in ("a/b", "c/d")}
        leads = self.collect(fs.collect_github_doc_issues, [
            issue("a/b", "Update docs"), issue("a/b", "Add quickstart guide", ["help wanted"]),
            issue("c/d", "Update docs", kind="Bot"),
        ], metas)
        self.assertEqual([x["url"] for x in leads], ["Add quickstart guide"])

    def test_one_lead_per_owner_keeps_best(self):
        def commit(repo):
            return {"commit": {"message": "Migrate docs to Mintlify"}, "repository": {"full_name": repo}, "html_url": repo}
        metas = {"a/x": fs._repo_meta_from_graphql(node("a/x", 5)), "a/y": fs._repo_meta_from_graphql(node("a/y", 500)),
                 "b/z": fs._repo_meta_from_graphql(node("b/z", 30))}
        leads = self.collect(fs.collect_github_docs_configs, [commit(r) for r in metas], metas)
        self.assertEqual([x["repo"] for x in leads], ["a/y", "b/z"])

    def test_writer_request(self):
        for t in ("Looking for a technical writer", "Technical writer wanted", "Need help with docs", "We need a docs writer"):
            self.assertTrue(fs.WRITER_REQUEST_RE.search(t), t)
        for t in ("[docs-writer] README", "Tighten the docs-writer role", "Senior Technical Writer (Tier 2)"):
            self.assertFalse(fs.WRITER_REQUEST_RE.search(t), t)


if __name__ == "__main__":
    unittest.main()
