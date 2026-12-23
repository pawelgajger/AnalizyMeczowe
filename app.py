import os
import requests
from dotenv import load_dotenv
import google.generativeai as genai
import streamlit as st
from streamlit_searchbox import st_searchbox

from cechy import DB_NAME, MODEL_FILENAME, Historia, liczba, prognozuj, wczytaj_mecze, wczytaj_model

# --- Konfiguracja strony Streamlit ---
st.set_page_config(page_title="⚽ AI Football Predictor", layout="wide")

# Wczytanie kluczy
load_dotenv()
API_KEY = os.environ.get("FOOTBALL_API_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

API_HOST = "v3.football.api-sports.io"
headers = {'x-rapidapi-host': API_HOST, 'x-rapidapi-key': API_KEY}

if GEMINI_API_KEY:
    genai.configure(api_key=GEMINI_API_KEY)
    ai_model = genai.GenerativeModel('gemini-2.5-flash')
else:
    ai_model = None

# --- Wczytywanie modelu i danych ---
# Czas modyfikacji pliku jest kluczem cache: po pobraniu danych lub treningu
# aplikacja sama wczyta nową wersję.
@st.cache_resource(max_entries=1)
def load_model(zmieniono):
    return wczytaj_model()

@st.cache_resource(max_entries=1)
def load_historia(zmieniono):
    return Historia.z_meczow(wczytaj_mecze())

# --- NOWA FUNKCJA WYSZUKIWANIA DLA DROPDOWNA ---
def search_teams_api(searchterm: str):
    """Funkcja wywoływana dynamicznie podczas wpisywania tekstu."""
    if not searchterm or len(searchterm) < 3:
        return [] # Zwraca pustą listę, dopóki nie ma min. 3 liter
    
    url = f"https://{API_HOST}/teams"
    params = {'search': searchterm}
    try:
        response = requests.get(url, headers=headers, params=params, timeout=15)
        response.raise_for_status()
        data = response.json()
        teams = data.get('response', [])
        
        # Oczekiwany format przez st_searchbox: [(etykieta_do_wyswietlenia, wartosc_do_zwrocenia), ...]
        return [
            (f"{t['team']['name']} ({t['team']['country']})", (t['team']['id'], t['team']['name'])) 
            for t in teams
        ]
    except Exception as e:
        print(f"Błąd wyszukiwania: {e}")
        return []

# --- GUI Streamlit ---
st.title("⚽ AI Football Predictor & Analyst")
st.markdown("Zacznij wpisywać nazwę drużyny (minimum 3 litery), a po chwili pojawi się lista podpowiedzi.")

try:
    model = load_model(os.path.getmtime(MODEL_FILENAME))
    historia = load_historia(os.path.getmtime(DB_NAME))
except Exception as e:
    st.error(f"Błąd ładowania modeli lub bazy danych: {e}")
    st.stop()

# Zastąpienie st.text_input nowymi, inteligentnymi polami wyszukiwania
col1, col2 = st.columns(2)
with col1:
    st.markdown("**GOSPODARZ**")
    home_team_data = st_searchbox(
        search_teams_api,
        key="home_search",
        placeholder="Wpisz np. Real..."
    )

with col2:
    st.markdown("**GOŚĆ**")
    away_team_data = st_searchbox(
        search_teams_api,
        key="away_search",
        placeholder="Wpisz np. Barcelona..."
    )

if st.button("Analizuj Mecz 🚀", use_container_width=True):
    if not home_team_data or not away_team_data:
        st.warning("Wybierz poprawnie obie drużyny z rozwijanej listy podpowiedzi!")
    else:
        # Rozpakowanie tupli zwróconej przez st_searchbox (id, name)
        home_id, home_name = home_team_data
        away_id, away_name = away_team_data

        with st.spinner('Przetwarzanie danych historycznych i analizowanie...'):
            try:
                w = prognozuj(model, historia, home_id, away_id, home_name, away_name)
            except ValueError as e:
                st.warning(str(e))
                st.stop()

            # --- WYŚWIETLANIE WYNIKÓW ---
            st.divider()
            st.subheader(f"🏟️ {home_name} vs {away_name}")
            for ostrzezenie in w["ostrzezenia"]:
                st.warning(ostrzezenie)

            st.markdown("### 📊 Predykcja modelu")
            col_p1, col_p2, col_p3 = st.columns(3)
            col_p1.metric(f"Wygrana {home_name}", f"{w['dom']*100:.1f}%")
            col_p2.metric("Remis", f"{w['remis']*100:.1f}%")
            col_p3.metric(f"Wygrana {away_name}", f"{w['gosc']*100:.1f}%")

            st.progress(w["dom"], text=f"Szansa {home_name}")

            fd, fg = w["forma_dom"], w["forma_gosc"]
            _, h2h_home, h2h_draw, h2h_away = w["h2h"]
            st.caption(f"Elo: {w['elo_dom']:.0f} – {w['elo_gosc']:.0f} · "
                       f"śr. gole (5 meczów): {liczba(fd['goals_scored'])} – {liczba(fg['goals_scored'])} · "
                       f"śr. xG: {liczba(fd['xg'])} – {liczba(fg['xg'])}")

            st.markdown("### 🤖 Komentarz Eksperta AI (Gemini)")
            if ai_model:
                prompt = f"Jako ekspert piłkarski przeanalizuj mecz {home_name} vs {away_name}. Szanse z mojego modelu: Wygrywa {home_name} ({w['dom']*100:.1f}%), Remis ({w['remis']*100:.1f}%), Wygrywa {away_name} ({w['gosc']*100:.1f}%). Elo: {w['elo_dom']:.0f} vs {w['elo_gosc']:.0f}. Śr gole {home_name}: {liczba(fd['goals_scored'])}, xG: {liczba(fd['xg'])}. Śr gole {away_name}: {liczba(fg['goals_scored'])}, xG: {liczba(fg['xg'])}. H2H (wygrane-remisy-porażki {home_name}): {h2h_home}-{h2h_draw}-{h2h_away}. Krótki komentarz analityczny. Nie wymyślaj dodatkowych statystyk."
                try:
                    st.info(ai_model.generate_content(prompt).text)
                except Exception as e:
                    st.warning(f"Komentarz AI niedostępny: {e}")
            else:
                st.warning("Brak klucza Gemini API w .env")

# uruchomienie skryptu -> streamlit run app.py
