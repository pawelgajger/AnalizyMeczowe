"""Aplikacja: streamlit run app.py

Korzysta bezpośrednio z funkcji backend.py, więc serwera API nie trzeba uruchamiać.
"""
from datetime import datetime, time, timedelta

import altair as alt
import pandas as pd
import streamlit as st
from streamlit_searchbox import st_searchbox

import aktualizacja
import backend
import gemini
import ustawienia
from cechy import liczba
from pobieranie_danych import BladApi

st.set_page_config(page_title="⚽🎾 Analizy meczowe", layout="wide")

BLEDY = (backend.BrakKonfiguracji, BladApi, FileNotFoundError, ValueError)


def procent(p):
    return "–" if p is None else f"{p * 100:.1f}%"


def czas(tekst):
    return datetime.fromisoformat(tekst).astimezone(backend.STREFA).strftime("%d.%m.%Y %H:%M")


def formularz_zapisu(klucz, zapisz):
    """Zapis prognozy w dzienniku; zapisz(start, rozgrywki) wykonuje właściwą pracę."""
    with st.expander("📒 Zapisz prognozę w dzienniku"), st.form(f"zapis_{klucz}"):
        k1, k2, k3 = st.columns(3)
        dzien = k1.date_input("Data meczu", value=backend.dzisiaj() + timedelta(days=1), format="DD.MM.YYYY")
        godzina = k2.time_input("Godzina", value=time(20, 0))
        rozgrywki = k3.text_input("Rozgrywki (opcjonalnie)")
        if st.form_submit_button("Zapisz"):
            try:
                wpis = zapisz(datetime.combine(dzien, godzina, tzinfo=backend.STREFA), rozgrywki or None)
                st.success(f"W dzienniku: {wpis['strona_a']} – {wpis['strona_b']}, {czas(wpis['start'])}.")
            except BLEDY as e:
                st.error(str(e))


# --- Pojedynczy mecz piłkarski ---

def szukaj_druzyn(tekst):
    st.session_state.pop("blad_szukania", None)
    if not tekst or len(tekst.strip()) < 2:
        return []
    try:
        znalezione = backend.druzyny(tekst.strip())
    except BLEDY as e:
        st.session_state["blad_szukania"] = str(e)
        return []
    return [(d["nazwa"] + (f" · {d['liga']}" if d["liga"] else "") + ("" if d["prognoza"] else " · za mało meczów"),
             (d["id"], d["nazwa"])) for d in znalezione]


def komentarz_ai(dom, gosc, w):
    fd, fg, h = w["forma_dom"], w["forma_gosc"], w["h2h"]
    prompt = (
        f"Jako ekspert piłkarski przeanalizuj mecz {dom} vs {gosc}. Szanse z mojego modelu: "
        f"wygrywa {dom} ({procent(w['dom'])}), remis ({procent(w['remis'])}), wygrywa {gosc} ({procent(w['gosc'])}). "
        f"Elo: {w['elo_dom']:.0f} vs {w['elo_gosc']:.0f}. "
        f"Śr. gole {dom}: {liczba_lub_brak(fd['goals_scored'])}, xG: {liczba_lub_brak(fd['xg'])}. "
        f"Śr. gole {gosc}: {liczba_lub_brak(fg['goals_scored'])}, xG: {liczba_lub_brak(fg['xg'])}. "
        f"H2H u gospodarza (wygrane-remisy-porażki {dom}): {h['wygrane_dom']}-{h['remisy']}-{h['wygrane_gosc']}. "
        "Krótki komentarz analityczny. Nie wymyślaj dodatkowych statystyk.")
    return gemini.komentarz(prompt)


def liczba_lub_brak(x):
    return "brak danych" if x is None else liczba(x)


def strona_mecz():
    try:
        znane, bez_nazwy = backend.druzyny_w_bazie()
    except BLEDY as e:
        st.error(str(e))
        return
    if not znane and not ustawienia.klucz("FOOTBALL_API_KEY"):
        st.info("Wyszukiwarka nie zna jeszcze nazw drużyn. Dodaj klucz API-Football na stronie ⚙️ Ustawienia.")
    elif bez_nazwy > len(znane):
        st.info("Na stronie ⚙️ Ustawienia pobierz nazwy drużyn. Wyszukiwanie będzie szybsze i nie zużyje limitu API.")
    st.caption("Zacznij pisać nazwę. Polskie znaki i drobne literówki nie przeszkadzają.")
    k1, k2 = st.columns(2)
    with k1:
        st.markdown("**GOSPODARZ**")
        dom = st_searchbox(szukaj_druzyn, key="home_search", placeholder="np. Real Madryt", debounce=400)
    with k2:
        st.markdown("**GOŚĆ**")
        gosc = st_searchbox(szukaj_druzyn, key="away_search", placeholder="np. Barcelona", debounce=400)
    if "blad_szukania" in st.session_state:
        st.warning(f"Wyszukiwanie drużyn: {st.session_state['blad_szukania']}")

    if st.button("Analizuj mecz 🚀", width="stretch"):
        st.session_state.pop("analiza", None)
        if not dom or not gosc:
            st.warning("Wybierz obie drużyny z listy podpowiedzi.")
        else:
            try:
                with st.spinner("Analizuję..."):
                    w = backend.pilka_prognoza(dom[0], gosc[0], dom[1], gosc[1])
                    st.session_state["analiza"] = (dom, gosc, w, komentarz_ai(dom[1], gosc[1], w) if ustawienia.klucz("GEMINI_API_KEY") else None)
            except BLEDY as e:
                st.warning(str(e))

    if "analiza" not in st.session_state:
        return
    (dom_id, dom), (gosc_id, gosc), w, komentarz = st.session_state["analiza"]
    st.divider()
    st.subheader(f"🏟️ {dom} – {gosc}")
    for o in w["ostrzezenia"]:
        st.warning(o)
    k1, k2, k3 = st.columns(3)
    k1.metric(f"Wygrana {dom}", procent(w["dom"]))
    k2.metric("Remis", procent(w["remis"]))
    k3.metric(f"Wygrana {gosc}", procent(w["gosc"]))
    fd, fg = w["forma_dom"], w["forma_gosc"]
    st.caption(f"Elo: {w['elo_dom']:.0f} – {w['elo_gosc']:.0f} · "
               f"śr. gole (5 meczów): {liczba_lub_brak(fd['goals_scored'])} – {liczba_lub_brak(fg['goals_scored'])} · "
               f"śr. xG: {liczba_lub_brak(fd['xg'])} – {liczba_lub_brak(fg['xg'])}")
    if komentarz:
        st.markdown("### 🤖 Komentarz AI (Gemini)")
        st.info(komentarz)
    else:
        st.caption("Komentarz AI jest wyłączony. Klucz Gemini dodasz na stronie ⚙️ Ustawienia.")
    formularz_zapisu("pilka", lambda start, rozgrywki: backend.zapisz_pilke(backend.NowaPilka(
        dom_id=dom_id, gosc_id=gosc_id, dom=dom, gosc=gosc, start=start, rozgrywki=rozgrywki)))


# --- Mecze dnia ---

DUZA_ROZNICA = 0.10


def opis_roznicy(r):
    if not r:
        return ""
    k = max(r, key=lambda k: abs(r[k]))
    znak = {"dom": "1", "remis": "X", "gosc": "2", "a": "1", "b": "2"}[k]
    return f"{'⚠️ ' if abs(r[k]) >= DUZA_ROZNICA else ''}{znak}: model {r[k] * 100:+.0f} pp"


def strona_mecze_dnia():
    k1, k2, k3, k4 = st.columns([2, 1, 1, 1], vertical_alignment="bottom")
    dzien = k1.date_input("Dzień", value=backend.dzisiaj(), format="DD.MM.YYYY")
    pokaz = k2.button("Pokaż mecze", width="stretch")
    kursy = k3.button("Pobierz kursy", width="stretch", help="Około jednego zapytania na każdą ligę grającą tego dnia.")
    zapisz = k4.button("Zapisz prognozy dnia", width="stretch", help="Zapisuje prognozy razem z kursami.")
    # API pytamy tylko po kliknięciu, żeby nie zużywać dziennego limitu.
    if pokaz or kursy or zapisz:
        st.session_state.pop("mecze_dnia", None)
        try:
            with st.spinner("Pobieram terminarz..."):
                if zapisz:
                    z = backend.zapisz_dzien(dzien)
                    st.success(f"Zapisane w dzienniku: {z['zapisane']}, pominięte: {z['pominiete']} "
                               f"(mecz już trwa albo brakuje danych). Mecze z kursami: {z['z_kursami']}.")
                    if z["blad_kursow"]:
                        st.warning(f"Nie udało się pobrać wszystkich kursów: {z['blad_kursow']}")
                elif kursy:
                    try:
                        k = backend.odswiez_kursy(dzien)
                        if not k["mecze_z_kursami"]:
                            st.info("API nie ma jeszcze kursów na te mecze.")
                    except BladApi as e:
                        st.warning(f"Nie udało się pobrać wszystkich kursów: {e}")
                st.session_state["mecze_dnia"] = (dzien, backend.mecze_dnia(dzien))
        except BLEDY as e:
            st.error(str(e))

    zapisany = st.session_state.get("mecze_dnia")
    if not zapisany or zapisany[0] != dzien:
        st.info("Wybierz dzień i kliknij „Pokaż mecze”. Zobaczysz mecze z obserwowanych lig.")
        return
    mecze = zapisany[1]
    if not mecze:
        st.info("Brak meczów z obserwowanych lig w tym dniu.")
        return
    wiersze, sa_kursy = [], any(m["rynek"] for m in mecze)
    for m in mecze:
        p = m["prognoza"] or {"dom": None, "remis": None, "gosc": None}
        wiersze.append({
            "Start": czas(m["start"]), "Rozgrywki": m["rozgrywki"], "Mecz": f"{m['dom']} – {m['gosc']}",
            "1": procent(p["dom"]), "X": procent(p["remis"]), "2": procent(p["gosc"]),
            **({"Rynek 1 / X / 2": " / ".join(procent(m["rynek"][k]) for k in ("dom", "remis", "gosc")) if m["rynek"] else "",
                "Największa różnica": opis_roznicy(m["roznica"])} if sa_kursy else {}),
            **({"Nieobecni": f"{len(m['nieobecni']['dom'])} / {len(m['nieobecni']['gosc'])}"} if m["nieobecni"] else {}),
            "Wynik": "" if m["gole_dom"] is None else f"{m['gole_dom']}:{m['gole_gosc']} ({m['status']})",
            "Dziennik": "✅" if m["w_dzienniku"] else "", "Uwagi": " ".join(m["uwagi"])})
    st.dataframe(wiersze, hide_index=True, width="stretch")
    st.caption("Po rozpoczęciu meczu widać tylko prognozę zapisaną wcześniej w dzienniku.")
    if sa_kursy:
        st.caption(f"Rynek to szanse wynikające ze środkowych kursów wielu bukmacherów, bez marży. ⚠️ oznacza różnicę "
                   f"co najmniej {DUZA_ROZNICA * 100:.0f} punktów procentowych. Zwykle znaczy to, że rynek wie coś, "
                   "czego nie wie model (kontuzje, składy), a nie że trafiła się okazja.")
    szczegoly_meczu(dzien, mecze)


def szczegoly_meczu(dzien, mecze):
    st.markdown("#### Kontuzje i składy")
    k1, k2, k3 = st.columns([2, 1, 1], vertical_alignment="bottom")
    po_id = {m["id"]: m for m in mecze}  # numery, bo dane meczu zmieniają się po pobraniu kontuzji
    m = po_id[k1.selectbox("Mecz", list(po_id), format_func=lambda i: f"{po_id[i]['dom']} – {po_id[i]['gosc']}")]
    if k2.button("Pobierz kontuzje dnia", width="stretch", help="Zwykle jedno zapytanie na wszystkie mecze."):
        try:
            if not backend.pobierz_nieobecnych(dzien)["zawodnicy"]:
                st.toast("API nie podaje żadnych nieobecnych w tym dniu.")
            st.session_state["mecze_dnia"] = (dzien, backend.mecze_dnia(dzien))
            st.rerun()
        except BLEDY as e:
            st.error(str(e))
    if k3.button("Pobierz składy", width="stretch", help="Jedno zapytanie. Składy pojawiają się krótko przed meczem."):
        try:
            st.session_state["sklady"] = (m["id"], backend.sklady(m["id"]))
        except BLEDY as e:
            st.error(str(e))
    if m["nieobecni"]:
        for kolumna, strona in zip(st.columns(2), ("dom", "gosc")):
            with kolumna:
                st.text(f"Nieobecni: {m[strona]}")
                if m["nieobecni"][strona]:
                    st.dataframe([{"Zawodnik": z["zawodnik"], "Status": z["status"], "Powód": z["powod"]}
                                  for z in m["nieobecni"][strona]], hide_index=True, width="stretch")
                else:
                    st.caption("API nikogo nie podaje. W mniejszych ligach może to oznaczać brak danych.")
        st.caption("Model nie uwzględnia nieobecnych. Gdy brakuje ważnych zawodników, traktuj prognozę ostrożniej.")
    numer, druzyny = st.session_state.get("sklady", (None, None))
    if numer == m["id"]:
        if not druzyny:
            st.info("Składów jeszcze nie ma.")
        for kolumna, d in zip(st.columns(2), druzyny):
            with kolumna:
                st.text(f"{d['druzyna']} ({d['ustawienie'] or 'ustawienie nieznane'})")
                st.dataframe([{"Nr": z["nr"], "Zawodnik": z["zawodnik"], "Pozycja": z["pozycja"]} for z in d["sklad"]],
                             hide_index=True, width="stretch", height=35 * (len(d["sklad"]) + 1) + 3)


# --- Tenis ---

def strona_tenis():
    czesci = {"Pojedynczy mecz": mecz_tenisowy, "Mecze dnia": mecze_dnia_tenis, "Ocena modelu": ocena_tenisa}
    czesci[st.radio("Tenis", list(czesci), horizontal=True, label_visibility="collapsed")]()


def mecze_dnia_tenis():
    k1, k2, k3, k4 = st.columns([2, 1, 1, 1], vertical_alignment="bottom")
    dzien = k1.date_input("Dzień", value=backend.dzisiaj(), format="DD.MM.YYYY")
    pokaz = k2.button("Pokaż mecze", width="stretch")
    kursy = k3.button("Pobierz kursy", width="stretch")
    zapisz = k4.button("Zapisz prognozy dnia", width="stretch", help="Zapisuje prognozy razem z kursami.")
    if pokaz or kursy or zapisz:
        st.session_state.pop("tenis_dnia", None)
        try:
            with st.spinner("Pobieram terminarz..."):
                if zapisz:
                    z = backend.zapisz_dzien_tenis(dzien)
                    st.success(f"Zapisane w dzienniku: {z['zapisane']}, pominięte: {z['pominiete']}. "
                               f"Mecze z kursami: {z['z_kursami']}.")
                    if z["blad_kursow"]:
                        st.warning(f"Nie udało się pobrać kursów: {z['blad_kursow']}")
                elif kursy:
                    try:
                        if not backend.odswiez_kursy_tenis(dzien)["mecze_z_kursami"]:
                            st.info("API nie ma jeszcze kursów na te mecze.")
                    except BladApi as e:
                        st.warning(f"Nie udało się pobrać kursów: {e}")
                st.session_state["tenis_dnia"] = (dzien, backend.mecze_dnia_tenis(dzien))
        except BLEDY as e:
            st.error(str(e))
    zapisany = st.session_state.get("tenis_dnia")
    if not zapisany or zapisany[0] != dzien:
        st.info("Wybierz dzień i kliknij „Pokaż mecze”. Zobaczysz single ATP i WTA.")
        return
    mecze = zapisany[1]
    if not mecze:
        st.info("Brak meczów ATP i WTA w tym dniu.")
        return
    sa_kursy = any(m["rynek"] for m in mecze)
    st.dataframe([{
        "Start": czas(m["start"]) if m["start"] else "nieustalony", "Turniej": f"{m['tour']} {m['turniej']}",
        "Nawierzchnia": NAWIERZCHNIE.get(m["nawierzchnia"], m["nawierzchnia"] or "?"), "Mecz": f"{m['a']} – {m['b']}",
        "1": procent(m["prognoza"] and m["prognoza"]["a"]), "2": procent(m["prognoza"] and m["prognoza"]["b"]),
        **({"Rynek 1 / 2": f"{procent(m['rynek']['a'])} / {procent(m['rynek']['b'])}" if m["rynek"] else "",
            "Największa różnica": opis_roznicy(m["roznica"])} if sa_kursy else {}),
        "Wynik": f"{m['wynik']} ({m['status']})" if m["wynik"] else "", "Dziennik": "✅" if m["w_dzienniku"] else "",
        "Uwagi": " ".join(m["uwagi"])} for m in mecze], hide_index=True, width="stretch")
    st.caption("Po rozpoczęciu meczu widać tylko prognozę zapisaną wcześniej w dzienniku.")
    if sa_kursy:
        st.caption("Rynek to szanse ze środkowych kursów, bez marży. Przy ⚠️ rynek zwykle wie coś, czego nie wie model, "
                   "na przykład o kontuzji.")


def ocena_tenisa():
    try:
        with st.spinner("Liczę..."):
            ocena = backend.ocena_tenisa()
    except BLEDY as e:
        st.info(f"Ocena czeka na dane. {e}")
        return
    st.dataframe([{"Cykl": tour, "Mecze": o["mecze"], "Od": o["od"], "Trafność": procent(o["trafnosc"]),
                   "Zapowiadana": procent(o["zapowiadana"]), "Log loss": f"{o['log_loss']:.3f}"}
                  for tour, o in ocena.items()], hide_index=True, width="stretch")
    st.caption("Najnowsze 20% meczów; każda prognoza korzysta tylko z wcześniejszych dni. Zgadywanie daje 50% i log loss "
               "0,693 (mniej = lepiej). Porównanie z bukmacherami zbiera Dziennik.")


NAWIERZCHNIE = {"Hard": "twarda", "Clay": "mączka", "Grass": "trawa", "Carpet": "dywan"}


def mecz_tenisowy():
    try:
        elo = backend.elo()
    except BLEDY as e:
        st.info(f"Tenis czeka na dane. Dodaj klucz API-Tennis w Ustawieniach i kliknij „Aktualizuj dane i model”. ({e})")
        return
    k1, k2 = st.columns(2)
    tour = k1.selectbox("Cykl", sorted({t for t, _ in elo.ostatni_mecz}))
    nawierzchnia = k2.selectbox("Nawierzchnia", sorted({n for t, n, _ in elo.mecze if t == tour and n}),
                                format_func=lambda n: NAWIERZCHNIE.get(n, n))
    gracze = sorted(g for t, g in elo.ostatni_mecz if t == tour)
    k1, k2 = st.columns(2)
    a = k1.selectbox("Pierwszy gracz", gracze, index=None, placeholder="Wybierz lub wpisz")
    b = k2.selectbox("Drugi gracz", gracze, index=None, placeholder="Wybierz lub wpisz")
    if not a or not b:
        return
    try:
        w = backend.prognoza_tenis(tour, nawierzchnia, a, b)
    except BLEDY as e:
        st.warning(str(e))
        return
    for o in w["ostrzezenia"]:
        st.warning(o)
    k1, k2, k3 = st.columns(3)
    k1.metric(f"Wygrana {a}", procent(w["a"]))
    k2.metric(f"Wygrana {b}", procent(w["b"]))
    k3.metric("Bilans spotkań", f"{w['h2h']['a']}–{w['h2h']['b']}")
    formularz_zapisu("tenis", lambda start, rozgrywki: backend.zapisz_tenis(backend.NowyTenis(
        tour=tour, nawierzchnia=nawierzchnia, a=a, b=b, start=start, rozgrywki=rozgrywki)))


# --- Dziennik ---

def pokaz_podsumowanie(p):
    st.markdown(f"**{'⚽ Piłka' if p['sport'] == 'pilka' else '🎾 Tenis'}**")
    m = p["model"]
    k1, k2, k3 = st.columns(3)
    k1.metric("Rozliczone / zapisane", f"{m['mecze'] if m else 0} / {p['zapisane']}")
    k2.metric("Trafność", procent(m and m["trafnosc"]))
    k3.metric("Zapowiadana trafność", procent(m and m["oczekiwana_trafnosc"]),
              help="Przy wiarygodnych procentach obie trafności są z czasem podobne.")
    por = p["porownanie_z_kursami"]
    if por:
        model, rynek = por["model"], por["bukmacherzy"]
        st.caption(f"Mecze z kursami: {model['mecze']}. Log loss (mniej = lepiej): "
                   f"model {model['log_loss']:.3f}, bukmacherzy {rynek['log_loss']:.3f}.")


def wykres_skutecznosci(przebieg):
    ciemny = st.context.theme.type == "dark"
    kolory = ["#338ced", "#e76624"] if ciemny else ["#257de0", "#f47230"]
    serie = {"trafnosc": "Rzeczywista", "oczekiwana_trafnosc": "Zapowiadana"}
    szeroka = pd.DataFrame(przebieg)
    szeroka["dzien"] = pd.to_datetime(szeroka["dzien"])
    dluga = szeroka.melt(["dzien", "mecze"], list(serie), "seria", "wartosc").replace({"seria": serie})
    x = alt.X("dzien:T", title=None, axis=alt.Axis(format="%d.%m", grid=False, tickCount=8))
    najblizszy = alt.selection_point(nearest=True, on="pointerover", fields=["dzien"], empty=False, clear="pointerout")
    linie = alt.Chart(dluga).mark_line(strokeWidth=2).encode(
        x=x, y=alt.Y("wartosc:Q", title=None, axis=alt.Axis(format=".0%", tickCount=5), scale=alt.Scale(zero=False, padding=12)),
        color=alt.Color("seria:N", title=None, scale=alt.Scale(domain=list(serie.values()), range=kolory),
                        legend=alt.Legend(orient="top", symbolType="stroke")),
        strokeDash=alt.StrokeDash("seria:N", title=None, legend=None,
                                  scale=alt.Scale(domain=list(serie.values()), range=[[1, 0], [5, 4]])))
    punkty = linie.mark_point(size=70, filled=True).encode(
        opacity=alt.condition(najblizszy, alt.value(1), alt.value(0)), strokeDash=alt.value([1, 0]))
    celownik = alt.Chart(szeroka).mark_rule(strokeWidth=1, color="#9c9c9c").encode(
        x=x, opacity=alt.condition(najblizszy, alt.value(1), alt.value(0)),
        tooltip=[alt.Tooltip("dzien:T", title="Dzień", format="%d.%m.%Y"), alt.Tooltip("trafnosc:Q", title="Rzeczywista", format=".1%"),
                 alt.Tooltip("oczekiwana_trafnosc:Q", title="Zapowiadana", format=".1%"),
                 alt.Tooltip("mecze:Q", title="Mecze łącznie")]).add_params(najblizszy)
    st.altair_chart(alt.layer(linie, punkty, celownik).properties(height=260), width="stretch")


def szczegoly_skutecznosci(d, sport):
    rozgrywki = d.wedlug_rozgrywek(sport)
    if not rozgrywki:
        return
    przebieg = d.przebieg(sport)
    st.markdown("#### Trafność narastająco")
    if len(przebieg) >= 2:
        wykres_skutecznosci(przebieg)
        st.caption("Linie powinny się zbliżać. Jeśli zapowiadana jest stale wyżej, model jest zbyt pewny siebie.")
    else:
        st.info("Wykres pojawi się po rozliczeniu co najmniej 10 meczów z różnych dni.")
    st.markdown("#### Według rozgrywek")
    st.dataframe([{
        "Rozgrywki": r["rozgrywki"], "Mecze": r["mecze"], "Trafność": procent(r["trafnosc"]),
        "Zapowiadana": procent(r["oczekiwana_trafnosc"]), "Z kursami": r["z_kursami"],
        "Log loss: model": f"{r['model_na_kursach']['log_loss']:.3f}" if r["z_kursami"] else "–",
        "Log loss: rynek": f"{r['bukmacherzy']['log_loss']:.3f}" if r["z_kursami"] else "–",
    } for r in rozgrywki], hide_index=True, width="stretch")
    if sum(r["mecze"] for r in rozgrywki) < 200:
        st.caption("Przy mniej niż około 200 meczach wyniki w dużej mierze zależą od przypadku.")


def edycja_wpisu(wpisy):
    otwarte = {w["id"]: w for w in wpisy if w["wynik"] is None}
    if not otwarte:
        return
    st.markdown("#### Uzupełnij wpis")
    w = otwarte[st.selectbox("Mecz", list(otwarte), format_func=lambda i: (
        f"{czas(otwarte[i]['start'])} · {otwarte[i]['strona_a']} – {otwarte[i]['strona_b']}"))]
    remis = w["p_remis"] is not None
    przed = datetime.fromisoformat(w["start"]) > datetime.now(backend.STREFA)
    if przed:
        with st.form(f"kursy_{w['id']}"):
            kolumny = st.columns(3 if remis else 2)
            ka = kolumny[0].number_input(f"Kurs: {w['strona_a']}", min_value=1.01, value=w["kurs_a"], placeholder="np. 2.10")
            kx = kolumny[1].number_input("Kurs: remis", min_value=1.01, value=w["kurs_remis"], placeholder="np. 3.40") if remis else None
            kb = kolumny[-1].number_input(f"Kurs: {w['strona_b']}", min_value=1.01, value=w["kurs_b"], placeholder="np. 3.20")
            if st.form_submit_button("Zapisz kursy"):
                if None in (ka, kb) or (remis and kx is None):
                    st.error("Wpisz wszystkie kursy.")
                else:
                    wykonaj(lambda: backend.dziennik().ustaw_kursy(w["id"], ka, kb, kx))
    with st.form(f"wynik_{w['id']}"):
        opcje = {"anulowany": "Mecz odwołany"}
        if not przed:
            opcje = {"a": f"Wygrana {w['strona_a']}", **({"remis": "Remis"} if remis else {}),
                     "b": f"Wygrana {w['strona_b']}", **opcje}
        wynik = st.radio("Wynik" + (" po 90 minutach" if remis else ""), list(opcje), format_func=opcje.get, horizontal=True)
        if st.form_submit_button("Zapisz wynik"):
            wykonaj(lambda: backend.dziennik().ustaw_wynik(w["id"], wynik))


def wykonaj(akcja):
    try:
        akcja()
    except BLEDY as e:
        st.error(str(e))
    else:
        st.rerun()


def strona_dziennik():
    if st.button("Pobierz wyniki meczów"):
        for sport, rozlicz in (("Piłka", backend.rozlicz), ("Tenis", backend.rozlicz_tenis)):
            try:
                r = rozlicz()
                st.success(f"{sport}: rozliczone {r['rozliczone']}, nadal czekają {r['nadal_oczekuja']}.")
            except BLEDY as e:
                st.error(f"{sport}: {e}")
    d = backend.dziennik()
    wpisy = d.lista(limit=1000)
    if not wpisy:
        st.info("Dziennik jest pusty. Zapisz pierwszą prognozę na stronie meczu albo w meczach dnia.")
        return
    for kolumna, sport in zip(st.columns(2), ("pilka", "tenis")):
        with kolumna:
            pokaz_podsumowanie(d.podsumowanie(sport))
    sporty = [s for s in ("pilka", "tenis") if any(w["sport"] == s and w["wynik"] in ("a", "remis", "b") for w in wpisy)]
    if sporty:
        sport = sporty[0] if len(sporty) == 1 else st.radio(
            "Szczegóły", sporty, format_func={"pilka": "⚽ Piłka", "tenis": "🎾 Tenis"}.get, horizontal=True)
        szczegoly_skutecznosci(d, sport)
    st.markdown("#### Wszystkie prognozy")
    nazwy = {None: "czeka", "remis": "remis", "anulowany": "odwołany"}
    st.dataframe([{
        "Start": czas(w["start"]), "Sport": "⚽" if w["sport"] == "pilka" else "🎾", "Rozgrywki": w["rozgrywki"] or "",
        "Mecz": f"{w['strona_a']} – {w['strona_b']}",
        "1": procent(w["p_a"]), "X": procent(w["p_remis"]), "2": procent(w["p_b"]),
        "Kursy": " / ".join(f"{k:.2f}" for k in (w["kurs_a"], w["kurs_remis"], w["kurs_b"]) if k),
        "Wynik": nazwy.get(w["wynik"]) or w[f"strona_{w['wynik']}"],
    } for w in wpisy], hide_index=True, width="stretch")
    edycja_wpisu(wpisy)


# --- Ustawienia ---

def sprawdz_pilke():
    k = backend.sprawdz_klucz_pilka()
    return f"Klucz działa. Plan {k['plan']}, dziś zużyto {k['zuzyte']} z {k['limit']} zapytań."


def sprawdz_tenis():
    cykle = backend.sprawdz_klucz_tenis()
    if not cykle:
        raise ValueError("Twój plan API-Tennis nie obejmuje singli ATP ani WTA.")
    return f"Klucz działa. Dostępne cykle: {', '.join(cykle)}."


def sprawdz_gemini():
    try:
        return f"Klucz działa. Model: {gemini.sprawdz()}."
    except Exception as e:  # biblioteka Google ma wiele rodzajów błędów
        raise ValueError(f"Gemini: {e}")


def pole_klucza(nazwa, tytul, opis, sprawdz):
    jest = ustawienia.klucz(nazwa) is not None
    with st.container(border=True):
        st.markdown(f"**{tytul}** · {'✅ zapisany' if jest else '➖ brak'}")
        st.caption(opis)
        with st.form(f"klucz_{nazwa}", clear_on_submit=True, border=False):
            wartosc = st.text_input("Nowy klucz", type="password", autocomplete="off",
                                    placeholder="Wklej, aby zastąpić obecny" if jest else "Wklej klucz")
            zapisano = st.form_submit_button("Zapisz klucz")
        if zapisano:
            try:
                ustawienia.zapisz_klucz(nazwa, wartosc)
            except (ValueError, OSError) as e:
                st.error(str(e))
            else:
                st.session_state["po_zapisie"] = nazwa
                st.rerun()
        if not jest:
            return
        k1, k2 = st.columns(2)
        test = k1.button("Sprawdź klucz", key=f"test_{nazwa}", width="stretch")
        if k2.button("Usuń klucz", key=f"usun_{nazwa}", width="stretch"):
            ustawienia.usun_klucz(nazwa)
            st.rerun()
        # Nowy klucz sprawdzamy od razu, żeby pomyłka wyszła tutaj, a nie przy meczu.
        if test or st.session_state.pop("po_zapisie" if st.session_state.get("po_zapisie") == nazwa else "-", None):
            try:
                with st.spinner("Sprawdzam..."):
                    st.success(sprawdz())
            except BLEDY as e:
                st.error(f"Klucz jest zapisany, ale sprawdzenie się nie udało. {e}")


@st.fragment(run_every=3)
def panel_aktualizacji():
    st.markdown("#### Dane i model")
    trwa, s = aktualizacja.trwa(), aktualizacja.stan()
    # Po zakończeniu odświeżamy całą stronę, bo zmieniły się też nazwy drużyn.
    if st.session_state.get("aktualizacja_trwala") and not trwa:
        st.session_state["aktualizacja_trwala"] = False
        st.rerun()
    st.session_state["aktualizacja_trwala"] = trwa
    if not trwa and not s:
        st.write("Pobiera wyniki, uczy model, rozlicza dziennik i zapisuje prognozy z kursami na dziś i jutro. "
                 "Wystarczy raz dziennie.")
    if trwa:
        st.info(f"Trwa: {s.get('etap', 'uruchamianie')}. Możesz normalnie korzystać z aplikacji.")
        st.code(aktualizacja.koniec_dziennika() or "...", language=None)
        if st.button("Zatrzymaj", help="Pobrane dane zostaną, resztę można dokończyć później."):
            aktualizacja.zatrzymaj()
        return
    if s.get("koniec"):
        st.write(f"Ostatnia aktualizacja: {czas(s['koniec'])}. {s['komunikat']}")
    elif s:
        st.warning("Poprzednia aktualizacja została przerwana. Pobrane dane są zapisane.")
    klucz = any(ustawienia.klucz(k) for k in ("FOOTBALL_API_KEY", "TENNIS_API_KEY"))
    if st.button("Aktualizuj dane i model", type="primary", disabled=not klucz,
                 help=None if klucz else "Najpierw dodaj klucz API-Football albo API-Tennis."):
        aktualizacja.uruchom()
        st.session_state["aktualizacja_trwala"] = True
        st.rerun(scope="fragment")


def strona_ustawienia():
    st.caption("Klucze są zapisane tylko na tym komputerze, w pliku .env, którego git nie wysyła. "
               "Aplikacja nigdy nie pokazuje zapisanego klucza.")
    k1, k2, k3 = st.columns(3)
    with k1:
        pole_klucza("FOOTBALL_API_KEY", "⚽ API-Football", "Mecze dnia, nazwy drużyn i wyniki. "
                    "Klucz znajdziesz na dashboard.api-football.com.", sprawdz_pilke)
    with k2:
        pole_klucza("TENNIS_API_KEY", "🎾 API-Tennis", "Historia, mecze dnia i kursy ATP i WTA. "
                    "Klucz znajdziesz po zalogowaniu na api-tennis.com.", sprawdz_tenis)
    with k3:
        pole_klucza("GEMINI_API_KEY", "🤖 Google Gemini", "Komentarze AI (opcjonalnie). "
                    "Klucz utworzysz na aistudio.google.com/apikey.", sprawdz_gemini)

    panel_aktualizacji()

    st.markdown("#### Nazwy drużyn")
    try:
        znane, bez_nazwy = backend.druzyny_w_bazie()
        pary = backend.wyszukiwarka.zapytania_o_nazwy(backend.cechy.DB_NAME) if bez_nazwy else []
    except BLEDY as e:
        st.error(str(e))
        return
    st.write(f"Wyszukiwarka zna {len(znane)} z {len(znane) + bez_nazwy} drużyn w bazie.")
    if not pary:
        return
    if st.button(f"Pobierz brakujące nazwy (do {len(pary)} zapytań)", disabled=not ustawienia.klucz("FOOTBALL_API_KEY")):
        pasek = st.progress(0.0, "Pobieram nazwy. Przy limicie na minutę może to potrwać kilka minut.")
        try:
            w = backend.pobierz_nazwy(pasek.progress)
            st.success(f"Gotowe. Wyszukiwarka zna {w['z_nazwa']} drużyn, bez nazwy zostało {w['bez_nazwy']}.")
        except BLEDY as e:
            st.error(f"Przerwano: {e} Pobrane nazwy są zapisane, resztę możesz pobrać później.")


STRONY = {"⚽ Mecz": strona_mecz, "📅 Mecze dnia": strona_mecze_dnia,
          "🎾 Tenis": strona_tenis, "📒 Dziennik": strona_dziennik, "⚙️ Ustawienia": strona_ustawienia}

st.title("Analizy meczowe")
# Zwykłe zakładki uruchamiałyby kod wszystkich stron naraz.
strona = st.segmented_control("Strona", list(STRONY), default="⚽ Mecz", label_visibility="collapsed")
STRONY[strona or "⚽ Mecz"]()
