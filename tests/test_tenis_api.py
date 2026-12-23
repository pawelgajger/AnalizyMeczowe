import random
from datetime import timedelta

import pytest

import aktualizacja
import backend
import pobieranie_danych as pob
import tenis_api
from dziennik import Dziennik
from test_app import app, klik, strona  # noqa: F401  (fixtures)
from test_backend import klient  # noqa: F401

DZIS = backend.dzisiaj()


def fx(i, dzien, a, b, wygral=None, status="", godzina="23:59", turniej=1):
    return {"event_key": i, "event_date": dzien.isoformat(), "event_time": godzina, "event_first_player": f"G. {a}",
            "first_player_key": a, "event_second_player": f"G. {b}", "second_player_key": b, "event_final_result": "2 - 0" if wygral else "-",
            "event_winner": wygral, "event_status": status, "tournament_name": "Turniej", "tournament_key": turniej, "tournament_season": "2026"}


@pytest.fixture
def api(klient, monkeypatch):
    """Podstawiony serwer API-Tennis: 40 tygodni historii, w której niższy numer gracza jest lepszy."""
    monkeypatch.setenv("TENNIS_API_KEY", "tajny-klucz-1")
    r, mecze = random.Random(1), {265: [], 266: []}
    for i in range(1600):
        a, b = r.sample(range(1, 13), 2)
        w = (a < b) == (r.random() < 0.8)
        mecze[265 + i % 2].append(fx(10_000 + i, DZIS - timedelta(days=2 + i // 6), a, b, f"{'First' if w else 'Second'} Player", "Finished", turniej=1 + i % 3))
    stan = {"zapytania": [], "mecze": mecze, "kursy": {}, "blad": None}

    class R:
        status_code = 200

        def __init__(self, d):
            self.json = lambda: d

    def post(url, data, timeout):
        assert "tajny" not in url
        stan["zapytania"].append(data)
        if stan["blad"]:
            return R({"error": "1", "result": [stan["blad"]]})
        if data["method"] == "get_fixtures":
            return R({"success": 1, "result": [m for m in stan["mecze"][data["event_type_key"]]
                                               if data["date_start"] <= m["event_date"] <= data["date_stop"]]})
        if data["method"] == "get_draw":
            naw = {"1": "Hard (Indoor)", "2": "Clay"}.get(data["tournament_key"])
            return R({"success": 1, "result": {"tournament": {"tournament_surface": naw}}} if naw else
                     {"error": "1", "result": [{"msg": "No draw", "cod": 7}]})
        if data["method"] == "get_odds":
            return R({"success": 1, "result": stan["kursy"] if data["event_type_key"] == 265 else []})
        return R({"success": 1, "result": [{"event_type_key": "265", "event_type_type": "Atp Singles"}]})
    monkeypatch.setattr(pob.requests, "post", post)
    return stan


def test_historia_nawierzchnie_i_wznawianie(api):
    tenis_api.main()
    df = tenis_api.wczytaj_mecze()
    assert len(df) == 1600 and set(df["Surface"]) == {"Hard", "Clay", None} and df["Date"].is_monotonic_increasing
    ile = len(api["zapytania"])
    api["zapytania"].clear()
    tenis_api.main()  # drugi raz tylko świeże tygodnie, bez ponownego pytania o turnieje
    assert len(api["zapytania"]) < ile / 2 and not [z for z in api["zapytania"] if z["method"] == "get_draw"]
    o = backend.ocena_tenisa()
    assert o["ATP"]["trafnosc"] > 0.65 and o["ATP"]["log_loss"] < 0.65


def test_te_same_nazwiska_to_rozni_gracze(api):
    for m in api["mecze"][265]:
        for k, n in (("first_player_key", "event_first_player"), ("second_player_key", "event_second_player")):
            if m[k] in (1, 12):
                m[n] = "A. Nowak"
    tenis_api.main()
    n = tenis_api.nazwy()
    assert (n["ATP", "1"], n["ATP", "12"], n["WTA", "1"]) == ("A. Nowak (nr 1)", "A. Nowak (nr 12)", "G. 1")


def test_mecze_dnia_kursy_dziennik_i_rozliczenie(klient, api):
    assert klient.get("/tenis/mecze").status_code == 503  # jeszcze bez historii
    tenis_api.main()
    jutro = DZIS + timedelta(days=1)
    api["mecze"][265] += [fx(1, jutro, 1, 12), fx(2, jutro, 2, 11, turniej=3), fx(3, jutro, 3, 10, godzina=""), fx(4, jutro, 4, 99)]
    api["kursy"] = {"1": {"Home/Away": {"Home": {"x": "1.50", "y": "1.60", "z": "9"}, "Away": {"x": "2.50", "y": "2.70"}}}}
    r = klient.post("/dziennik/tenis/dzien", params={"data": jutro.isoformat()}).json()
    assert r == {"zapisane": 2, "pominiete": 2, "z_kursami": 1, "blad_kursow": None}
    m = {w["id"]: w for w in klient.get("/tenis/mecze", params={"data": jutro.isoformat()}).json()}
    assert m["1"]["prognoza"]["a"] > 0.6 and m["1"]["kursy"] == {"a": 1.55, "b": 2.6} and m["1"]["nawierzchnia"] == "Hard"
    assert "godziny" in m["3"]["uwagi"][-1] and "Za mało" in m["4"]["uwagi"][0]

    d = Dziennik()
    with d._baza() as c:  # upływ czasu
        c.execute("UPDATE prognozy SET start = ?", (f"{DZIS - timedelta(days=1)}T10:00:00+00:00",))
    api["mecze"][265] += [fx(1, DZIS, 1, 12, "Second Player", "Finished"), fx(2, DZIS, 2, 11, "First Player", "Retired")]
    assert klient.post("/dziennik/tenis/rozlicz").json() == {"rozliczone": 2, "nadal_oczekuja": 0}
    assert {w["zewn_id"]: w["wynik"] for w in d.lista("tenis")} == {"1": "b", "2": "anulowany"}


def test_rozpoczety_mecz_bez_nowej_prognozy(klient, api):
    tenis_api.main()
    api["mecze"][265] += [fx(1, DZIS, 1, 12, status="Set 1"), fx(2, DZIS, 1, 12, godzina="00:00")]
    assert [m["prognoza"] for m in klient.get("/tenis/mecze").json()] == [None, None]


def test_reczny_wpis_w_odwrotnej_kolejnosci_to_ten_sam_mecz(klient):
    d, start = Dziennik(), backend.datetime.now(backend.STREFA) + timedelta(hours=5)
    d.zapisz("tenis", "reczny:x", start, "B", "A", 0.4, None, 0.6)
    wpis, nowy = d.zapisz("tenis", "5", start, "A", "B", 0.6, None, 0.4)
    assert not nowy and wpis["zewn_id"] == "reczny:x"


def test_zly_klucz_i_brak_klucza_w_komunikatach(klient, api, monkeypatch):
    api["blad"] = {"param": None, "msg": "Wrong login credentials", "cod": 1004}
    with pytest.raises(pob.StopApi, match="odrzuciło klucz"):
        backend.sprawdz_klucz_tenis()
    monkeypatch.setattr(pob.requests, "post", lambda *a, **k: (_ for _ in ()).throw(pob.requests.ConnectionError("tajny-klucz-1")))
    with pytest.raises(pob.StopApi) as e:
        backend.sprawdz_klucz_tenis()
    assert "tajny" not in str(e.value)


def test_aktualizacja_w_tle_i_strona(app, api, monkeypatch):
    import analiza_model
    monkeypatch.setattr(analiza_model, "main", lambda: None)
    jutro = DZIS + timedelta(days=1)
    api["mecze"][265].append(fx(1, jutro, 1, 12))
    aktualizacja.main()
    assert "Tenis: gotowe" in aktualizacja.stan()["komunikat"]
    assert [w["zewn_id"] for w in Dziennik().lista("tenis")] == ["1"]
    strona(app, "🎾 Tenis")
    app.radio[0].set_value("Mecze dnia").run()
    app.date_input[0].set_value(jutro).run()
    klik(app, "Pokaż mecze")
    assert app.dataframe[0].value["Dziennik"].tolist() == ["✅"]
    app.radio[0].set_value("Ocena modelu").run()
    assert not app.exception and app.dataframe[0].value["Cykl"].tolist() == ["ATP", "WTA"]
    klik(strona(app, "⚙️ Ustawienia"), "Sprawdź klucz")
    assert "ATP" in app.success[0].value
