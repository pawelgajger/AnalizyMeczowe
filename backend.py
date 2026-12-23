"""Backend aplikacji (REST API): uvicorn backend:app

Dokumentacja i testowanie w przeglądarce: http://127.0.0.1:8000/docs
Backend nie ma logowania, więc uruchamiaj go tylko lokalnie.
"""
import os
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field

import cechy
import kursy as rynek
import pobieranie_danych as api_pilka
import tenis
import tenis_api
import wyszukiwarka
from dziennik import Dziennik
from ustawienia import klucz as klucz_api

STREFA = ZoneInfo(os.environ.get("STREFA_CZASOWA", "Europe/Warsaw"))
CACHE_KURSOW_S = 3600
MAKS_STRON_KURSOW = 3
CACHE_S = 600  # terminarz trzymamy 10 minut, żeby oszczędzać limit zapytań
NIEROZPOCZETE = {"NS", "TBD"}
ANULOWANE = {"CANC", "ABD", "AWD", "WO"}

app = FastAPI(title="Analizy meczowe", description="Prognozy piłki nożnej i tenisa z dziennikiem skuteczności.")
_blokada = threading.Lock()
_terminarz = {}
_szukane_w_api = {}
CACHE_NIEOBECNYCH_S = 7200
CACHE_SKLADOW_S = 300
_nieobecni = {}  # dzień: (czas pobrania, {(id meczu, id drużyny): [zawodnicy]})
_sklady = {}
_terminarz_tenis = {}
_kursy_tenis = {}  # dzień: (czas pobrania, {id meczu: kursy})
_kursy = {}  # (dzień, liga): (czas pobrania, {id meczu: kursy})
# aktualizacja.py działa w tle, więc może poczekać na limit minutowy
czekaj_na_limit = False


class BrakKonfiguracji(Exception):
    """Brakuje klucza API albo plików z danymi."""


@app.exception_handler(BrakKonfiguracji)
@app.exception_handler(FileNotFoundError)
def _brak(_, e):
    return JSONResponse(status_code=503, content={"detail": str(e)})


@app.exception_handler(api_pilka.BladApi)
def _blad_api(_, e):
    return JSONResponse(status_code=502, content={"detail": str(e) if str(e).startswith("API-Tennis") else f"API-Football: {e}"})


@app.exception_handler(ValueError)
def _zle_dane(_, e):
    return JSONResponse(status_code=422, content={"detail": str(e)})


# --- Dane i modele: wczytywane raz, a ponownie dopiero po zmianie plików ---

@lru_cache(maxsize=1)
def _historia(plik, zmieniono):
    return cechy.Historia.z_meczow(cechy.wczytaj_mecze(plik))


@lru_cache(maxsize=1)
def _model(plik, zmieniono):
    return cechy.wczytaj_model(plik)


@lru_cache(maxsize=1)
def _elo(zrodlo, stan):
    return tenis.Elo.z_meczow(tenis.wczytaj_najlepsze()[1])


@lru_cache(maxsize=1)
def _ocena_tenisa(zrodlo, stan):
    test, wynik = tenis.mecze_testowe(tenis.wczytaj_najlepsze()[1]), {}
    for tour, t in test.groupby("tour"):
        trafnosc, log_loss = tenis.miary(t["p"])
        wynik[tour] = {"mecze": len(t), "od": t["Date"].min().date().isoformat(), "trafnosc": float(trafnosc),
                       "zapowiadana": float(t["p"].clip(lower=1 - t["p"]).mean()), "log_loss": float(log_loss)}
    return wynik


def pilka():
    cechy.przygotuj_dane()
    for plik, rada in ((cechy.DB_NAME, "pobieranie_danych.py"), (cechy.MODEL_FILENAME, "analiza_model.py")):
        if not os.path.exists(plik):
            raise BrakKonfiguracji(f"Brak pliku {plik}. Uruchom: python {rada}")
    with _blokada:
        return (_model(cechy.MODEL_FILENAME, os.stat(cechy.MODEL_FILENAME).st_mtime_ns),
                _historia(cechy.DB_NAME, os.stat(cechy.DB_NAME).st_mtime_ns))


def stan_tenisa():
    """Źródło danych i znacznik, który zmienia się razem z nimi."""
    if tenis.zrodlo() == "api":
        return "api", tenis_api.PLIK.stat().st_mtime_ns
    stan = tuple(sorted((str(p), p.stat().st_mtime_ns) for p in Path(tenis.FOLDER).glob("**/*") if p.is_file()))
    return "pliki", stan


def elo():
    stan = stan_tenisa()
    with _blokada:
        return _elo(*stan)


def dziennik():
    return Dziennik()


def zapytaj_pilka(sciezka, params, **opcje):
    klucz = klucz_api("FOOTBALL_API_KEY")
    if not klucz:
        raise BrakKonfiguracji("Brak klucza API-Football. Dodaj go w Ustawieniach aplikacji "
                               "albo w pliku .env jako FOOTBALL_API_KEY.")
    return api_pilka.zapytaj(sciezka, params, klucz, czekaj=czekaj_na_limit, rezerwa=False, **opcje)


def terminarz(dzien):
    """Mecze z obserwowanych lig w danym dniu (jedno zapytanie na 10 minut)."""
    zapis = _terminarz.get(dzien)
    if zapis and time.monotonic() - zapis[0] < CACHE_S:
        return zapis[1]
    mecze = [m for m in zapytaj_pilka("fixtures", {"date": dzien.isoformat(), "timezone": str(STREFA)})
             if m["league"]["id"] in api_pilka.LIGI]
    _terminarz.clear()
    _terminarz[dzien] = (time.monotonic(), mecze)
    return mecze


def strony(sciezka, params, maks):
    """Kolejne strony odpowiedzi. Błąd pierwszej zgłasza, a przy następnych oddaje to, co już ma."""
    wynik, strona, stron = [], 1, 1
    while strona <= min(stron, maks):
        try:
            odp = zapytaj_pilka(sciezka, {**params, **({"page": strona} if strona > 1 else {})}, pelna=True)
        except api_pilka.StopApi:
            raise
        except api_pilka.BladApi:
            if strona == 1:
                raise
            break
        wynik += odp.get("response") or []
        stron = (odp.get("paging") or {}).get("total") or 1
        strona += 1
    return wynik


def pobierz_kursy(dzien):
    """Kursy nierozpoczętych meczów dnia: jedno zapytanie na ligę (czasem więcej), ważne godzinę."""
    for klucz in [k for k in _kursy if k[0] != dzien]:
        del _kursy[klucz]
    ligi = {(m["league"]["id"], m["league"].get("season")) for m in terminarz(dzien)
            if m["fixture"]["status"]["short"] in NIEROZPOCZETE}
    for liga, sezon in sorted(ligi):
        zapis = _kursy.get((dzien, liga))
        if zapis and time.monotonic() - zapis[0] < CACHE_KURSOW_S:
            continue
        try:
            odp = strony("odds", {"league": liga, "season": sezon, "date": dzien.isoformat(), "timezone": str(STREFA),
                                  "bet": rynek.ZAKLAD_1X2}, MAKS_STRON_KURSOW)
        except api_pilka.StopApi:
            raise
        except api_pilka.BladApi:
            odp = []  # np. liga bez kursów w planie; pozostałe mogą się udać
        _kursy[dzien, liga] = (time.monotonic(), dict(k for k in map(rynek.odczytaj, odp) if k[1]))


def kursy_meczu(dzien, m, wpis):
    """Kursy z dziennika, a przed meczem także świeżo pobrane. Tylko odczyt, bez zapytań."""
    if wpis and wpis["kurs_a"] and (wpis["kursy_zrodlo"] != "api" or m["fixture"]["status"]["short"] not in NIEROZPOCZETE):
        return {"dom": wpis["kurs_a"], "remis": wpis["kurs_remis"], "gosc": wpis["kurs_b"]}
    if m["fixture"]["status"]["short"] in NIEROZPOCZETE:
        k = _kursy.get((dzien, m["league"]["id"]), (0, {}))[1].get(m["fixture"]["id"])
        if k:
            return {p: k[p] for p in ("dom", "remis", "gosc")}
    if wpis and wpis["kurs_a"]:
        return {"dom": wpis["kurs_a"], "remis": wpis["kurs_remis"], "gosc": wpis["kurs_b"]}
    return None


def dzisiaj():
    return datetime.now(STREFA).date()


# --- Stan ---

@app.get("/stan", tags=["Stan"])
def stan():
    """Co jest skonfigurowane i jak świeże są dane."""
    wynik = {"klucz_pilka": bool(klucz_api("FOOTBALL_API_KEY")),
             "pilka": {"gotowa": False}, "tenis": {"gotowy": False}}
    try:
        _, historia = pilka()
        ostatni = max(historia.ostatni_mecz.values(), default=None)
        wynik["pilka"] = {"gotowa": True, "druzyny": len(historia.ostatni_mecz), "ostatni_mecz": ostatni}
    except Exception as e:
        wynik["pilka"]["powod"] = str(e)
    try:
        e = elo()
        wynik["tenis"] = {"gotowy": True, "gracze": len(e.ostatni_mecz),
                          "ostatni_mecz": max(e.ostatni_mecz.values(), default=None)}
    except Exception as e:
        wynik["tenis"]["powod"] = str(e)
    return wynik


# --- Piłka ---

def bez_nan(forma):
    return {k: None if v != v else round(float(v), 2) for k, v in forma.items()}


def prognoza_pilka(dom_id, gosc_id, dom, gosc):
    w = cechy.prognozuj(*pilka(), dom_id, gosc_id, dom, gosc)
    return {**w, "forma_dom": bez_nan(w["forma_dom"]), "forma_gosc": bez_nan(w["forma_gosc"]),
            "h2h": dict(zip(("mecze", "wygrane_dom", "remisy", "wygrane_gosc"), w["h2h"]))}


@lru_cache(maxsize=1)
def _druzyny(plik, zmieniono):
    return wyszukiwarka.wczytaj_druzyny(plik)


def druzyny_w_bazie():
    """(drużyny z nazwami, liczba drużyn bez nazwy)"""
    cechy.przygotuj_dane()
    if not os.path.exists(cechy.DB_NAME):
        raise BrakKonfiguracji(f"Brak pliku {cechy.DB_NAME}. Uruchom: python pobieranie_danych.py")
    with _blokada:
        return _druzyny(cechy.DB_NAME, os.stat(cechy.DB_NAME).st_mtime_ns)


@app.get("/pilka/druzyny", tags=["Piłka"])
def druzyny(szukaj: str = Query(min_length=2, max_length=50)):
    """Szuka w bazie (polskie znaki i literówki nie przeszkadzają), a gdy nic nie znajdzie, w API-Football."""
    znane, bez_nazwy = druzyny_w_bazie()
    wynik = wyszukiwarka.szukaj(znane, szukaj)
    fraza = wyszukiwarka.uprosc(szukaj)
    # Gdy baza zna wszystkie nazwy, drużyna spoza niej i tak nie dostałaby prognozy.
    if wynik or not bez_nazwy or len(fraza) < 3:
        return wynik
    if fraza not in _szukane_w_api:
        znalezione = zapytaj_pilka("teams", {"search": fraza})
        if len(_szukane_w_api) > 500:
            _szukane_w_api.clear()
        _szukane_w_api[fraza] = [(t["team"]["id"], t["team"]["name"], t["team"].get("country") or "") for t in znalezione]
    _, historia = pilka()
    wynik = [{"id": i, "nazwa": n, "liga": kraj, "mecze": None,
              "prognoza": historia.liczba_meczow(i) >= cechy.N_MATCHES_FORM} for i, n, kraj in _szukane_w_api[fraza]]
    return sorted(wynik, key=lambda d: not d["prognoza"])


def pobierz_nazwy(postep=lambda ulamek: None):
    """Uzupełnia w bazie nazwy drużyn. Przerwane (np. limitem) można później dokończyć."""
    klucz = klucz_api("FOOTBALL_API_KEY")
    if not klucz:
        raise BrakKonfiguracji("Najpierw dodaj klucz API-Football.")
    cechy.przygotuj_dane()
    pary = wyszukiwarka.zapytania_o_nazwy(cechy.DB_NAME)
    conn = sqlite3.connect(cechy.DB_NAME)
    try:
        api_pilka.setup_database(conn)
        for i, (liga, sezon) in enumerate(pary, 1):
            try:
                odpowiedz = api_pilka.zapytaj("teams", {"league": liga, "season": sezon}, klucz)
            except api_pilka.StopApi:
                raise
            except api_pilka.BladApi:
                odpowiedz = []  # np. sezon poza planem; pozostałe ligi mogą się udać
            conn.executemany("INSERT INTO teams VALUES (?, ?) ON CONFLICT(team_id) DO UPDATE SET name = excluded.name",
                             [(t["team"]["id"], t["team"]["name"]) for t in odpowiedz])
            conn.commit()
            postep(i / len(pary))
    finally:
        conn.close()
    znane, bez_nazwy = druzyny_w_bazie()
    return {"z_nazwa": len(znane), "bez_nazwy": bez_nazwy}


def sprawdz_klucz_pilka():
    """Plan i zużycie limitu; to zapytanie nie wlicza się do limitu API-Football."""
    s = zapytaj_pilka("status", {})
    if not isinstance(s, dict):
        raise api_pilka.BladApi("nieoczekiwana odpowiedź")
    return {"plan": s["subscription"]["plan"], "zuzyte": s["requests"]["current"], "limit": s["requests"]["limit_day"]}


def uwagi_o_lidze(liga):
    w = cechy.slabe_ligi().get(liga)
    if not w:
        return []
    return [f"Ostrożnie: w tej lidze model w teście nie był lepszy od średnich szans "
            f"(trafność {w['trafnosc'] * 100:.0f}% w {w['mecze']} meczach)."]


@app.get("/pilka/prognoza", tags=["Piłka"])
def pilka_prognoza(dom_id: int, gosc_id: int, dom: str = "Gospodarze", gosc: str = "Goście"):
    w = prognoza_pilka(dom_id, gosc_id, dom, gosc)
    # Ligę znamy tylko wtedy, gdy obie drużyny grają na co dzień w tej samej.
    ligi = {d["id"]: d["liga_id"] for d in druzyny_w_bazie()[0]}
    if dom_id in ligi and ligi[dom_id] == ligi.get(gosc_id):
        w["ostrzezenia"] = uwagi_o_lidze(ligi[dom_id]) + w["ostrzezenia"]
    return w


@app.get("/pilka/mecze", tags=["Piłka"])
def mecze_dnia(data: date | None = None):
    """Mecze dnia z prognozami. Po rozpoczęciu meczu widać tylko prognozę zapisaną wcześniej."""
    zapisane = {w["zewn_id"]: w for w in dziennik().lista("pilka", limit=-1)}
    wynik = []
    dzien = data or dzisiaj()
    for m in terminarz(dzien):
        dom, gosc, status = m["teams"]["home"], m["teams"]["away"], m["fixture"]["status"]["short"]
        wpis = {"id": m["fixture"]["id"], "start": m["fixture"]["date"], "status": status,
                "rozgrywki": m["league"]["name"], "dom": dom["name"], "gosc": gosc["name"],
                "gole_dom": m["goals"]["home"], "gole_gosc": m["goals"]["away"],
                "prognoza": None, "kursy": None, "rynek": None, "roznica": None, "nieobecni": None, "uwagi": [], "w_dzienniku": str(m["fixture"]["id"]) in zapisane}
        if wpis["w_dzienniku"]:
            z = zapisane[str(wpis["id"])]
            wpis["prognoza"] = {"dom": z["p_a"], "remis": z["p_remis"], "gosc": z["p_b"]}
        elif status in NIEROZPOCZETE:
            try:
                p = prognoza_pilka(dom["id"], gosc["id"], dom["name"], gosc["name"])
                wpis["prognoza"] = {k: p[k] for k in ("dom", "remis", "gosc")}
                wpis["uwagi"] = uwagi_o_lidze(m["league"]["id"]) + p["ostrzezenia"]
            except cechy.ZaMaloDanych as e:
                wpis["uwagi"] = [str(e)]
        if dzien in _nieobecni:
            lista = _nieobecni[dzien][1]
            wpis["nieobecni"] = {"dom": lista.get((m["fixture"]["id"], dom["id"]), []),
                                 "gosc": lista.get((m["fixture"]["id"], gosc["id"]), [])}
        wpis["kursy"] = kursy_meczu(dzien, m, zapisane.get(str(m["fixture"]["id"])))
        if wpis["kursy"]:
            wpis["rynek"] = rynek.bez_marzy(wpis["kursy"])
            if wpis["prognoza"]:
                wpis["roznica"] = {k: wpis["prognoza"][k] - wpis["rynek"][k] for k in wpis["rynek"]}
        wynik.append(wpis)
    return sorted(wynik, key=lambda w: w["start"])


@app.post("/pilka/kursy", tags=["Piłka"])
def odswiez_kursy(data: date | None = None):
    """Pobiera kursy dnia i zapisuje je przy prognozach z dziennika. Potem widać je w /pilka/mecze."""
    dzien = data or dzisiaj()
    try:
        pobierz_kursy(dzien)
    finally:  # przy wyczerpanym limicie zapisujemy przynajmniej to, co już mamy
        zapisane = zapisz_kursy_w_dzienniku(dzien)
    return {"mecze_z_kursami": sum(len(k) for (d, _), (_, k) in _kursy.items() if d == dzien), "w_dzienniku": zapisane}


POWODY = {"Missing Fixture": "nie zagra", "Questionable": "niepewny"}


@app.post("/pilka/nieobecni", tags=["Piłka"])
def pobierz_nieobecnych(data: date | None = None):
    """Kontuzje i zawieszenia na dany dzień: zwykle jedno zapytanie na wszystkie ligi."""
    dzien = data or dzisiaj()
    zapis = _nieobecni.get(dzien)
    if not zapis or time.monotonic() - zapis[0] >= CACHE_NIEOBECNYCH_S:
        lista = {}
        for w in strony("injuries", {"date": dzien.isoformat(), "timezone": str(STREFA)}, 5):
            z = w["player"]
            # Słownik po numerze zawodnika: API potrafi powtórzyć ten sam wpis.
            lista.setdefault((w["fixture"]["id"], w["team"]["id"]), {})[z.get("id") or z.get("name")] = {
                "zawodnik": z.get("name") or "?", "status": POWODY.get(z.get("type"), z.get("type") or "?"),
                "powod": z.get("reason") or ""}
        _nieobecni.clear()
        _nieobecni[dzien] = (time.monotonic(), {k: list(v.values()) for k, v in lista.items()})
    return {"zawodnicy": sum(map(len, _nieobecni[dzien][1].values()))}


@app.get("/pilka/sklady", tags=["Piłka"])
def sklady(mecz_id: int):
    """Oficjalne składy; pojawiają się dopiero krótko przed meczem."""
    zapis = _sklady.get(mecz_id)
    if zapis and time.monotonic() - zapis[0] < CACHE_SKLADOW_S:
        return zapis[1]
    zawodnicy = lambda lista: [{"nr": z["player"].get("number"), "zawodnik": z["player"].get("name") or "?",
                                "pozycja": z["player"].get("pos") or ""} for z in lista or []]
    wynik = [{"druzyna": d["team"]["name"], "ustawienie": d.get("formation"), "sklad": zawodnicy(d.get("startXI")),
              "rezerwa": zawodnicy(d.get("substitutes"))}
             for d in zapytaj_pilka("fixtures/lineups", {"fixture": mecz_id})]
    if wynik:
        _sklady[mecz_id] = (time.monotonic(), wynik)
    return wynik


def zapisz_kursy_w_dzienniku(dzien):
    d, ile = dziennik(), 0
    wpisy = {w["zewn_id"]: w for w in d.lista("pilka", limit=-1) if w["wynik"] is None}
    for (kiedy, _), (_, mecze) in list(_kursy.items()):
        for numer, k in mecze.items() if kiedy == dzien else ():
            wpis = wpisy.get(str(numer))
            if not wpis:
                continue
            try:
                ile += d.ustaw_kursy(wpis["id"], k["dom"], k["gosc"], k["remis"], zrodlo="api")["kursy_zrodlo"] == "api"
            except ValueError:
                pass  # mecz już się zaczął: zostają ostatnie kursy sprzed meczu
    return ile


# --- Tenis ---

@app.get("/tenis/gracze", tags=["Tenis"])
def gracze(tour: Literal["ATP", "WTA"], szukaj: str = Query(min_length=2, max_length=50)):
    return sorted(g for t, g in elo().ostatni_mecz if t == tour and szukaj.lower() in g.lower())[:20]


def prognoza_tenis(tour, nawierzchnia, a, b):
    w = tenis.prognozuj(elo(), tour, nawierzchnia, a, b)
    return {**w, "h2h": {"a": w["h2h"][0], "b": w["h2h"][1]}}


@app.get("/tenis/prognoza", tags=["Tenis"])
def tenis_prognoza(tour: Literal["ATP", "WTA"], nawierzchnia: str, a: str, b: str):
    return prognoza_tenis(tour, nawierzchnia, a, b)


def zapytaj_tenis(metoda, **params):
    return tenis_api.zapytaj(metoda, klucz_tenis(), czekaj_na_limit, **params)


def klucz_tenis():
    klucz = klucz_api("TENNIS_API_KEY")
    if not klucz:
        raise BrakKonfiguracji("Brak klucza API-Tennis. Dodaj go w Ustawieniach aplikacji "
                               "albo w pliku .env jako TENNIS_API_KEY.")
    return klucz


def sprawdz_klucz_tenis():
    typy = {str(t.get("event_type_key")) for t in zapytaj_tenis("get_events")}
    return [tour for tour, numer in tenis_api.TYPY.items() if str(numer) in typy]


def terminarz_tenis(dzien):
    """[(tour, mecz)] z jednego dnia: jedno zapytanie na cykl, ważne 10 minut."""
    zapis = _terminarz_tenis.get(dzien)
    if zapis and time.monotonic() - zapis[0] < CACHE_S:
        return zapis[1]
    mecze = [(tour, m) for tour, numer in tenis_api.TYPY.items()
             for m in zapytaj_tenis("get_fixtures", date_start=dzien.isoformat(), date_stop=dzien.isoformat(),
                                    event_type_key=numer, timezone=str(STREFA))]
    with tenis_api.baza() as c:
        tenis_api.uzupelnij_nawierzchnie(c, sorted({(str(m["tournament_key"]), str(m.get("tournament_season") or ""))
                                                    for _, m in mecze}), klucz_tenis(), dzisiaj())
    _terminarz_tenis.clear()
    _terminarz_tenis[dzien] = (time.monotonic(), mecze)
    return mecze


def start_tenis(m):
    try:
        return datetime.fromisoformat(f"{m['event_date']}T{m['event_time']}").replace(tzinfo=STREFA)
    except (KeyError, ValueError):
        return None  # godzina jeszcze nieustalona


@app.get("/tenis/mecze", tags=["Tenis"])
def mecze_dnia_tenis(data: date | None = None):
    """Mecze ATP i WTA z prognozami. Po rozpoczęciu widać tylko prognozę zapisaną wcześniej."""
    klucz_tenis()
    dzien = data or dzisiaj()
    if tenis.zrodlo() != "api":  # nazwiska w plikach są zapisane inaczej niż w API
        raise BrakKonfiguracji("Najpierw pobierz historię tenisa: Ustawienia, „Aktualizuj dane i model”.")
    terminarz_ = terminarz_tenis(dzien)
    e, etykiety = elo(), tenis_api.nazwy()
    with tenis_api.baza() as c:
        nawierzchnie = {w["id"]: w["nawierzchnia"] for w in c.execute("SELECT * FROM turnieje")}
    znane = {(k[0], k[1]) for k in e.mecze if k[1]}
    zapisane = {w["zewn_id"]: w for w in dziennik().lista("tenis", limit=-1)}
    teraz, wynik = datetime.now(STREFA), []
    for tour, m in terminarz_:
        numer, start = str(m["event_key"]), start_tenis(m)
        a = etykiety.get((tour, str(m["first_player_key"])), m["event_first_player"])
        b = etykiety.get((tour, str(m["second_player_key"])), m["event_second_player"])
        naw, zapis = nawierzchnie.get(str(m["tournament_key"])), zapisane.get(numer)
        przed = not tenis_api.status(m) and not m.get("event_winner") and (start is None or start > teraz)
        wpis = {"id": numer, "start": start.isoformat() if start else None, "tour": tour, "turniej": m["tournament_name"],
                "nawierzchnia": naw, "a": a, "b": b, "status": m.get("event_status") or "",
                "wynik": m.get("event_final_result") if tenis_api.status(m) else None, "przed_meczem": przed,
                "prognoza": None, "kursy": None, "rynek": None, "roznica": None, "uwagi": [], "w_dzienniku": bool(zapis)}
        if zapis:
            wpis["prognoza"] = {"a": zapis["p_a"], "b": zapis["p_b"]}
        elif przed:
            try:
                p = tenis.prognozuj(e, tour, naw if (tour, naw) in znane else None, a, b)
                wpis["prognoza"] = {"a": p["a"], "b": p["b"]}
                wpis["uwagi"] = p["ostrzezenia"] + ([] if naw else ["Nieznana nawierzchnia, liczy się tylko siła ogólna."])
            except ValueError as blad:
                wpis["uwagi"] = [str(blad)]
        if przed and start is None:
            wpis["uwagi"].append("Brak godziny rozpoczęcia, więc prognozy jeszcze nie można zapisać.")
        swieze = _kursy_tenis.get(dzien, (0, {}))[1].get(numer) if przed else None
        z_dziennika = {"a": zapis["kurs_a"], "b": zapis["kurs_b"]} if zapis and zapis["kurs_a"] else None
        reczne = z_dziennika and zapis["kursy_zrodlo"] != "api"
        wpis["kursy"] = z_dziennika if reczne else swieze or z_dziennika
        if wpis["kursy"]:
            wpis["rynek"] = rynek.bez_marzy(wpis["kursy"])
            if wpis["prognoza"]:
                wpis["roznica"] = {k: wpis["prognoza"][k] - wpis["rynek"][k] for k in ("a", "b")}
        wynik.append(wpis)
    return sorted(wynik, key=lambda w: (w["start"] is None, w["start"] or "", w["turniej"]))


@app.post("/tenis/kursy", tags=["Tenis"])
def odswiez_kursy_tenis(data: date | None = None):
    """Kursy dnia (jedno zapytanie na cykl, ważne godzinę); zapisuje je też przy prognozach z dziennika."""
    dzien = data or dzisiaj()
    zapis = _kursy_tenis.get(dzien)
    if not zapis or time.monotonic() - zapis[0] >= CACHE_KURSOW_S:
        znalezione = {}
        for numer in tenis_api.TYPY.values():
            odp = zapytaj_tenis("get_odds", date_start=dzien.isoformat(), date_stop=dzien.isoformat(), event_type_key=numer)
            for mecz, rynki in odp.items() if isinstance(odp, dict) else ():
                k = rynek.odczytaj_tenis(rynki)
                if k:
                    znalezione[str(mecz)] = k
        _kursy_tenis.clear()
        _kursy_tenis[dzien] = (time.monotonic(), znalezione)
    kursy, d, ile = _kursy_tenis[dzien][1], dziennik(), 0
    for w in d.lista("tenis", limit=-1):
        k = kursy.get(w["zewn_id"])
        if k and w["wynik"] is None:
            try:
                ile += d.ustaw_kursy(w["id"], k["a"], k["b"], zrodlo="api")["kursy_zrodlo"] == "api"
            except ValueError:
                pass  # mecz już się zaczął: zostają ostatnie kursy sprzed meczu
    return {"mecze_z_kursami": len(kursy), "w_dzienniku": ile}


@app.get("/tenis/ocena", tags=["Tenis"])
def ocena_tenisa():
    """Skuteczność na najnowszych 20% meczów, liczona tylko z wcześniejszych wyników."""
    return _ocena_tenisa(*stan_tenisa())


# --- Dziennik ---

class NowyTenis(BaseModel):
    tour: Literal["ATP", "WTA"]
    nawierzchnia: str
    a: str
    b: str
    start: AwareDatetime = Field(description="Ze strefą, np. 2027-01-20T10:00:00+01:00")
    rozgrywki: str | None = None


class NowaPilka(BaseModel):
    dom_id: int
    gosc_id: int
    dom: str
    gosc: str
    start: AwareDatetime = Field(description="Ze strefą, np. 2027-01-20T20:45:00+01:00")
    rozgrywki: str | None = None


class Wynik(BaseModel):
    wynik: Literal["a", "remis", "b", "anulowany"] = Field(description="a = gospodarz / pierwszy gracz")


class Kursy(BaseModel):
    a: float = Field(gt=1)
    b: float = Field(gt=1)
    remis: float | None = Field(default=None, gt=1)


@app.get("/dziennik", tags=["Dziennik"])
def dziennik_lista(sport: Literal["pilka", "tenis"] | None = None, limit: int = Query(100, ge=1, le=1000)):
    return dziennik().lista(sport, limit)


@app.get("/dziennik/podsumowanie", tags=["Dziennik"])
def dziennik_podsumowanie():
    """Rzeczywista skuteczność zapisanych prognoz."""
    return [dziennik().podsumowanie(s) for s in ("pilka", "tenis")]


@app.get("/dziennik/szczegoly", tags=["Dziennik"])
def dziennik_szczegoly(sport: Literal["pilka", "tenis"] = "pilka"):
    """Skuteczność w czasie i w podziale na rozgrywki."""
    d = dziennik()
    return {"przebieg": d.przebieg(sport), "rozgrywki": d.wedlug_rozgrywek(sport)}


@app.post("/dziennik/pilka/dzien", tags=["Dziennik"])
def zapisz_dzien(data: date | None = None):
    """Zapisuje prognozy i kursy nierozpoczętych meczów dnia. Można powtarzać, żeby odświeżyć kursy."""
    d, nowe, pominiete = dziennik(), 0, 0
    for m in mecze_dnia(data):
        if m["w_dzienniku"]:
            continue
        if not m["prognoza"]:
            pominiete += 1
            continue
        p = m["prognoza"]
        try:
            _, nowy = d.zapisz("pilka", m["id"], datetime.fromisoformat(m["start"]), m["dom"], m["gosc"],
                               p["dom"], p["remis"], p["gosc"], m["rozgrywki"])
            nowe += nowy
        except ValueError:  # zaczął się, a terminarz jest sprzed kilku minut
            pominiete += 1
    kursy, blad = 0, None
    try:
        kursy = odswiez_kursy(data)["w_dzienniku"]
    except api_pilka.BladApi as e:  # prognozy są już zapisane, więc brak kursów to tylko uwaga
        blad = str(e)
    return {"zapisane": nowe, "pominiete": pominiete, "z_kursami": kursy, "blad_kursow": blad}


@app.post("/dziennik/tenis/dzien", tags=["Dziennik"])
def zapisz_dzien_tenis(data: date | None = None):
    """Jak /dziennik/pilka/dzien, dla meczów ATP i WTA."""
    d, nowe, pominiete = dziennik(), 0, 0
    for m in mecze_dnia_tenis(data):
        if m["w_dzienniku"]:
            continue
        if not m["prognoza"] or not m["start"]:
            pominiete += 1
            continue
        try:
            nowe += d.zapisz("tenis", m["id"], datetime.fromisoformat(m["start"]), m["a"], m["b"], m["prognoza"]["a"],
                             None, m["prognoza"]["b"], f"{m['tour']} {m['turniej']}")[1]
        except ValueError:
            pominiete += 1
    kursy, blad = 0, None
    try:
        kursy = odswiez_kursy_tenis(data)["w_dzienniku"]
    except api_pilka.BladApi as e:
        blad = str(e)
    return {"zapisane": nowe, "pominiete": pominiete, "z_kursami": kursy, "blad_kursow": blad}


@app.post("/dziennik/tenis/rozlicz", tags=["Dziennik"])
def rozlicz_tenis():
    """Wyniki zapisanych meczów. Krecz i walkower nie liczą się do skuteczności, tak jak w nauce modelu."""
    d, dzis, ile = dziennik(), dzisiaj(), 0
    wpisy = [w for w in d.do_rozliczenia("tenis") if w["zewn_id"].isdigit()]
    tygodnie = set()
    for w in wpisy:
        start = datetime.fromisoformat(w["start"]).astimezone(STREFA).date()
        # Deszcz przesuwa mecze, także na następny tydzień.
        tygodnie |= {tenis_api.poniedzialek(start), tenis_api.poniedzialek(min(start + timedelta(days=3), dzis))}
    if wpisy:
        with tenis_api.baza() as c:
            for od in sorted(tygodnie):
                for tour in tenis_api.TYPY:
                    tenis_api.pobierz_tydzien(c, tour, od, klucz_tenis(), dzis, czekaj_na_limit)
            for w in wpisy:
                m = c.execute("SELECT * FROM mecze WHERE id = ?", (w["zewn_id"],)).fetchone()
                wynik = m and (m["wygral"] if m["status"] == "finished" else "anulowany")
                if wynik:
                    d.ustaw_wynik(w["id"], wynik)
                    ile += 1
    return {"rozliczone": ile, "nadal_oczekuja": len(wpisy) - ile}


@app.post("/dziennik/pilka", tags=["Dziennik"], status_code=201)
def zapisz_pilke(m: NowaPilka):
    """Ręczny wpis, gdy mecz nie pochodzi z terminarza API. Wynik podajesz sam."""
    p = prognoza_pilka(m.dom_id, m.gosc_id, m.dom, m.gosc)
    klucz = f"reczny:{m.start.astimezone(STREFA).date()}:{m.dom_id}:{m.gosc_id}"
    return dziennik().zapisz("pilka", klucz, m.start, m.dom, m.gosc, p["dom"], p["remis"], p["gosc"], m.rozgrywki)[0]


@app.post("/dziennik/tenis", tags=["Dziennik"], status_code=201)
def zapisz_tenis(m: NowyTenis):
    p = prognoza_tenis(m.tour, m.nawierzchnia, m.a, m.b)
    gracze_ = ":".join(sorted((m.a, m.b)))
    klucz = f"reczny:{m.tour}:{m.start.astimezone(STREFA).date()}:{gracze_}"
    return dziennik().zapisz("tenis", klucz, m.start, m.a, m.b, p["a"], None, p["b"], m.rozgrywki)[0]


def wynik_meczu(m):
    """Wynik po 90 minutach, tak jak w zakładach 1X2; None, gdy mecz trwa."""
    status = m["fixture"]["status"]["short"]
    if status in ANULOWANE:
        return "anulowany"
    if status not in api_pilka.ZAKONCZONE:
        return None
    gole = (m.get("score") or {}).get("fulltime") or {}
    if None in (gole.get("home"), gole.get("away")):
        if status != "FT":
            return None  # po dogrywce sam wynik końcowy nie mówi, co było po 90 minutach
        gole = m["goals"]
    if None in (gole["home"], gole["away"]):
        return None
    return "a" if gole["home"] > gole["away"] else "b" if gole["home"] < gole["away"] else "remis"


@app.post("/dziennik/pilka/rozlicz", tags=["Dziennik"])
def rozlicz():
    """Pobiera wyniki rozpoczętych meczów z API-Football. Ręczne wpisy pomija."""
    d = dziennik()
    wpisy = {w["zewn_id"]: w for w in d.do_rozliczenia("pilka") if w["zewn_id"].isdigit()}
    numery, ile = list(wpisy), 0
    for i in range(0, len(numery), 20):  # API przyjmuje najwyżej 20 meczów naraz
        for m in zapytaj_pilka("fixtures", {"ids": "-".join(numery[i:i + 20])}):
            wynik, wpis = wynik_meczu(m), wpisy.get(str(m["fixture"]["id"]))
            if wynik and wpis:
                d.ustaw_wynik(wpis["id"], wynik)
                ile += 1
    return {"rozliczone": ile, "nadal_oczekuja": len(wpisy) - ile}


@app.put("/dziennik/{wpis_id}/wynik", tags=["Dziennik"])
def wpisz_wynik(wpis_id: int, w: Wynik):
    try:
        return dziennik().ustaw_wynik(wpis_id, w.wynik)
    except KeyError:
        raise HTTPException(404, "Nie ma takiego wpisu.")


@app.put("/dziennik/{wpis_id}/kursy", tags=["Dziennik"])
def wpisz_kursy(wpis_id: int, k: Kursy):
    """Kursy sprzed meczu pozwalają porównać model z bukmacherem."""
    try:
        return dziennik().ustaw_kursy(wpis_id, k.a, k.b, k.remis)
    except KeyError:
        raise HTTPException(404, "Nie ma takiego wpisu.")
