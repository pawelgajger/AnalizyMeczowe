import subprocess
import sys

from test_app import app, klik, strona  # noqa: F401
from test_backend import api, klient  # noqa: F401  (dodaje też ścieżkę projektu)

import aktualizacja
import analiza_model
import pobieranie_danych


def test_limit_api_nie_blokuje_uczenia_a_blokada_znika(klient, monkeypatch):
    kroki = []

    def pobieranie(przed_zapytaniem):
        assert aktualizacja.trwa()
        raise SystemExit("\nPrzerwano: limit\nDane zapisane.")
    monkeypatch.setattr(pobieranie_danych, "main", pobieranie)
    monkeypatch.setattr(analiza_model, "main", lambda: kroki.append("model"))
    monkeypatch.setattr(aktualizacja, "obsluz_dziennik", lambda: kroki.append("dziennik"))
    aktualizacja.main()
    assert kroki == ["model", "dziennik"] and not aktualizacja.trwa()
    assert aktualizacja.stan()["komunikat"] == "Pobieranie danych: Przerwano: limit Dane zapisane. Uczenie modelu: gotowe. Dziennik: gotowe."


def test_zatrzymanie_konczy_przed_nastepnym_zapytaniem(klient, monkeypatch):
    monkeypatch.setenv("FOOTBALL_API_KEY", "k" * 12)
    monkeypatch.setattr(pobieranie_danych.time, "sleep", lambda s: None)
    zapytania = []

    def get(*a, **k):
        zapytania.append(1)
        aktualizacja.zatrzymaj()

        class R:
            status_code, headers = 200, {}
            json = staticmethod(lambda: {"errors": [], "response": []})
        return R()
    monkeypatch.setattr(pobieranie_danych.requests, "get", get)
    monkeypatch.setattr(analiza_model, "main", lambda: None)
    aktualizacja.main()
    assert len(zapytania) == 1 and "na życzenie" in aktualizacja.stan()["komunikat"]
    assert not aktualizacja.STOP.exists()


def test_blokada_znika_po_zabiciu_procesu(klient):
    kod = f"import sys,time;sys.path.insert(0,{str(aktualizacja.Path(aktualizacja.__file__).parent)!r})\n" \
          "import aktualizacja\nwith aktualizacja.blokada():\n    print('ok',flush=True);time.sleep(60)"
    p = subprocess.Popen([sys.executable, "-c", kod], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "ok" and aktualizacja.trwa()
    p.kill()
    p.wait()
    p.stdout.close()
    assert not aktualizacja.trwa()


def test_przycisk_w_aplikacji(app, monkeypatch):
    strona(app, "⚙️ Ustawienia")
    przycisk = lambda: next(b for b in app.button if b.label == "Aktualizuj dane i model")
    assert przycisk().disabled
    monkeypatch.setenv("FOOTBALL_API_KEY", "k" * 12)
    app.run()
    assert not przycisk().disabled
    start = []
    monkeypatch.setattr(aktualizacja, "uruchom", lambda: start.append(1))
    klik(app, "Aktualizuj dane i model")
    assert start == [1]


def test_dziennik_w_tle_rozlicza_i_zapisuje_dzis_i_jutro(klient, monkeypatch):
    import backend
    wywolania = []
    monkeypatch.setattr(backend, "rozlicz", lambda: wywolania.append(backend.czekaj_na_limit) or {"rozliczone": 0})
    monkeypatch.setattr(backend, "zapisz_dzien", lambda d: wywolania.append(d) or {"zapisane": 1, "z_kursami": 1, "blad_kursow": None})
    aktualizacja.obsluz_dziennik()
    assert wywolania[0] is True and (wywolania[2] - wywolania[1]).days == 1 and backend.czekaj_na_limit is False
