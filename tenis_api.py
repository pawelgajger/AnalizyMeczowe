"""Historia, terminarz i kursy tenisa z API-Tennis (api-tennis.com).

    python tenis_api.py    # pobiera brakującą historię do dane/tenis.db
"""
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import requests

from cechy import FOLDER
from pobieranie_danych import BladApi, StopApi
from ustawienia import klucz as klucz_api

URL = "https://api.api-tennis.com/tennis/"
PLIK = Path(FOLDER, "tenis.db")
TYPY = {"ATP": 265, "WTA": 266}  # single głównego cyklu, razem z Wielkimi Szlemami
TYGODNI_HISTORII = 156
MAKS_PUSTYCH_TYGODNI = 10  # przerwa zimowa trwa krócej, więc dalej plan nie ma już danych
KONCOWE = {"finished", "retired", "walk over", "cancelled"}
STREFA = "Europe/Warsaw"


def zapytaj(metoda, klucz, czekaj=False, **params):
    """POST zamiast GET, żeby klucz nie był częścią adresu i nie trafił do komunikatów."""
    proby = 3 if czekaj else 1
    for proba in range(proby):
        if proba:
            time.sleep(5)
        try:
            r = requests.post(URL, data={"method": metoda, "APIkey": klucz, **params}, timeout=60)
        except requests.RequestException as e:
            powod = f"problem z połączeniem ({type(e).__name__})"
            continue
        if r.status_code in (401, 403, 429):
            raise StopApi(f"API-Tennis: odmowa lub limit zapytań (HTTP {r.status_code}).")
        if r.status_code != 200:
            powod = f"HTTP {r.status_code}"
            continue
        try:
            d = r.json()
        except ValueError:
            powod = "nieczytelna odpowiedź"
            continue
        if str(d.get("success")) == "1":
            return d.get("result") or []
        bledy = [b for b in d.get("result") or [] if isinstance(b, dict)]
        opis = "; ".join(str(b.get("msg")) for b in bledy) or "nieznany błąd"
        if {str(b.get("cod")) for b in bledy} & {"1004", "1005"}:
            raise StopApi("API-Tennis odrzuciło klucz.")
        raise BladApi(f"API-Tennis: {opis}")
    raise StopApi(f"API-Tennis: {powod}.")


@contextmanager
def baza(plik=None):
    plik = Path(plik or PLIK)
    plik.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(plik, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        c.execute("""CREATE TABLE IF NOT EXISTS mecze (
            id TEXT PRIMARY KEY, tour TEXT, dzien TEXT, a_id TEXT, a TEXT, b_id TEXT, b TEXT,
            status TEXT, wygral TEXT, turniej_id TEXT, sezon TEXT)""")
        c.execute("CREATE TABLE IF NOT EXISTS tygodnie (tour TEXT, od TEXT, pobrano TEXT, ile INTEGER, PRIMARY KEY (tour, od))")
        c.execute("CREATE TABLE IF NOT EXISTS turnieje (id TEXT PRIMARY KEY, nawierzchnia TEXT, sprawdzono TEXT)")
        yield c
    finally:
        c.close()


def status(m):
    return (m.get("event_status") or "").strip().lower()


def poniedzialek(dzien):
    return dzien - timedelta(days=dzien.weekday())


def zamkniety(pobrano, od):
    """Tydzień pobrany co najmniej 2 dni po niedzieli już się nie zmieni."""
    return date.fromisoformat(pobrano) >= od + timedelta(days=9)


def pobierz_tydzien(c, tour, od, klucz, dzis, czekaj=False):
    """Zapisuje zakończone mecze tygodnia; zwraca ich liczbę. Zamkniętych tygodni nie pobiera."""
    w = c.execute("SELECT * FROM tygodnie WHERE tour = ? AND od = ?", (tour, od.isoformat())).fetchone()
    if w and zamkniety(w["pobrano"], od):
        return w["ile"]
    mecze = zapytaj("get_fixtures", klucz, czekaj, date_start=od.isoformat(), timezone=STREFA, event_type_key=TYPY[tour],
                    date_stop=min(od + timedelta(days=6), dzis).isoformat())
    gotowe = [m for m in mecze if status(m) in KONCOWE]
    with c:
        c.executemany("INSERT OR REPLACE INTO mecze VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            (str(m["event_key"]), tour, m["event_date"], str(m["first_player_key"]), m["event_first_player"],
             str(m["second_player_key"]), m["event_second_player"], status(m),
             {"First Player": "a", "Second Player": "b"}.get(m.get("event_winner")),
             str(m["tournament_key"]), str(m.get("tournament_season") or "")) for m in gotowe])
        c.execute("INSERT OR REPLACE INTO tygodnie VALUES (?, ?, ?, ?)", (tour, od.isoformat(), dzis.isoformat(), len(gotowe)))
    return len(gotowe)


def _nawierzchnia(tekst):
    tekst = (tekst or "").lower()
    return next((n.capitalize() for n in ("hard", "clay", "grass", "carpet") if n in tekst), None)


def uzupelnij_nawierzchnie(c, turnieje, klucz, dzis, czekaj=False, przed=lambda: None):
    """Jedno zapytanie na turniej; turnieje bez odpowiedzi sprawdzamy ponownie po 30 dniach."""
    znane = {w["id"] for w in c.execute("SELECT * FROM turnieje WHERE nawierzchnia IS NOT NULL OR sprawdzono > ?",
                                       ((dzis - timedelta(days=30)).isoformat(),))}
    for numer, sezon in turnieje:
        if numer in znane:
            continue
        przed()
        try:
            odp = zapytaj("get_draw", klucz, czekaj, tournament_key=numer, tournament_season=sezon)
        except StopApi:
            raise
        except BladApi:
            odp = {}
        opis = (odp.get("tournament") or {}).get("tournament_surface") if isinstance(odp, dict) else None
        with c:
            c.execute("INSERT OR REPLACE INTO turnieje VALUES (?, ?, ?)", (numer, _nawierzchnia(opis), dzis.isoformat()))
        znane.add(numer)


def ile_meczow():
    if not PLIK.exists():
        return 0
    with baza() as c:
        return c.execute("SELECT COUNT(*) FROM mecze WHERE status = 'finished'").fetchone()[0]


def nazwy():
    """{(tour, id gracza): nazwa}; przy dwóch graczach „A. Nowak” dopisuje numer."""
    with baza() as c:
        ostatnie = {(w["tour"], w["gracz"]): w["nazwa"] for w in c.execute("""
            SELECT tour, a_id AS gracz, a AS nazwa, dzien FROM mecze
            UNION ALL SELECT tour, b_id, b, dzien FROM mecze ORDER BY dzien""")}
    ile = {}
    for (tour, _), nazwa in ostatnie.items():
        ile[tour, nazwa] = ile.get((tour, nazwa), 0) + 1
    return {k: n if ile[k[0], n] == 1 else f"{n} (nr {k[1]})" for k, n in ostatnie.items()}


def wczytaj_mecze():
    """Ten sam układ co tenis.wczytaj_mecze. Krecze i walkowery pomijamy."""
    etykiety = nazwy()
    with baza() as c:
        wiersze = [dict(w) for w in c.execute("""
            SELECT m.*, t.nawierzchnia FROM mecze m LEFT JOIN turnieje t ON t.id = m.turniej_id
            WHERE status = 'finished' AND wygral IS NOT NULL ORDER BY dzien, m.id""")]
    if not wiersze:
        raise FileNotFoundError("Brak pobranej historii tenisa.")
    return pd.DataFrame([{
        "Date": pd.Timestamp(w["dzien"]), "Surface": w["nawierzchnia"], "tour": w["tour"],
        "Winner": etykiety[w["tour"], w["a_id" if w["wygral"] == "a" else "b_id"]],
        "Loser": etykiety[w["tour"], w["b_id" if w["wygral"] == "a" else "a_id"]],
        "WRank": float("nan"), "LRank": float("nan"), "AvgW": float("nan"), "AvgL": float("nan"),
    } for w in wiersze]).astype({"Surface": object}).replace({"Surface": {float("nan"): None}})


def main(przed_zapytaniem=None):
    """Od najnowszych tygodni wstecz, więc po przerwaniu brakuje tylko najstarszych."""
    przed = przed_zapytaniem or (lambda: None)
    klucz = klucz_api("TENNIS_API_KEY")
    if not klucz:
        raise SystemExit("Brak klucza TENNIS_API_KEY w pliku .env")
    dzis = datetime.now().date()
    try:
        with baza() as c:
            for tour in TYPY:
                puste = razem = 0
                for i in range(TYGODNI_HISTORII):
                    przed()
                    try:
                        n = pobierz_tydzien(c, tour, poniedzialek(dzis) - timedelta(weeks=i), klucz, dzis, czekaj=True)
                    except StopApi:
                        raise
                    except BladApi as e:
                        print(f"{tour}: koniec dostępnej historii ({e})")
                        break
                    razem += n
                    puste = 0 if n else puste + 1
                    if puste >= MAKS_PUSTYCH_TYGODNI:
                        break
                    if i % 10 == 9:
                        print(f"{tour}: {i + 1} tygodni, {razem} meczów")
                print(f"{tour}: razem {razem} meczów")
            turnieje = [tuple(w) for w in c.execute(
                "SELECT turniej_id, MAX(sezon) FROM mecze GROUP BY turniej_id ORDER BY MAX(dzien) DESC")]
            uzupelnij_nawierzchnie(c, turnieje, klucz, dzis, czekaj=True, przed=przed)
            bez = c.execute("SELECT COUNT(*) FROM turnieje WHERE nawierzchnia IS NULL").fetchone()[0]
            print(f"Turnieje: {len(turnieje)}, bez znanej nawierzchni: {bez}")
    except BladApi as e:
        raise SystemExit(f"Przerwano: {e} Pobrane dane są zapisane, następne uruchomienie dokończy.")


if __name__ == "__main__":
    main()
