"""Wspólna logika piłkarska: wczytanie bazy, cechy meczu i prognoza.

Trening (analiza_model.py) i prognozowanie (app.py, przewidywanie.py) korzystają
z tego samego kodu, więc cechy zawsze liczone są identycznie.
"""
import json
import os
import shutil
import sqlite3
from collections import defaultdict, deque
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

# Pliki robocze zmieniają się przy każdej aktualizacji, więc git ich nie śledzi.
# Pliki z repo są tylko punktem startowym i nigdy ich nie zmieniamy.
FOLDER = "dane"
DB_NAME = f"{FOLDER}/sports_data.db"
MODEL_FILENAME = f"{FOLDER}/model_pilka.joblib"
OCENA_FILENAME = f"{FOLDER}/ocena_modelu.json"

N_MATCHES_FORM = 5
ELO_START = 1500.0
ELO_K = 40.0
ELO_HOME_ADVANTAGE = 60.0
# Bilans H2H z kilku meczów to głównie szum, więc ściągamy go do średniej.
H2H_PRIOR = 0.45
H2H_PRIOR_MATCHES = 5
DNI_NIEAKTUALNE = 30

STATY = ["possession", "shots_on_goal", "shots_total", "corners", "expected_goals"]
FORMA = ["points", "goals_scored", "goals_conceded", "possession",
         "shots_on_goal", "shots_total", "corners", "xg"]
FEATURES = ([f"home_avg_{n}" for n in FORMA] + [f"away_avg_{n}" for n in FORMA]
            + ["h2h_home_win_perc", "elo_diff"])


def przygotuj_dane():
    """Przy pierwszym użyciu kopiuje pliki startowe do folderu roboczego."""
    for plik in map(Path, (DB_NAME, MODEL_FILENAME, OCENA_FILENAME)):
        startowy = Path(plik.name)
        plik.parent.mkdir(exist_ok=True)
        if not plik.exists() and startowy.exists():
            tymczasowy = plik.with_name(f"{plik.name}.{os.getpid()}.tmp")
            shutil.copyfile(startowy, tymczasowy)
            os.replace(tymczasowy, plik)  # nikt nie zobaczy pliku skopiowanego do połowy


class ZaMaloDanych(ValueError):
    """Drużyna ma w bazie za mało meczów, żeby uczciwie policzyć prognozę."""


def wczytaj_mecze(db_name=DB_NAME):
    """Mecze w kolejności chronologicznej; brakujące statystyki jako NaN."""
    kolumny = ", ".join(f"{a}.{s} AS {p}_{s}" for a, p in (("h", "home"), ("a", "away")) for s in STATY)
    query = f"""
    SELECT m.match_id, m.league_id, m.match_date, m.home_team_id, m.away_team_id,
           m.home_goals, m.away_goals, {kolumny}
    FROM matches m
    LEFT JOIN match_stats h ON m.match_id = h.match_id AND m.home_team_id = h.team_id
    LEFT JOIN match_stats a ON m.match_id = a.match_id AND m.away_team_id = a.team_id
    """
    conn = sqlite3.connect(db_name)
    try:
        df = pd.read_sql_query(query, conn)
    finally:
        conn.close()

    df["match_date"] = pd.to_datetime(df["match_date"], utc=True)
    df = df.sort_values(["match_date", "match_id"]).reset_index(drop=True)

    # Starsze wpisy mają 0 zamiast braku danych. Zero po obu stronach naraz
    # (posiadanie, strzały, xG...) nie zdarza się w meczu, który zmierzono.
    for s in STATY:
        para = [f"home_{s}", f"away_{s}"]
        df[para] = df[para].astype(float)
        df.loc[(df[para].fillna(0) == 0).all(axis=1), para] = np.nan

    # 2 = wygrana gospodarzy, 1 = remis, 0 = wygrana gości
    df["result"] = np.sign(df["home_goals"] - df["away_goals"]).astype(int) + 1
    return df


class Historia:
    """Stan wiedzy o drużynach po rozegraniu kolejnych meczów."""

    def __init__(self, k=ELO_K, przewaga=ELO_HOME_ADVANTAGE):
        self.k, self.przewaga = k, przewaga
        self.forma = defaultdict(lambda: deque(maxlen=N_MATCHES_FORM))
        self.elo = defaultdict(lambda: ELO_START)
        self.h2h = defaultdict(list)
        self.ostatni_mecz = {}

    @classmethod
    def z_meczow(cls, df):
        historia = cls()
        for mecz in df.itertuples(index=False):
            historia.dodaj(mecz)
        return historia

    def dodaj(self, m):
        dom, gosc = m.home_team_id, m.away_team_id
        pkt_dom, pkt_gosc = {2: (3, 0), 1: (1, 1), 0: (0, 3)}[m.result]
        self.forma[dom].append([pkt_dom, m.home_goals, m.away_goals]
                               + [getattr(m, f"home_{s}") for s in STATY])
        self.forma[gosc].append([pkt_gosc, m.away_goals, m.home_goals]
                                + [getattr(m, f"away_{s}") for s in STATY])
        self.h2h[dom, gosc].append(m.result)

        roznica = self.elo[dom] - self.elo[gosc] + self.przewaga
        oczekiwany = 1 / (1 + 10 ** (-roznica / 400))
        zmiana = self.k * (m.result / 2 - oczekiwany)
        self.elo[dom] += zmiana
        self.elo[gosc] -= zmiana
        self.ostatni_mecz[dom] = self.ostatni_mecz[gosc] = m.match_date

    def liczba_meczow(self, team_id):
        """Liczba meczów użytych do formy (najwyżej N_MATCHES_FORM)."""
        return len(self.forma[team_id]) if team_id in self.forma else 0

    def srednia_forma(self, team_id):
        """Średnie z ostatnich meczów; NaN tam, gdzie nie ma żadnego pomiaru."""
        tab = np.array(self.forma[team_id], dtype=float)
        ile = (~np.isnan(tab)).sum(axis=0)
        return np.where(ile > 0, np.nansum(tab, axis=0) / np.maximum(ile, 1), np.nan)

    def bilans_h2h(self, dom, gosc):
        """(mecze, wygrane gospodarzy, remisy, wygrane gości) na tym stadionie."""
        w = self.h2h.get((dom, gosc), [])
        return len(w), w.count(2), w.count(1), w.count(0)

    def cechy(self, dom, gosc):
        """Wektor cech w kolejności FEATURES albo None, gdy brakuje historii."""
        if min(self.liczba_meczow(dom), self.liczba_meczow(gosc)) < N_MATCHES_FORM:
            return None
        n, wygrane, _, _ = self.bilans_h2h(dom, gosc)
        h2h = (wygrane + H2H_PRIOR * H2H_PRIOR_MATCHES) / (n + H2H_PRIOR_MATCHES)
        return np.concatenate([self.srednia_forma(dom), self.srednia_forma(gosc),
                               [h2h, self.elo[dom] - self.elo[gosc]]])


def zbuduj_zbior(df, **parametry_elo):
    """Cechy (X), wyniki (y) oraz data i liga. Każdy mecz widzi tylko wcześniejsze mecze."""
    historia = Historia(**parametry_elo)
    X, y, opis = [], [], []
    # Mecze o tej samej godzinie nie mogą znać nawzajem swoich wyników.
    for data, grupa in df.groupby("match_date", sort=True):
        mecze = list(grupa.itertuples(index=False))
        for m in mecze:
            cechy = historia.cechy(m.home_team_id, m.away_team_id)
            if cechy is not None:
                X.append(cechy)
                y.append(m.result)
                opis.append((data, m.league_id))
        for m in mecze:
            historia.dodaj(m)
    return pd.DataFrame(X, columns=FEATURES), np.array(y), pd.DataFrame(opis, columns=["data", "liga"])


def wczytaj_model(filename=MODEL_FILENAME):
    return joblib.load(filename)


def slabe_ligi(filename=OCENA_FILENAME):
    """Ligi, w których model wypadł w teście nie lepiej niż średnie szanse tej ligi."""
    try:
        ligi = json.loads(Path(filename).read_text(encoding="utf-8"))["ligi"]
    except FileNotFoundError:
        return {}
    return {int(k): v for k, v in ligi.items() if v["log_loss"] >= v["log_loss_bazy"]}


def prognozuj(model, historia, dom_id, gosc_id, dom, gosc, teraz=None):
    """Prawdopodobieństwa i dane do pokazania. Rzuca ZaMaloDanych zamiast zgadywać."""
    if dom_id == gosc_id:
        raise ValueError("Wybierz dwie różne drużyny.")
    braki = [f"{nazwa}: {historia.liczba_meczow(i)}" for i, nazwa in ((dom_id, dom), (gosc_id, gosc))
             if historia.liczba_meczow(i) < N_MATCHES_FORM]
    if braki:
        raise ZaMaloDanych(f"Za mało meczów w bazie, żeby policzyć prognozę "
                           f"(potrzeba {N_MATCHES_FORM}). Jest – " + ", ".join(braki) + ".")

    x = pd.DataFrame([historia.cechy(dom_id, gosc_id)], columns=FEATURES)
    p = model.predict_proba(x)[0]  # kolejność klas: 0, 1, 2

    teraz = teraz if teraz is not None else pd.Timestamp.now(tz="UTC")
    ostrzezenia = []
    for i, nazwa in ((dom_id, dom), (gosc_id, gosc)):
        dni = (teraz - historia.ostatni_mecz[i]).days
        if dni > DNI_NIEAKTUALNE:
            ostrzezenia.append(f"{nazwa}: ostatni mecz w bazie jest sprzed {dni} dni. "
                               "Uruchom pobieranie_danych.py, bo forma może być nieaktualna.")
    return {
        "dom": float(p[2]), "remis": float(p[1]), "gosc": float(p[0]),
        "forma_dom": dict(zip(FORMA, historia.srednia_forma(dom_id))),
        "forma_gosc": dict(zip(FORMA, historia.srednia_forma(gosc_id))),
        "elo_dom": historia.elo[dom_id], "elo_gosc": historia.elo[gosc_id],
        "h2h": historia.bilans_h2h(dom_id, gosc_id),
        "ostrzezenia": ostrzezenia,
    }


def liczba(wartosc):
    """Liczba do wyświetlenia; „brak danych” zamiast nan."""
    return "brak danych" if np.isnan(wartosc) else f"{wartosc:.2f}"
