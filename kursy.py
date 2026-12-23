"""Kursy 1X2 z API-Football: średni rynek zamiast jednego bukmachera."""
from statistics import median

ZAKLAD_1X2 = 1  # „Match Winner” w API-Football
_POLA = {"Home": "dom", "Draw": "remis", "Away": "gosc"}


def bez_marzy(kursy):
    """Szanse z kursów po usunięciu marży: {"dom": 2.1, ...} -> {"dom": 0.45, ...}"""
    odwrotne = {k: 1 / v for k, v in kursy.items()}
    suma = sum(odwrotne.values())  # ponad 1 o marżę bukmachera
    return {k: v / suma for k, v in odwrotne.items()}


def odczytaj(mecz):
    """(id meczu, mediana kursów wszystkich bukmacherów) albo (id, None), gdy kursów brak."""
    zebrane = []
    for bukmacher in mecz.get("bookmakers") or []:
        for zaklad in bukmacher.get("bets") or []:
            if zaklad.get("id") != ZAKLAD_1X2:
                continue
            kursy = {}
            for w in zaklad.get("values") or []:
                try:
                    kurs = float(w["odd"])
                except (KeyError, TypeError, ValueError):
                    continue
                if w.get("value") in _POLA and kurs > 1:
                    kursy[_POLA[w["value"]]] = kurs
            if len(kursy) == 3:  # niepełny komplet zafałszowałby marżę
                zebrane.append(kursy)
    if not zebrane:
        return mecz["fixture"]["id"], None
    return mecz["fixture"]["id"], {**{k: round(median(z[k] for z in zebrane), 2) for k in _POLA.values()},
                                   "bukmacherzy": len(zebrane)}
