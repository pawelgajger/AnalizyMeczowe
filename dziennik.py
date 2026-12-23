"""Dziennik prognoz: co model przewidział przed meczem i co się stało.

Prognozy zapisujemy tylko przed rozpoczęciem meczu i nigdy ich nie zmieniamy,
żeby podsumowanie uczciwie pokazywało skuteczność.
"""
import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from kursy import bez_marzy

DB_DZIENNIKA = "dziennik.db"
WYNIKI = ("a", "remis", "b", "anulowany")


class Dziennik:
    def __init__(self, plik=DB_DZIENNIKA):
        self.plik = plik
        with self._baza() as c:
            c.execute("""
            CREATE TABLE IF NOT EXISTS prognozy (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sport TEXT NOT NULL, zewn_id TEXT NOT NULL, rozgrywki TEXT,
                start TEXT NOT NULL, strona_a TEXT NOT NULL, strona_b TEXT NOT NULL,
                p_a REAL NOT NULL, p_remis REAL, p_b REAL NOT NULL,
                kurs_a REAL, kurs_remis REAL, kurs_b REAL,
                wynik TEXT, zapisano TEXT NOT NULL,
                kursy_zrodlo TEXT,
                UNIQUE (sport, zewn_id)
            )""")
            if "kursy_zrodlo" not in {w["name"] for w in c.execute("PRAGMA table_info(prognozy)")}:
                c.execute("ALTER TABLE prognozy ADD COLUMN kursy_zrodlo TEXT")

    @contextmanager
    def _baza(self):
        c = sqlite3.connect(self.plik)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def zapisz(self, sport, zewn_id, start, strona_a, strona_b, p_a, p_remis, p_b, rozgrywki=None, teraz=None):
        """Zwraca (wpis, czy_nowy). Ponowny zapis tego samego meczu niczego nie zmienia."""
        teraz = teraz or datetime.now(timezone.utc)
        start = start.astimezone(timezone.utc)
        with self._baza() as c:
            istnieje = c.execute("SELECT * FROM prognozy WHERE sport = ? AND zewn_id = ?",
                                 (sport, str(zewn_id))).fetchone()
            if istnieje:
                return dict(istnieje), False
            # Ten sam mecz mógł trafić do dziennika inną drogą: ręcznie albo z terminarza API.
            podobny = next((w for w in c.execute(
                """SELECT * FROM prognozy WHERE sport = ? AND ((strona_a = ? AND strona_b = ?)
                   OR (sport = 'tenis' AND strona_a = ? AND strona_b = ?))""", (sport, strona_a, strona_b, strona_b, strona_a))
                if abs(datetime.fromisoformat(w["start"]) - start) <= timedelta(hours=36)
                and w["zewn_id"].startswith("reczny:") != str(zewn_id).startswith("reczny:")), None)
            if podobny:
                # Numer z API pozwoli rozliczyć mecz automatycznie. Prognoza zostaje pierwsza,
                # o ile naprawdę powstała przed prawdziwą godziną rozpoczęcia.
                # Przy odwrotnej kolejności tenisistów numer zapisałby wynik drugiemu graczowi.
                if podobny["zewn_id"].startswith("reczny:") and podobny["strona_a"] == strona_a and datetime.fromisoformat(podobny["zapisano"]) < start:
                    c.execute("UPDATE prognozy SET zewn_id = ?, start = ?, rozgrywki = ? WHERE id = ?",
                              (str(zewn_id), start.isoformat(), rozgrywki, podobny["id"]))
                return dict(c.execute("SELECT * FROM prognozy WHERE id = ?", (podobny["id"],)).fetchone()), False
            if start <= teraz:
                raise ValueError("Mecz już się rozpoczął, więc prognozy nie można zapisać.")
            # OR IGNORE: ten sam mecz mogło w tej chwili zapisać inne żądanie
            nowy = c.execute("""
            INSERT OR IGNORE INTO prognozy
                (sport, zewn_id, rozgrywki, start, strona_a, strona_b, p_a, p_remis, p_b, zapisano)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                             (sport, str(zewn_id), rozgrywki, start.isoformat(), strona_a, strona_b,
                              p_a, p_remis, p_b, teraz.isoformat())).rowcount == 1
            wpis = c.execute("SELECT * FROM prognozy WHERE sport = ? AND zewn_id = ?",
                             (sport, str(zewn_id))).fetchone()
        return dict(wpis), nowy

    def pobierz(self, wpis_id):
        with self._baza() as c:
            w = c.execute("SELECT * FROM prognozy WHERE id = ?", (wpis_id,)).fetchone()
        if w is None:
            raise KeyError(wpis_id)
        return dict(w)

    def lista(self, sport=None, limit=100):
        with self._baza() as c:
            return [dict(w) for w in c.execute(
                "SELECT * FROM prognozy WHERE ? IS NULL OR sport = ? ORDER BY start DESC, id DESC LIMIT ?",
                (sport, sport, limit))]

    def do_rozliczenia(self, sport, teraz=None):
        teraz = teraz or datetime.now(timezone.utc)
        with self._baza() as c:
            return [dict(w) for w in c.execute(
                "SELECT * FROM prognozy WHERE sport = ? AND wynik IS NULL AND start <= ? ORDER BY start",
                (sport, teraz.isoformat()))]

    def ustaw_wynik(self, wpis_id, wynik, teraz=None):
        w = self.pobierz(wpis_id)
        if wynik not in WYNIKI or (wynik == "remis" and w["p_remis"] is None):
            raise ValueError(f"Nieprawidłowy wynik: {wynik}")
        if wynik != "anulowany" and datetime.fromisoformat(w["start"]) > (teraz or datetime.now(timezone.utc)):
            raise ValueError("Mecz jeszcze się nie rozpoczął.")
        with self._baza() as c:
            c.execute("UPDATE prognozy SET wynik = ? WHERE id = ?", (wynik, wpis_id))
        return self.pobierz(wpis_id)

    def ustaw_kursy(self, wpis_id, a, b, remis=None, teraz=None, zrodlo="reczne"):
        """Ostatni zapis przed meczem wygrywa, ale automat nie zmienia kursów wpisanych ręcznie."""
        w = self.pobierz(wpis_id)
        if (remis is None) != (w["p_remis"] is None):
            raise ValueError("Kurs na remis podaj w piłce, a w tenisie go pomiń.")
        if datetime.fromisoformat(w["start"]) <= (teraz or datetime.now(timezone.utc)):
            raise ValueError("Kursy można wpisać tylko przed rozpoczęciem meczu.")
        if zrodlo != "reczne" and w["kurs_a"] and w["kursy_zrodlo"] != zrodlo:
            return w
        with self._baza() as c:
            c.execute("UPDATE prognozy SET kurs_a = ?, kurs_remis = ?, kurs_b = ?, kursy_zrodlo = ? WHERE id = ?",
                      (a, remis, b, zrodlo, wpis_id))
        return self.pobierz(wpis_id)

    def podsumowanie(self, sport):
        with self._baza() as c:
            wpisy = [dict(w) for w in c.execute("SELECT * FROM prognozy WHERE sport = ?", (sport,))]
        gotowe = [w for w in wpisy if w["wynik"] in ("a", "remis", "b")]
        z_kursami = [w for w in gotowe if w["kurs_a"]]
        return {
            "sport": sport,
            "zapisane": len(wpisy),
            "oczekujace": sum(w["wynik"] is None for w in wpisy),
            "anulowane": sum(w["wynik"] == "anulowany" for w in wpisy),
            "model": _miary(gotowe, _szanse_modelu),
            "porownanie_z_kursami": {
                "model": _miary(z_kursami, _szanse_modelu),
                "bukmacherzy": _miary(z_kursami, _szanse_z_kursow),
            } if z_kursami else None,
        }


    def _rozliczone(self, sport):
        with self._baza() as c:
            return [dict(w) for w in c.execute(
                "SELECT * FROM prognozy WHERE sport = ? AND wynik IN ('a', 'remis', 'b') ORDER BY start, id", (sport,))]

    def przebieg(self, sport, od_meczu=10):
        """Trafność rzeczywista i zapowiadana narastająco, na koniec każdego dnia z meczem."""
        wpisy, dni = self._rozliczone(sport), {}
        trafione = zapowiadane = 0
        for n, w in enumerate(wpisy, 1):
            p = _szanse_modelu(w)
            trafione += max(p, key=p.get) == w["wynik"]
            zapowiadane += max(p.values())
            if n >= od_meczu:  # wcześniej linia skacze od 0 do 100%
                dni[w["start"][:10]] = {"dzien": w["start"][:10], "mecze": n, "trafnosc": trafione / n,
                                        "oczekiwana_trafnosc": zapowiadane / n}
        return list(dni.values())

    def wedlug_rozgrywek(self, sport):
        grupy = {}
        for w in self._rozliczone(sport):
            grupy.setdefault(w["rozgrywki"] or "bez nazwy", []).append(w)
        wynik = []
        for nazwa, wpisy in grupy.items():
            z_kursami = [w for w in wpisy if w["kurs_a"]]
            wynik.append({"rozgrywki": nazwa, **_miary(wpisy, _szanse_modelu),
                          "z_kursami": len(z_kursami),
                          "model_na_kursach": _miary(z_kursami, _szanse_modelu),
                          "bukmacherzy": _miary(z_kursami, _szanse_z_kursow)})
        return sorted(wynik, key=lambda w: -w["mecze"])


def _szanse_modelu(w):
    return {k: w[f"p_{k}"] for k in ("a", "remis", "b") if w[f"p_{k}"] is not None}


def _szanse_z_kursow(w):
    return bez_marzy({k: w[f"kurs_{k}"] for k in ("a", "remis", "b") if w[f"kurs_{k}"]})


def _miary(wpisy, szanse):
    if not wpisy:
        return None
    lista = [(szanse(w), w["wynik"]) for w in wpisy]
    n = len(lista)
    return {
        "mecze": n,
        "trafnosc": sum(max(p, key=p.get) == wynik for p, wynik in lista) / n,
        # Dobrze skalibrowane prognozy trafiają mniej więcej tak często, jak zapowiadają.
        "oczekiwana_trafnosc": sum(max(p.values()) for p, _ in lista) / n,
        "log_loss": -sum(math.log(max(p[wynik], 1e-6)) for p, wynik in lista) / n,
    }
