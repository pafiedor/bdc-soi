"""Portfolio totals: what is read from a filing, which total is chosen, and what happens to filings without one."""
import pandas as pd
import pytest

from bdc_soi import denominators
from bdc_soi.denominators import CANDS, aff_class, aff_sum, choose, derive, final_denominator, one, pick_fv_total, run
from bdc_soi.workdir import UsageError, Workdir
from fixtures import instance, write

FV = "InvestmentOwnedAtFairValue"
DISC = "InvestmentsFairValueDisclosure"
AFF_AXIS = "us-gaap:InvestmentIssuerAffiliationAxis"
PERIOD = "2026-06-30"
CANDIDATES = ["fv_total", "fv_disc", "assets_fv_disc", "lti", "cost_total", "assets", "fv_disc_net",
              "loans_amortised_cost", "fv_recurring", "fv_type_total", "net_assets"]
RAW_COLUMNS = ["cik", "name", "period", "form", "acc", "filed", "instance", "n_pos_facts", "n_fv_total",
               "fv_total_all", "aff_values", *CANDIDATES]
DERIVED_COLUMNS = ["fv_aff_sum", "aff_ignored", "n_fv_total_material", "denom", "denom_src", "denom_flags"]


def read(tmp_path, **parts):
    return one(write(tmp_path, "a.xml", instance(PERIOD, parts.pop("positions", []), **parts)), PERIOD)


def derived(**cells):
    row = {"fv_total_all": "", "aff_values": "", "fv_disc": None, **cells}
    return derive(pd.DataFrame([row])).iloc[0]


# the affiliation axis

@pytest.mark.parametrize("member,cls", [
    ("InvestmentUnaffiliatedIssuerMember", "unaff"),
    ("NonControlledNonAffiliatedInvestmentsMember", "unaff"),
    ("InvestmentAffiliatedIssuerControlledMember", "ctrl"),
    ("InvestmentAffiliatedIssuerNoncontrolledMember", "nonctrl"),
    ("AffiliatesNotMajorityOwnedMember", "nonctrl"),
    ("InvestmentAffiliatedIssuerMember", "agg"),
    ("ControlledAndNonControlledAffiliatesMember", "agg"),
    ("TotalInvestmentsMember", "total"),
    ("CashEquivalentsMember", "ignore"),
    ("UnfundedCommitmentsUnaffiliatedMember", "ignore"),
    ("SeniorSecuredLoansMember", "ignore"),
])
def test_members_of_the_affiliation_axis_are_classified(member, cls):
    assert aff_class(member) == cls


def test_the_affiliation_sum_prefers_the_two_affiliated_parts_to_their_aggregate():
    parts = "InvestmentAffiliatedIssuerControlledMember=10|InvestmentAffiliatedIssuerNoncontrolledMember=20"
    unaffiliated = "InvestmentUnaffiliatedIssuerMember=70"
    assert aff_sum(f"InvestmentAffiliatedIssuerMember=35|{parts}|{unaffiliated}") == (100.0, 0)
    assert aff_sum(f"InvestmentAffiliatedIssuerMember=35|{unaffiliated}") == (105.0, 0)
    assert aff_sum(unaffiliated) == (70.0, 0)


def test_a_custom_member_repeating_a_standard_one_counts_once():
    assert aff_sum("InvestmentUnaffiliatedIssuerMember=70|NonAffiliatedIssuersMember=70"
                   "|InvestmentAffiliatedIssuerControlledMember=30") == (100.0, 0)


def test_a_tagged_total_member_is_the_affiliation_sum():
    assert aff_sum("InvestmentUnaffiliatedIssuerMember=70|InvestmentsMember=120") == (120.0, 0)


def test_an_unrecognised_member_alone_gives_no_affiliation_sum():
    assert aff_sum("SeniorSecuredLoansMember=70") == (None, 1)


def test_an_unrecognised_member_is_left_out_of_the_sum_and_counted():
    assert aff_sum("InvestmentUnaffiliatedIssuerMember=70|SeniorSecuredLoansMember=40") == (70.0, 1)


def test_affiliated_members_without_an_unaffiliated_one_give_no_sum():
    assert aff_sum("InvestmentAffiliatedIssuerMember=30") == (None, 0)


@pytest.mark.parametrize("nothing", ["", None, float("nan")])
def test_no_members_give_no_sum(nothing):
    assert aff_sum(nothing) == (None, 0)


# several undimensioned totals

def test_among_several_totals_the_one_matching_an_anchor_wins():
    assert pick_fv_total("400123|1000456|2000000", [1000000.0, None]) == 1000456.0


def test_of_two_totals_matching_an_anchor_the_larger_wins():
    assert pick_fv_total("999123|1000456", [1000000.0]) == 1000456.0


def test_the_first_anchor_that_matches_a_total_decides():
    assert pick_fv_total("400123|1000456", [None, 700000.0, 400123.0]) == 400123.0


def test_without_an_anchor_the_most_precise_total_wins_over_a_round_one():
    assert pick_fv_total("3051234567|3100000000", [None, float("nan")]) == 3051234567.0


def test_equally_precise_totals_go_to_the_larger():
    assert pick_fv_total("1234|5678", []) == 5678.0


@pytest.mark.parametrize("nothing", ["", None, float("nan")])
def test_no_totals_give_none(nothing):
    assert pick_fv_total(nothing, [100.0]) is None


def test_derive_picks_the_total_that_matches_the_affiliation_sum():
    r = derived(fv_total_all="400123|1000456", fv_total=1000456.0,
                aff_values="InvestmentUnaffiliatedIssuerMember=300000|InvestmentAffiliatedIssuerMember=100123")
    assert (r.fv_aff_sum, r.aff_ignored, r.fv_total) == (400123.0, 0, 400123.0)
    assert r.n_fv_total_material == 1


def test_totals_that_differ_by_rounding_are_not_material():
    r = derived(fv_total_all="1000000|1000456")
    assert (r.fv_total, r.n_fv_total_material) == (1000456.0, 0)


def test_a_zero_total_is_no_material_difference():
    r = derived(fv_total_all="0")
    assert (r.fv_total, r.n_fv_total_material) == (0.0, 0)


# the first choice and its flags

def test_the_first_candidate_present_is_chosen_in_the_order_of_cands():
    assert CANDS == ["fv_total", "fv_aff_sum", "fv_disc", "fv_disc_net", "fv_recurring", "fv_type_total", "lti"]
    for i, name in enumerate(CANDS):
        r = choose(pd.Series({k: 100.0 for k in CANDS[i:]}))
        assert (r.denom, r.denom_src, r.denom_flags) == (100.0, name, "")


def test_a_zero_candidate_is_passed_over():
    assert choose(pd.Series({"fv_total": 0.0, "fv_disc": 50.0})).denom_src == "fv_disc"


@pytest.mark.parametrize("cells,flags", [
    ({"fv_disc": 100.9}, ""),
    ({"fv_disc": 102.0}, "candidates_disagree"),
    ({"n_fv_total_material": 1}, "multi_fv_total"),
    ({"assets": 98.1}, ""),
    ({"assets": 98.0}, "gt_assets"),
    ({"assets": 200.0}, ""),
    ({"assets": 201.0}, "lt_half_assets"),
    ({"cost_total": 200.0}, ""),
    ({"cost_total": 201.0}, "fv_cost_ratio"),
    ({"cost_total": 66.0}, "fv_cost_ratio"),
    ({"fv_disc": 300.0, "assets": 300.0}, "candidates_disagree|lt_half_assets"),
])
def test_each_failed_check_is_flagged(cells, flags):
    r = choose(pd.Series({"fv_total": 100.0, **cells}))
    assert (r.denom, r.denom_flags) == (100.0, flags)


def test_a_filing_with_no_candidate_has_a_flag_and_no_denominator():
    r = choose(pd.Series({"fv_total": None, "assets": 500.0}))
    assert (r.denom, r.denom_src, r.denom_flags) == (None, None, "no_candidate")
    assert choose(pd.Series({"loans_amortised_cost": 80.0})).denom_flags == "amortised_cost_filer"


# the second choice, with the position sum

def chosen(denom, src="fv_total", **cells):
    return {"denom": denom, "denom_src": src, src: denom, **cells}


def test_a_partial_total_overshot_by_the_positions_gives_way_to_the_total_they_match():
    r = chosen(600.0, fv_aff_sum=1000.0, fv_disc=1015.0, assets=1100.0)
    assert final_denominator(r, 1001.0) == (1000.0, "fv_aff_sum", "position_adjudicated")


def test_the_positions_never_make_a_total_the_filer_did_not_tag():
    r = chosen(600.0, fv_disc=1000.0, assets=1100.0)
    assert final_denominator(r, 800.0) == (600.0, "fv_total", "")


def test_the_choice_stands_when_the_positions_are_within_two_percent():
    assert final_denominator(chosen(1000.0, fv_disc=1019.0), 1019.0) == (1000.0, "fv_total", "")


def test_a_total_within_one_percent_of_the_choice_does_not_replace_it():
    assert final_denominator(chosen(1000.0, fv_disc=1009.0), 1025.0) == (1000.0, "fv_total", "")


def test_a_total_below_half_of_assets_gives_way_to_a_plausible_one():
    r = chosen(100.0, fv_aff_sum=1200.0, fv_disc=900.0, assets=1000.0)
    assert final_denominator(r, None) == (900.0, "fv_disc", "plausibility_switch")
    assert final_denominator(chosen(100.0, fv_disc=300.0, assets=1000.0)) == (100.0, "fv_total", "")


def test_the_positions_have_the_last_word_after_a_plausibility_switch():
    r = chosen(100.0, fv_aff_sum=900.0, fv_disc=700.0, assets=1000.0)
    assert final_denominator(r, 700.0) == (700.0, "fv_disc", "position_adjudicated")


@pytest.mark.parametrize("no_sum", [None, float("nan"), 0.0])
def test_without_a_position_sum_the_first_choice_stands(no_sum):
    assert final_denominator(chosen(600.0, fv_disc=1000.0, assets=1100.0), no_sum) == (600.0, "fv_total", "")


@pytest.mark.parametrize("denom", [None, float("nan")])
def test_a_filing_with_no_candidate_has_no_final_denominator(denom):
    assert final_denominator({"denom": denom, "denom_src": None}, 1000.0) == (None, None, "")


# reading one instance

def test_undimensioned_facts_become_candidates(tmp_path):
    r = read(tmp_path, positions=[("Acme, First lien", {FV: "100", "InvestmentOwnedAtCost": "98"})],
             totals={FV: "101", DISC: "102", "AssetsFairValueDisclosure": "103", "Investments": "104",
                     "LongTermInvestments": "99", "InvestmentOwnedAtCost": "105", "Assets": "106",
                     "InvestmentsFairValueDisclosureNet": "107", "LoansHeldForInvestmentCarryingValue": "108",
                     "AssetsNet": "50", "StockholdersEquity": "60", "Liabilities": "999"})
    assert r == {"n_pos_facts": 2, "n_fv_total": 1, "fv_total_all": "101", "aff_values": "", "fv_total": 101.0,
                 "fv_disc": 102.0, "assets_fv_disc": 103.0, "lti": 104.0, "cost_total": 105.0, "assets": 106.0,
                 "fv_disc_net": 107.0, "loans_amortised_cost": 108.0, "fv_recurring": None, "fv_type_total": None,
                 "net_assets": 50.0}
    assert list(r) == ["n_pos_facts", "n_fv_total", "fv_total_all", "aff_values", *CANDIDATES]


def test_a_position_fact_with_a_second_dimension_is_not_counted(tmp_path):
    r = read(tmp_path, positions=[("Acme, First lien", {FV: "100"})],
             extra_dims=[("Acme, First lien", "us-gaap:InvestmentTypeAxis", {FV: "100"})])
    assert r["n_pos_facts"] == 1


def test_net_assets_fall_back_to_stockholders_equity(tmp_path):
    assert read(tmp_path, totals={"StockholdersEquity": "60"})["net_assets"] == 60.0


def test_dimensioned_totals_are_read_from_their_own_axes_only(tmp_path):
    recurring = ("us-gaap:FairValueByMeasurementFrequencyAxis", "us-gaap:FairValueMeasurementsRecurringMember")
    r = read(tmp_path, others=[
        ([recurring], {DISC: "200"}),
        ([recurring, ("us-gaap:FairValueByFairValueHierarchyLevelAxis", "us-gaap:FairValueInputsLevel3Member")],
         {DISC: "900"}),
        ([("us-gaap:InvestmentTypeAxis", "x:TotalInvestmentsMember")], {FV: "300"}),
        ([("us-gaap:InvestmentTypeAxis", "us-gaap:SeniorLoansMember")], {FV: "901"}),
        ([("us-gaap:EquitySecuritiesByIndustryAxis", "x:TotalInvestmentsMember")], {FV: "902"}),
        ([(AFF_AXIS, "us-gaap:InvestmentUnaffiliatedIssuerMember")], {FV: "250", DISC: "903"}),
        ([(AFF_AXIS, "us-gaap:InvestmentAffiliatedIssuerMember")], {FV: "50"}),
    ])
    assert (r["fv_recurring"], r["fv_type_total"], r["fv_total"], r["fv_disc"]) == (200.0, 300.0, None, None)
    assert r["aff_values"] == "InvestmentAffiliatedIssuerMember=50|InvestmentUnaffiliatedIssuerMember=250"


def test_every_distinct_total_is_kept_and_text_is_skipped(tmp_path):
    body = instance(PERIOD, [], totals={FV: "100"}).replace(
        b"</xbrli:xbrl>", b"".join(f'<us-gaap:{FV} contextRef="c0">{v}</us-gaap:{FV}>'.encode()
                                   for v in ("250", "100", "n/a")) + b"</xbrli:xbrl>")
    r = one(write(tmp_path, "a.xml", body), PERIOD)
    assert (r["n_fv_total"], r["fv_total_all"], r["fv_total"]) == (2, "100|250", 250.0)


def test_only_instants_at_the_period_count(tmp_path):
    body = instance(PERIOD, [("Acme, First lien", {FV: "100"})], totals={FV: "100"})
    path = write(tmp_path, "a.xml", body)
    assert one(path, "2026-03-31")["n_pos_facts"] == 0
    duration = body.replace(b"<xbrli:instant>", b"<xbrli:startDate>2026-04-01</xbrli:startDate><xbrli:endDate>")
    path = write(tmp_path, "b.xml", duration.replace(b"</xbrli:instant>", b"</xbrli:endDate>"))
    assert (one(path, PERIOD)["n_pos_facts"], one(path, PERIOD)["fv_total"]) == (0, None)


@pytest.mark.parametrize("body", [b"", b"<xbrl><context>", b"not xml"])
def test_an_unreadable_file_gives_an_error_and_nothing_else(tmp_path, body):
    r = one(write(tmp_path, "a.xml", body), PERIOD)
    assert list(r) == ["parse_error"]
    assert 0 < len(r["parse_error"]) <= 120
    assert str(tmp_path) not in r["parse_error"]


# the whole step

def workdir(tmp_path, bodies, statuses=None):
    """A workdir with one filing per body; a body of None is in the log but not on disk."""
    w = Workdir.at(tmp_path / "work")
    (w.raw / PERIOD).mkdir(parents=True)
    w.out.mkdir()
    rows = []
    for i, body in enumerate(bodies):
        name = f"raw/{PERIOD}/{i}.xml"
        if body is not None:
            (w.root / name).write_bytes(body)
        rows.append({"cik": i, "name": f"Fund {i}", "last_register": "2026-01-01", "form": "10-Q",
                     "acc": f"00000000002600000{i}", "filed": "2026-08-01", "period": PERIOD, "prim": "x.htm",
                     "status": statuses[i] if statuses else "ok",
                     "instance": None if statuses and statuses[i] != "ok" else name})   # as fetch writes it
    pd.DataFrame(rows).to_csv(w.out / "fetch_log_history.csv", index=False)
    return w


GOOD = instance(PERIOD, [("Acme, First lien", {FV: "100"})], totals={FV: "100", "Assets": "120"})


def test_run_writes_both_tables_in_a_fixed_column_order(tmp_path):
    w = workdir(tmp_path, [GOOD, instance(PERIOD, [])])
    r = run(w, workers=1)
    assert list(r) == RAW_COLUMNS + DERIVED_COLUMNS
    assert list(pd.read_csv(w.out / "denominators_raw.csv")) == RAW_COLUMNS
    written = pd.read_csv(w.out / "denominators_history.csv", dtype={"acc": str})
    assert list(written) == RAW_COLUMNS + DERIVED_COLUMNS
    assert list(written.acc) == ["000000000026000000", "000000000026000001"]
    assert list(written.instance) == [f"raw/{PERIOD}/0.xml", f"raw/{PERIOD}/1.xml"]
    assert written.denom[0] == 100.0 and pd.isna(written.denom[1])
    assert written.denom_flags[1] == "no_candidate"


def test_run_reads_only_filings_with_an_instance(tmp_path):
    w = workdir(tmp_path, [GOOD, None], ["ok", "no inline XBRL instance"])
    assert list(run(w, workers=1).cik) == [0]


def test_unreadable_files_keep_their_rows_and_say_why(tmp_path):
    w = workdir(tmp_path, [b"", GOOD, None])
    r = run(w, workers=1)
    assert list(r) == RAW_COLUMNS + ["parse_error"] + DERIVED_COLUMNS
    assert list(r.denom_flags) == ["no_candidate", "", "no_candidate"]
    assert r.parse_error[0].startswith("Document is empty")
    assert pd.isna(r.parse_error[1])
    assert r.parse_error[2] == f"FileNotFoundError: raw/{PERIOD}/2.xml"
    for table in ("denominators_raw.csv", "denominators_history.csv"):
        assert str(tmp_path) not in (w.out / table).read_text()


def test_a_log_with_no_readable_file_still_gives_a_table(tmp_path):
    r = run(workdir(tmp_path, [b"", None]), workers=1)
    assert list(r.denom_flags) == ["no_candidate", "no_candidate"]
    assert r.parse_error.notna().all()


@pytest.mark.parametrize("statuses", [["no inline XBRL instance"], ["error: down", "no inline XBRL instance"]])
def test_a_log_with_no_instance_is_a_usage_error_and_writes_nothing(tmp_path, statuses):
    w = workdir(tmp_path, [None] * len(statuses), statuses)
    with pytest.raises(UsageError, match="^fetch_log_history.csv has no fetched filing; run fetch again$"):
        run(w, workers=1)
    assert [p.name for p in w.out.iterdir()] == ["fetch_log_history.csv"]


def test_two_workers_give_the_table_of_one(tmp_path):
    w = workdir(tmp_path, [GOOD, instance(PERIOD, []), b"", GOOD])
    one_worker = run(w, workers=1)
    raw = (w.out / "denominators_raw.csv").read_bytes()
    pd.testing.assert_frame_equal(run(w, workers=2), one_worker)
    assert (w.out / "denominators_raw.csv").read_bytes() == raw


def test_derive_only_rebuilds_the_table_without_the_instances(tmp_path):
    w = workdir(tmp_path, [GOOD, instance(PERIOD, []), b""])
    run(w, workers=1)
    history = w.out / "denominators_history.csv"
    before = history.read_bytes()
    history.unlink()
    (w.out / "fetch_log_history.csv").unlink()
    for f in (w.raw / PERIOD).iterdir():
        f.unlink()
    run(w, derive_only=True)
    assert history.read_bytes() == before


@pytest.mark.parametrize("derive_only,message", [
    (False, "^raw/ is not there; run fetch first$"),
    (True, "^denominators_raw.csv is not there; run denominators first$"),
])
def test_run_names_the_step_to_run_first(tmp_path, derive_only, message):
    with pytest.raises(UsageError, match=message):
        run(Workdir.at(tmp_path), derive_only=derive_only)


def test_run_needs_the_fetch_log_beside_raw(tmp_path):
    w = Workdir.at(tmp_path)
    w.raw.mkdir()
    with pytest.raises(UsageError, match="^fetch_log_history.csv is not there; run fetch first$"):
        run(w)


def test_one_worker_starts_no_process(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("a process pool was started")
    monkeypatch.setattr(denominators, "ProcessPoolExecutor", refuse)
    assert len(run(workdir(tmp_path, [GOOD]), workers=1)) == 1
