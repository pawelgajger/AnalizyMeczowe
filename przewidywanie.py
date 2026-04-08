import os
import requests
import sqlite3
import pandas as pd
import numpy as np
import joblib
from datetime import datetime
from dotenv import load_dotenv
import google.generativeai as genai

# Wczytanie zmiennych środowiskowych z pliku .env
load_dotenv()

# --- Konfiguracja ---
DB_NAME = "sports_data.db"
MODEL_FILENAME = 'xgboost_model.joblib'
SCALER_FILENAME = 'scaler.joblib'
N_MATCHES_FORM = 5

# --- Konfiguracja API ---
API_KEY = os.environ.get("FOOTBALL_API_KEY")
API_HOST = "v3.football.api-sports.io"
headers = {
    'x-rapidapi-host': API_HOST,
    'x-rapidapi-key': API_KEY
}

# --- Konfiguracja AI ---
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
if GEMINI_API_KEY:
    genai.configure(api_key=GEMINI_API_KEY)
    ai_model = genai.GenerativeModel('gemini-2.5-flash')
else:
    ai_model = None

def get_rolling_averages(all_matches_df, team_id, match_date, n_matches=N_MATCHES_FORM):
    team_matches = all_matches_df[
        ((all_matches_df['home_team_id'] == team_id) | (all_matches_df['away_team_id'] == team_id)) &
        (all_matches_df['match_date'] < match_date)
    ].tail(n_matches)

    if len(team_matches) < n_matches:
        print(f"OSTRZEŻENIE: Znaleziono tylko {len(team_matches)} meczów historycznych dla drużyny ID {team_id}. Forma może być niedokładna.")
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
    return pd.Series([
        avg_points / num_games, avg_goals_scored / num_games, avg_goals_conceded / num_games,
        avg_possession / num_games, avg_shots_on_goal / num_games, avg_shots_total / num_games,
        avg_corners / num_games, avg_xg / num_games
    ])

def get_h2h_stats(all_matches_df, home_team_id, away_team_id, match_date):
    h2h_matches = all_matches_df[
        (all_matches_df['home_team_id'] == home_team_id) & 
        (all_matches_df['away_team_id'] == away_team_id) &
        (all_matches_df['match_date'] < match_date)
    ]
    
    if len(h2h_matches) == 0:
        return 0.5, 0, 0, 0, 0 

    home_wins = h2h_matches[h2h_matches['result'] == 2].shape[0]
    draws = h2h_matches[h2h_matches['result'] == 1].shape[0]
    away_wins = h2h_matches[h2h_matches['result'] == 0].shape[0]
    total_matches = len(h2h_matches)
    
    return home_wins / total_matches, total_matches, home_wins, draws, away_wins

def load_all_historical_data():
    print("Wczytywanie danych historycznych z bazy...")
    conn = sqlite3.connect(DB_NAME)
    query = """
    SELECT 
        m.match_id, m.league_id, m.season, m.match_date,
        m.home_team_id, m.away_team_id, m.home_goals, m.away_goals,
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
    df = df.sort_values(by='match_date')
    df = df.fillna(0)

    def get_result(row):
        if row['home_goals'] > row['away_goals']: return 2
        elif row['home_goals'] == row['away_goals']: return 1
        else: return 0
    df['result'] = df.apply(get_result, axis=1)
    
    def get_points(result, team_type):
        if team_type == 'home':
            if result == 2: return 3
            if result == 1: return 1
            return 0
        else:
            if result == 0: return 3
            if result == 1: return 1
            return 0
            
    df['home_points'] = df['result'].apply(lambda x: get_points(x, 'home'))
    df['away_points'] = df['result'].apply(lambda x: get_points(x, 'away'))
    print(f"Wczytano {len(df)} meczów historycznych.")
    return df

def find_team_id_by_name(team_name_query):
    print(f"\nWyszukiwanie ID dla: '{team_name_query}'...")
    url = f"https://{API_HOST}/teams"
    params = {'search': team_name_query}
    try:
        response = requests.get(url, headers=headers, params=params)
        response.raise_for_status()
        data = response.json()
        teams_found = data.get('response', [])
        
        if not teams_found:
            print("Nie znaleziono drużyny o tej nazwie.")
            return None
        
        print("Znalezione drużyny:")
        results = {}
        for i, item in enumerate(teams_found):
            team_info = item['team']
            print(f"  {i+1}. ID: {team_info['id']}, Nazwa: {team_info['name']}, Kraj: {team_info['country']}")
            results[i+1] = {'id': team_info['id'], 'name': team_info['name']}

        if len(results) == 1:
             print(f"Automatycznie wybrano: {results[1]['name']} (ID: {results[1]['id']})")
             return results[1]['id'], results[1]['name']

        while True:
            try:
                choice_str = input(f"Wybierz numer drużyny (1-{len(results)} lub 0 aby anulować): ")
                choice_num = int(choice_str)

                if choice_num == 0:
                    print("Anulowano wybór.")
                    return None, None 

                if 1 <= choice_num <= len(results):
                    selected_team = results[choice_num]
                    print(f"Wybrano: {selected_team['name']} (ID: {selected_team['id']})")
                    return selected_team['id'], selected_team['name']
                else:
                    print("Nieprawidłowy numer. Spróbuj ponownie.")

            except ValueError:
                print("Nieprawidłowe wejście. Proszę wprowadzić numer.")
            except KeyError:
                 print("Wystąpił wewnętrzny błąd przy wyborze drużyny.")
                 return None, None

    except requests.exceptions.HTTPError as e:
         print(f"Błąd API {e.response.status_code}. Sprawdź klucz API lub limit zapytań.")
         return None
    except requests.exceptions.RequestException as e:
        print(f"Błąd połączenia podczas wyszukiwania drużyny: {e}")
        return None

def generate_ai_commentary(home_team_name, away_team_name, probabilities, home_form, away_form, h2h_stats):
    if not ai_model:
        return "Moduł AI wyłączony. Brak klucza GEMINI_API_KEY w pliku .env."
        
    prompt = f"""
    Jako ekspert piłkarski przeanalizuj nadchodzący mecz {home_team_name} vs {away_team_name}.
    Mój model uczenia maszynowego wygenerował następujące prawdopodobieństwa:
    - Wygrana {home_team_name}: {probabilities[2]*100:.1f}%
    - Remis: {probabilities[1]*100:.1f}%
    - Wygrana {away_team_name}: {probabilities[0]*100:.1f}%
    
    Statystyki {home_team_name} z ostatnich 5 meczów:
    Śr. Gole zdobyte: {home_form[1]:.2f}, Śr. Gole stracone: {home_form[2]:.2f}, Śr. xG: {home_form[7]:.2f}
    
    Statystyki {away_team_name} z ostatnich 5 meczów:
    Śr. Gole zdobyte: {away_form[1]:.2f}, Śr. Gole stracone: {away_form[2]:.2f}, Śr. xG: {away_form[7]:.2f}
    
    H2H (liczba meczów: {h2h_stats[1]}): Wygrane gospodarzy: {h2h_stats[2]}, Remisy: {h2h_stats[3]}, Wygrane gości: {h2h_stats[4]}.
    
    Na podstawie tych danych, napisz krótki (maksymalnie 3 akapity), profesjonalny komentarz analityczny dotyczący tego, jak może przebiegać spotkanie. Nie wymyślaj dodatkowych statystyk. Zwróć uwagę na wskaźnik xG.
    """
    
    try:
        response = ai_model.generate_content(prompt)
        return response.text
    except Exception as e:
        return f"Wystąpił błąd podczas generowania komentarza AI: {str(e)}"

def predict_match(home_team_id, away_team_id, home_team_name, away_team_name, historical_data):
    print(f"\nAnaliza meczu: {home_team_name} (ID {home_team_id}) vs {away_team_name} (ID {away_team_id})")
    
    current_date = pd.Timestamp.now(tz='UTC')

    print("Obliczanie formy...")
    home_form = get_rolling_averages(historical_data, home_team_id, current_date)
    away_form = get_rolling_averages(historical_data, away_team_id, current_date)
    
    print("Obliczanie H2H...")
    h2h_perc, h2h_matches_count, h2h_home, h2h_draw, h2h_away = get_h2h_stats(historical_data, home_team_id, away_team_id, current_date)
    h2h_stats_tuple = (h2h_perc, h2h_matches_count, h2h_home, h2h_draw, h2h_away)

    features = [
        home_form[0], home_form[1], home_form[2], home_form[3], home_form[4], home_form[5], home_form[6], home_form[7],
        away_form[0], away_form[1], away_form[2], away_form[3], away_form[4], away_form[5], away_form[6], away_form[7],
        h2h_perc
    ]
    
    if np.isnan(features).any():
        print("BŁĄD KRYTYCZNY: Nie można było obliczyć pełnej formy dla jednej z drużyn (zbyt mało danych historycznych). Predykcja niemożliwa.")
        return None

    features_scaled = scaler.transform([features])

    print("Generowanie predykcji...")
    probabilities = model.predict_proba(features_scaled)[0] 
    
    print("\n--- ANALIZA MECZU ---")
    print(f"Data analizy: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"Drużyna Gospodarzy: {home_team_name} (ID: {home_team_id})")
    print(f"Drużyna Gości:     {away_team_name} (ID: {away_team_id})")
    
    print("\nFORMA (ostatnie 5 meczów):")
    print(f"  {home_team_name}: Śr. Pkt: {home_form[0]:.2f}, Śr. G+: {home_form[1]:.2f}, Śr. G-: {home_form[2]:.2f}, Śr. xG: {home_form[7]:.2f}")
    print(f"  {away_team_name}: Śr. Pkt: {away_form[0]:.2f}, Śr. G+: {away_form[1]:.2f}, Śr. G-: {away_form[2]:.2f}, Śr. xG: {away_form[7]:.2f}")
    
    print(f"\nH2H ({home_team_name} vs {away_team_name} na stadionie {home_team_name}, {h2h_matches_count} meczów):")
    print(f"  Wygrane {home_team_name}: {h2h_home} ({h2h_perc*100:.1f}%)")
    print(f"  Remisy:               {h2h_draw} ({(h2h_draw/h2h_matches_count)*100:.1f}%)" if h2h_matches_count > 0 else "  Remisy: 0 (0.0%)")
    print(f"  Wygrane {away_team_name}: {h2h_away} ({(h2h_away/h2h_matches_count)*100:.1f}%)" if h2h_matches_count > 0 else f"  Wygrane {away_team_name}: 0 (0.0%)")
    
    print("\n--- PREDYKCJA MODELU ML ---")
    print(f"Wygrana {home_team_name} (1): {probabilities[2]*100:.1f}%")
    print(f"Remis (X):                {probabilities[1]*100:.1f}%")
    print(f"Wygrana {away_team_name} (2): {probabilities[0]*100:.1f}%")
    
    print("\n--- KOMENTARZ AI ---")
    ai_analysis = generate_ai_commentary(home_team_name, away_team_name, probabilities, home_form, away_form, h2h_stats_tuple)
    print(ai_analysis)
    
    return probabilities

if __name__ == "__main__":
    print("--- Skrypt Predykcyjny z Analizą AI ---")
    
    try:
        model = joblib.load(MODEL_FILENAME)
        scaler = joblib.load(SCALER_FILENAME)
        print("Model i skaler wczytane pomyślnie.")
    except FileNotFoundError:
        print(f"BŁĄD: Nie znaleziono plików '{MODEL_FILENAME}' lub '{SCALER_FILENAME}'.")
        print("Uruchom najpierw 'analiza_model.py'.")
        exit()

    if not API_KEY:
        print("\n!!! BŁĄD KRYTYCZNY !!!")
        print("Nie znaleziono klucza FOOTBALL_API_KEY w zmiennych środowiskowych.")
        exit()

    historical_data = load_all_historical_data()
    
    while True:
        home_name_query = input("\nPodaj nazwę drużyny GOSPODARZY (lub 'q' aby zakończyć): ")
        if home_name_query.lower() == 'q':
            break
        
        home_result = find_team_id_by_name(home_name_query)
        if not home_result: 
            continue 
        home_id, home_name = home_result 

        away_name_query = input(f"Podaj nazwę drużyny GOŚCI (grającą z {home_name}): ")
        if away_name_query.lower() == 'q':
            break
            
        away_result = find_team_id_by_name(away_name_query)
        if not away_result:
            continue
        away_id, away_name = away_result

        known_team_ids = set(historical_data['home_team_id'].unique()) | set(historical_data['away_team_id'].unique())
        if home_id not in known_team_ids:
             print(f"OSTRZEŻENIE: Drużyna {home_name} (ID: {home_id}) nie została znaleziona w Twojej bazie danych historycznych. Forma może być niedokładna.")
        if away_id not in known_team_ids:
             print(f"OSTRZEŻENIE: Drużyna {away_name} (ID: {away_id}) nie została znaleziona w Twojej bazie danych historycznych. Forma może być niedokładna.")

        predict_match(home_id, away_id, home_name, away_name, historical_data)
            
    print("\nZakończono działanie skryptu.")