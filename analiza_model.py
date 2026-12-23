"""Trening modelu piłkarskiego: python analiza_model.py"""
import json
import os
from pathlib import Path

import joblib
import numpy as np
from scipy.optimize import minimize_scalar
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, log_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from cechy import MODEL_FILENAME, OCENA_FILENAME, przygotuj_dane, wczytaj_mecze, zbuduj_zbior

UDZIAL_TESTU = 0.2
MIN_MECZOW = 500
MIN_MECZOW_LIGI = 50  # przy mniejszej próbie ocena ligi to głównie przypadek


def nowy_model():
    # Bez ważenia klas: ważenie zawyżało szanse remisu (34% zamiast 24%).
    return make_pipeline(SimpleImputer(), StandardScaler(), LogisticRegression(max_iter=2000))


def dopasuj(X, y):
    """Uczy model i łagodzi zbyt pewne prognozy.

    Korektę dobieramy na najnowszych 20% meczów, których próbny model nie widział.
    Dane muszą być w kolejności chronologicznej.
    """
    k = int(len(X) * 0.8)
    logity = np.log(nowy_model().fit(X[:k], y[:k]).predict_proba(X[k:]))

    def strata(t):
        p = np.exp(logity / t)
        return log_loss(y[k:], p / p.sum(axis=1, keepdims=True), labels=[0, 1, 2])

    t = minimize_scalar(strata, bounds=(0.7, 2.0), method="bounded").x
    model = nowy_model().fit(X, y)
    regresja = model[-1]
    regresja.coef_ = regresja.coef_ / t
    regresja.intercept_ = regresja.intercept_ / t
    return model


def ocen_ligi(p, y, ligi, y_trening, ligi_trening):
    wynik = {}
    for liga in np.unique(ligi):
        w, wt = ligi == liga, ligi_trening == liga
        if w.sum() < MIN_MECZOW_LIGI or wt.sum() < MIN_MECZOW_LIGI:
            continue
        # +1, żeby żaden wynik nie miał zerowej szansy
        czestosci = (np.bincount(y_trening[wt], minlength=3) + 1) / (wt.sum() + 3)
        wynik[str(liga)] = {
            "mecze": int(w.sum()), "trafnosc": float(accuracy_score(y[w], p[w].argmax(axis=1))),
            "log_loss": float(log_loss(y[w], p[w], labels=[0, 1, 2])),
            "log_loss_bazy": float(log_loss(y[w], np.tile(czestosci, (w.sum(), 1)), labels=[0, 1, 2]))}
    return wynik


def ocen(X, y, opis):
    """Uczy na starszych meczach, sprawdza na najnowszych. Zwraca raport."""
    daty, ligi = opis["data"], opis["liga"].to_numpy()
    granica = daty.iloc[int(len(X) * (1 - UDZIAL_TESTU))]
    trening, test = (daty < granica).to_numpy(), (daty >= granica).to_numpy()
    p = dopasuj(X[trening], y[trening]).predict_proba(X[test])
    czestosci = np.bincount(y[trening], minlength=3) / trening.sum()
    baza = np.tile(czestosci, (test.sum(), 1))

    print(f"\nTest na {test.sum()} najnowszych meczach (od {granica:%Y-%m-%d}):")
    straty = []
    for nazwa, q in (("Model", p), ("Punkt odniesienia*", baza)):
        straty.append(log_loss(y[test], q, labels=[0, 1, 2]))
        print(f"  {nazwa:20s} trafność {accuracy_score(y[test], q.argmax(axis=1)) * 100:.1f}%"
              f"   log loss {straty[-1]:.4f}")
    print("  * te same, historyczne częstości wyników dla każdego meczu")

    print("\nCzy procenty są wiarygodne (średnia prognoza / rzeczywistość):")
    faktyczne = np.bincount(y[test], minlength=3) / test.sum()
    for klasa, nazwa in ((2, "Gospodarze"), (1, "Remis"), (0, "Goście")):
        print(f"  {nazwa:12s} {p[:, klasa].mean() * 100:.1f}% / {faktyczne[klasa] * 100:.1f}%")

    raport = {"od": f"{granica:%Y-%m-%d}", "mecze": int(test.sum()), "log_loss": float(straty[0]),
              "log_loss_bazy": float(straty[1]), "trafnosc": float(accuracy_score(y[test], p.argmax(axis=1))),
              "ligi": ocen_ligi(p, y[test], ligi[test], y[trening], ligi[trening])}
    print("\nLigi (log loss modelu / średnich szans ligi):")
    for liga, w in raport["ligi"].items():
        uwaga = "  <- model nie pomaga" if w["log_loss"] >= w["log_loss_bazy"] else ""
        print(f"  {liga:>4s}  {w['mecze']:4d} meczów  {w['log_loss']:.3f} / {w['log_loss_bazy']:.3f}{uwaga}")
    return raport


def podmien(plik, zapisz):
    """Zapis przez plik tymczasowy: przerwany trening nie zepsuje działającego modelu."""
    tymczasowy = Path(f"{plik}.tmp")
    zapisz(tymczasowy)
    os.replace(tymczasowy, plik)


def main():
    przygotuj_dane()
    df = wczytaj_mecze()
    X, y, opis = zbuduj_zbior(df)
    print(f"Mecze w bazie: {len(df)}, z pełną historią obu drużyn: {len(X)}")
    if len(X) < MIN_MECZOW:
        raise SystemExit(f"Za mało meczów do treningu (potrzeba {MIN_MECZOW}). Model bez zmian.")

    raport = ocen(X, y, opis)
    if raport["log_loss"] >= raport["log_loss_bazy"]:
        raise SystemExit("\nModel nie jest lepszy od punktu odniesienia. Poprzedni plik zostaje.")

    # Ocena gotowa, więc do codziennego użytku uczymy na wszystkich meczach.
    model = dopasuj(X, y)
    podmien(MODEL_FILENAME, lambda p: joblib.dump(model, p))
    podmien(OCENA_FILENAME, lambda p: p.write_text(json.dumps(raport, indent=2), encoding="utf-8"))
    print(f"\nZapisano model: {MODEL_FILENAME}")


if __name__ == "__main__":
    main()
