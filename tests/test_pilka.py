import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cechy
import pobieranie_danych as pob


def mecz_api(i, dom=1, gosc=2, gole=(1, 0), status="FT", data="2026-01-01T15:00:00+00:00"):
    return {"fixture": {"id": i, "date": data, "status": {"short": status}},
            "league": {"name": "Test"},
            "teams": {"home": {"id": dom}, "away": {"id": gosc}},
            "goals": {"home": gole[0], "away": gole[1]}}


def staty_api(strzaly, xg="1.5"):
    return [{"team": {"id": t}, "statistics": [
        {"type": "Total Shots", "value": strzaly}, {"type": "Ball Possession", "value": "50%" if strzaly else None},
        {"type": "expected_goals", "value": xg}]} for t in (1, 2)]


@pytest.fixture
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "t.db")
    pob.setup_database(c)
    yield c
    c.close()


def baza(conn, tmp_path, ile):
    for i in range(ile):
        pob.zapisz_mecze(conn, 1, 2026, [mecz_api(i, data=f"2026-01-{i + 1:02d}T15:00:00+00:00", gole=(i % 3, 1))])
    return cechy.wczytaj_mecze(tmp_path / "t.db")


def test_mecz_w_trakcie_pominiety_a_zly_wynik_poprawiony(conn):
    assert pob.zapisz_mecze(conn, 1, 2026, [mecz_api(1, status="HT")]) == 0
    pob.zapisz_mecze(conn, 1, 2026, [mecz_api(1, gole=(0, 0))])
    pob.zapisz_mecze(conn, 1, 2026, [mecz_api(1, gole=(2, 1))])
    assert conn.execute("SELECT home_goals, away_goals FROM matches").fetchall() == [(2, 1)]


def test_migracja_starej_bazy_zachowuje_dane():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE matches (match_id INTEGER PRIMARY KEY, league_id INTEGER, season INTEGER, "
              "match_date TEXT, home_team_id INTEGER, away_team_id INTEGER, home_goals INTEGER, away_goals INTEGER)")
    c.execute("INSERT INTO matches VALUES (1,1,2025,'2025-01-01T00:00:00+00:00',1,2,3,0)")
    pob.setup_database(c)
    pob.setup_database(c)
    assert c.execute("SELECT home_goals, stats_unavailable FROM matches").fetchone() == (3, 0)


def test_brak_statystyki_to_none_a_zero_zostaje():
    s = [{"type": "Fouls", "value": 0}, {"type": "Total Shots", "value": None}, {"type": "Ball Possession", "value": "61%"}]
    assert [pob.find_stat(s, n) for n in ("Fouls", "Total Shots", "Ball Possession", "Corner Kicks")] == [0, None, 61, None]


def test_brak_statystyk_ponawiany_tylko_dla_swiezych_meczow(conn):
    data = "2026-01-01T15:00:00+00:00"
    pob.zapisz_mecze(conn, 1, 2026, [mecz_api(1)])
    flaga = lambda: conn.execute("SELECT stats_unavailable FROM matches").fetchone()[0]
    pob.zapisz_statystyki(conn, 1, data, staty_api(None, None), datetime(2026, 1, 3, tzinfo=timezone.utc))
    assert flaga() == 0
    pob.zapisz_statystyki(conn, 1, data, [], datetime(2026, 2, 1, tzinfo=timezone.utc))
    assert flaga() == 1


def test_uzupelnia_statystyki_zapisanych_meczow_i_konczy_na_limicie(conn, monkeypatch):
    pob.zapisz_mecze(conn, 1, 2026, [mecz_api(1), mecz_api(2, data="2026-01-02T15:00:00+00:00")])
    pytania = []

    def zapytaj(_, params, __):
        pytania.append(params["fixture"])
        if len(pytania) == 2:
            raise pob.StopApi("limit")
        return staty_api(10)
    monkeypatch.setattr(pob, "zapytaj", zapytaj)
    with pytest.raises(pob.StopApi):
        pob.uzupelnij_statystyki(conn, "k")
    assert pytania == [2, 1]  # najnowszy najpierw
    assert conn.execute("SELECT DISTINCT match_id FROM match_stats").fetchall() == [(2,)]


class Odp:
    def __init__(self, dane, kod=200, zostalo=""):
        self.dane, self.status_code = dane, kod
        self.headers = {"x-ratelimit-requests-remaining": zostalo}

    def json(self):
        return self.dane


def test_bledy_api_ukryte_w_statusie_200(monkeypatch):
    monkeypatch.setattr(pob.time, "sleep", lambda s: None)
    odp = [Odp({"errors": {"rateLimit": "x"}}), Odp({"errors": [], "response": [7]})]
    monkeypatch.setattr(pob.requests, "get", lambda *a, **k: odp.pop(0))
    assert pob.zapytaj("x", {}, "k") == [7]
    odp.append(Odp({"errors": {"requests": "limit dzienny"}}))
    with pytest.raises(pob.StopApi):
        pob.zapytaj("x", {}, "k")
    odp.append(Odp({"errors": {"plan": "sezon"}}))
    with pytest.raises(pob.BladApi) as e:
        pob.zapytaj("x", {}, "k")
    assert not isinstance(e.value, pob.StopApi)


def dzien(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_sezony_dochodza_same_i_nie_sa_pobierane_bez_potrzeby(conn):
    pob.zapisz_mecze(conn, 39, 2023, [mecz_api(1)])
    pary = pob.sezony_do_pobrania(conn, dzien(2026, 12, 23))
    assert (39, 2023) not in pary and {(39, 2024), (39, 2025), (39, 2026)} <= set(pary)
    assert pary[0][1] == 2026
    assert (39, 2027) not in pob.sezony_do_pobrania(conn, dzien(2027, 3, 1))
    pozniej = pob.sezony_do_pobrania(conn, dzien(2028, 9, 1))
    assert {(39, 2028), (106, 2027), (10, 2028)} <= set(pozniej)

    def zapisz(sezon, kiedy):
        conn.execute("INSERT OR REPLACE INTO fetched_seasons VALUES (39, ?, ?)", (sezon, kiedy.isoformat()))
    zapisz(2025, dzien(2026, 12, 23))  # po końcu sezonu: komplet
    zapisz(2026, dzien(2026, 12, 23))  # w trakcie: ważne kilka godzin
    assert not {(39, 2025), (39, 2026)} & set(pob.sezony_do_pobrania(conn, dzien(2026, 12, 23, 3)))
    nazajutrz = pob.sezony_do_pobrania(conn, dzien(2026, 12, 24))
    assert (39, 2025) not in nazajutrz and (39, 2026) in nazajutrz


def test_zostawia_rezerwe_limitu_na_mecze_dnia(monkeypatch):
    monkeypatch.setattr(pob.time, "sleep", lambda s: None)
    monkeypatch.setattr(pob, "_limit", {})
    monkeypatch.setattr(pob.requests, "get", lambda *a, **k: Odp({"errors": [], "response": []}, zostalo="10"))
    pob.zapytaj("x", {}, "k")
    with pytest.raises(pob.StopApi, match="mecze dnia"):
        pob.zapytaj("x", {}, "k")
    assert pob.zapytaj("x", {}, "k", czekaj=False) == []  # aplikacja nadal może pytać


def test_pliki_startowe_kopiowane_raz_i_nietkniete(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("sports_data.db").write_text("start")
    cechy.przygotuj_dane()
    Path(cechy.DB_NAME).write_text("nowe")
    cechy.przygotuj_dane()
    assert (Path(cechy.DB_NAME).read_text(), Path("sports_data.db").read_text()) == ("nowe", "start")


def test_trening_lagodzi_zbyt_pewny_model_i_ocenia_ligi():
    import analiza_model as am
    r = np.random.default_rng(1)
    X = pd.DataFrame(r.normal(size=(3000, 3)), columns=list("abc"))
    # Zależność słabnie z czasem, więc model uczony na przeszłości jest zbyt pewny.
    sila = np.where(np.arange(3000) < 2400, 2.0, 0.7)
    y = np.clip(np.round(1 + sila * X["a"] * 0.6 + r.normal(size=3000) * 0.7), 0, 2).astype(int).to_numpy()
    zwykly, lagodny = am.nowy_model().fit(X, y).predict_proba(X), am.dopasuj(X, y).predict_proba(X)
    assert lagodny.max(axis=1).mean() < zwykly.max(axis=1).mean()
    assert (lagodny.argmax(axis=1) == zwykly.argmax(axis=1)).mean() > 0.9
    np.testing.assert_allclose(lagodny.sum(axis=1), 1)

    yy = np.array([2] * 60 + [0] * 60)
    dobre = np.tile([.1, .1, .8], (60, 1))
    ligi = np.array([39] * 60 + [106] * 60)
    w = am.ocen_ligi(np.vstack([dobre, dobre]), yy, ligi, np.array([0, 1, 2] * 40), ligi)
    assert w["39"]["log_loss"] < w["39"]["log_loss_bazy"] and w["106"]["log_loss"] > w["106"]["log_loss_bazy"]


def test_cechy_nie_widza_przyszlosci_i_sa_takie_same_w_prognozie(conn, tmp_path):
    df = baza(conn, tmp_path, 9)
    X, _, _ = cechy.zbuduj_zbior(df)
    zmieniony = df.copy()
    zmieniony.loc[7:, ["home_goals", "result"]] = [9, 2]
    X2, _, _ = cechy.zbuduj_zbior(zmieniony)
    pd.testing.assert_frame_equal(X.iloc[:3], X2.iloc[:3])  # mecze 5, 6, 7
    np.testing.assert_allclose(cechy.Historia.z_meczow(df.iloc[:7]).cechy(1, 2), X.iloc[2])


def test_stare_zera_to_brak_danych_a_prawdziwe_zero_zostaje(conn, tmp_path):
    pob.zapisz_mecze(conn, 1, 2026, [mecz_api(1), mecz_api(2)])
    conn.executemany("INSERT INTO match_stats (match_id, team_id, shots_on_goal, expected_goals) VALUES (?,?,?,?)",
                     [(1, 1, 4, 0), (1, 2, 0, 0), (2, 1, 3, 1.0), (2, 2, 3, 2.0)])
    conn.commit()
    df = cechy.wczytaj_mecze(tmp_path / "t.db")
    assert np.isnan(df.home_expected_goals[0]) and df.away_shots_on_goal[0] == 0
    h = cechy.Historia.z_meczow(df)
    assert h.srednia_forma(1)[cechy.FORMA.index("xg")] == 1.0  # średnia tylko z pomiarów


def test_prognoza_odmawia_i_ostrzega(conn, tmp_path):
    class Model:
        def predict_proba(self, x):
            return np.array([[0.2, 0.3, 0.5]])
    h = cechy.Historia.z_meczow(baza(conn, tmp_path, 5))
    with pytest.raises(cechy.ZaMaloDanych, match="Nowa: 0"):
        cechy.prognozuj(Model(), h, 1, 99, "A", "Nowa")
    with pytest.raises(ValueError):
        cechy.prognozuj(Model(), h, 1, 1, "A", "A")
    w = cechy.prognozuj(Model(), h, 1, 2, "A", "B", pd.Timestamp("2026-01-10", tz="UTC"))
    assert (w["dom"], w["remis"], w["gosc"], w["ostrzezenia"]) == (0.5, 0.3, 0.2, [])
    assert len(cechy.prognozuj(Model(), h, 1, 2, "A", "B", pd.Timestamp("2026-06-01", tz="UTC"))["ostrzezenia"]) == 2
