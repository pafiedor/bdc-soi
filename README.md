# bdc-soi

`bdc-soi` builds position-level tables from the Schedules of Investments of US business development companies
(BDCs). It lists the BDCs, downloads the inline XBRL instances of their 10-Q and 10-K filings from SEC EDGAR, reads
the positions, removes subtotals and repeated lines, and compares what is left with the portfolio total that each
filing reports. The coverage table below shows how much of the panel reconciles, quarter by quarter.

## What it does not do

- It does not match borrowers across filers. Issuer names stay as each filer writes them.
- It does not read any field from the filing HTML, only from the XBRL instance.
- It ships no compiled data. The repository holds the code, a list of the filings used and the coverage table;
  the positions have to be built.
- It has no dashboard.

## Install

Python 3.10 or later.

```sh
git clone https://github.com/pafiedor/bdc-soi
cd bdc-soi
pip install -e .
```

The SEC asks automated clients to identify themselves. `SEC_USER_AGENT` must be set to a name and a contact email
address before `universe` or `fetch` runs, and before `listing` if it has submissions to download. There is no
default. The value must contain only ASCII or other Latin-1 characters. It is sent to the SEC with each request and is
never stored in a file or printed.

```sh
export SEC_USER_AGENT="your name and your email address"
```

## Run

The commands run in this order. `--workdir` names the directory that holds the downloads and the results; the default
is the current directory.

```sh
bdc-soi --workdir work universe
bdc-soi --workdir work fetch
bdc-soi --workdir work denominators
bdc-soi --workdir work build
bdc-soi --workdir work coverage
bdc-soi --workdir work listing
```

| command | reads | writes | time in the reference build |
| --- | --- | --- | --- |
| `universe` | SEC lists, EDGAR full-text search, submissions | `out/universe.csv`, `out/registers/`, `out/bdc_universe_2022_2026.csv`, `out/n54a_filers.csv` | live check: 7 min 6 s, with waits after server errors |
| `fetch` | submissions, filing folders | `raw/`, `out/fetch_log_history.csv` | not timed in full; live check: 50 s for three companies (45 filings) |
| `denominators` | `raw/` | `out/denominators_raw.csv`, `out/denominators_history.csv` | 21 s |
| `build` | `raw/`, the totals | `out/positions/`, `out/facts_long/`, `out/recon_history.csv`, `out/recon_gap_panel.csv` | 212 s |
| `coverage` | `out/recon_history.csv` | `out/coverage_by_quarter.csv` | under 1 s |
| `listing` | `raw/`, submissions | `subm/`, `out/cover_tags_*.csv`, `out/listing_*.csv` | 146 s |

The reference build read 2733 instances that were already on disk, on a computer with 8 processor cores.
`denominators` uses all of them unless `--workers` says otherwise; the other commands use one. The time of `listing`
is for a first run with the submissions already on disk; a later run reads only the cover pages of new instances.
Requests to the SEC are at least 0.2 seconds apart, and a new instance takes two of them, so a first `fetch` of the
full panel is long. It can be interrupted: a rerun skips the instances that are complete.

The later steps read the filings in the log, `out/fetch_log_history.csv`. The log is that of the last `fetch` that ran
to its end: a run in progress writes `out/fetch_log_history.csv.part` beside it, so an interrupted run leaves the
earlier log as it was, and a first run that is interrupted leaves none. Each `fetch` without `--only` writes the log
anew, and `--since` narrows it, and with it the next `build`, to the periods from that date. If the submissions of a
company cannot be read, the log keeps the rows it had for that company, `fetch` says so and returns 1. An instance
that arrives empty is not saved, and its row has the status `error: empty instance`. `denominators`, `build` and
`listing` stop if the log has no fetched filing, and leave their earlier output as it was.

Other options:

```sh
bdc-soi --workdir work universe --refresh              # search for N-54A filers again
bdc-soi --workdir work fetch --since 2024-01-01        # periods that end on or after a date (default 2022-06-30)
bdc-soi --workdir work fetch --only 17313 1287750      # some companies; the log keeps its rows for the others
bdc-soi --workdir work denominators --derive-only      # choose the totals again without reading the instances
bdc-soi --workdir work coverage --readme README.md     # also replace the table in this file
bdc-soi --workdir work manifest --to manifest          # write manifest/filings.csv and manifest/coverage.csv
bdc-soi --workdir work verify                          # which filings of the manifest are not in the workdir
```

The exit code is 0 on success, 1 if a request failed or `verify` found an instance missing, and 2 if a command cannot
run as given, for example because an earlier step has not run. The message names that step.

`manifest/filings.csv` lists the 2954 filings, by 218 companies, behind the reference build: 2733 have an inline XBRL
instance and 221 do not. `accession` is the 18-digit accession number without dashes; read it as text. `verify`
compares the list with a workdir. `fetch` does not read the list: it takes the filings that EDGAR shows on the day it
runs, so a later panel can have more of them.

## Coverage

One row per calendar quarter. A company counts once per quarter, with its latest period.

<!-- coverage:start -->
| quarter | companies | with_total | investments_bn | assets_bn | total_unflagged_pct | positions_pct | within_2_pct | within_5_pct | within_2_n |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2022Q2 | 30 | 2 | 2.0 | 2.9 | 100.0 | 0.0 | 0.0 | 0.0 | 0 |
| 2022Q3 | 55 | 52 | 172.8 | 183.0 | 94.9 | 0.0 | 0.0 | 0.0 | 0 |
| 2022Q4 | 113 | 67 | 184.9 | 195.6 | 92.7 | 0.1 | 0.0 | 0.1 | 0 |
| 2023Q1 | 134 | 132 | 265.3 | 280.5 | 90.3 | 0.0 | 0.0 | 0.0 | 0 |
| 2023Q2 | 143 | 140 | 274.2 | 291.0 | 90.5 | 93.2 | 56.1 | 71.2 | 43 |
| 2023Q3 | 148 | 143 | 277.7 | 295.8 | 90.9 | 97.5 | 54.5 | 70.4 | 48 |
| 2023Q4 | 151 | 147 | 301.2 | 319.1 | 90.1 | 97.9 | 56.9 | 72.0 | 49 |
| 2024Q1 | 158 | 152 | 323.6 | 344.7 | 89.1 | 97.8 | 56.4 | 70.5 | 56 |
| 2024Q2 | 162 | 158 | 353.4 | 375.4 | 88.8 | 97.9 | 62.4 | 72.6 | 61 |
| 2024Q3 | 167 | 162 | 385.3 | 408.4 | 90.1 | 98.4 | 61.6 | 72.5 | 63 |
| 2024Q4 | 167 | 163 | 417.2 | 440.8 | 89.4 | 98.6 | 64.0 | 70.1 | 55 |
| 2025Q1 | 171 | 169 | 448.1 | 474.2 | 88.8 | 98.6 | 58.0 | 68.9 | 48 |
| 2025Q2 | 168 | 167 | 476.7 | 501.9 | 92.3 | 99.9 | 76.1 | 85.3 | 101 |
| 2025Q3 | 172 | 169 | 506.6 | 533.9 | 90.9 | 99.9 | 80.9 | 85.6 | 108 |
| 2025Q4 | 178 | 175 | 543.5 | 572.3 | 85.9 | 99.9 | 77.6 | 87.6 | 106 |
| 2026Q1 | 181 | 176 | 544.0 | 574.4 | 85.5 | 99.8 | 75.6 | 86.4 | 105 |
| 2026Q2 | 181 | 178 | 549.7 | 576.1 | 89.0 | 99.8 | 76.4 | 84.1 | 115 |
| 2026Q3 | 174 | 172 | 544.0 | 571.4 | 85.7 | 99.8 | 74.9 | 83.1 | 101 |
<!-- coverage:end -->

- `companies`: companies in scope with an instance; `with_total`: those with a reported portfolio total.
- `investments_bn`, `assets_bn`: sums of the reported portfolio totals and of total assets, in billions of dollars.
- `total_unflagged_pct`: share of `investments_bn` whose reported total passes every check of the `denominators` step.
- `positions_pct`: share in filings with positions.
- `within_2_pct`, `within_5_pct`: share in filings whose cleaned positions sum to within 2 or 5 per cent of the
  reported total; `within_2_n` is the number of companies within 2 per cent.

`out/recon_history.csv` has the gap of every company and period. The reference build has 2680 company-periods: 2076
with positions, 577 without, 27 after the end of the company's scope, and none that could not be parsed.

## Removed lines

Filers tag subtotals, affiliate schedules and the holdings of joint ventures on the same axis as their positions. Each
line of `out/positions/` has a verdict in the column `drop`: empty for a line that is kept, else the rule that
removed it. No line is deleted. The reference build kept 704529 lines, 603832 of them with a fair value, and removed 50936, 50116 of them with a
fair value.

| verdict | lines removed | what the rule finds |
| --- | --- | --- |
| `cash` | 804 | cash and money market funds |
| `JV look-through` | 2906 | holdings of a joint venture, named after a vertical bar |
| `issuer subtotal` | 18002 | a line within 0.5 per cent or $1 million of the sum of the issuer's other lines |
| `duplicate line` | 2504 | a line equal to another of the issuer, with no instrument or only an affiliation label |
| `prefix` | 11680 | a line whose name begins other names and whose value is their sum |
| `block` | 2373 | a line equal to the sum of the lines directly above it |
| `jv` | 5930 | holdings of a joint venture that the company also holds as a line, in any other format |
| `affdup` | 547 | an affiliate schedule that repeats an issuer and value without cost or principal |
| `grand` | 890 | a line without principal worth more than half the reported total |
| `pctlabel` | 654 | a heading that ends in a percentage of net assets |
| `affsection` | 1821 | an affiliate schedule that repeats a holding under a section heading |
| `tail` | 1356 | an appendix after the unfunded commitments, only if removing it reconciles the filing |
| `fsk_repeat` | 320 | FS KKR Capital Corp: holdings listed again under an asset class |
| `cgbd_jv` | 1099 | Carlyle Secured Lending: the schedules of its two joint ventures |
| `cgbd_affrepeat` | 50 | Carlyle Secured Lending: affiliated holdings listed again |

The rules run in this order. `grand` and `tail` use the reported total, so for those lines the reconciliation is not
an independent check.

## Universe

A company is a candidate if it is in one of two sources:

1. the SEC's Business Development Company Report lists, 2022 to 2026. Every company on them is included, unless
   EDGAR has no submissions for it;
2. the N-54A filings (election to be a BDC) found by EDGAR full-text search from 2001. A company that is only here is
   included if it elected in 2010 or later, has a 10-Q or 10-K in the window, and did not withdraw before it.

A run of `universe --refresh` on 31 December 2026 gave 415 candidates, of which 274 are included: 253 from the SEC
lists and 21 by N-54A election. Of the 141 left out, 118 withdrew before the window, 17 elected before 2010 and are on
no SEC list, 4 have no 10-Q or 10-K in the window, and 2 have no submissions on EDGAR. The universe behind the
reference build is a little older: 413 candidates, 273 included (253 and 20). The two candidates added since are N-54A
elections filed in September and October 2026; one is included and one has no periodic filing yet. Two companies
included in both have since filed an N-54C, which ends their scope at 2026-09-30. Of the 273 companies of the
reference build, 218 have a filing in the manifest.

`out/universe.csv` keeps every candidate, with the reason for its inclusion or exclusion. The scope of a company ends
with the last quarter-end before it files an N-54C (withdrawal of the election). Two overrides in
`src/bdc_soi/data/scope_overrides.csv` cover changes of status that no N-54C on EDGAR shows:

- NewtekOne (CIK 1587987), out of scope after 2022-12-31: it became a financial holding company in January 2023;
- Terra Income Fund 6 (CIK 1577134), out of scope after 2022-09-30: it merged into another structure in 2022.

If a request for a company's submissions fails, `universe` stops and leaves an earlier `out/universe.csv` as it was.

`universe` downloads each SEC list once and keeps it in `out/registers/`; delete a file there to download it again.
It keeps the result of the N-54A search in `out/n54a_filers.csv` and repeats the search only with `--refresh`, so
without it a company that elected after the first run and is on no SEC list does not become a candidate.

## Listing status

`listing` gives each filing a status at its period end. `out/listing_flag.csv` has one row per company and period.

| status | filings | evidence |
| --- | --- | --- |
| `listed` | 905 | common stock on an exchange in the cover-page tags of any of its filings; for companies that listed inside the panel, from the date of the Form 8-A12B |
| `otc` | 31 | from the date of delisting from the exchange, or throughout for a company that traded over the counter |
| `nontraded_nav` | 792 | not listed, with at least three issuer tender offers (SC TO-I) since 2021, or a hand-reviewed override |
| `nontraded_other` | 1005 | none of these |

The dates and the overrides, with their reasons, are in `src/bdc_soi/data/listing_dates.csv` and
`src/bdc_soi/data/nav_overrides.csv`. A tender programme counts as stopped if its last offer is more than nine months
before the panel end; it then ends six months after that offer. `--panel-end` sets that date; pass it only to reproduce a build as of an earlier date. The default is the latest
period end among the filings; the reference build used 2026-06-30.

`listing` downloads the submissions of each company once, into `subm/`, and never again. Delete `subm/`, or the file
of a company, before a later run: otherwise the forms and tender offers counted are those of the first run, and a
company that has since listed, delisted or started a tender programme keeps its old status.

The status is compared with the cover page of the same filing. In the reference build 1676 filings agree, 1051 have no
cover-page tags, 5 differ because the company listed or delisted between period end and filing, and 1 conflicts.

## Known limits

- There are almost no positions before 2023Q2: filings up to then rarely tag them.
- Before 2023Q1 most filings have no XBRL instance at all: 200 of the 221 filings without one have periods in 2022Q2
  to 2022Q4, and the table has only 30, 55 and 113 companies in those quarters, against 134 in 2023Q1. From 2023Q2 to
  2025Q1 between 22 and 46 companies a quarter have an instance and no positions; `positions_pct` is weighted by
  value and does not show them.
- Reconciliation is weaker before 2025Q2. From 2023Q2 to 2025Q1, filings within 2 per cent hold between 54.5 and 64.0
  per cent of investments; from 2025Q2 to 2026Q3, between 74.9 and 80.9 per cent.
- Some filings report several totals that disagree. If the positions sum to within 2 per cent of one of them and not of
  the first choice, that one is used, so the choice of total is not always independent of the positions. The column
  `denom_note` of `out/recon_history.csv` marks these filings.
- A gap near zero does not prove that every line is right, since errors can offset each other.
- `bdc_soi.families` maps companies to manager families by keywords in the company name
  (`src/bdc_soi/data/families.csv`). It is not a record of ownership or advisory contracts. A company that no keyword
  matches is its own family.
- Exchange listing dates are the dates of registration forms. First trading dates were not checked independently.
- In `out/listing_cover.csv` and `out/listing_status.csv` the column `acc` is a number: it has lost its leading zeros
  and can end in `.0`. Join on `cik`, `period`, `form` and `filed`, or use `manifest/filings.csv`. Without `filed` the
  key is not unique: two companies amended a 10-K twice.
- An instance that is not well-formed XML does not stop a step. `build` gives it a `parse error` status in the
  reconciliation table. `listing` skips it with a line on stderr, and its filing reads as one without cover-page tags;
  the next `listing` tries it again.

## Licence and citation

The code is under the MIT licence (`LICENSE`). The files in `manifest/` are under CC BY 4.0 (`manifest/LICENSE`).
Neither covers the SEC filings themselves.

To cite: *bdc-soi: Schedule-of-investments tables for business development companies, built from SEC filings*,
version 0.1.0, 2026, https://github.com/pafiedor/bdc-soi.
