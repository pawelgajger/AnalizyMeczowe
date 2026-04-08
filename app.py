import os
import requests
import sqlite3
import pandas as pd
import numpy as np
import joblib
from datetime import datetime
from dotenv import load_dotenv
import google.generativeai as genai
import streamlit as st
from streamlit_searchbox import st_searchbox # NOWY IMPORT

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

# --- Wczytywanie modeli i danych ---
@st.cache_resource
def load_models():
    return joblib.load('xgboost_model.joblib'), joblib.load('scaler.joblib')

@st.cache_data
def load_all_historical_data():
    conn = sqlite3.connect("sports_data.db")
    query = """
    SELECT 
        m.match_id, m.match_date, m.home_team_id, m.away_team_id, m.home_goals, m.away_goals,
        s_home.possession AS home_possession, s_home.shots_on_goal AS home_shots_on_goal, 
        s_home.shots_total AS home_shots_total, s_home.corners AS home_corners, s_home.expected_goals AS home_xg,
        s_away.possession AS away_possession, s_away.shots_on_goal AS away_shots_on_goal, 
        s_away.shots_total AS away_shots_total, s_away.corners AS away_corners, s_away.expected_goals AS away_xg
    FROM matches m
    LEFT JOIN match_stats s_home ON m.match_id = s_home.match_id AND m.home_team_id = s_home.team_id
    LEFT JOIN match_stats s_away ON m.match_id = s_away.match_id AND m.away_team_id = s_away.team_id
    """
    df = pd.read_sql_query(query, conn)
    conn.close()
    
    df['match_date'] = pd.to_datetime(df['match_date'])
    df = df.sort_values(by='match_date').fillna(0)

    def get_result(row):
        if row['home_goals'] > row['away_goals']: return 2
        elif row['home_goals'] == row['away_goals']: return 1
        else: return 0
    df['result'] = df.apply(get_result, axis=1)
    df['home_points'] = df['result'].apply(lambda x: 3 if x == 2 else (1 if x == 1 else 0))
    df['away_points'] = df['result'].apply(lambda x: 3 if x == 0 else (1 if x == 1 else 0))
    return df

# --- NOWA FUNKCJA WYSZUKIWANIA DLA DROPDOWNA ---
def search_teams_api(searchterm: str):
    """Funkcja wywoływana dynamicznie podczas wpisywania tekstu."""
    if not searchterm or len(searchterm) < 3:
        return [] # Zwraca pustą listę, dopóki nie ma min. 3 liter
    
    url = f"https://{API_HOST}/teams"
    params = {'search': searchterm}
    try:
        response = requests.get(url, headers=headers, params=params)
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

# --- Funkcje analityczne ML ---
def get_rolling_averages(all_matches_df, team_id, match_date, n_matches=5):
    team_matches = all_matches_df[
        ((all_matches_df['home_team_id'] == team_id) | (all_matches_df['away_team_id'] == team_id)) &
        (all_matches_df['match_date'] < match_date)
    ].tail(n_matches)
    if len(team_matches) < n_matches:
        return pd.Series([0] * 8) 
    avg_points, avg_goals_scored, avg_goals_conceded, avg_possession, avg_shots_on_goal, avg_shots_total, avg_corners, avg_xg = 0, 0, 0, 0, 0, 0, 0, 0
    for _, row in team_matches.iterrows():
        if row['home_team_id'] == team_id:
            avg_points += row['home_points']
            avg_goals_scored += row['home_goals']
            avg_goals_conceded += row['away_goals']
            avg_possession += row['home_possession']
            avg_shots_on_goal += row['home_shots_on_goal']
            avg_shots_total += row['home_shots_total']
            avg_corners += row['home_corners']
            avg_xg += row['home_xg'] 
        else:
            avg_points += row['away_points']
            avg_goals_scored += row['away_goals']
            avg_goals_conceded += row['home_goals']
            avg_possession += row['away_possession']
            avg_shots_on_goal += row['away_shots_on_goal']
            avg_shots_total += row['away_shots_total']
            avg_corners += row['away_corners']
            avg_xg += row['away_xg'] 
    num_games = len(team_matches)
    return pd.Series([avg_points/num_games, avg_goals_scored/num_games, avg_goals_conceded/num_games, avg_possession/num_games, avg_shots_on_goal/num_games, avg_shots_total/num_games, avg_corners/num_games, avg_xg/num_games])

def get_h2h_stats(all_matches_df, home_team_id, away_team_id, match_date):
    h2h_matches = all_matches_df[(all_matches_df['home_team_id'] == home_team_id) & (all_matches_df['away_team_id'] == away_team_id) & (all_matches_df['match_date'] < match_date)]
    if len(h2h_matches) == 0: return 0.5, 0, 0, 0, 0 
    home_wins = h2h_matches[h2h_matches['result'] == 2].shape[0]
    draws = h2h_matches[h2h_matches['result'] == 1].shape[0]
    away_wins = h2h_matches[h2h_matches['result'] == 0].shape[0]
    return home_wins / len(h2h_matches), len(h2h_matches), home_wins, draws, away_wins

# --- GUI Streamlit ---
st.title("⚽ AI Football Predictor & Analyst")
st.markdown("Zacznij wpisywać nazwę drużyny (minimum 3 litery), a po chwili pojawi się lista podpowiedzi.")

try:
    model, scaler = load_models()
    historical_data = load_all_historical_data()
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
            current_date = pd.Timestamp.now(tz='UTC')
            home_form = get_rolling_averages(historical_data, home_id, current_date)
            away_form = get_rolling_averages(historical_data, away_id, current_date)
            h2h_perc, h2h_matches_count, h2h_home, h2h_draw, h2h_away = get_h2h_stats(historical_data, home_id, away_id, current_date)

            features = [home_form[0], home_form[1], home_form[2], home_form[3], home_form[4], home_form[5], home_form[6], home_form[7],
                        away_form[0], away_form[1], away_form[2], away_form[3], away_form[4], away_form[5], away_form[6], away_form[7], h2h_perc]
            
            features_scaled = scaler.transform([features])
            probabilities = model.predict_proba(features_scaled)[0]

            # --- WYŚWIETLANIE WYNIKÓW ---
            st.divider()
            st.subheader(f"🏟️ {home_name} vs {away_name}")
            
            st.markdown("### 📊 Predykcja Modelu XGBoost")
            col_p1, col_p2, col_p3 = st.columns(3)
            col_p1.metric(f"Wygrana {home_name}", f"{probabilities[2]*100:.1f}%")
            col_p2.metric("Remis", f"{probabilities[1]*100:.1f}%")
            col_p3.metric(f"Wygrana {away_name}", f"{probabilities[0]*100:.1f}%")

            st.progress(float(probabilities[2]), text=f"Szansa {home_name}")

            st.markdown("### 🤖 Komentarz Eksperta AI (Gemini)")
            if ai_model:
                prompt = f"Jako ekspert piłkarski przeanalizuj mecz {home_name} vs {away_name}. Szanse z mojego modelu: Wygrywa {home_name} ({probabilities[2]*100:.1f}%), Remis ({probabilities[1]*100:.1f}%), Wygrywa {away_name} ({probabilities[0]*100:.1f}%). Śr gole {home_name}: {home_form[1]:.2f}, xG: {home_form[7]:.2f}. Śr gole {away_name}: {away_form[1]:.2f}, xG: {away_form[7]:.2f}. H2H wygrane: {h2h_home}-{h2h_draw}-{h2h_away}. Krótki komentarz analityczny."
                response = ai_model.generate_content(prompt)
                st.info(response.text)
            else:
                st.warning("Brak klucza Gemini API w .env")

# uruchomienie skryptu -> streamlit run app.py 