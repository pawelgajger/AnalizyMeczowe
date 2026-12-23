import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from test_backend import TERAZ, api, klient, mecz  # noqa: F401  (fixtures)

APP = str(Path(__file__).resolve().parents[1] / "app.py")


@pytest.fixture
def app(klient, monkeypatch):
    import streamlit_searchbox
    monkeypatch.setattr(streamlit_searchbox, "st_searchbox",
                        lambda f, key, **k: (1, "Łódź") if key == "home_search" else (2, "Beta"))
    return AppTest.from_file(APP, default_timeout=30).run()


def strona(app, nazwa):
    app.segmented_control[0].set_value(nazwa).run()
    assert not app.exception
    return app


def klik(app, napis):
    next(b for b in app.button if b.label == napis).click().run()
    assert not app.exception
    return app


def test_wszystkie_strony_dzialaja_bez_kluczy(app):
    assert not app.exception
    strona(app, "📅 Mecze dnia")
    assert "Ustawieniach" in klik(app, "Pokaż mecze").error[0].value
    assert "czeka na dane" in strona(app, "🎾 Tenis").info[0].value
    assert "pusty" in strona(app, "📒 Dziennik").info[0].value


def test_analiza_zapis_kursy_i_wynik(app):
    klik(app, "Analizuj mecz 🚀")
    assert [m.value for m in app.metric] == ["50.0%", "30.0%", "20.0%"]
    assert "W dzienniku" in klik(app, "Zapisz").success[0].value  # analiza nie znika po zapisie
    strona(app, "📒 Dziennik")
    assert "wszystkie kursy" in klik(app, "Zapisz kursy").error[0].value  # nic nie jest wpisane za użytkownika
    for pole, kurs in zip(app.number_input, (2.1, 3.4, 3.2)):
        pole.set_value(kurs)
    klik(app, "Zapisz kursy")
    assert app.dataframe[0].value["Kursy"][0] == "2.10 / 3.40 / 3.20"
    with sqlite3.connect("dziennik.db") as c:  # upływ czasu
        c.execute("UPDATE prognozy SET start = ?", ((TERAZ - timedelta(hours=3)).isoformat(),))
    c.close()
    app.run()
    klik(app, "Zapisz wynik")  # domyślnie wygrana gospodarza
    assert app.dataframe[-1].value["Wynik"][0] == "Łódź"
    assert "100.0%" in [m.value for m in app.metric]


def test_mecze_dnia_pytaja_api_tylko_po_kliknieciu(app, api):
    api["odp"] = [mecz(100, TERAZ + timedelta(minutes=5)), mecz(101, TERAZ - timedelta(hours=1), "1H", (1, 0))]
    strona(app, "📅 Mecze dnia")
    assert api["zapytania"] == []
    klik(app, "Zapisz prognozy dnia")
    t = app.dataframe[0].value.set_index("Wynik")
    assert t.loc[""][["1", "Dziennik"]].tolist() == ["50.0%", "✅"]
    assert t.loc["1:0 (1H)"]["1"] == "–"
    app.run()
    assert [z[0] for z in api["zapytania"]] == ["fixtures", "odds"]


def test_roznica_z_rynkiem_i_wykres(app, api):
    from dziennik import Dziennik
    from test_backend import kursy_api
    api["odp"] = [mecz(100, TERAZ + timedelta(minutes=5))]
    api["kursy"] = [kursy_api(100, ("4.00", "4.00", "2.00"))]
    strona(app, "📅 Mecze dnia")
    klik(app, "Pobierz kursy")
    t = app.dataframe[0].value
    assert t["Największa różnica"][0] == "⚠️ 2: model -30 pp" and t["Rynek 1 / X / 2"][0] == "25.0% / 25.0% / 50.0%"
    d, dawno = Dziennik(), TERAZ - timedelta(days=60)
    for i in range(15):
        w, _ = d.zapisz("pilka", i, dawno + timedelta(days=i), f"A{i}", f"B{i}", .5, .3, .2, "Liga", teraz=dawno - timedelta(days=1))
        d.ustaw_wynik(w["id"], "a")
    strona(app, "📒 Dziennik")
    assert any("narastająco" in m.value for m in app.markdown)
    assert app.dataframe[0].value["Trafność"][0] == "100.0%"


def test_tenis(app):
    from test_tenis import dane
    Path("dane_tenis").mkdir()
    dane(1500).to_csv("dane_tenis/a.csv", index=False)
    strona(app, "🎾 Tenis")
    app.selectbox[2].set_value("A0")
    app.selectbox[3].set_value("A1").run()
    assert not app.exception and len(app.metric) == 3
    assert "A0 – A1" in klik(app, "Zapisz").success[0].value


def test_kontuzje_i_sklady_w_meczach_dnia(app, api):
    from test_backend import kontuzja
    api["odp"] = [mecz(100, TERAZ + timedelta(minutes=5))]
    api["kontuzje"] = [kontuzja(100, 1, 7)]
    strona(app, "📅 Mecze dnia")
    klik(app, "Pokaż mecze")
    klik(app, "Pobierz kontuzje dnia")
    assert app.dataframe[0].value["Nieobecni"][0] == "1 / 0" and app.dataframe[1].value["Zawodnik"][0] == "Z7"
    assert "Składów jeszcze nie ma" in klik(app, "Pobierz składy").info[0].value
