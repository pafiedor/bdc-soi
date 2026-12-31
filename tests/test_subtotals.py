"""The subtotal and duplicate rules, each on a few lines of one filing."""
import numpy as np
import pandas as pd
import pytest

from bdc_soi.subtotals import CO, FV, PR, RULES, apply_rules, norm_id

NONE = np.nan
FSK, CGBD = 1422183, 1544206


def lines(*rows):
    """(identifier, fair value, cost, principal), in $m and in document order."""
    g = pd.DataFrame(rows, columns=["inv_id", FV, CO, PR]).astype({FV: float, CO: float, PR: float})
    g[[FV, CO, PR]] *= 1e6
    g["nid"] = g.inv_id.map(norm_id)
    g["ord"] = range(len(g))
    g["drop"] = ""
    return g


def verdicts(*rows, **kwargs):
    # the build's frames are sorted by identifier, not by document order
    out = apply_rules(lines(*rows).sort_values("inv_id"), **kwargs)
    return out.sort_values("ord")["drop"].tolist()


ACME = ("Acme First lien loan", 60, 59, 61)
BETA = ("Beta First lien loan", 30, 30, 31)


def test_norm_id_collapses_white_space():
    assert norm_id("  Acme,\n  Inc.\u00a0 loan ") == "Acme, Inc. loan"


def test_a_prefix_equal_to_the_sum_of_its_descendants_is_dropped():
    assert verdicts(("Acme, Inc.", 90, NONE, NONE), ("Acme, Inc., One stop 1", 60, 59, 61),
                    ("Acme, Inc., One stop 2", 30, 30, 31), ("Beta loan", 20, 20, 20)) == ["prefix", "", "", ""]


def test_a_prefix_with_another_value_or_ending_inside_a_word_is_kept():
    assert verdicts(("Acme, Inc.", 80, 80, 80), ("Acme, Inc., One stop 1", 60, 59, 61),
                    ("Acme, Inc., One stop 2", 30, 30, 31)) == ["", "", ""]
    assert verdicts(("Acme loan 1", 60, 60, 60), ("Acme loan 12", 60, 60, 60)) == ["", ""]


def test_a_header_equal_to_the_run_above_it_is_a_block():
    assert verdicts(ACME, BETA, ("Software", 90, NONE, NONE)) == ["", "", "block"]


def test_a_block_label_naming_an_instrument_is_kept():
    assert verdicts(ACME, BETA, ("Gamma Preferred stock", 90, NONE, NONE)) == ["", "", ""]


def test_a_block_total_absorbs_the_totals_above_it():
    assert verdicts(ACME, BETA, ("Total Acme and Beta", 90, 89, 92), ("Gamma First lien loan", 40, 40, 40),
                    ("Software", 130, NONE, NONE)) == ["", "", "block", "", "block"]


def test_a_block_of_one_line_needs_a_principal_above_and_none_of_its_own():
    assert verdicts(ACME, ("Software", 60, NONE, NONE)) == ["", "block"]
    assert verdicts(("Acme", 60, 59, NONE), ("Software", 60, 59, NONE)) == ["", ""]
    assert verdicts(ACME, ("Total Software", 60, 59, 61)) == ["", ""]


def test_a_block_must_match_to_rounding():
    assert verdicts(ACME, BETA, ("Software", 90.001, NONE, NONE)) == ["", "", "block"]
    assert verdicts(ACME, BETA, ("Software", 90.3, NONE, NONE)) == ["", "", ""]


LOOK_THROUGH = [("Acme, Inc., Emerald JV LP", 6, 6, 6), ("Beta LLC Emerald JV LP", 5, 5, 5),
                ("Emerald JV LP, Gamma Corp", 4, 4, 4), ("Delta, Emerald JV LP", 3, 3, 3)]


def test_the_book_of_a_jv_held_as_a_line_is_look_through():
    assert verdicts(("BCRED Emerald JV LP", 90, 90, NONE), *LOOK_THROUGH) == ["", "jv", "jv", "jv", "jv"]


def test_a_jv_needs_a_holding_line_and_five_lines_and_its_interest_is_kept():
    assert verdicts(*LOOK_THROUGH, ("Epsilon, Emerald JV LP", 2, 2, 2)) == [""] * 5
    assert verdicts(("BCRED Emerald JV LP", 90, 90, NONE), *LOOK_THROUGH[:3]) == [""] * 4
    assert verdicts(("BCRED Emerald JV LP", 90, 90, NONE), *LOOK_THROUGH,
                    ("Emerald JV LP, Multi-Sector Holdings, Membership Interest", 8, 8, NONE))[-1] == ""


HELD = ("Acme, Inc. | First lien loan", 60, 59, 61)


def test_an_affiliate_repeat_without_cost_or_instrument_is_affdup():
    assert verdicts(HELD, BETA, ("Acme, Inc. (c) | Non-controlled/affiliated investments", 60, NONE, NONE)
                    ) == ["", "", "affdup"]


def test_affdup_keeps_a_line_with_cost_or_an_instrument_or_an_original_without_cost():
    assert verdicts(HELD, BETA, ("Acme, Inc. (c)", 60, 59, NONE)) == ["", "", ""]
    assert verdicts(HELD, BETA, ("Acme, Inc. | Secured Debt 1.1", 60, NONE, NONE)) == ["", "", ""]
    assert verdicts(("Acme, Inc. | First lien loan", 60, NONE, NONE), BETA,
                    ("Acme, Inc. (c)", 60, NONE, NONE)) == ["", "", ""]


def test_a_line_above_half_the_total_without_principal_is_grand():
    total = ("Investments before cash equivalents", 95, NONE, NONE)
    assert verdicts(total, ACME, BETA, denom=90e6) == ["grand", "", ""]
    assert verdicts(total, ACME, BETA, denom=200e6) == ["", "", ""]
    assert verdicts(total, ACME, BETA) == ["", "", ""]


def test_grand_keeps_a_line_that_names_a_company_unless_it_says_total():
    assert verdicts(("Denali Equity Holdings LLC", 84, 80, NONE), BETA, denom=100e6) == ["", ""]
    assert verdicts(("Total Denali Holdings LLC", 84, 80, NONE), BETA, denom=100e6) == ["grand", ""]


def test_a_category_header_with_a_percentage_is_pctlabel():
    assert verdicts(("Debt Investments Software (66.64%)", 95, NONE, NONE), ACME, BETA) == ["pctlabel", "", ""]
    assert verdicts(("Investments - 218.7%", 95, NONE, NONE), ACME, BETA) == ["pctlabel", "", ""]


def test_pctlabel_keeps_coupons_and_deductions():
    assert verdicts(("Gamma Holdings LLC Term Loan - 9.50%", 95, 95, NONE), ACME,
                    ("Less unfunded loan commitments (55.7%)", -5, NONE, NONE)) == ["", "", ""]


def test_a_repeat_under_an_affiliation_section_is_affsection():
    held = ("Merx Aviation Finance, LLC | First lien loan", 60, 59, 61)
    assert verdicts(held, BETA, ("Controlled Investments Merx Aviation, Revolver", 60, NONE, NONE)
                    ) == ["", "", "affsection"]
    assert verdicts(held, BETA, ("Controlled Investments Gamma, Revolver", 60, NONE, NONE)) == ["", "", ""]


def test_an_appendix_after_the_commitments_is_tail_only_if_the_total_confirms_it():
    commitments = [(f"Commitment {n}", NONE, NONE, NONE) for n in range(10)]
    book = [ACME, BETA, *commitments, ("Gamma First lien loan", 25, 25, 25), ("Delta First lien loan", 15, 15, 15)]
    assert verdicts(*book, denom=90e6) == [""] * 12 + ["tail", "tail"]
    assert verdicts(*book, denom=130e6) == [""] * 14
    assert verdicts(*book, denom=110e6) == [""] * 14
    assert verdicts(*book) == [""] * 14
    # a small appendix on a filing that already agrees with its total stays, though the total allows its removal
    assert verdicts(*book[:12], ("Gamma First lien loan", 1, 1, 1), denom=90e6) == [""] * 13
    assert verdicts(*book[:2], *commitments[:9], *book[12:], denom=90e6) == [""] * 13


def test_a_frame_on_which_no_rule_fires_is_returned_unchanged():
    g = lines(ACME, BETA, ("Gamma Common stock", 5, 4, NONE), ("Delta commitment", NONE, NONE, NONE))
    pd.testing.assert_frame_equal(apply_rules(g, denom=95e6, cik=FSK), g)


def test_the_first_rule_that_fires_is_recorded_and_earlier_verdicts_stay():
    # "Acme" is a prefix of the two lines above it and also the block total of that run
    g = lines(("Acme loan 1", 60, 59, 61), ("Acme loan 2", 30, 30, 31), ("Acme", 90, NONE, NONE),
              ("Cash and cash equivalents", 90, NONE, NONE))
    g.loc[3, "drop"] = "cash"
    before = g.copy()
    assert apply_rules(g, denom=90e6)["drop"].tolist() == ["", "", "prefix", "cash"]
    assert apply_rules(g, rules=RULES[1:], denom=90e6)["drop"].tolist() == ["", "", "block", "cash"]
    pd.testing.assert_frame_equal(g, before)


def test_a_line_already_dropped_is_not_seen_by_the_rules():
    g = lines(ACME, BETA, ("Software", 90, NONE, NONE))
    g.loc[1, "drop"] = "duplicate line"
    assert apply_rules(g)["drop"].tolist() == ["", "duplicate line", ""]


ROEMANU = [("Roemanu LLC, ABF Equity, Financial Services", 60, 59, NONE), BETA,
           ("Roemanu LLC, Private Equity", 60, NONE, NONE)]


@pytest.mark.parametrize("cik, last", [(FSK, "fsk_repeat"), (str(FSK), "fsk_repeat"), (CGBD + 1, ""), (None, "")])
def test_a_repeat_under_any_label_is_dropped_for_one_filer_only(cik, last):
    assert verdicts(*ROEMANU, cik=cik) == ["", "", last]


def test_filer_rules_run_only_with_the_full_rule_set():
    assert verdicts(*ROEMANU, cik=FSK, rules=RULES[:1]) == ["", "", ""]


def test_the_jv_schedules_and_affiliate_repeats_of_carlyle_secured_lending():
    book = [("Middle Market Credit Fund, LLC, Subordinated Loan and Member's Interest", 60, 59, NONE), BETA,
            ("Middle Market Credit Fund LLC, Member's Interest", 60, 59, NONE),
            ("Credit Fund - First Lien Debt - Radwell Parent, LLC, Wholesale", 7, 7, 7),
            ("Credit Fund II | First Lien Debt | AP Plastics", 8, 8, 8)]
    assert verdicts(*book, cik=CGBD) == ["", "", "cgbd_affrepeat", "cgbd_jv", "cgbd_jv"]
    assert verdicts(*book) == [""] * 5
