"""Klucze API zapisane lokalnie w pliku .env (pomijanym przez git).

Z tego samego pliku korzystają aplikacja, backend i skrypty z konsoli.
"""
import os
import re
from pathlib import Path

from dotenv import load_dotenv, set_key, unset_key

PLIK_ENV = Path(__file__).resolve().parent / ".env"
KLUCZE = ("FOOTBALL_API_KEY", "TENNIS_API_KEY", "GEMINI_API_KEY")

load_dotenv(PLIK_ENV)


def klucz(nazwa):
    """Wartość klucza albo None; puste i przykładowe z .env.example to brak klucza."""
    wartosc = (os.environ.get(nazwa) or "").strip()
    return None if not wartosc or wartosc.startswith("your_") else wartosc


def zapisz_klucz(nazwa, wartosc):
    if nazwa not in KLUCZE:
        raise ValueError("Nieznany klucz.")
    wartosc = wartosc.strip()
    if not re.fullmatch(r"[A-Za-z0-9._\-]{10,300}", wartosc):
        raise ValueError("To nie wygląda na klucz API. Skopiuj go jeszcze raz, bez spacji i cudzysłowów.")
    # Plik tylko dla właściciela, zanim trafi do niego klucz (na Windows bez znaczenia).
    PLIK_ENV.touch(mode=0o600, exist_ok=True)
    PLIK_ENV.chmod(0o600)
    set_key(PLIK_ENV, nazwa, wartosc)
    os.environ[nazwa] = wartosc


def usun_klucz(nazwa):
    if nazwa not in KLUCZE:
        raise ValueError("Nieznany klucz.")
    if PLIK_ENV.exists() and re.search(rf"^\s*(export\s+)?{nazwa}\s*=", PLIK_ENV.read_text(encoding="utf-8"), re.M):
        unset_key(PLIK_ENV, nazwa)
    os.environ.pop(nazwa, None)
