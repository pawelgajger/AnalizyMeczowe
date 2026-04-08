import sqlite3
import pandas as pd
import joblib
import numpy as np
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler
# Usunęliśmy LogisticRegression, bo używamy XGBoost
# from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, classification_report
from sklearn.utils.class_weight import compute_sample_weight # Do ważenia klas
from xgboost import XGBClassifier # Importujemy XGBoost

try:
    from tqdm import tqdm
    tqdm.pandas()
    USE_TQDM = True
except ImportError:
    print("Biblioteka 'tqdm' nie znaleziona. Pasek postępu będzie wyłączony.")
    print("Aby włączyć, uruchom: pip install tqdm")
    USE_TQDM = False

DB_NAME = "sports_data.db"

def load_and_prepare_data():
    """Wczytuje dane z bazy SQLite (Z xG!) i łączy je."""
    
    print("Wczytywanie danych z bazy (oczekuję kolumn xG)...")
    conn = sqlite3.connect(DB_NAME)
    
    query = """
    SELECT 
        m.match_id, m.league_id, m.season, m.match_date,
        m.home_team_id, m.away_team_id,
        m.home_goals, m.away_goals,
        
        s_home.shots_on_goal AS home_shots_on_goal,
        s_home.shots_total AS home_shots_total,
        s_home.possession AS home_possession,
        s_home.passes AS home_passes,
        s_home.fouls AS home_fouls,
        s_home.corners AS home_corners,
        s_home.expected_goals AS home_xg,
        
        s_away.shots_on_goal AS away_shots_on_goal,
        s_away.shots_total AS away_shots_total,
        s_away.possession AS away_possession,
        s_away.passes AS away_passes,
        s_away.fouls AS away_fouls,
        s_away.corners AS away_corners,
        s_away.expected_goals AS away_xg
        
    FROM matches m
    LEFT JOIN match_stats s_home ON m.match_id = s_home.match_id AND m.home_team_id = s_home.team_id
    LEFT JOIN match_stats s_away ON m.match_id = s_away.match_id AND m.away_team_id = s_away.team_id
    """
    
    df = pd.read_sql_query(query, conn)
    conn.close()
    
    print(f"Wczytano {len(df)} meczów.")
    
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
        if team_type == 'away':
            if result == 0: return 3
            if result == 1: return 1
            return 0
    df['home_points'] = df['result'].apply(lambda x: get_points(x, 'home'))
    df['away_points'] = df['result'].apply(lambda x: get_points(x, 'away'))
    
    print("Dane wczytane i przygotowane (z xG).")
    return df

def get_rolling_averages(all_matches_df, team_id, match_date, n_matches=5):
    """Oblicza formę drużyny (W TYM xG) na podstawie N ostatnich meczów."""
    
    team_matches = all_matches_df[
        ((all_matches_df['home_team_id'] == team_id) | (all_matches_df['away_team_id'] == team_id)) &
        (all_matches_df['match_date'] < match_date)
    ].tail(n_matches)
    
    if len(team_matches) < n_matches:
        return pd.Series([np.nan] * 8) 

    avg_points = 0
    avg_goals_scored = 0
    avg_goals_conceded = 0
    avg_possession = 0
    avg_shots_on_goal = 0
    avg_shots_total = 0
    avg_corners = 0
    avg_xg = 0 
    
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
        avg_points / num_games,
        avg_goals_scored / num_games,
        avg_goals_conceded / num_games,
        avg_possession / num_games,
        avg_shots_on_goal / num_games,
        avg_shots_total / num_games,
        avg_corners / num_games,
        avg_xg / num_games
    ])

def get_h2h_stats(all_matches_df, home_team_id, away_team_id, match_date):
    """Oblicza statystyki H2H (procent wygranych home)."""
    h2h_matches = all_matches_df[
        (all_matches_df['home_team_id'] == home_team_id) & 
        (all_matches_df['away_team_id'] == away_team_id) &
        (all_matches_df['match_date'] < match_date)
    ]
    
    if len(h2h_matches) == 0:
        return 0.5 
    
    home_wins = h2h_matches[h2h_matches['result'] == 2].shape[0]
    return home_wins / len(h2h_matches)

def create_features(df):
    """Tworzy kolumny cech (Z xG) dla modelu ML."""
    
    print("Rozpoczynam tworzenie cech (z xG)...")
    if USE_TQDM:
        print("To może potrwać kilka minut...")
    
    apply_method = 'apply'
    if USE_TQDM:
        apply_method = 'progress_apply'

    print("Obliczanie formy drużyn (rolling averages)...")
    
    form_cols_home = [
        'home_avg_points', 'home_avg_goals_scored', 'home_avg_goals_conceded',
        'home_avg_possession', 'home_avg_shots_on_goal', 'home_avg_shots_total', 'home_avg_corners',
        'home_avg_xg'
    ]
    form_features_home = getattr(df, apply_method)(
        lambda row: get_rolling_averages(df, row['home_team_id'], row['match_date']),
        axis=1
    )
    form_features_home.columns = form_cols_home

    form_cols_away = [
        'away_avg_points', 'away_avg_goals_scored', 'away_avg_goals_conceded',
        'away_avg_possession', 'away_avg_shots_on_goal', 'away_avg_shots_total', 'away_avg_corners',
        'away_avg_xg'
    ]
    form_features_away = getattr(df, apply_method)(
        lambda row: get_rolling_averages(df, row['away_team_id'], row['match_date']),
        axis=1
    )
    form_features_away.columns = form_cols_away

    print("Obliczanie statystyk H2H...")
    h2h_features = getattr(df, apply_method)(
        lambda row: get_h2h_stats(df, row['home_team_id'], row['away_team_id'], row['match_date']),
        axis=1
    )
    h2h_features.name = 'h2h_home_win_perc'

    df = pd.concat([df, form_features_home, form_features_away, h2h_features], axis=1)
    
    print("Tworzenie cech zakończone.")
    return df

# --- GŁÓWNE URUCHOMIENIE (Faza II + Faza III) ---
if __name__ == "__main__":
    
    master_df = load_and_prepare_data()
    
    if 'home_xg' not in master_df.columns:
        print("\n\n!!! KRYTYCZNY BŁĄD !!!")
        print("W Twojej bazie danych 'sports_data.db' brakuje kolumny 'expected_goals'.")
        print("Upewnij się, że używasz poprawnej bazy danych.")
    else:
        df_features = create_features(master_df)
        
        features_list = [
            'home_avg_points', 'home_avg_goals_scored', 'home_avg_goals_conceded',
            'home_avg_possession', 'home_avg_shots_on_goal', 'home_avg_shots_total', 'home_avg_corners',
            'home_avg_xg',
            'away_avg_points', 'away_avg_goals_scored', 'away_avg_goals_conceded',
            'away_avg_possession', 'away_avg_shots_on_goal', 'away_avg_shots_total', 'away_avg_corners',
            'away_avg_xg',
            'h2h_home_win_perc'
        ]
        target_column = 'result'
        
        df_model = df_features.dropna(subset=features_list).copy()

        X = df_model[features_list]
        y = df_model[target_column]
        
        print(f"\nLiczba meczów w bazie: {len(master_df)}")
        print(f"Liczba meczów do trenowania modelu (po odfiltrowaniu): {len(X)}")

        if len(X) > 0:
            X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42, stratify=y)
            
            scaler = StandardScaler()
            X_train_scaled = scaler.fit_transform(X_train)
            X_test_scaled = scaler.transform(X_test)
            
            # --- MODEL OSTATECZNY: XGBoost Z WAŻENIEM KLAS ---
            print("Trenowanie modelu XGBoostClassifier (z ważeniem klas)...")

            # Dzielimy dane treningowe na główną część i walidacyjną (dla early stopping)
            X_train_scaled_main, X_val, y_train_main, y_val = train_test_split(X_train_scaled, y_train, test_size=0.1, random_state=42, stratify=y_train)

            # Obliczamy wagi TYLKO dla głównego zbioru treningowego, który idzie do .fit()
            sample_weights = compute_sample_weight(class_weight='balanced', y=y_train_main)

            model = XGBClassifier(
                objective='multi:softmax',
                num_class=3,
                n_estimators=200,
                learning_rate=0.1,
                max_depth=3,
                early_stopping_rounds=10,
                random_state=42
            )

            # Przekazujemy wagi do metody fit
            model.fit(
                X_train_scaled_main,
                y_train_main,
                eval_set=[(X_val, y_val)],
                sample_weight=sample_weights, # <-- Przekazujemy wagi
                verbose=False
            )

            # --- OCENA MODELU ---
            print("Trenowanie zakończone. Ocena modelu...")
            y_pred = model.predict(X_test_scaled)
            accuracy = accuracy_score(y_test, y_pred)

            print(f"\n--- WYNIKI MODELU (XGBoost z xG i ważeniem) ---")
            print(f"Skuteczność (Accuracy): {accuracy * 100:.2f}%")

            print("\nSzczegółowy Raport Klasyfikacji:")
            print(classification_report(y_test, y_pred, target_names=['Away Win (0)', 'Draw (1)', 'Home Win (2)']))
        else:
            print("\n!!! BŁĄD: Nie znaleziono żadnych danych do trenowania modelu po filtrowaniu !!!")

# --- ZAPIS MODELU I SKALERA DO PLIKU ---
model_filename = 'xgboost_model.joblib'
scaler_filename = 'scaler.joblib'

print(f"\nZapisywanie wytrenowanego modelu do pliku: {model_filename}")
joblib.dump(model, model_filename)

print(f"Zapisywanie skalera do pliku: {scaler_filename}")
joblib.dump(scaler, scaler_filename)

print("Model i skaler zapisane.")