"""Reading one instance, and choosing which filing of a period to read."""
import pytest

from bdc_soi.parse import FV, choose_filing, parse
from fixtures import instance, write

ONE = [("Acme, First lien", {FV: "100"})]


def test_only_the_period_and_the_identifier_axis_count(tmp_path):
    body = instance("2026-06-30", [("Acme, First lien", {FV: "100", "InvestmentOwnedAtCost": "98"})],
                    totals={FV: "100"}, extra_dims=[("Acme, First lien", "us-gaap:InvestmentTypeAxis", {FV: "100"})])
    pos, total = parse(write(tmp_path, "a.xml", body), "2026-06-30")
    assert pos == [("Acme, First lien", FV, "100"), ("Acme, First lien", "InvestmentOwnedAtCost", "98")]
    assert total == 100.0
    assert parse(write(tmp_path, "a.xml", body), "2026-03-31") == ([], None)


def test_the_total_is_the_largest_undimensioned_fair_value(tmp_path):
    body = instance("2026-06-30", ONE, totals={FV: "100", "Assets": "900"},
                    extra_dims=[("Acme, First lien", "us-gaap:InvestmentTypeAxis", {FV: "999"})])
    # a second undimensioned total, and a larger fact on some other axis alone
    member = '<xbrldi:explicitMember dimension="us-gaap:InvestmentTypeAxis">us-gaap:OtherMember</xbrldi:explicitMember>'
    other = (f'<xbrli:context id="o"><xbrli:entity><xbrli:segment>{member}</xbrli:segment></xbrli:entity>'
             "<xbrli:period><xbrli:instant>2026-06-30</xbrli:instant></xbrli:period></xbrli:context>"
             f'<us-gaap:{FV} contextRef="o">500</us-gaap:{FV}>'
             f'<us-gaap:{FV} contextRef="c1">250</us-gaap:{FV}></xbrli:xbrl>').encode()
    path = write(tmp_path, "a.xml", body.replace(b"</xbrli:xbrl>", other))
    assert parse(path, "2026-06-30")[1] == 250.0


def test_a_duration_end_date_and_a_typed_identifier_are_read(tmp_path):
    body = instance("2026-06-30", ONE)
    body = body.replace(b"<xbrli:instant>2026-06-30</xbrli:instant>",
                        b"<xbrli:startDate>2026-01-01</xbrli:startDate><xbrli:endDate>2026-06-30</xbrli:endDate>")
    body = body.replace(b"explicitMember", b"typedMember").replace(b"Acme, First lien", b"<d>Acme, First lien</d>")
    assert parse(write(tmp_path, "a.xml", body), "2026-06-30") == ([("Acme, First lien", FV, "100")], None)


@pytest.mark.parametrize("as_type", [str, lambda p: p])
def test_reads_gz_beside_the_named_xml(tmp_path, as_type):
    packed = write(tmp_path, "a.xml", instance("2026-06-30", ONE, totals={FV: "100"}), gz=True)
    expected = ([("Acme, First lien", FV, "100")], 100.0)
    assert not (tmp_path / "a.xml").exists()
    assert parse(as_type(tmp_path / "a.xml"), "2026-06-30") == expected
    assert parse(as_type(packed), "2026-06-30") == expected


def test_a_missing_instance_is_an_error_naming_it(tmp_path):
    with pytest.raises(FileNotFoundError, match="nothing.xml"):
        parse(tmp_path / "nothing.xml", "2026-06-30")


def test_a_part_three_amendment_does_not_beat_the_annual_report():
    assert choose_filing({"10K": (0, True, "2023-02-20"), "10KA": (0, False, "2023-04-28")}) == "10K"


def test_more_position_facts_win_over_a_later_filing():
    assert choose_filing({"a": (900, True, "2023-02-20"), "b": (3, True, "2023-04-28")}) == "a"


def test_the_latest_filed_wins_when_the_rest_is_equal():
    assert choose_filing({"a": (3, True, "2023-02-20"), "b": (3, True, "2023-04-28")}) == "b"


def test_on_an_exact_tie_the_first_in_order_wins():
    same = (3, True, "2023-02-20")
    assert choose_filing({"b": same, "a": same}) == "b"
    assert choose_filing({"a": same, "b": same}) == "a"
