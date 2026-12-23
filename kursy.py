"""Kursy 1X2 z API-Football: średni rynek zamiast jednego bukmachera."""
from statistics import median

ZAKLAD_1X2 = 1  # „Match Winner” w API-Football
_POLA = {"Home": "dom", "Draw": "remis", "Away": "gosc"}


def bez_marzy(kursy):
    """Szanse z kursów po usunięciu marży: {"dom": 2.1, ...} -> {"dom": 0.45, ...}"""
    odwrotne = {k: 1 / v for k, v in kursy.items()}
    suma = sum(odwrotne.values())  # ponad 1 o marżę bukmachera
    return {k: v / suma for k, v in odwrotne.items()}


def odczytaj_tenis(rynki):
    """Mediana kursów na zwycięzcę z API-Tennis: {"a": 1.5, "b": 2.6} albo None."""
    strony = (rynki.get("Home/Away") if isinstance(rynki, dict) else None) or {}
    dom, gosc = strony.get("Home") or {}, strony.get("Away") or {}
    pary = []
    for bukmacher in dom.keys() & gosc.keys():  # tylko z obu stron, inaczej marża byłaby fałszywa
        try:
            a, b = float(dom[bukmacher]), float(gosc[bukmacher])
        except (TypeError, ValueError):
            continue
        if a > 1 and b > 1:
            pary.append((a, b))
    return {"a": round(median(p[0] for p in pary), 2), "b": round(median(p[1] for p in pary), 2)} if pary else None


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
