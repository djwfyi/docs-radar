---
title: Guide
description: How to use docs-radar leads, what the labels mean, how scores work, and known limits.
---

docs-radar looks for companies and projects that may need a technical writer. It checks public sources once a week and lists what it finds. Most entries are not job posts.

## How to use a lead

1. **Check the evidence.** Open the main link on the card. Confirm that the job, issue, or product is still current.
2. **Look at their docs yourself.** The automatic check can miss docs, especially behind a login or at an unusual address.
3. **Decide whether they can pay.** Pricing, customers, funding, and open engineering jobs are better signs than GitHub stars.
4. **Make a specific offer.** Name one problem you found and one thing you would deliver.
5. **Hide leads you’ve finished with.** Hidden leads are saved only in this browser.

## What the labels mean

**Hiring now**
: The latest run found a docs or writer job title on a job board, in a company’s structured job data, or in a Hacker News hiring post.

**Cold lead**
: No docs job was confirmed. You would be introducing yourself.

**Open issue**
: A public project has an open issue about its docs. This is usually unpaid.

**Possible role, unconfirmed**
: A careers page has a matching heading, but no structured job listing. It adds no score.

**Pick** and **Editor’s note**
: Chosen or commented on by a person. Everything else is automatic.

**New**
: First found in the seven days up to the latest run.

### What you can do

**Apply or pitch a full-time role**
: They have an open docs role, or may be big enough to need a writer.

**Pitch a first docs project**
: Small or early team that may not have anyone on docs.

**Offer to fix or migrate docs**
: Their docs look improvised, or they are moving platforms.

**Contribute a docs fix**
: There is a public docs issue. Usually unpaid, but it gives you a visible work sample.

### Docs status

**Docs found**
: A docs site or platform was detected.

**No docs site found**
: The usual addresses, such as `docs.company.com` and `/docs`, returned nothing. They may still have docs elsewhere.

**Not verified**
: The check couldn’t tell.

### Sources and terms

**Y Combinator (YC)**
: A startup investor that funds companies in groups called batches.

**Hacker News (HN)**
: A technology forum. *Show HN* posts are product launches. *Who is hiring?* is its monthly jobs thread.

**Docs commit**
: A recent code change that added or moved a docs tool.

**GitHub stars**
: Bookmarks from GitHub users. They show attention, not budget or a need for docs.

## What scores mean

A higher score means more or stronger signs, up to 115. It is not your chance of getting hired. As a rough guide, 80 or more is strong and below 60 is weak.

<details>
<summary>Full scoring rules</summary>

Each lead starts with points for its source, then gains or loses points for the signs below. Each card’s **Details** section lists its exact points.

**Open docs role:** 85 to start. +5 early-stage company, +5 pricing page, +5 if the role is contract or part-time. The title must appear on a public job board (Greenhouse, Lever, Ashby, or Workable) or in the careers page’s structured job data.

**HN hiring post:** 70 to start in “Who is hiring?”, or 80 for a company seeking a freelancer. +10 contract or freelance wording, +5 remote, +5 early-stage wording, +5 company site listed. The post must name the role as an opening. The contract points apply only to “Who is hiring?” posts. The last two threads of each kind are checked.

**Docs commit:** 50 to start for Mintlify, Docusaurus, MkDocs, VitePress, Starlight, Fumadocs, Antora, or a docs migration that names a tool or a new site or repo. +10 at 25 stars, +20 at 100, or +25 at 1,000. For `llms.txt` or Vale, 35 to start, +10 at 25 stars or +20 at 250. All: +15 custom domain, +10 docs migration wording.

**Docs issue:** 40 to start. +4 at 15 stars, +8 at 100, +12 at 1,000, or +15 at 5,000. +15 “help wanted” or “good first issue”, +15 if the title asks for a writer or help with docs, +10 live site or detected docs. The title must mention docs, the author must not be a bot, and the project must have at least 30 stars (personal) or 10 (organization) and recent activity within 90 days.

**Show HN:** 35 to start. +10 at 25 HN points, +18 at 75, or +25 at 200. +5 at 100 stars or +10 at 500. +12 no docs site found on a custom domain, +8 docs found, or −10 for a personal `github.io` page with under 100 stars.

**Y Combinator (hiring):** 45 to start. +10 for a team of 10–50 or +6 for 51–200. +8 developer product, +5 hiring in developer relations, +5 five or more open engineering roles, +10 no docs site found on a developer product, or +6 custom or early docs. Only companies Y Combinator marks as hiring are checked. They are listed when they have a docs role, a possible one, or a developer product with at least three open engineering roles or a developer-relations role. The top 80 are kept.

**Y Combinator (recent):** 38 to start. Up to 200 companies from the last six batches, with those that are hiring first.

- Docs: +16 none found on a developer product, +8 none found and product type unclear, +2 none found on hardware or non-software, +10 custom or early docs, +6 established platform, or +4 not verified.
- Team: +10 for 4–25 people, +5 for 2–3, or +4 larger or unlisted.
- Batch: +8 current, +5 recent, or +2 older.
- Product: +4 developer-facing.
- Verified GitHub organization: +2, +4 at 25 stars, +6 at 100, +9 at 1,000, or +12 at 5,000. Halved when docs are on an established platform.

**All leads:** +5 pricing, demo, careers page, or job board found. Docs issues, docs commits, and Show HN leads with none of these, or with no website, lose 20 points, and docs issues and commits also lose half their star points. +5 hiring three or more engineers. +10 found through more than one source. A source from the last 28 days counts, except that jobs and docs issues must be in the latest run. Since the previous weekly run: +5 for at least 10 new stars and 2% growth, or +10 for at least 25 and 5%. Age alone never changes a score.

GitHub commit and issue results keep the best lead per owner and the top 60 of each.

</details>

## Known limits

- **Search is sampled.** GitHub limits how much can be read, so each weekly run reads part of the results for common searches. For docs issues, it reads the ones with the most comments and reactions.
- **Coverage is narrow.** Most leads are Y Combinator companies, and many recent ones are very small. A small team may not have a budget for a writer.
- **Docs checks make mistakes.** A slow or blocked site can look like it has no docs.
- **Information gets old.** Jobs close and issues get fixed between weekly runs.
- **A source sometimes fails.** Its earlier leads stay for up to 15 days, marked “Not rechecked since”.
- **No personal contact details are collected.** You need to find the right person yourself.
