"""Trening modelu piłkarskiego: python analiza_model.py"""
import joblib
import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, log_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from cechy import MODEL_FILENAME, wczytaj_mecze, zbuduj_zbior

UDZIAL_TESTU = 0.2
MIN_MECZOW = 500


def nowy_model():
    # Bez ważenia klas: ważenie zawyżało szanse remisu (34% zamiast 24%).
    return make_pipeline(SimpleImputer(), StandardScaler(), LogisticRegression(max_iter=2000))


def ocen(X, y, daty):
    """Uczy na starszych meczach, sprawdza na najnowszych. Zwraca (log loss modelu, bazy)."""
    granica = daty.iloc[int(len(X) * (1 - UDZIAL_TESTU))]
    trening, test = (daty < granica).to_numpy(), (daty >= granica).to_numpy()
    p = nowy_model().fit(X[trening], y[trening]).predict_proba(X[test])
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
    return straty


def main():
    df = wczytaj_mecze()
    X, y, daty = zbuduj_zbior(df)
    print(f"Mecze w bazie: {len(df)}, z pełną historią obu drużyn: {len(X)}")
    if len(X) < MIN_MECZOW:
        raise SystemExit(f"Za mało meczów do treningu (potrzeba {MIN_MECZOW}). Model bez zmian.")

    strata, strata_bazy = ocen(X, y, daty)
    if strata >= strata_bazy:
        raise SystemExit("\nModel nie jest lepszy od punktu odniesienia. Poprzedni plik zostaje.")

    # Ocena gotowa, więc do codziennego użytku uczymy na wszystkich meczach.
    joblib.dump(nowy_model().fit(X, y), MODEL_FILENAME)
    print(f"\nZapisano model: {MODEL_FILENAME}")


if __name__ == "__main__":
    main()
