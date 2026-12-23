"""Wyszukiwanie drużyn w lokalnej bazie: bez polskich znaków, z literówkami, od najlepszych."""
import sqlite3
import unicodedata
from difflib import SequenceMatcher

from cechy import N_MATCHES_FORM

NAZWY_LIG = {
    39: "Premier League", 140: "La Liga", 61: "Ligue 1", 135: "Serie A", 94: "Primeira Liga", 78: "Bundesliga",
    106: "Ekstraklasa", 2: "Liga Mistrzów", 3: "Liga Europy", 848: "Liga Konferencji", 96: "Puchar Portugalii",
    1: "Reprezentacje", 4: "Reprezentacje", 5: "Reprezentacje", 10: "Reprezentacje", 32: "Reprezentacje",
    38: "Reprezentacje U21", 850: "Reprezentacje U21",
}
PODOBIENSTWO = 0.75
_LITERY = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i"})


def uprosc(tekst):
    """„Śląsk Wrocław” -> „slask wroclaw”"""
    tekst = unicodedata.normalize("NFKD", tekst.casefold().translate(_LITERY))
    tekst = "".join(z if z.isalnum() else " " for z in tekst if not unicodedata.combining(z))
    return " ".join(tekst.split())


def wczytaj_druzyny(plik):
    """(drużyny z nazwami, liczba drużyn bez nazwy). Tylko drużyny, które mają mecze w bazie."""
    conn = sqlite3.connect(f"file:{plik}?mode=ro", uri=True)
    try:
        ligi = {}
        for druzyna, liga, ile in conn.execute("""
            SELECT team_id, league_id, COUNT(*) FROM (
                SELECT home_team_id AS team_id, league_id FROM matches
                UNION ALL SELECT away_team_id, league_id FROM matches) GROUP BY 1, 2"""):
            ligi.setdefault(druzyna, {})[liga] = ile
        try:
            nazwy = dict(conn.execute("SELECT team_id, name FROM teams"))
        except sqlite3.OperationalError:
            nazwy = {}  # baza sprzed dodania tabeli teams
    finally:
        conn.close()
    wynik = [{"id": i, "nazwa": nazwy[i], "liga": NAZWY_LIG.get(max(l, key=l.get), ""), "liga_id": max(l, key=l.get), "mecze": sum(l.values()),
              "prognoza": sum(l.values()) >= N_MATCHES_FORM, "_szukana": uprosc(nazwy[i])}
             for i, l in ligi.items() if i in nazwy]
    return wynik, len(ligi) - len(wynik)


def _ocena(fraza, nazwa):
    """Im mniej, tym lepiej; None = nie pasuje."""
    if nazwa == fraza:
        return 0
    if nazwa.startswith(fraza):
        return 1
    czesci, slowa = fraza.split(), nazwa.split()
    if all(any(s.startswith(c) for s in slowa) for c in czesci):
        return 2  # „man utd” -> „manchester utd”, kolejność dowolna
    if fraza in nazwa:
        return 3
    # Literówki sprawdzamy dopiero od 4 liter, bo krótsze pasowałyby do wszystkiego.
    if len(fraza) >= 4:
        podobne = [max(SequenceMatcher(None, c, s[:len(c) + 1]).ratio() for s in slowa) for c in czesci if slowa]
        if podobne and min(podobne) >= PODOBIENSTWO:
            return 5 - min(podobne)
    return None


def szukaj(druzyny, tekst, limit=20):
    fraza = uprosc(tekst)
    if not fraza:
        return []
    trafienia = [(o, -d["mecze"], d["nazwa"], d) for d in druzyny if (o := _ocena(fraza, d["_szukana"])) is not None]
    if any(t[0] < 4 for t in trafienia):  # przybliżone wyniki tylko wtedy, gdy nie ma dokładnych
        trafienia = [t for t in trafienia if t[0] < 4]
    trafienia.sort(key=lambda t: t[:3])
    return [{k: v for k, v in t[3].items() if k not in ("_szukana", "liga_id")} for t in trafienia[:limit]]


def zapytania_o_nazwy(plik, limit=30):
    """Pary (liga, sezon), które najmniejszą liczbą zapytań uzupełnią brakujące nazwy."""
    conn = sqlite3.connect(f"file:{plik}?mode=ro", uri=True)
    try:
        try:
            znane = {i for i, in conn.execute("SELECT team_id FROM teams")}
        except sqlite3.OperationalError:
            znane = set()
        grupy = {}
        for liga, sezon, dom, gosc in conn.execute("SELECT league_id, season, home_team_id, away_team_id FROM matches"):
            grupy.setdefault((liga, sezon), set()).update({dom, gosc} - znane)
    finally:
        conn.close()
    wynik = []
    while grupy and len(wynik) < limit:
        para = max(grupy, key=lambda g: (len(grupy[g]), g))
        nowe = grupy.pop(para)
        if not nowe:
            break
        wynik.append(para)
        for g in grupy.values():
            g -= nowe
    return wynik
