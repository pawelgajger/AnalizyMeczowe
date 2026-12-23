import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backend
import pobieranie_danych as pob
import ustawienia
from dziennik import Dziennik

TERAZ = datetime.now(timezone.utc)


class Model:
    def predict_proba(self, x):
        return np.array([[0.2, 0.3, 0.5]])


def mecz(i, start, status="NS", gole=(None, None), po90=None, dom=1, gosc=2, liga=39):
    return {"fixture": {"id": i, "date": start.isoformat(), "status": {"short": status}},
            "league": {"id": liga, "name": "Liga"},
            "teams": {"home": {"id": dom, "name": "Łódź"}, "away": {"id": gosc, "name": "Beta"}},
            "goals": {"home": gole[0], "away": gole[1]},
            "score": {"fulltime": dict(zip(("home", "away"), po90 or gole))}}


@pytest.fixture
def klient(tmp_path, monkeypatch):
    """Pusty folder roboczy z małą bazą; żadne żądanie nie wychodzi do sieci."""
    monkeypatch.chdir(tmp_path)
    for k in ustawienia.KLUCZE:  # monkeypatch przywróci je po teście
        monkeypatch.setenv(k, "")
    monkeypatch.setattr(ustawienia, "PLIK_ENV", tmp_path / ".env")
    monkeypatch.setattr(pob.requests, "get", lambda *a, **k: pytest.fail("prawdziwe zapytanie do sieci"))
    monkeypatch.setattr(pob.requests, "post", lambda *a, **k: pytest.fail("prawdziwe zapytanie do sieci"))
    Path("dane").mkdir()
    c = sqlite3.connect("dane/sports_data.db")
    pob.setup_database(c)
    pob.zapisz_mecze(c, 39, 2026, [mecz(i, TERAZ - timedelta(days=20 - i), "FT", (i % 3, 1)) for i in range(6)])
    c.close()
    Path("dane/model_pilka.joblib").write_bytes(b"x")
    pob._limit.clear()
    monkeypatch.setattr(backend.cechy, "wczytaj_model", lambda p: Model())
    for f in (backend._model, backend._historia, backend._elo, backend._druzyny, backend._ocena_tenisa):
        f.cache_clear()
    backend._terminarz.clear()
    backend._szukane_w_api.clear()
    for pamiec in (backend._kursy, backend._nieobecni, backend._sklady, backend._terminarz_tenis, backend._kursy_tenis):
        pamiec.clear()
    return TestClient(backend.app)


@pytest.fixture
def api(monkeypatch):
    """Podstawione API-Football; zwraca listę zapytań i odpowiedzi do ustawienia."""
    monkeypatch.setenv("FOOTBALL_API_KEY", "k")
    stan = {"zapytania": [], "odp": [], "kursy": [], "kontuzje": [], "sklady": []}

    def zapytaj(sciezka, params, klucz, czekaj=True, rezerwa=True, pelna=False):
        assert czekaj is False or sciezka == "teams"
        stan["zapytania"].append((sciezka, params))
        if sciezka == "odds":
            if isinstance(stan["kursy"], Exception):
                raise stan["kursy"]
            return {"response": stan["kursy"], "paging": {"current": 1, "total": stan.get("stron", 1)}}
        if sciezka == "injuries":
            return {"response": stan["kontuzje"], "paging": {"current": 1, "total": 1}}
        if sciezka == "fixtures/lineups":
            return stan["sklady"]
        return stan["odp"]
    monkeypatch.setattr(pob, "zapytaj", zapytaj)
    return stan


def test_bez_klucza_i_danych_tenisa_dziala_reszta(klient):
    s = klient.get("/stan").json()
    assert s["klucz_pilka"] is False and s["pilka"]["gotowa"] and not s["tenis"]["gotowy"]
    assert klient.get("/pilka/mecze").status_code == 503
    assert klient.get("/tenis/gracze", params={"tour": "ATP", "szukaj": "ab"}).status_code == 503
    p = klient.get("/pilka/prognoza", params={"dom_id": 1, "gosc_id": 2}).json()
    assert (p["dom"], p["remis"], p["gosc"]) == (0.5, 0.3, 0.2)
    assert p["forma_dom"]["xg"] is None  # NaN nie jest poprawnym JSON-em
    assert klient.get("/pilka/prognoza", params={"dom_id": 1, "gosc_id": 9}).status_code == 422
    assert klient.get("/pilka/druzyny", params={"szukaj": "bet"}).json()[0]["id"] == 2
    assert klient.get("/pilka/druzyny", params={"szukaj": "łódź"}).json() == [
        {"id": 1, "nazwa": "Łódź", "liga": "Premier League", "mecze": 6, "prognoza": True}]


def test_blad_api_to_502(klient, monkeypatch):
    monkeypatch.setenv("FOOTBALL_API_KEY", "tajny")

    def blad(*a, **k):
        raise pob.StopApi("limit")
    monkeypatch.setattr(pob, "zapytaj", blad)
    r = klient.get("/pilka/mecze")
    assert r.status_code == 502 and "tajny" not in r.text


def test_mecze_dnia_i_dziennik_od_zapisu_do_rozliczenia(klient, api, monkeypatch):
    api["odp"] = [mecz(100, TERAZ + timedelta(hours=2)), mecz(101, TERAZ - timedelta(hours=1), "1H", (1, 0)),
                  mecz(102, TERAZ + timedelta(hours=3), gosc=9), mecz(103, TERAZ + timedelta(hours=3), liga=99999)]
    m = {x["id"]: x for x in klient.get("/pilka/mecze").json()}
    assert set(m) == {100, 101, 102}
    assert m[100]["prognoza"]["dom"] == 0.5
    assert m[101]["prognoza"] is None  # trwający mecz: żadnej prognozy po fakcie
    assert m[102]["prognoza"] is None and "Za mało" in m[102]["uwagi"][0]

    assert klient.post("/dziennik/pilka/dzien").json() == {
        "zapisane": 1, "pominiete": 2, "z_kursami": 0, "blad_kursow": None}
    assert klient.post("/dziennik/pilka/dzien").json()["zapisane"] == 0
    assert [z[0] for z in api["zapytania"]] == ["fixtures", "odds"]  # reszta z pamięci podręcznej
    wpis = klient.get("/dziennik").json()[0]
    url = f"/dziennik/{wpis['id']}"
    assert klient.put(url + "/kursy", json={"a": 2, "b": 4}).status_code == 422
    assert klient.put(url + "/kursy", json={"a": 2, "b": 4, "remis": 4}).status_code == 200
    assert klient.put(url + "/wynik", json={"wynik": "a"}).status_code == 422  # jeszcze przed meczem

    with sqlite3.connect("dziennik.db") as c:  # upływ czasu
        c.execute("UPDATE prognozy SET start = ?", ((TERAZ - timedelta(hours=3)).isoformat(),))
    c.close()
    api["odp"] = [mecz(100, TERAZ, "AET", (2, 1), po90=(1, 1))]
    assert klient.post("/dziennik/pilka/rozlicz").json() == {"rozliczone": 1, "nadal_oczekuja": 0}
    assert api["zapytania"][-1] == ("fixtures", {"ids": "100"})
    assert klient.get("/dziennik").json()[0]["wynik"] == "remis"  # po 90 minutach, nie po dogrywce
    p = klient.get("/dziennik/podsumowanie").json()[0]
    assert p["model"]["trafnosc"] == 0 and p["model"]["log_loss"] == pytest.approx(-np.log(0.3))
    assert p["porownanie_z_kursami"]["bukmacherzy"]["log_loss"] == pytest.approx(-np.log(0.25))


def test_tenis_od_prognozy_do_wyniku(klient):
    from test_tenis import dane
    Path("dane_tenis").mkdir()
    dane(1500).to_csv("dane_tenis/a.csv", index=False)
    assert "A1" in klient.get("/tenis/gracze", params={"tour": "ATP", "szukaj": "a1"}).json()
    zapytanie = {"tour": "ATP", "nawierzchnia": "Clay", "a": "A0", "b": "A1"}
    p = klient.get("/tenis/prognoza", params=zapytanie).json()
    start = (TERAZ + timedelta(hours=5)).isoformat()
    r = klient.post("/dziennik/tenis", json={**zapytanie, "start": start})
    assert r.status_code == 201 and r.json()["p_a"] == p["a"] and r.json()["p_remis"] is None
    odwrotnie = klient.post("/dziennik/tenis", json={**zapytanie, "a": "A1", "b": "A0", "start": start}).json()
    assert odwrotnie["id"] == r.json()["id"]  # ten sam mecz z zamienionymi graczami
    assert klient.put(f"/dziennik/{r.json()['id']}/wynik", json={"wynik": "remis"}).status_code == 422
    assert klient.put(f"/dziennik/{r.json()['id']}/wynik", json={"wynik": "anulowany"}).status_code == 200
    assert klient.put("/dziennik/999/wynik", json={"wynik": "a"}).status_code == 404
    assert klient.post("/dziennik/tenis", json={**zapytanie, "start": "2030-01-01T10:00:00"}).status_code == 422


def test_nie_mozna_zapisac_po_rozpoczeciu(tmp_path):
    d = Dziennik(tmp_path / "d.db")
    with pytest.raises(ValueError):
        d.zapisz("pilka", 1, TERAZ - timedelta(minutes=1), "A", "B", .5, .3, .2)
    assert d.lista() == []


def test_szybkie_zapytanie_nie_czeka_na_limit(monkeypatch):
    class R:
        status_code = 429
    monkeypatch.setattr(pob.time, "sleep", lambda s: pytest.fail("czekanie"))
    monkeypatch.setattr(pob.requests, "get", lambda *a, **k: R())
    with pytest.raises(pob.StopApi):
        pob.zapytaj("x", {}, "k", czekaj=False)


def test_ten_sam_mecz_recznie_i_z_api_to_jeden_wpis(tmp_path):
    start = TERAZ + timedelta(hours=5)
    d = Dziennik(tmp_path / "d.db")
    reczny, _ = d.zapisz("pilka", "reczny:x", start, "A", "B", .5, .3, .2)
    z_api, nowy = d.zapisz("pilka", 123, start + timedelta(hours=1), "A", "B", .1, .1, .8, "Liga")
    assert not nowy and z_api["id"] == reczny["id"] and z_api["p_a"] == .5  # pierwsza prognoza zostaje
    assert z_api["zewn_id"] == "123" and z_api["rozgrywki"] == "Liga"  # i da się ją rozliczyć automatycznie
    assert d.zapisz("pilka", "reczny:y", start, "A", "B", .1, .1, .8)[0]["id"] == reczny["id"]
    assert d.zapisz("pilka", 124, start + timedelta(days=90), "A", "B", .5, .3, .2)[1]  # rewanż to inny mecz
    assert d.zapisz("pilka", 125, start, "B", "A", .5, .3, .2)[1]
    assert len(d.lista()) == 3


def test_podlaczenie_nie_ratuje_prognozy_zapisanej_po_rozpoczeciu(tmp_path):
    d = Dziennik(tmp_path / "d.db")
    d.zapisz("pilka", "reczny:x", TERAZ + timedelta(hours=5), "A", "B", .5, .3, .2)
    w, nowy = d.zapisz("pilka", 123, TERAZ - timedelta(hours=1), "A", "B", .5, .3, .2)
    assert not nowy and w["zewn_id"] == "reczny:x"


def test_ostrzezenie_o_slabej_lidze(klient):
    Path("dane/ocena_modelu.json").write_text(
        '{"ligi": {"39": {"mecze": 90, "trafnosc": 0.34, "log_loss": 1.2, "log_loss_bazy": 1.1}}}')
    r = klient.get("/pilka/prognoza", params={"dom_id": 1, "gosc_id": 2}).json()
    assert "34% w 90 meczach" in r["ostrzezenia"][0]


def kursy_api(i, *bukmacherzy):
    return {"fixture": {"id": i}, "bookmakers": [{"bets": [{"id": 1, "values": [
        {"value": n, "odd": o} for n, o in zip(("Home", "Draw", "Away"), b)]}]} for b in bukmacherzy]}


def test_kursy_srodkowe_i_tylko_pelne_komplety():
    from kursy import bez_marzy, odczytaj
    _, k = odczytaj(kursy_api(1, ("2.00", "3.40", "4.00"), ("2.10", "3.30", "3.80"), ("9.00", "3.50", "3.90"), ("1.01", "3")))
    assert k == {"dom": 2.1, "remis": 3.4, "gosc": 3.9, "bukmacherzy": 3}
    assert odczytaj({"fixture": {"id": 2}, "bookmakers": []}) == (2, None)
    p = bez_marzy({"dom": 1.9, "gosc": 1.9})
    assert p == {"dom": 0.5, "gosc": 0.5}


def test_kursy_w_meczach_dnia_i_dzienniku(klient, api):
    api["odp"] = [mecz(100, TERAZ + timedelta(minutes=30))]
    api["kursy"] = [kursy_api(100, ("4.00", "4.00", "2.00"))]
    assert klient.get("/pilka/mecze").json()[0]["rynek"] is None
    assert [z[0] for z in api["zapytania"]] == ["fixtures"]  # samo oglądanie nie kosztuje kursów
    assert klient.post("/dziennik/pilka/dzien").json()["z_kursami"] == 1
    m = klient.get("/pilka/mecze").json()[0]
    assert m["rynek"] == {"dom": 0.25, "remis": 0.25, "gosc": 0.5} and m["roznica"]["dom"] == pytest.approx(0.25)

    backend._kursy.clear()  # po godzinie: świeższe kursy zastępują starsze
    api["kursy"] = [kursy_api(100, ("3.00", "4.00", "2.20"))]
    klient.post("/pilka/kursy")
    wpis = klient.get("/dziennik").json()[0]
    assert (wpis["kurs_a"], wpis["kurs_remis"], wpis["kurs_b"]) == (3, 4, 2.2)

    klient.put(f"/dziennik/{wpis['id']}/kursy", json={"a": 5, "b": 1.5, "remis": 4})
    backend._kursy.clear()
    klient.post("/pilka/kursy")
    assert klient.get("/dziennik").json()[0]["kurs_a"] == 5  # ręczne zostają


def test_blad_kursow_nie_traci_prognoz(klient, api):
    api["odp"] = [mecz(100, TERAZ + timedelta(minutes=30))]
    api["kursy"] = pob.StopApi("limit")
    r = klient.post("/dziennik/pilka/dzien").json()
    assert (r["zapisane"], r["blad_kursow"]) == (1, "limit")


def test_kolejne_strony_kursow(klient, api):
    api["odp"], api["stron"] = [mecz(100, TERAZ + timedelta(minutes=30))], 9
    klient.post("/pilka/kursy")
    assert [z[1].get("page") for z in api["zapytania"] if z[0] == "odds"] == [None, 2, 3]


def test_przebieg_podzial_na_ligi_i_stary_dziennik(tmp_path):
    plik = tmp_path / "d.db"
    d = Dziennik(plik)
    with sqlite3.connect(plik) as c:
        c.execute("ALTER TABLE prognozy DROP COLUMN kursy_zrodlo")  # dziennik sprzed tej zmiany
    c.close()
    d = Dziennik(plik)
    dawno = TERAZ - timedelta(days=60)
    for i in range(12):
        w, _ = d.zapisz("pilka", i, dawno + timedelta(days=i), f"A{i}", f"B{i}", .5, .3, .2, "X" if i < 8 else "Y", teraz=dawno - timedelta(days=1))
        d.ustaw_wynik(w["id"], "a" if i % 2 else "b")
    p = d.przebieg("pilka")
    assert [x["mecze"] for x in p] == [10, 11, 12] and p[-1]["trafnosc"] == p[-1]["oczekiwana_trafnosc"] == 0.5
    assert [(r["rozgrywki"], r["mecze"], r["z_kursami"]) for r in d.wedlug_rozgrywek("pilka")] == [("X", 8, 0), ("Y", 4, 0)]


def kontuzja(mecz_id, druzyna, zawodnik, typ="Missing Fixture"):
    return {"player": {"id": zawodnik, "name": f"Z{zawodnik}", "type": typ, "reason": "Knee Injury"},
            "team": {"id": druzyna}, "fixture": {"id": mecz_id}}


def test_kontuzje_i_sklady(klient, api):
    api["odp"] = [mecz(100, TERAZ + timedelta(minutes=30))]
    api["kontuzje"] = [kontuzja(100, 1, 7), kontuzja(100, 1, 7), kontuzja(100, 2, 8, "Questionable"), kontuzja(999, 1, 9)]
    assert klient.get("/pilka/mecze").json()[0]["nieobecni"] is None
    klient.post("/pilka/nieobecni")
    klient.post("/pilka/nieobecni")
    assert [z[0] for z in api["zapytania"]] == ["fixtures", "injuries"]
    n = klient.get("/pilka/mecze").json()[0]["nieobecni"]
    assert [z["zawodnik"] for z in n["dom"]] == ["Z7"] and n["gosc"][0]["status"] == "niepewny"
    assert klient.get("/pilka/sklady", params={"mecz_id": 100}).json() == []
    api["sklady"] = [{"team": {"name": "Łódź"}, "formation": "4-4-2", "startXI": [{"player": {"name": "X", "number": 1, "pos": "G"}}]}]
    s = klient.get("/pilka/sklady", params={"mecz_id": 100}).json()[0]
    assert s["sklad"] == [{"nr": 1, "zawodnik": "X", "pozycja": "G"}] and s["rezerwa"] == []
