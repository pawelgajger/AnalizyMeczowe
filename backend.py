"""Backend aplikacji (REST API): uvicorn backend:app

Dokumentacja i testowanie w przeglądarce: http://127.0.0.1:8000/docs
Backend nie ma logowania, więc uruchamiaj go tylko lokalnie.
"""
import os
import sqlite3
import threading
import time
from datetime import date, datetime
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
    return JSONResponse(status_code=502, content={"detail": f"API-Football: {e}"})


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
def _elo(folder, stan):
    return tenis.Elo.z_meczow(tenis.wczytaj_mecze(folder))


def pilka():
    cechy.przygotuj_dane()
    for plik, rada in ((cechy.DB_NAME, "pobieranie_danych.py"), (cechy.MODEL_FILENAME, "analiza_model.py")):
        if not os.path.exists(plik):
            raise BrakKonfiguracji(f"Brak pliku {plik}. Uruchom: python {rada}")
    with _blokada:
        return (_model(cechy.MODEL_FILENAME, os.stat(cechy.MODEL_FILENAME).st_mtime_ns),
                _historia(cechy.DB_NAME, os.stat(cechy.DB_NAME).st_mtime_ns))


def elo():
    stan = tuple(sorted((str(p), p.stat().st_mtime_ns) for p in Path(tenis.FOLDER).glob("**/*") if p.is_file()))
    with _blokada:
        return _elo(tenis.FOLDER, stan)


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
        znalezione, strona, stron = {}, 1, 1
        while strona <= min(stron, MAKS_STRON_KURSOW):
            params = {"league": liga, "season": sezon, "date": dzien.isoformat(), "timezone": str(STREFA),
                      "bet": rynek.ZAKLAD_1X2, **({"page": strona} if strona > 1 else {})}
            try:
                odp = zapytaj_pilka("odds", params, pelna=True)
            except api_pilka.StopApi:
                raise
            except api_pilka.BladApi:
                break  # np. liga bez kursów w planie; pozostałe mogą się udać
            znalezione.update(filter(lambda k: k[1], map(rynek.odczytaj, odp.get("response") or [])))
            stron = (odp.get("paging") or {}).get("total") or 1
            strona += 1
        _kursy[dzien, liga] = (time.monotonic(), znalezione)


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
                "prognoza": None, "kursy": None, "rynek": None, "roznica": None, "uwagi": [], "w_dzienniku": str(m["fixture"]["id"]) in zapisane}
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
