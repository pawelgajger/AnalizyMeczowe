import os
import requests
import sqlite3
import pandas as pd
import time
from dotenv import load_dotenv

# --- KONFIGURACJA BEZPIECZNA ---
load_dotenv()
API_KEY = os.environ.get("FOOTBALL_API_KEY")

if not API_KEY:
    print("BŁĄD: Brak klucza FOOTBALL_API_KEY w pliku .env")
    exit()

API_HOST = "v3.football.api-sports.io"
DB_NAME = "sports_data.db"

headers = {
    'x-rapidapi-host': API_HOST,
    'x-rapidapi-key': API_KEY
}

def setup_database():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS matches (
        match_id INTEGER PRIMARY KEY, league_id INTEGER, season INTEGER, match_date TEXT,
        home_team_id INTEGER, away_team_id INTEGER, home_goals INTEGER, away_goals INTEGER
    )
    ''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS match_stats (
        stat_id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER, team_id INTEGER,
        shots_on_goal INTEGER, shots_total INTEGER, possession INTEGER, passes INTEGER,
        fouls INTEGER, corners INTEGER, expected_goals REAL,
        FOREIGN KEY(match_id) REFERENCES matches(match_id)
    )
    ''')
    conn.commit()
    conn.close()
    print(f"Baza danych '{DB_NAME}' gotowa.")

def find_stat(stats_list, stat_name):
    if not stats_list: return 0
    for stat in stats_list:
        if stat['type'] == stat_name:
            value = stat['value']
            if value is None or value == "": return 0
            if stat_name == 'expected_goals':
                try: return float(value)
                except ValueError: return 0
            if isinstance(value, str) and '%' in value:
                return int(value.replace('%', ''))
            return value
    return 0

def fetch_matches_by_league(league_id, season):
    print(f"\n--- Pobieranie: Liga {league_id}, Sezon {season} ---")
    url_matches = f"https://{API_HOST}/fixtures"
    params_matches = {'league': league_id, 'season': season}
    
    try:
        response = requests.get(url_matches, headers=headers, params=params_matches)
        response.raise_for_status()
        json_response = response.json()
        
        matches = json_response.get('response', [])
        if not matches:
            print("Nie znaleziono meczów.")
            return True 

        conn = sqlite3.connect(DB_NAME)
        cursor = conn.cursor()

        for match_counter, match in enumerate(matches):
            fixture_id = match['fixture']['id']
            cursor.execute("SELECT 1 FROM matches WHERE match_id = ?", (fixture_id,))
            if cursor.fetchone():
                continue # Pomijamy mecze już zapisane
                
            m = match['fixture']
            t = match['teams']
            g = match['goals']
            
            if g['home'] is None or g['away'] is None:
                continue # Pomijamy mecze, które się nie odbyły
                
            cursor.execute('''
            INSERT INTO matches (match_id, league_id, season, match_date, home_team_id, away_team_id, home_goals, away_goals)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (fixture_id, league_id, season, m['date'], t['home']['id'], t['away']['id'], g['home'], g['away']))
            
            print(f"Pobieram statystyki meczu {fixture_id} [{match_counter+1}/{len(matches)}]")
            
            # Odporność na błędy i limity (Retry Logic)
            max_retries = 3
            for attempt in range(max_retries):
                time.sleep(1) # Zwiększony odstęp ratunkowy dla API-Sports
                url_stats = f"https://{API_HOST}/fixtures/statistics"
                stats_response = requests.get(url_stats, headers=headers, params={'fixture': fixture_id})
                
                if stats_response.status_code == 429: 
                    print("Limit zapytań! Czekam 60 sekund...")
                    time.sleep(60)
                    continue # Spróbuj ponownie
                elif stats_response.status_code != 200:
                    break # Inny błąd, przerywamy pętlę retries
                
                match_stats = stats_response.json().get('response', [])
                for team_stats in match_stats:
                    team_id = team_stats['team']['id']
                    cursor.execute('''
                    INSERT INTO match_stats (match_id, team_id, shots_on_goal, shots_total, possession, passes, fouls, corners, expected_goals)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (fixture_id, team_id, 
                          find_stat(team_stats['statistics'], 'Shots on Goal'),
                          find_stat(team_stats['statistics'], 'Total Shots'),
                          find_stat(team_stats['statistics'], 'Ball Possession'),
                          find_stat(team_stats['statistics'], 'Total passes'),
                          find_stat(team_stats['statistics'], 'Fouls'),
                          find_stat(team_stats['statistics'], 'Corner Kicks'),
                          find_stat(team_stats['statistics'], 'expected_goals')))
                break # Sukces, wychodzimy z pętli retries
            
            conn.commit()

        conn.close()
        return True
    
    except Exception as e:
        print(f"Wystąpił błąd podczas pobierania ligi {league_id}: {e}")
        return False

if __name__ == "__main__":
    if not os.path.exists(DB_NAME):
        setup_database()
    
    # Lista lig do pobrania (ID Ligi, Sezon)
# Pełna lista lig do pobrania, w tym odblokowane sezony 2025 i 2026!
    leagues_to_fetch = [
        (39, 2023), (39, 2024), (39, 2025), (39, 2026), # Premier League
        (140, 2023), (140, 2024), (140, 2025), (140, 2026), # Hiszpańska La Liga 
        (61, 2023), (61, 2024), (61, 2025), (61, 2026), # Francuska  
        (135, 2023), (135, 2024), (135, 2025), (135, 2026), # Włoska 
        (94, 2023), (94, 2024), (94, 2025), (94, 2026), # Portugalska
        (78, 2023), (78, 2024), (78, 2025), (78, 2026), # Bundesliga
        (106, 2023), (106, 2024), (106, 2025), (106, 2026), # Ekstraklasa
        (2, 2023), (2, 2024), (2, 2025), (2, 2026), # Liga Mistrzów 
        (3, 2023), (3, 2024), (3, 2025), (3, 2026), # Liga Europy 
        (848, 2023), (848, 2024), (848, 2025), (848, 2026), # Liga Konferencji
        
        # --- REPREZENTACJE NARODOWE ---
        (1, 2022),(1, 2026), # Mistrzostwa Świata (World Cup) - ID: 1
        (4, 2020),(4, 2024), # Mistrzostwa Europy (Euro) - ID: 4
        (5, 2023), (5, 2025), (5, 2026), # Liga Narodów UEFA (UEFA Nations League) - ID: 5
        (10, 2023), (10, 2024), (10, 2025), (10, 2026), # Mecze Towarzyskie (Friendlies) - ID: 10
        (32, 2025), (32, 2026), # Kwalifikacje do Mistrzostw Świata (Europa) - ID: 32
        (96, 2023), (96, 2024), (96, 2025), (96, 2026), # Kwalifikacje do Euro - ID: 96
        (38, 2023), (38, 2024), (38, 2025), (38, 2026), # Kwalifikacje U21 - ID: 38
        (850, 2023), (850, 2024), (850, 2025), (850, 2026), # Kwalifikacje U21 - ID: 850
    ]

    for league, season in leagues_to_fetch:
        fetch_matches_by_league(league, season)
        time.sleep(5) # Odpoczynek dla serwera pomiędzy ligami
        
    print("\nPROCES ZAKOŃCZONY.")