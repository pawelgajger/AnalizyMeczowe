import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tenis


def dane(n=3000, seed=0):
    """Sztuczni gracze o znanej sile; A0 jest dużo lepszy na mączce niż na trawie."""
    r = np.random.default_rng(seed)
    sila = r.normal(0, 200, 30)
    w = []
    for i in range(n):
        a, b = r.choice(30, 2, replace=False)
        naw = ["Clay", "Grass"][i % 2]
        bonus = lambda g: (300 if naw == "Clay" else -300) if g == 0 else 0
        p = 1 / (1 + 10 ** ((sila[b] + bonus(b) - sila[a] - bonus(a)) / 400))
        if r.random() > p:
            a, b, p = b, a, 1 - p
        w.append({"ATP": 1, "Date": pd.Timestamp("2024-01-01") + pd.Timedelta(days=i // 10), "Surface": naw,
                  "Winner": f"A{a}", "Loser": f"A{b}", "Comment": "Completed",
                  "WRank": a + 1, "LRank": b + 1, "AvgW": 0.95 / p, "AvgL": 0.95 / (1 - p)})
    return pd.DataFrame(w)


@pytest.fixture
def mecze(tmp_path):
    dane().to_excel(tmp_path / "2024.xlsx", index=False)
    return tenis.wczytaj_mecze(tmp_path)


def test_model_uczy_sie_sily_i_nawierzchni(mecze):
    acc, ll = tenis.ocen(mecze)["ATP"]["Model"]
    assert acc > 0.6 and ll < 0.66
    e = tenis.Elo.z_meczow(mecze)
    assert e.szansa("ATP", "Clay", "A0", "A1") > e.szansa("ATP", "Grass", "A0", "A1") + 0.1
    assert e.szansa("ATP", "Clay", "A0", "A1") + e.szansa("ATP", "Clay", "A1", "A0") == pytest.approx(1)


def test_szanse_nie_widza_wyniku_tego_samego_dnia_ani_przyszlosci(mecze):
    p = tenis.szanse_przed_meczem(mecze)
    zmienione = mecze.copy()
    od = mecze.index[mecze["Date"] == mecze["Date"].iloc[2000]][0]
    zmienione.loc[od:, ["Winner", "Loser"]] = mecze.loc[od:, ["Loser", "Winner"]].to_numpy()
    q = tenis.szanse_przed_meczem(zmienione)
    np.testing.assert_allclose(p[:od], q[:od])
    np.testing.assert_allclose(p[od:od + 10], 1 - q[od:od + 10])


def test_wczytywanie_pomija_krecze_i_duplikaty_i_rozdziela_toury(tmp_path):
    df = dane(5)
    df.loc[0, "Comment"] = "Retired"
    df.loc[1, "Winner"] += " "
    df.to_csv(tmp_path / "a.csv", index=False)
    df.to_csv(tmp_path / "kopia.csv", index=False)
    df.rename(columns={"ATP": "WTA"}).to_csv(tmp_path / "w.csv", index=False)
    m = tenis.wczytaj_mecze(tmp_path)
    assert m["tour"].value_counts().to_dict() == {"ATP": 4, "WTA": 4}
    assert not m["Winner"].str.endswith(" ").any()


def test_zly_uklad_pliku_i_pusty_folder(tmp_path):
    with pytest.raises(FileNotFoundError):
        tenis.wczytaj_mecze(tmp_path)
    pd.DataFrame({"x": [1]}).to_csv(tmp_path / "a.csv")
    with pytest.raises(ValueError, match="nieznany układ"):
        tenis.wczytaj_mecze(tmp_path)


def test_prognoza_odmawia_i_ostrzega(mecze):
    e = tenis.Elo.z_meczow(mecze)
    for args in (("ATP", "Clay", "A0", "Nowy"), ("ATP", "Clay", "A0", "A0"), ("ATP", "Lód", "A0", "A1"), ("WTA", "Clay", "A0", "A1")):
        with pytest.raises(ValueError):
            tenis.prognozuj(e, *args)
    ostatni = mecze["Date"].max()
    assert tenis.prognozuj(e, "ATP", "Clay", "A0", "A1", ostatni)["ostrzezenia"] == []
    assert len(tenis.prognozuj(e, "ATP", "Clay", "A0", "A1", ostatni + pd.Timedelta(days=200))["ostrzezenia"]) == 2
