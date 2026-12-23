"""Pobieranie meczów i statystyk z API-Football: python pobieranie_danych.py

Można uruchamiać codziennie i przerwać w dowolnej chwili. Najpierw aktualizuje
wyniki, potem uzupełnia brakujące statystyki od najnowszych meczów. Gdy skończy
się dzienny limit zapytań, następne uruchomienie dokończy resztę.
"""
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import requests

from cechy import DB_NAME, przygotuj_dane
from ustawienia import klucz as klucz_api

API_HOST = "v3.football.api-sports.io"
ZAKONCZONE = {"FT", "AET", "PEN"}
PRZERWA_S = 1
PROBY = 3
# API potrafi dodać statystyki z opóźnieniem; po tylu dniach przestajemy pytać.
DNI_NA_STATYSTYKI = 7

# Liga: pierwszy pobierany sezon. Kolejne sezony dochodzą same.
LIGI_KLUBOWE = {
    39: 2023,   # Premier League
    140: 2023,  # La Liga
    61: 2023,   # Ligue 1
    135: 2023,  # Serie A
    94: 2023,   # Primeira Liga (Portugalia)
    78: 2023,   # Bundesliga
    106: 2023,  # Ekstraklasa
    2: 2023,    # Liga Mistrzów
    3: 2023,    # Liga Europy
    848: 2023,  # Liga Konferencji
    96: 2023,   # Puchar Portugalii (wcześniej błędnie: kwalifikacje Euro)
}
# Turnieje nie są co roku, więc znane sezony wypisujemy; od 2027 pytamy o każdy rok.
REPREZENTACJE = {
    1: [2022, 2026],                # Mistrzostwa Świata
    4: [2020, 2024],                # Euro
    5: [2023, 2025, 2026],          # Liga Narodów UEFA
    10: [2023, 2024, 2025, 2026],   # Mecze towarzyskie
    32: [2025, 2026],               # Kwalifikacje MŚ (Europa)
    38: [2023, 2024, 2025, 2026],   # Euro U21
    850: [2023, 2024, 2025, 2026],  # Kwalifikacje Euro U21
}
LIGI = LIGI_KLUBOWE.keys() | REPREZENTACJE.keys()
MIESIAC_NOWEGO_SEZONU = 7
# Ponowne uruchomienie tego samego dnia nie pyta znów o te same terminarze.
GODZINY_WAZNOSCI = 6
# Tyle zapytań dziennie zostawiamy na mecze dnia, kursy i rozliczanie dziennika.
REZERWA_ZAPYTAN = 20
_limit = {}
_przed_zapytaniem = None  # ustawia aktualizacja.py, żeby można było przerwać pobieranie

STATYSTYKI = ["Shots on Goal", "Total Shots", "Ball Possession", "Total passes",
              "Fouls", "Corner Kicks", "expected_goals"]


class BladApi(Exception):
    """API odrzuciło to zapytanie (np. sezon poza planem)."""


class StopApi(BladApi):
    """Dalsze zapytania nie mają sensu: limit dzienny albo zły klucz."""


def zapytaj(sciezka, params, klucz, czekaj=True, rezerwa=True, pelna=False):
    """Zwraca listę wyników. API zgłasza błędy także w odpowiedziach ze statusem 200.

    czekaj=False: jedna próba bez przerw, dla aplikacji, w której ktoś czeka na odpowiedź.
    rezerwa=False: wolno zużyć zapytania odłożone na mecze dnia.
    pelna=True: cała odpowiedź, razem z liczbą stron.
    """
    if czekaj and _przed_zapytaniem:
        _przed_zapytaniem()
    if czekaj and rezerwa and _limit and time.monotonic() - _limit["kiedy"] < 600 and _limit["zostalo"] <= REZERWA_ZAPYTAN:
        raise StopApi(f"Dzienny limit prawie wyczerpany. Ostatnie {_limit['zostalo']} zapytań zostaje na mecze dnia.")
    for _ in range(PROBY if czekaj else 1):
        if czekaj:
            time.sleep(PRZERWA_S)
        try:
            r = requests.get(f"https://{API_HOST}/{sciezka}", params=params, timeout=30,
                             headers={"x-rapidapi-host": API_HOST, "x-rapidapi-key": klucz})
        except requests.RequestException as e:
            if not czekaj:
                raise StopApi(f"Problem z połączeniem ({type(e).__name__}).")
            print(f"Problem z połączeniem ({type(e).__name__}), ponawiam...")
            time.sleep(5)
            continue
        if r.status_code in (401, 403):
            raise StopApi(f"API odrzuciło klucz (HTTP {r.status_code}).")
        if not czekaj and (r.status_code == 429 or r.status_code >= 500):
            raise StopApi(f"API chwilowo niedostępne lub limit zapytań (HTTP {r.status_code}).")
        if r.status_code == 429:
            print("Limit zapytań na minutę, czekam 60 sekund...")
            time.sleep(60)
            continue
        if r.status_code >= 500:
            time.sleep(5)
            continue
        if r.status_code != 200:
            raise BladApi(f"HTTP {r.status_code}")

        zostalo = r.headers.get("x-ratelimit-requests-remaining", "")
        if zostalo.isdigit():
            _limit.update(zostalo=int(zostalo), kiedy=time.monotonic())
        dane = r.json()
        bledy = dane.get("errors")
        if not bledy:
            return dane if pelna else dane.get("response", [])
        if isinstance(bledy, dict):
            if "rateLimit" in bledy and czekaj:
                print("Limit zapytań na minutę, czekam 60 sekund...")
                time.sleep(60)
                continue
            if {"requests", "token", "access", "rateLimit"} & bledy.keys():
                raise StopApi(str(bledy))
        raise BladApi(str(bledy))
    raise StopApi(f"Brak poprawnej odpowiedzi po {PROBY} próbach.")


def setup_database(conn):
    """Tworzy tabele i dodaje nową kolumnę w starszej bazie. Nie usuwa danych."""
    conn.execute("""
    CREATE TABLE IF NOT EXISTS matches (
        match_id INTEGER PRIMARY KEY, league_id INTEGER, season INTEGER, match_date TEXT,
        home_team_id INTEGER, away_team_id INTEGER, home_goals INTEGER, away_goals INTEGER
    )""")
    conn.execute("""
    CREATE TABLE IF NOT EXISTS match_stats (
        stat_id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER, team_id INTEGER,
        shots_on_goal INTEGER, shots_total INTEGER, possession INTEGER, passes INTEGER,
        fouls INTEGER, corners INTEGER, expected_goals REAL,
        FOREIGN KEY(match_id) REFERENCES matches(match_id)
    )""")
    conn.execute("CREATE TABLE IF NOT EXISTS teams (team_id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
    conn.execute("""CREATE TABLE IF NOT EXISTS fetched_seasons (
        league_id INTEGER, season INTEGER, fetched_at TEXT NOT NULL, PRIMARY KEY (league_id, season))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_stats_match ON match_stats(match_id)")
    kolumny = {w[1] for w in conn.execute("PRAGMA table_info(matches)")}
    if "stats_unavailable" not in kolumny:
        # 1 = API nie ma statystyk tego meczu, nie pytaj ponownie
        conn.execute("ALTER TABLE matches ADD COLUMN stats_unavailable INTEGER NOT NULL DEFAULT 0")
    conn.commit()


def find_stat(stats_list, stat_name):
    """Wartość statystyki albo None, gdy jej brakuje (brak danych to nie zero)."""
    for stat in stats_list or []:
        if stat["type"] == stat_name:
            wartosc = stat["value"]
            if wartosc is None or wartosc == "":
                return None
            try:
                liczba = float(str(wartosc).replace("%", ""))
            except ValueError:
                return None
            return liczba if stat_name == "expected_goals" else int(liczba)
    return None


def zapisz_mecze(conn, league_id, season, mecze):
    """Zapisuje zakończone mecze, a w już zapisanych poprawia datę i wynik."""
    ile = 0
    for m in mecze:
        gole = m["goals"]
        if m["fixture"]["status"]["short"] not in ZAKONCZONE or None in (gole["home"], gole["away"]):
            continue
        conn.execute("""
        INSERT INTO matches (match_id, league_id, season, match_date,
                             home_team_id, away_team_id, home_goals, away_goals)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(match_id) DO UPDATE SET
            match_date = excluded.match_date,
            home_goals = excluded.home_goals, away_goals = excluded.away_goals
        """, (m["fixture"]["id"], league_id, season, m["fixture"]["date"],
              m["teams"]["home"]["id"], m["teams"]["away"]["id"], gole["home"], gole["away"]))
        for druzyna in m["teams"].values():
            if druzyna.get("name"):
                conn.execute("INSERT INTO teams VALUES (?, ?) ON CONFLICT(team_id) DO UPDATE SET name = excluded.name",
                             (druzyna["id"], druzyna["name"]))
        ile += 1
    conn.commit()
    return ile


def zapisz_statystyki(conn, match_id, match_date, odpowiedz, teraz=None):
    """Podmienia statystyki meczu. Zwraca False, gdy API nie ma ich dla obu drużyn."""
    wiersze = []
    for druzyna in odpowiedz:
        wartosci = [find_stat(druzyna["statistics"], s) for s in STATYSTYKI]
        if any(v is not None for v in wartosci):
            wiersze.append((match_id, druzyna["team"]["id"], *wartosci))

    if len(wiersze) < 2:
        teraz = teraz or datetime.now(timezone.utc)
        if teraz - datetime.fromisoformat(match_date) > timedelta(days=DNI_NA_STATYSTYKI):
            conn.execute("UPDATE matches SET stats_unavailable = 1 WHERE match_id = ?", (match_id,))
            conn.commit()
        return False

    conn.execute("DELETE FROM match_stats WHERE match_id = ?", (match_id,))
    conn.executemany("""
    INSERT INTO match_stats (match_id, team_id, shots_on_goal, shots_total, possession,
                             passes, fouls, corners, expected_goals)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", wiersze)
    conn.commit()
    return True


def koniec_sezonu(liga, sezon):
    """Od tej daty terminarz sezonu już się nie zmieni."""
    if liga in LIGI_KLUBOWE:
        return datetime(sezon + 1, MIESIAC_NOWEGO_SEZONU, 1, tzinfo=timezone.utc)
    return datetime(sezon + 2, 1, 1, tzinfo=timezone.utc)  # eliminacje bywają rozciągnięte na dwa lata


def sezony_do_pobrania(conn, teraz):
    """Najnowsze sezony najpierw. Pomija zakończone i już pobrane oraz pobrane przed chwilą."""
    biezacy = teraz.year if teraz.month >= MIESIAC_NOWEGO_SEZONU else teraz.year - 1
    pary = [(liga, s) for liga, od in LIGI_KLUBOWE.items() for s in range(od, biezacy + 1)]
    pary += [(liga, s) for liga, znane in REPREZENTACJE.items()
             for s in [*znane, *range(2027, teraz.year + 1)]]

    w_bazie = set(conn.execute("SELECT DISTINCT league_id, season FROM matches"))
    pobrane = {(liga, s): datetime.fromisoformat(kiedy)
               for liga, s, kiedy in conn.execute("SELECT league_id, season, fetched_at FROM fetched_seasons")}

    def potrzebny(para):
        koniec = koniec_sezonu(*para)
        if para in pobrane:
            return pobrane[para] < koniec and teraz - pobrane[para] > timedelta(hours=GODZINY_WAZNOSCI)
        # Starsza baza nie ma zapisanych dat: dawne sezony są w niej kompletne.
        return para not in w_bazie or teraz < koniec + timedelta(days=365)
    return sorted(filter(potrzebny, pary), key=lambda p: -p[1])


def aktualizuj_mecze(conn, klucz):
    teraz = datetime.now(timezone.utc)
    for liga, sezon in sezony_do_pobrania(conn, teraz):
        try:
            mecze = zapytaj("fixtures", {"league": liga, "season": sezon}, klucz)
        except StopApi:
            raise
        except BladApi as e:
            print(f"Liga {liga}, sezon {sezon}: pominięto ({e})")
            continue
        nazwa = mecze[0]["league"]["name"] if mecze else "brak meczów"
        print(f"Liga {liga} ({nazwa}), sezon {sezon}: zakończone mecze: "
              f"{zapisz_mecze(conn, liga, sezon, mecze)}")
        conn.execute("INSERT OR REPLACE INTO fetched_seasons VALUES (?, ?, ?)", (liga, sezon, teraz.isoformat()))
        conn.commit()


def uzupelnij_statystyki(conn, klucz):
    braki = conn.execute("""
    SELECT match_id, match_date FROM matches m
    WHERE stats_unavailable = 0
      AND NOT EXISTS (SELECT 1 FROM match_stats s WHERE s.match_id = m.match_id)
    ORDER BY match_date DESC""").fetchall()
    print(f"\nMecze bez statystyk do sprawdzenia: {len(braki)}")
    for i, (match_id, data) in enumerate(braki, 1):
        try:
            odpowiedz = zapytaj("fixtures/statistics", {"fixture": match_id}, klucz)
        except StopApi:
            raise
        except BladApi as e:
            print(f"[{i}/{len(braki)}] mecz {match_id}: pominięto ({e})")
            continue
        jest = zapisz_statystyki(conn, match_id, data, odpowiedz)
        print(f"[{i}/{len(braki)}] mecz {match_id}: {'zapisano' if jest else 'brak statystyk w API'}")


def main(przed_zapytaniem=None):
    global _przed_zapytaniem
    _przed_zapytaniem = przed_zapytaniem
    klucz = klucz_api("FOOTBALL_API_KEY")
    if not klucz:
        raise SystemExit("BŁĄD: Brak klucza FOOTBALL_API_KEY w pliku .env")
    przygotuj_dane()
    conn = sqlite3.connect(DB_NAME)
    try:
        setup_database(conn)
        aktualizuj_mecze(conn, klucz)
        uzupelnij_statystyki(conn, klucz)
    except StopApi as e:
        raise SystemExit(f"\nPrzerwano: {e}\nDotychczasowe dane są zapisane. "
                         "Uruchom skrypt ponownie, aby dokończyć.")
    finally:
        conn.close()
    print("\nGotowe. Teraz uruchom: python analiza_model.py")


if __name__ == "__main__":
    main()
