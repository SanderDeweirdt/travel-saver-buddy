from mmscan import airports


def test_place_name_is_city_and_code():
    name = airports.place_name("FRA")
    assert name.startswith("Frankfurt") and name.endswith("(FRA)")


def test_place_name_ignores_case_and_spaces():
    assert airports.place_name(" fra ") == airports.place_name("FRA")


def test_unknown_code_shows_the_bare_upper_case_code():
    assert airports.place_name("XYZ") == "XYZ"
    assert airports.place_name("xyz") == "XYZ"


def test_no_code_shows_nothing():
    assert airports.place_name(None) == ""
    assert airports.place_name("") == ""


def test_an_airport_without_a_city_falls_back_to_its_name(monkeypatch):
    monkeypatch.setattr(
        airports, "_table", lambda: {"AAA": {"city": "", "name": "Alpha Field", "country": "ZZ"}}
    )
    assert airports.place_name("AAA") == "Alpha Field (AAA)"


def test_search_text_holds_city_name_country_and_code():
    text = airports.airport_search_text("SIN")
    assert "singapore" in text and "sin" in text
    assert airports.airport_search_text("XYZ") == "xyz"


def test_search_text_ignores_accents():
    text = airports.airport_search_text("HAN")
    assert "hanoi" in text and "ha noi" in text
