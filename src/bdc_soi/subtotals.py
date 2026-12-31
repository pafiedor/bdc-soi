"""Generic subtotal / duplicate detection for BDC Schedule-of-Investments lines.

Operates on one filing's position lines (one row per identifier, core concepts wide) with an
`ord` column giving document order (first appearance of the identifier in the instance).
Each rule returns a boolean mask of lines to drop; `apply_rules` runs them in sequence on the
lines still kept and records the first rule that fired in `drop`.

Rules
  prefix   A line whose identifier is a strict prefix (at a non-alphanumeric boundary) of other
           identifiers, and whose FV equals the sum of its bottom-level descendants (±tol).
           Goldman Sachs BDC, Sixth Street Lending Partners, Ares Capital, Golub ("Issuer, One stop 1").
  block    (candidate label must not name an instrument; see INSTR_RE)
           Reading in document order: a line whose FV equals the sum of the contiguous run of
           unabsorbed lines directly above it is a subtotal and replaces that run, so a sector
           total can later absorb issuer totals. Match must be exact up to rounding ($1,000 per
           summed line, or 0.01%); the candidate must have no principal or say "Total". A run of
           one counts only if the candidate has no principal and the line above does (so
           identical consecutive loans survive). A 0.5% tolerance broke 336 filings by coincidence.
           Apollo Debt Solutions sector totals, Hercules "Total <issuer>".
  jv       Look-through lines of a joint venture the BDC also holds as a line, any separator or
           position: BCRED "X, Emerald JV LP", "X Emerald JV LP", "Emerald JV LP, X".
  grand      no-principal line worth >50% of the portfolio (needs the denominator); not if the
             label names a company/fund/security (CORP_RE) unless it says "Total" -- Ares Core
             Infrastructure's Denali Equity Holdings LLC is 84% of its portfolio and real
  pctlabel   header labelled with a percent of net assets, no principal, same name guard (TCW's
             "... Holdings LLC Term Loan - 9.50%" is a coupon)
  affsection affiliate-schedule repeat under a section prefix, matched on FV + a shared name token
  tail       appendix after the unfunded-commitments list, dropped only when the filer's own total
             confirms it (see rule_tail)
  affdup   Affiliate-schedule repeats: same normalised issuer and same FV (±0.1%) as an earlier
           kept line that has cost or principal, while the repeat has neither and carries no
           instrument text (only issuer, footnote markers, affiliation labels). Blue Owl "(c)"
           affiliate lines. (Matching against lines without cost/principal broke MSC Income Fund,
           which tags neither, so equal-valued tranches of one issuer looked like repeats; MSC's
           "Secured Debt 1.1" lines name a tranche and are real.)
"""
from __future__ import annotations

import bisect
import re

import numpy as np
import pandas as pd

FV = "InvestmentOwnedAtFairValue"
CO = "InvestmentOwnedAtCost"
PR = "InvestmentOwnedBalancePrincipalAmount"


def norm_id(s):
    return re.sub(r"\s+", " ", str(s)).strip()


def rule_prefix(g, tol=0.005):
    ids = g.nid.tolist()
    fvs = g[FV].to_numpy(float)
    n = len(ids)
    order = sorted(range(n), key=lambda i: ids[i])
    sid = [ids[i] for i in order]
    desc = []
    for pos, i in enumerate(order):
        p = ids[i]
        hi = bisect.bisect_left(sid, p + "\uffff")
        desc.append((i, [order[j] for j in range(pos + 1, hi)
                         if len(sid[j]) > len(p) and not sid[j][len(p)].isalnum()]))
    desc = dict(desc)
    has = np.array([bool(desc[i]) for i in range(n)])
    out = np.zeros(n, bool)
    for i in range(n):
        if not has[i] or not (fvs[i] > 0):
            continue
        leaves = [j for j in desc[i] if not has[j] and np.isfinite(fvs[j])]
        ls = fvs[leaves].sum() if leaves else 0.0
        out[i] = ls > 0 and abs(fvs[i] - ls) <= tol * abs(fvs[i])
    return out


# instrument words: a label containing one names a position, not a subtotal (unless it says "Total")
INSTR_RE = re.compile(r"(?i)\b(?:loans?|lien|term|revolv\w*|delayed draw|notes?|bonds?|debt|units?|shares?|stock|"
                      r"warrants?|interests?|equity|preferred|common|membership|subordinated|unitranche|one stop|"
                      r"tranche|facility|claim|certificates?)\b")


def rule_block(g, max_back=400):
    g = g.sort_values("ord")
    idx = g.index.to_numpy()
    fv = g[FV].to_numpy(float)
    pr = g[PR].to_numpy(float) if PR in g else np.full(len(g), np.nan)
    lab_total = g.nid.str.contains(r"\btotal\b", case=False, regex=True).to_numpy()
    lab_instr = g.nid.str.contains(INSTR_RE, regex=True).to_numpy()
    stack = []            # open items: (fv, has_principal)
    drop = np.zeros(len(g), bool)
    for k in range(len(g)):
        v = fv[k]
        if not np.isfinite(v):
            continue
        matched = 0
        eligible = v > 0 and stack and (lab_total[k] or (np.isnan(pr[k]) and not lab_instr[k]))
        if eligible:
            cum = 0.0
            for depth in range(1, min(len(stack), max_back) + 1):
                cum += stack[-depth][0]
                # schedules print in thousands: a true subtotal is exact up to rounding of its parts
                if abs(cum - v) <= max(1000.0 * depth, 1e-4 * abs(v)):
                    if depth >= 2 or (np.isnan(pr[k]) and stack[-1][1]):
                        matched = depth
                    break
                if cum > v * 1.001 and all(s[0] >= 0 for s in stack[-depth:]):
                    break
        if matched:
            drop[k] = True
            del stack[-matched:]
            stack.append((v, False))
        else:
            stack.append((v, np.isfinite(pr[k])))
    return pd.Series(drop, index=idx)


JV_CORE_RE = re.compile(r"\b([A-Z][\w&'.-]*(?:\s+[A-Z][\w&'.-]*){0,3}\s+JV)\b")
JV_FILLER = {"lp", "llc", "l", "p", "inc", "interest", "interests", "lp interest", "member", "units", "the",
             "bcred", "co"}


def _residual_tokens(s, core):
    rest = s.replace(core, " ")
    return [t for t in re.findall(r"[A-Za-z][A-Za-z0-9&'.-]+", rest) if t.lower().strip(".") not in JV_FILLER]


def rule_jv(g):
    """JV look-through: lines naming a JV the BDC also holds as a line, whatever the separator or position:
    "X, Emerald JV LP" (2024Q3+), "X Emerald JV LP" (2023Q4-2024Q2), "Emerald JV LP, X" (2023Q3).
    Holding line = the JV core name with only filler around it ("BCRED Emerald JV", "BCRED Emerald JV LP -
    LP Interest"). Any real name token makes it look-through ("UKG, Inc., Emerald JV LP").
    Look-through = any other line containing the core plus a real name (a residual token).
    Only when >=5 lines name the JV, and never a "membership / partnership / LP interest" line: Oaktree's
    "OCSI Glick JV LLC, Multi-Sector Holdings, Membership Interest" is its stake, not look-through."""
    cores = set()
    for s in g.nid:
        for c in JV_CORE_RE.findall(s):
            c = re.sub(r"^(?:BCRED|The)\s+", "", c)
            if len(c) >= 6:
                cores.add(c)
    out = np.zeros(len(g), bool)
    ids = g.nid.tolist()
    interest_line = [bool(re.search(r"(?i)\b(?:membership|partnership|lp|llc|member)\s+interests?\b", s)) for s in ids]
    for core in cores:
        has = [core in s for s in ids]
        if sum(has) < 5:
            continue      # a JV stake is 1-3 lines; a look-through lists the JV's whole book
        holding = [h and len(_residual_tokens(s, core)) == 0 for h, s in zip(has, ids, strict=True)]
        if not any(holding):
            continue
        out |= np.array([h and not hl and not il and len(_residual_tokens(s, core)) >= 1
                         for h, hl, il, s in zip(has, holding, interest_line, ids, strict=True)])
    return out


AFF_WORDS = r"(?:non[- ]?controlled|controlled|affiliated|non[- ]?affiliated|affiliates?|investments?|issuer)"


def issuer_key(s):
    s = s.split("|")[0]
    s = re.sub(r"\((?:[a-z]{1,2}|\d{1,2})\)", " ", s)                  # footnote markers (c), (12)
    s = re.sub(r"\b" + AFF_WORDS + r"\b", " ", s, flags=re.I)
    s = re.sub(r"\s+\d+\s*$", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def has_instrument_text(s):
    """True if anything beyond issuer name, footnote markers and affiliation labels is in the identifier."""
    parts = s.split("|")
    rest = " ".join(parts[1:]) if len(parts) > 1 else ""
    rest = re.sub(r"\((?:[a-z]{1,2}|\d{1,2})\)", " ", rest)
    rest = re.sub(r"\b" + AFF_WORDS + r"\b", " ", rest, flags=re.I)
    return bool(re.sub(r"[^a-z0-9]+", "", rest.lower()))


def rule_affdup(g, tol=0.001):
    g = g.sort_values("ord")
    key = g.nid.map(issuer_key)
    instr = g.nid.map(has_instrument_text)
    seen = {}
    drop = pd.Series(False, index=g.index)
    for i, k, v, p, c, it in zip(g.index, key, g[FV], g.get(PR, pd.Series(np.nan, index=g.index)),
                                 g.get(CO, pd.Series(np.nan, index=g.index)), instr, strict=True):
        if not np.isfinite(v) or v <= 0:
            continue
        full = not (np.isnan(p) and np.isnan(c))
        if not full and not it and any(abs(v - w) <= tol * v for w in seen.get(k, [])):
            drop[i] = True
            continue
        if full:
            seen.setdefault(k, []).append(v)     # only lines with cost/principal can be repeated
    return drop


# a company / fund / security name: a total's label never contains one unless it says "Total"
CORP_RE = re.compile(r"(?i)\b(?:llc|l\.l\.c|inc|corp|corporation|co\.|ltd|limited|l\.p|lp|plc|gmbh|s\.a|b\.v|"
                     r"holdings?|holdco|topco|bidco|fund|trust|treasury|money\s?market|t-bills?)\b|MoneyMarket")


def namey(g):
    member = g.nid.str.fullmatch(r"[A-Za-z0-9]+Member")          # raw XBRL member names name a security
    return ((g.nid.str.contains(CORP_RE) | member) & ~g.nid.str.contains(r"(?i)\btotal\b")).to_numpy()


def rule_grand(g, denom=None):
    """A single no-principal line worth more than half the portfolio is a total, never a position
    (the largest single holdings, JVs, are ~15%). Hercules and Apollo "Investments before/after
    cash equivalents". Needs the filing's denominator."""
    if not denom or not np.isfinite(denom):
        return np.zeros(len(g), bool)
    nopr = g[PR].isna() if PR in g else pd.Series(True, index=g.index)
    return ((g[FV] > 0.5 * denom) & nopr).to_numpy() & ~namey(g)


PCT_RE = re.compile(r"\(\s*\d{1,3}(?:\.\d+)?\s*%\s*\)\s*$|\s-\s\d{1,3}\.\d+\s*%\s*$")


def rule_pctlabel(g):
    """Category headers labelled with percent of net assets: "Debt Investments Software (66.64%)",
    "Investments - 218.7%". No principal, and the label ends in the percentage."""
    nopr = g[PR].isna() if PR in g else pd.Series(True, index=g.index)
    # positive only: negative lines ("Less unfunded loan commitments (55.7%)", Manulife) are deducted inside the total
    return (g.nid.str.contains(PCT_RE) & nopr & (g[FV] > 0)).to_numpy() & ~namey(g)


AFF_SECTION = re.compile(r"(?i)\b(?:non-?controlled|controlled|affiliated|affiliate|control)\b")
STOP = {"llc", "inc", "corp", "co", "lp", "ltd", "holdings", "holding", "the", "and", "of", "investment", "investments",
        "loan", "term", "first", "lien", "secured", "debt", "equity", "common", "preferred", "interests", "interest",
        "membership", "units", "senior", "controlled", "non", "affiliated", "affiliates", "sofr", "company", "group"}


def toks(s):
    return {t for t in re.findall(r"[a-z][a-z0-9]{2,}", s.lower()) if t not in STOP}


def rule_affsection(g, tol=0.001):
    """Affiliate-schedule repeats written under a section prefix ("Controlled Investments X, Term Loan";
    "Investments controlled/affiliated ... X"): a line with no cost and no principal whose label has an
    affiliation-section phrase, and an equal-FV line with cost or principal sharing a distinctive name
    token. MidCap (Merx Aviation), Morgan Stanley Direct Lending (Capstone Lending)."""
    co = g[CO] if CO in g else pd.Series(np.nan, index=g.index)
    pr = g[PR] if PR in g else pd.Series(np.nan, index=g.index)
    full = ~(co.isna() & pr.isna())
    cand = (~full) & g.nid.str.contains(AFF_SECTION) & (g[FV] > 0)
    F = g[full & (g[FV] > 0)]
    fv_full = F[FV].to_numpy()
    tok_full = [toks(x) for x in F.nid]
    out = pd.Series(False, index=g.index)
    for i in g.index[cand]:
        v = g.at[i, FV]
        t = toks(g.at[i, "nid"])
        hit = np.where(np.abs(fv_full - v) <= tol * v)[0]
        if any(t & tok_full[j] for j in hit):
            out[i] = True
    return out


def rule_tail(g, denom=None, run=10, band=0.02):
    """Appendix after the unfunded-commitments list. Structure: the last run of >=`run` consecutive
    lines without FV (the commitments table) sits in the second half of the document; lines with FV
    after it are an appendix -- affiliate schedules (OBDC, MidCap), JV look-through with the vehicle
    named only in XBRL dimensions (HPS's ULTRA III, LLC), other sub-schedules (Prospect).
    Adjudicated: dropped only if the filing is outside +/-`band` of the denominator and removing
    exactly this block brings it inside. Unconditionally, the rule fixed 57 filings and broke 35
    (Main Street, Diameter, TCW DL VII, Audax keep real positions there)."""
    if not denom or not np.isfinite(denom):
        return np.zeros(len(g), bool)
    g2 = g.sort_values("ord")
    nan = g2[FV].isna().to_numpy()
    last, cnt = -1, 0
    for i, x in enumerate(nan):
        cnt = cnt + 1 if x else 0
        if cnt >= run:
            last = i
    if last < 0 or last < 0.5 * len(g2):
        return np.zeros(len(g), bool)
    tail = np.zeros(len(g2), bool)
    tail[last + 1:] = True
    tail &= ~nan
    tot = np.nansum(g2[FV].to_numpy())
    cut = np.nansum(g2[FV].to_numpy()[tail])
    if abs(tot / denom - 1) <= band or abs((tot - cut) / denom - 1) > band:
        return np.zeros(len(g), bool)
    return pd.Series(tail, index=g2.index).reindex(g.index).to_numpy()


RULES = [("prefix", rule_prefix), ("block", rule_block), ("jv", rule_jv), ("affdup", rule_affdup),
         ("grand", rule_grand), ("pctlabel", rule_pctlabel), ("affsection", rule_affsection),
         ("tail", rule_tail)]


# ---------------------------------------------------------------------------------------------------
# Filer-specific rules. Keyed by CIK; run after the generic rules.
# ---------------------------------------------------------------------------------------------------


def rule_repeat_any_label(g, tol=0.001):
    """Same issuer (text before the first ',' or '|') and same FV (±0.1%) as an earlier line that has
    cost or principal, while this line has neither -- whatever its label says. FS KKR lists holdings
    a second time under an asset-class heading ("Roemanu LLC ..., ABF Equity, Financial Services" and
    "Roemanu LLC ..., Private Equity", both $233.4m at 2024Q2). Not safe generically: MSC Income
    Fund's "Secured Debt 1.1" lines look the same and are real."""
    g = g.sort_values("ord")
    iss = g.nid.str.split(r"[|,]").str[0].str.replace(r"\s+\d+\s*$", "", regex=True).str.strip().str.lower()
    co = g[CO] if CO in g else pd.Series(np.nan, index=g.index)
    pr = g[PR] if PR in g else pd.Series(np.nan, index=g.index)
    seen = {}
    out = pd.Series(False, index=g.index)
    for i, k, v, c, p in zip(g.index, iss, g[FV], co, pr, strict=True):
        if not np.isfinite(v) or v <= 0:
            continue
        full = not (np.isnan(c) and np.isnan(p))
        if not full and any(abs(v - w) <= tol * v for w in seen.get(k, [])):
            out[i] = True
            continue
        if full:
            seen.setdefault(k, []).append(v)
    return out


_CG_SEC = re.compile(r"(?i)^(?:investments?|investment funds|(?:non-)?affiliated(?: issuer)?"
                     r"|(?:non-)?controlled(?: affiliated)?(?: issuer)?|first lien(?: debt)?|second lien(?: debt)?"
                     r"|equity investments|first and second lien debt)$")


def _cg_segs(s):
    return [x.strip() for x in re.split(r"\s*[|,]\s*|\s+[-–]\s+", str(s).strip()) if x.strip()]


def rule_cgbd_lookthrough(g):
    """Carlyle Secured Lending (CGBD) prints the full schedules of its two unconsolidated JVs, Middle
    Market Credit Fund ("Credit Fund") and MMCF II ("Credit Fund II"), after its own schedule and tags them
    on the position axis: "Credit Fund - First Lien Debt - Radwell Parent, LLC, Wholesale",
    "Credit Fund | First Lien Debt | AP Plastics ...". Those are the JVs' holdings, not CGBD's (CGBD holds
    the JV interests, tagged separately as "Middle Market Credit Fund, LLC, Subordinated Loan and Member's
    Interest"). Drop lines whose first segment is exactly "Credit Fund" or "Credit Fund II".
    2023Q2-2026Q2: +36-70% overcount -> within +/-0.3% together with rule_cgbd_affrepeat."""
    return g.inv_id.map(lambda s: bool(re.fullmatch(r"(?i)credit fund(?: ii)?", (_cg_segs(s) or [""])[0])))


def rule_cgbd_affrepeat(g, tol=0.001):
    """CGBD repeats its affiliated holdings (the two JV interests, Direct Travel, SPF Borrower / HoldCo) in
    the affiliate schedule under a bare name ("Middle Market Credit Fund II LLC, Member's Interest",
    "Direct Travel, Inc. (Equity)") with the same FV. Drop a later line whose name (first non-section
    segment, legal suffix and trailing tranche number stripped) and FV (+/-0.1%) match an earlier line.
    The repeats sometimes carry cost, so the FS KKR no-cost guard does not apply; kept filer-specific."""
    g = g.sort_values("ord")

    def name(s):
        ss = [x for x in _cg_segs(s) if not _CG_SEC.match(x)]
        n = ss[0] if ss else str(s)
        n = re.sub(r"\(.*?\)", "", n)
        n = re.sub(r"\s+\d+\s*$", "", n)
        n = re.sub(r"(?i)\s+(?:llc|inc|l\.?p|ltd|corp)\.?\s*$", "", n)
        return re.sub(r"[^a-z0-9]", "", n.lower())

    seen = {}
    out = pd.Series(False, index=g.index)
    for i, s, v in zip(g.index, g.inv_id, g[FV], strict=True):
        if not np.isfinite(v) or v == 0:
            continue
        k = name(s)
        if any(abs(v - w) <= tol * abs(v) for w in seen.get(k, [])):
            out[i] = True
            continue
        seen.setdefault(k, []).append(v)
    return out


FILER_RULES = {
    1422183: [("fsk_repeat", rule_repeat_any_label)],     # FS KKR Capital Corp
    1544206: [("cgbd_jv", rule_cgbd_lookthrough),         # Carlyle Secured Lending
              ("cgbd_affrepeat", rule_cgbd_affrepeat)],
}


def apply_rules(g, rules=RULES, denom=None, cik=None):
    """g: one filing's lines with `drop` from clean.dedupe ('' = kept), `nid`, `ord`. Returns g with drop updated.

    `denom` is the filing's own portfolio total; without it the rules grand and tail do not fire. The rules of
    FILER_RULES run last, and only when `rules` is the full RULES."""
    g = g.copy()
    for name, fn in rules:
        live = g[g["drop"] == ""]
        if live.empty:
            break
        m = fn(live, denom) if name in ("grand", "tail") else fn(live)
        m = (pd.Series(np.asarray(m), index=live.index) if not isinstance(m, pd.Series)
             else m.reindex(live.index).fillna(False))
        g.loc[m[m].index, "drop"] = name
    if cik is not None and rules is RULES:
        for name, fn in FILER_RULES.get(int(cik), []):
            live = g[g["drop"] == ""]
            if live.empty:
                break
            m = fn(live)
            m = (m.reindex(live.index).fillna(False) if isinstance(m, pd.Series)
                 else pd.Series(np.asarray(m), index=live.index))
            g.loc[m[m].index, "drop"] = name
    return g
