"""Model tenisowy: Elo ogólne i osobne dla każdej nawierzchni.

Dane: historia pobrana przez tenis_api.py albo pliki roczne w układzie
tennis-data.co.uk (.xlsx lub .csv) w folderze dane_tenis/.

    python tenis.py ocena
    python tenis.py prognoza ATP Clay "Nazwisko A." "Nazwisko B."
"""
import argparse
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

FOLDER = "dane_tenis"
ELO_START = 1500.0
WAGA_NAWIERZCHNI = 0.5
MIN_MECZOW = 10
MIN_HISTORII = 2000
DNI_NIEAKTUALNE = 60
UDZIAL_TESTU = 0.2
WYMAGANE = ["Date", "Surface", "Winner", "Loser"]
OPCJONALNE = ["Comment", "WRank", "LRank", "AvgW", "AvgL"]


def wczytaj_mecze(folder=FOLDER):
    """Rozegrane do końca mecze z wszystkich plików, chronologicznie."""
    pliki = sorted(p for p in Path(folder).glob("**/*") if p.suffix.lower() in (".xlsx", ".csv"))
    if not pliki:
        raise FileNotFoundError(f"Brak plików .xlsx lub .csv w folderze {folder}/")
    czesci = []
    for plik in pliki:
        df = pd.read_csv(plik) if plik.suffix.lower() == ".csv" else pd.read_excel(plik)
        tour = next((t for t in ("ATP", "WTA") if t in df.columns), None)
        braki = [k for k in WYMAGANE if k not in df.columns]
        if tour is None or braki:
            raise ValueError(f"{plik}: nieznany układ kolumn (brak: {', '.join(braki) or 'ATP/WTA'})")
        df = df.reindex(columns=WYMAGANE + OPCJONALNE)
        df["tour"] = tour
        czesci.append(df)
    df = pd.concat(czesci, ignore_index=True)

    df["Date"] = pd.to_datetime(df["Date"])
    for k in ("Surface", "Winner", "Loser", "Comment"):
        df[k] = df[k].astype("string").str.strip()
    for k in ("WRank", "LRank", "AvgW", "AvgL"):
        df[k] = pd.to_numeric(df[k], errors="coerce")
    # Krecz i walkower mało mówią o sile graczy.
    df = df[df["Comment"].fillna("Completed").str.lower() == "completed"]
    df = df.dropna(subset=WYMAGANE).drop_duplicates(["tour", "Date", "Winner", "Loser"])
    return df.sort_values("Date", kind="stable").reset_index(drop=True)


class Elo:
    """Siła graczy; ATP i WTA są liczone oddzielnie."""

    def __init__(self):
        # klucz: (tour, nawierzchnia albo None dla Elo ogólnego, gracz)
        self.elo = defaultdict(lambda: ELO_START)
        self.mecze = defaultdict(int)
        self.h2h = defaultdict(int)
        self.ostatni_mecz = {}

    @classmethod
    def z_meczow(cls, df):
        elo = cls()
        for m in df.itertuples(index=False):
            elo.dodaj(m)
        return elo

    def dodaj(self, m):
        for naw in {None, m.Surface}:  # bez znanej nawierzchni zmienia się tylko Elo ogólne
            w, p = (m.tour, naw, m.Winner), (m.tour, naw, m.Loser)
            oczekiwany = 1 / (1 + 10 ** ((self.elo[p] - self.elo[w]) / 400))
            for klucz, znak in ((w, 1), (p, -1)):
                # Nowi gracze zmieniają się szybciej niż ci z długą historią.
                k = 250 / (self.mecze[klucz] + 5) ** 0.4
                self.elo[klucz] += znak * k * (1 - oczekiwany)
                self.mecze[klucz] += 1
        self.h2h[m.tour, m.Winner, m.Loser] += 1
        for gracz in (m.Winner, m.Loser):
            self.ostatni_mecz[m.tour, gracz] = m.Date

    def ile(self, tour, gracz, nawierzchnia=None):
        return self.mecze.get((tour, nawierzchnia, gracz), 0)

    def sila(self, tour, gracz, nawierzchnia):
        ogolne = self.elo.get((tour, None, gracz), ELO_START)
        # Bez historii na nawierzchni zostaje samo Elo ogólne; waga rośnie z liczbą meczów.
        n = self.ile(tour, gracz, nawierzchnia)
        waga = WAGA_NAWIERZCHNI * n / (n + MIN_MECZOW)
        return (1 - waga) * ogolne + waga * self.elo.get((tour, nawierzchnia, gracz), ELO_START)

    def szansa(self, tour, nawierzchnia, a, b):
        """Prawdopodobieństwo, że gracz a pokona gracza b."""
        return 1 / (1 + 10 ** ((self.sila(tour, b, nawierzchnia) - self.sila(tour, a, nawierzchnia)) / 400))


def prognozuj(elo, tour, nawierzchnia, a, b, teraz=None):
    if a == b:
        raise ValueError("Wybierz dwóch różnych graczy.")
    if nawierzchnia is not None and nawierzchnia not in {k[1] for k in elo.mecze if k[0] == tour and k[1]}:
        raise ValueError(f"Brak meczów {tour} na nawierzchni „{nawierzchnia}”.")
    for gracz in (a, b):
        if elo.ile(tour, gracz) < MIN_MECZOW:
            raise ValueError(f"Za mało meczów w danych: {gracz} ma {elo.ile(tour, gracz)}, potrzeba {MIN_MECZOW}.")
    teraz = teraz if teraz is not None else pd.Timestamp.now()
    ostrzezenia = []
    for gracz in (a, b):
        if elo.ile(tour, gracz, nawierzchnia) < MIN_MECZOW:
            ostrzezenia.append(f"{gracz}: mało meczów na tej nawierzchni ({elo.ile(tour, gracz, nawierzchnia)}).")
        dni = (teraz - elo.ostatni_mecz[tour, gracz]).days
        if dni > DNI_NIEAKTUALNE:
            ostrzezenia.append(f"{gracz}: ostatni mecz w danych jest sprzed {dni} dni.")
    p = elo.szansa(tour, nawierzchnia, a, b)
    return {"a": p, "b": 1 - p, "h2h": (elo.h2h.get((tour, a, b), 0), elo.h2h.get((tour, b, a), 0)),
            "ostrzezenia": ostrzezenia}


def szanse_przed_meczem(df):
    """Szansa późniejszego zwycięzcy liczona tylko z wcześniejszych dni; NaN bez historii."""
    elo, wynik = Elo(), []
    for _, dzien in df.groupby("Date", sort=True):
        mecze = list(dzien.itertuples(index=False))
        for m in mecze:
            znani = min(elo.ile(m.tour, m.Winner), elo.ile(m.tour, m.Loser)) >= MIN_MECZOW
            wynik.append(elo.szansa(m.tour, m.Surface, m.Winner, m.Loser) if znani else np.nan)
        for m in mecze:
            elo.dodaj(m)
    return np.array(wynik)


def miary(p):
    """(trafność, log loss) dla szans przypisanych faktycznym zwycięzcom."""
    p = np.asarray(p, dtype=float)
    return np.mean((p > 0.5) + 0.5 * (p == 0.5)), -np.mean(np.log(np.clip(p, 1e-6, 1)))


def mecze_testowe(df):
    df = df.assign(p=szanse_przed_meczem(df))
    test = df[df["Date"] >= df["Date"].iloc[int(len(df) * (1 - UDZIAL_TESTU))]].dropna(subset=["p"])
    if test.empty:
        raise ValueError("Za mało danych do oceny.")
    return test


def ocen(df):
    test, wyniki = mecze_testowe(df), {}
    for tour, t in test.groupby("tour"):
        print(f"\n{tour}: {len(t)} meczów od {t['Date'].min():%Y-%m-%d}")
        wyniki[tour] = {"Model": miary(t["p"])}
        rank = t.dropna(subset=["WRank", "LRank"])
        if len(rank):
            trafne = (rank["WRank"] < rank["LRank"]) + 0.5 * (rank["WRank"] == rank["LRank"])
            wyniki[tour]["Wyżej w rankingu"] = (trafne.mean(), np.nan)
        kursy = t[(t["AvgW"] > 1) & (t["AvgL"] > 1)]
        if len(kursy):
            # Szansa z kursów po usunięciu marży; model na tych samych meczach.
            rynek = (1 / kursy["AvgW"]) / (1 / kursy["AvgW"] + 1 / kursy["AvgL"])
            wyniki[tour][f"Bukmacherzy ({len(kursy)})"] = miary(rynek)
            wyniki[tour][f"Model ({len(kursy)})"] = miary(kursy["p"])
        for nazwa, (acc, ll) in wyniki[tour].items():
            print(f"  {nazwa:24s} trafność {acc * 100:.1f}%" + ("" if np.isnan(ll) else f"   log loss {ll:.4f}"))
    return wyniki


def wczytaj_najlepsze():
    """(źródło, mecze): pobrana historia, a gdy jest jej mało, pliki z dane_tenis/."""
    import tenis_api
    return ("api", tenis_api.wczytaj_mecze()) if zrodlo() == "api" else ("pliki", wczytaj_mecze())


def zrodlo():
    import tenis_api
    n = tenis_api.ile_meczow()
    sa_pliki = any(p.suffix.lower() in (".xlsx", ".csv") for p in Path(FOLDER).glob("**/*"))
    return "api" if n >= MIN_HISTORII or (n and not sa_pliki) else "pliki"


def main():
    parser = argparse.ArgumentParser(description="Model tenisowy Elo")
    komendy = parser.add_subparsers(dest="komenda", required=True)
    komendy.add_parser("ocena", help="sprawdź model na najnowszych meczach")
    p = komendy.add_parser("prognoza", help="szanse w jednym meczu")
    p.add_argument("tour", choices=["ATP", "WTA"])
    p.add_argument("nawierzchnia", help="np. Hard, Clay, Grass")
    p.add_argument("gracz_a")
    p.add_argument("gracz_b")
    a = parser.parse_args()
    try:
        _, df = wczytaj_najlepsze()
        if a.komenda == "ocena":
            ocen(df)
            return
        w = prognozuj(Elo.z_meczow(df), a.tour, a.nawierzchnia, a.gracz_a, a.gracz_b)
    except (FileNotFoundError, ValueError) as e:
        raise SystemExit(f"BŁĄD: {e}")
    for o in w["ostrzezenia"]:
        print(f"OSTRZEŻENIE: {o}")
    print(f"{a.gracz_a}: {w['a'] * 100:.1f}%\n{a.gracz_b}: {w['b'] * 100:.1f}%\nH2H: {w['h2h'][0]}-{w['h2h'][1]}")


if __name__ == "__main__":
    main()
