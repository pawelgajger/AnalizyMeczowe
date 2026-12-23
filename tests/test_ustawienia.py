import stat
import sys

import pytest
from dotenv import dotenv_values

from test_app import app, klik, strona  # noqa: F401
from test_backend import api, klient  # noqa: F401  (dodaje też ścieżkę projektu)

import ustawienia
import wyszukiwarka

KLUCZ = "nowy-klucz-1234567890"


def test_zapis_zachowuje_reszte_pliku_i_usuwanie(klient, monkeypatch):
    ustawienia.PLIK_ENV.write_text("STREFA_CZASOWA=UTC\nGEMINI_API_KEY=your_gemini_api_key_here\n")
    monkeypatch.setenv("GEMINI_API_KEY", "your_gemini_api_key_here")
    assert ustawienia.klucz("GEMINI_API_KEY") is None
    ustawienia.zapisz_klucz("GEMINI_API_KEY", f"  {KLUCZ}\n")
    assert dotenv_values(ustawienia.PLIK_ENV) == {"STREFA_CZASOWA": "UTC", "GEMINI_API_KEY": KLUCZ}
    assert ustawienia.klucz("GEMINI_API_KEY") == KLUCZ
    if sys.platform != "win32":
        assert stat.S_IMODE(ustawienia.PLIK_ENV.stat().st_mode) == 0o600
    ustawienia.usun_klucz("GEMINI_API_KEY")
    ustawienia.usun_klucz("GEMINI_API_KEY")
    assert dotenv_values(ustawienia.PLIK_ENV) == {"STREFA_CZASOWA": "UTC"} and not ustawienia.klucz("GEMINI_API_KEY")


@pytest.mark.parametrize("zly", ["", "krotki", "klucz ze spacja w srodku", "abcdefghijk\nPATH=x", "'abcdefghijkl'"])
def test_odrzuca_zle_klucze(klient, zly):
    with pytest.raises(ValueError):
        ustawienia.zapisz_klucz("FOOTBALL_API_KEY", zly)
    with pytest.raises(ValueError):
        ustawienia.zapisz_klucz("PATH", KLUCZ)
    assert not ustawienia.PLIK_ENV.exists()


def druzyna(i, nazwa, mecze=50):
    return {"id": i, "nazwa": nazwa, "liga": "", "mecze": mecze, "prognoza": True, "_szukana": wyszukiwarka.uprosc(nazwa)}


@pytest.mark.parametrize("tekst, oczekiwane", [
    ("slask", ["Śląsk Wrocław"]), ("ŁKS", ["ŁKS Łódź"]), ("lodz", ["Widzew Łódź", "ŁKS Łódź"]),
    ("man utd", ["Manchester Utd"]), ("barcelnoa", ["Barcelona"]), ("real", ["Real Madrid", "Real Sociedad", "Villarreal"]),
    ("madrid atl", ["Atletico Madrid"]), ("xyzq", []), ("--", [])])
def test_wyszukiwarka(tekst, oczekiwane):
    nazwy = ["Śląsk Wrocław", "ŁKS Łódź", "Widzew Łódź", "Manchester Utd", "Barcelona", "Real Sociedad",
             "Real Madrid", "Villarreal", "Atletico Madrid"]
    baza = [druzyna(i, n, 90 if n in ("Real Madrid", "Widzew Łódź") else 50) for i, n in enumerate(nazwy)]
    assert [d["nazwa"] for d in wyszukiwarka.szukaj(baza, tekst)] == oczekiwane


def usun_nazwy():
    import sqlite3
    with sqlite3.connect("dane/sports_data.db") as c:
        c.execute("DELETE FROM teams")
    c.close()


def test_bez_nazw_szuka_w_api_raz_a_potem_pobiera_nazwy(klient, api):
    usun_nazwy()
    api["odp"] = [{"team": {"id": 77, "name": "Łódź II"}}, {"team": {"id": 1, "name": "Łódź"}}]
    for _ in range(2):
        wynik = klient.get("/pilka/druzyny", params={"szukaj": "Łódź"}).json()
    assert [(d["id"], d["prognoza"]) for d in wynik] == [(1, True), (77, False)]
    assert api["zapytania"] == [("teams", {"search": "lodz"})]


def test_ustawienia_w_aplikacji(app, api, monkeypatch):
    usun_nazwy()
    monkeypatch.setenv("FOOTBALL_API_KEY", "")
    strona(app, "⚙️ Ustawienia")
    assert next(b for b in app.button if b.label.startswith("Pobierz brakujące")).disabled
    api["odp"] = {"subscription": {"plan": "Free"}, "requests": {"current": 3, "limit_day": 100}}
    app.text_input[0].set_value(KLUCZ)
    klik(app, "Zapisz klucz")
    assert dotenv_values(ustawienia.PLIK_ENV)["FOOTBALL_API_KEY"] == KLUCZ
    assert "3 z 100" in app.success[0].value  # sprawdzony od razu po zapisie
    assert KLUCZ not in str(app.main)
    assert app.text_input[0].value == ""

    api["odp"] = [{"team": {"id": 1, "name": "Łódź"}}, {"team": {"id": 2, "name": "Beta"}}]
    klik(app, "Pobierz brakujące nazwy (do 1 zapytań)")
    assert "zna 2 drużyn" in app.success[0].value
    assert api["zapytania"][-1] == ("teams", {"league": 39, "season": 2026})
    klik(app, "Usuń klucz")
    assert "FOOTBALL_API_KEY" not in dotenv_values(ustawienia.PLIK_ENV)
