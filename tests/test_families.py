"""Manager families from registrant names."""
import pytest

from bdc_soi.families import family


@pytest.mark.parametrize("name,expected", [
    ("Blue Owl Capital Corp", "Blue Owl"),
    ("OWL ROCK CORE INCOME CORP.", "Blue Owl"),
    ("Phillip Street Middle Market Lending Fund LLC", "Goldman Sachs"),
    ("MSC INCOME FUND, INC.", "Main Street"),
])
def test_a_name_maps_to_its_manager_in_any_case(name, expected):
    assert family(name) == expected


@pytest.mark.parametrize("name", ["Antares Vista Credit Fund", "Vista Credit Antares Fund"])
def test_the_first_match_in_the_table_wins(name):
    assert family(name) == "Antares"


def test_an_unmapped_name_is_its_own_family():
    assert family("Rand Capital Corp") == "Rand Capital Corp"


def test_a_pattern_with_word_boundaries_does_not_match_inside_a_word():
    assert family("Shares Lending Fund") == "Shares Lending Fund"


def test_gs_followed_by_a_space_keeps_its_separate_entry():
    assert family("GS Middle Market Lending Corp") == "Goldman"
    assert family("GSX Lending Corp") == "GSX Lending Corp"
