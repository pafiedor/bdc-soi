"""Splitting identifiers, and the first pass over one filing's lines."""
import pandas as pd
import pytest

from bdc_soi.clean import dedupe, split

FV = "InvestmentOwnedAtFairValue"


def verdicts(*lines):
    """The verdict on each (identifier, fair value in $m) line of one filing."""
    w = pd.DataFrame({"bdc": "1", "inv_id": [i for i, _ in lines], FV: [v * 1e6 for _, v in lines]})
    return dedupe(w)["drop"].tolist()


@pytest.mark.parametrize("inv_id, expected", [
    ("Acme, Inc. | First lien | Software", ("Acme, Inc.", "First lien | Software")),
    ("Acme, Inc. 2 (c)(12) | First lien", ("Acme, Inc.", "First lien")),
    ("Acme, Inc. | Non-Controlled/Non-Affiliated | First lien", ("Acme, Inc.", "First lien")),
    ("Acme, Inc.", ("Acme, Inc.", "")),
])
def test_split(inv_id, expected):
    assert split(inv_id) == expected


def test_the_sum_of_an_issuers_other_lines_is_an_issuer_subtotal():
    assert verdicts(("Acme, Inc. | First lien", 200), ("Acme, Inc. | Equity", 100), ("Acme, Inc.", 300),
                    ("Beta LLC | First lien", 300)) == ["", "", "issuer subtotal", ""]


def test_an_issuer_subtotal_matches_to_one_million_or_half_a_percent():
    assert verdicts(("Acme | A", 6), ("Acme | B", 4), ("Acme", 10.9)) == ["", "", "issuer subtotal"]
    assert verdicts(("Acme | A", 6), ("Acme | B", 4), ("Acme", 11.1)) == ["", "", ""]
    assert verdicts(("Acme | A", 600), ("Acme | B", 400), ("Acme", 1004)) == ["", "", "issuer subtotal"]
    assert verdicts(("Acme | A", 600), ("Acme | B", 400), ("Acme", 1006)) == ["", "", ""]


def test_cash_and_money_market_lines_are_cash():
    assert verdicts(("Cash and Cash Equivalents", 20), ("Some Money Market Fund", 10),
                    ("Acme, Inc. | First lien", 200)) == ["cash", "cash", ""]


def test_a_line_ending_in_a_jv_segment_is_look_through():
    assert verdicts(("Acme, Inc. | First lien | Emerald JV LP", 20), ("Emerald JV LP", 90),
                    ("Acme, Inc. | First lien", 200)) == ["JV look-through", "", ""]


@pytest.mark.parametrize("repeat", ["Acme, Inc.", "Acme, Inc. | Equity | Affiliated"])
def test_a_bare_or_affiliate_line_repeating_a_value_is_a_duplicate(repeat):
    assert verdicts(("Acme, Inc. | First lien", 200), ("Acme, Inc. | Warrants", 50),
                    (repeat, 200)) == ["", "", "duplicate line"]


def test_equal_values_on_two_instruments_are_kept():
    assert verdicts(("Acme, Inc. | First lien", 200), ("Acme, Inc. | Warrants", 50),
                    ("Acme, Inc. | Second lien", 200)) == ["", "", ""]


def test_of_two_equal_lines_the_first_is_the_issuer_subtotal():
    # odd, but the behaviour of the reference script: the second line is "the sum of the others"
    assert verdicts(("Acme, Inc. | First lien", 200), ("Acme, Inc. | Second lien", 200)) == ["issuer subtotal", ""]


def test_dedupe_adds_issuer_and_instrument_and_leaves_its_input_alone():
    w = pd.DataFrame({"bdc": "1", "inv_id": ["Acme, Inc. | First lien"], FV: [2e8]})
    before = w.copy()
    out = dedupe(w)
    assert out[["issuer", "instrument", "drop"]].values.tolist() == [["Acme, Inc.", "First lien", ""]]
    pd.testing.assert_frame_equal(w, before)
