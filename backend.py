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

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field

import cechy
import pobieranie_danych as api_pilka
import tenis
from dziennik import Dziennik

load_dotenv()
STREFA = ZoneInfo(os.environ.get("STREFA_CZASOWA", "Europe/Warsaw"))
CACHE_S = 600  # terminarz trzymamy 10 minut, żeby oszczędzać limit zapytań
NIEROZPOCZETE = {"NS", "TBD"}
ANULOWANE = {"CANC", "ABD", "AWD", "WO"}

app = FastAPI(title="Analizy meczowe", description="Prognozy piłki nożnej i tenisa z dziennikiem skuteczności.")
_blokada = threading.Lock()
_terminarz = {}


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


def zapytaj_pilka(sciezka, params):
    klucz = os.environ.get("FOOTBALL_API_KEY")
    if not klucz:
        raise BrakKonfiguracji("Brak klucza FOOTBALL_API_KEY w pliku .env")
    return api_pilka.zapytaj(sciezka, params, klucz, czekaj=False)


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


def dzisiaj():
    return datetime.now(STREFA).date()


# --- Stan ---

@app.get("/stan", tags=["Stan"])
def stan():
    """Co jest skonfigurowane i jak świeże są dane."""
    wynik = {"klucz_pilka": bool(os.environ.get("FOOTBALL_API_KEY")),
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


@app.get("/pilka/druzyny", tags=["Piłka"])
def druzyny(szukaj: str = Query(min_length=3, max_length=50)):
    """Najpierw szuka w bazie (bez zużywania limitu), potem w API-Football."""
    conn = sqlite3.connect(f"file:{cechy.DB_NAME}?mode=ro", uri=True)
    try:
        # Porównanie w Pythonie, bo lower() w SQLite nie zna polskich liter.
        lokalne = [(i, n) for i, n in conn.execute("SELECT team_id, name FROM teams ORDER BY name")
                   if szukaj.casefold() in n.casefold()][:20]
    except sqlite3.OperationalError:
        lokalne = []  # baza sprzed dodania tabeli teams
    finally:
        conn.close()
    if lokalne:
        return [{"id": i, "nazwa": n} for i, n in lokalne]
    return [{"id": t["team"]["id"], "nazwa": t["team"]["name"]} for t in zapytaj_pilka("teams", {"search": szukaj})]


@app.get("/pilka/prognoza", tags=["Piłka"])
def pilka_prognoza(dom_id: int, gosc_id: int, dom: str = "Gospodarze", gosc: str = "Goście"):
    return prognoza_pilka(dom_id, gosc_id, dom, gosc)


@app.get("/pilka/mecze", tags=["Piłka"])
def mecze_dnia(data: date | None = None):
    """Mecze dnia z prognozami. Po rozpoczęciu meczu widać tylko prognozę zapisaną wcześniej."""
    zapisane = {w["zewn_id"]: w for w in dziennik().lista("pilka", limit=-1)}
    wynik = []
    for m in terminarz(data or dzisiaj()):
        dom, gosc, status = m["teams"]["home"], m["teams"]["away"], m["fixture"]["status"]["short"]
        wpis = {"id": m["fixture"]["id"], "start": m["fixture"]["date"], "status": status,
                "rozgrywki": m["league"]["name"], "dom": dom["name"], "gosc": gosc["name"],
                "gole_dom": m["goals"]["home"], "gole_gosc": m["goals"]["away"],
                "prognoza": None, "uwagi": [], "w_dzienniku": str(m["fixture"]["id"]) in zapisane}
        if wpis["w_dzienniku"]:
            z = zapisane[str(wpis["id"])]
            wpis["prognoza"] = {"dom": z["p_a"], "remis": z["p_remis"], "gosc": z["p_b"]}
        elif status in NIEROZPOCZETE:
            try:
                p = prognoza_pilka(dom["id"], gosc["id"], dom["name"], gosc["name"])
                wpis["prognoza"] = {k: p[k] for k in ("dom", "remis", "gosc")}
                wpis["uwagi"] = p["ostrzezenia"]
            except cechy.ZaMaloDanych as e:
                wpis["uwagi"] = [str(e)]
        wynik.append(wpis)
    return sorted(wynik, key=lambda w: w["start"])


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


@app.post("/dziennik/pilka/dzien", tags=["Dziennik"])
def zapisz_dzien(data: date | None = None):
    """Zapisuje prognozy wszystkich nierozpoczętych meczów dnia. Można powtarzać."""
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
    return {"zapisane": nowe, "pominiete": pominiete}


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
