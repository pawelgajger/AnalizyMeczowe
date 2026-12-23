"""Komentarze AI z Google Gemini."""
import os

from google import genai

from ustawienia import klucz

# Google co jakiś czas wycofuje modele; nowszy można wskazać w .env jako GEMINI_MODEL.
DOMYSLNY_MODEL = "gemini-3.5-flash-lite"


def _model():
    return os.environ.get("GEMINI_MODEL") or DOMYSLNY_MODEL


def _klient():
    return genai.Client(api_key=klucz("GEMINI_API_KEY"), http_options={"timeout": 60_000})


def komentarz(prompt):
    """Tekst komentarza; przy problemie opis błędu, bo komentarz jest tylko dodatkiem."""
    try:
        with _klient() as klient:
            return klient.models.generate_content(model=_model(), contents=prompt).text or "Pusta odpowiedź modelu."
    except Exception as e:
        return f"Komentarz AI niedostępny: {e}"


def sprawdz():
    """Rzuca wyjątek, gdy klucz lub model nie działa. Niczego nie generuje."""
    with _klient() as klient:
        klient.models.get(model=_model())
    return _model()
