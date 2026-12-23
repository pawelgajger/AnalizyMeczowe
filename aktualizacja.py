"""Aktualizacja danych i modelu jednym poleceniem: python aktualizacja.py

Aplikacja uruchamia ten skrypt w tle. Limit API przerywa pobieranie, ale model
i tak uczy się na tym, co udało się pobrać. Na koniec rozlicza dziennik i zapisuje
prognozy z kursami na dziś i jutro. Z kluczem API-Tennis robi to samo dla tenisa.
"""
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cechy import FOLDER

STAN = Path(FOLDER, "aktualizacja.json")
LOG = Path(FOLDER, "aktualizacja.log")
STOP = Path(FOLDER, "aktualizacja.stop")
BLOKADA = Path(FOLDER, "blokada.db")


class JuzTrwa(Exception):
    pass


@contextmanager
def blokada():
    """Blokada SQLite: działa na każdym systemie i sama znika, gdy proces zginie."""
    BLOKADA.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(BLOKADA, timeout=0, isolation_level=None)
    try:
        try:
            c.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise JuzTrwa("Aktualizacja już trwa.")
        yield
    finally:
        c.close()


def trwa():
    if not BLOKADA.exists():
        return False
    try:
        with blokada():
            return False
    except JuzTrwa:
        return True


def stan():
    try:
        return json.loads(STAN.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _zapisz_stan(**dane):
    tymczasowy = STAN.with_suffix(".tmp")
    tymczasowy.write_text(json.dumps(dane, ensure_ascii=False), encoding="utf-8")
    os.replace(tymczasowy, STAN)


def koniec_dziennika(linie=8):
    try:
        return "\n".join(LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-linie:])
    except FileNotFoundError:
        return ""


def uruchom():
    """Startuje aktualizację w tle i czeka chwilę, aż proces założy blokadę."""
    if trwa():
        return
    LOG.parent.mkdir(exist_ok=True)
    STAN.unlink(missing_ok=True)
    with open(LOG, "w", encoding="utf-8") as log:
        proces = subprocess.Popen([sys.executable, "-u", str(Path(__file__).resolve())], stdout=log,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                  env={**os.environ, "PYTHONUTF8": "1"})
    for _ in range(100):
        if stan() or proces.poll() is not None:
            return
        time.sleep(0.1)


def zatrzymaj():
    """Prosi o przerwanie; pobieranie kończy się przed następnym zapytaniem."""
    STOP.touch()


def obsluz_dziennik():
    """Rozlicza zakończone mecze i zapisuje prognozy z kursami na dziś i jutro."""
    import backend
    from pobieranie_danych import BladApi

    backend.czekaj_na_limit = True
    try:
        print(f"Rozliczone mecze: {backend.rozlicz()['rozliczone']}")
        for dzien in (backend.dzisiaj(), backend.dzisiaj() + timedelta(days=1)):
            w = backend.zapisz_dzien(dzien)
            print(f"{dzien:%d.%m}: nowe prognozy {w['zapisane']}, z kursami {w['z_kursami']}")
            if w["blad_kursow"]:
                raise SystemExit(f"Kursy: {w['blad_kursow']}")
    except (BladApi, backend.BrakKonfiguracji) as e:
        raise SystemExit(str(e))
    finally:
        backend.czekaj_na_limit = False


def obsluz_tenis(przed_zapytaniem):
    """Historia tenisa, a potem to samo co w piłce: rozliczenie i prognozy na dziś i jutro."""
    import backend
    import tenis_api
    from pobieranie_danych import BladApi

    tenis_api.main(przed_zapytaniem)
    backend.czekaj_na_limit = True
    try:
        print(f"Rozliczone mecze: {backend.rozlicz_tenis()['rozliczone']}")
        for dzien in (backend.dzisiaj(), backend.dzisiaj() + timedelta(days=1)):
            w = backend.zapisz_dzien_tenis(dzien)
            print(f"{dzien:%d.%m}: nowe prognozy {w['zapisane']}, z kursami {w['z_kursami']}")
            if w["blad_kursow"]:
                raise SystemExit(f"Kursy: {w['blad_kursow']}")
    except (BladApi, backend.BrakKonfiguracji, FileNotFoundError) as e:
        raise SystemExit(str(e))
    finally:
        backend.czekaj_na_limit = False


def main():
    import analiza_model
    import pobieranie_danych
    from ustawienia import klucz

    def czy_stop():
        if STOP.exists():
            raise pobieranie_danych.StopApi("zatrzymano na życzenie.")

    with blokada():
        STOP.unlink(missing_ok=True)
        komunikaty = []
        tenis = [("tenis", lambda: obsluz_tenis(czy_stop))] if klucz("TENNIS_API_KEY") else []
        for etap, zadanie in (("pobieranie danych", lambda: pobieranie_danych.main(przed_zapytaniem=czy_stop)),
                              ("uczenie modelu", analiza_model.main),
                              ("dziennik", obsluz_dziennik), *tenis):
            _zapisz_stan(etap=etap)
            print(f"\n=== {etap} ===")
            try:
                zadanie()
                komunikaty.append(f"{etap.capitalize()}: gotowe.")
            except pobieranie_danych.StopApi as e:  # zatrzymanie w trakcie pobierania tenisa
                print(e)
                komunikaty.append(f"{etap.capitalize()}: {e}")
            except SystemExit as e:  # oczekiwane: limit API, brak klucza, za mało danych
                print(e)
                komunikaty.append(f"{etap.capitalize()}: {' '.join(str(e).split())}")
            except Exception as e:
                print(f"{type(e).__name__}: {e}")
                komunikaty.append(f"{etap.capitalize()}: nieoczekiwany błąd ({type(e).__name__}: {e}).")
        STOP.unlink(missing_ok=True)
        _zapisz_stan(koniec=datetime.now(timezone.utc).isoformat(), komunikat=" ".join(komunikaty))


if __name__ == "__main__":
    try:
        main()
    except JuzTrwa as e:
        raise SystemExit(str(e))
