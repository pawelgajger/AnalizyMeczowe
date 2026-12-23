import os
import requests
from datetime import datetime
from dotenv import load_dotenv
import google.generativeai as genai

from cechy import Historia, liczba, prognozuj, wczytaj_mecze, wczytaj_model

# Wczytanie zmiennych środowiskowych z pliku .env
load_dotenv()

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

def find_team_id_by_name(team_name_query):
    print(f"\nWyszukiwanie ID dla: '{team_name_query}'...")
    url = f"https://{API_HOST}/teams"
    params = {'search': team_name_query}
    try:
        response = requests.get(url, headers=headers, params=params, timeout=15)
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
                    return None 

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
                 return None

    except requests.exceptions.HTTPError as e:
         print(f"Błąd API {e.response.status_code}. Sprawdź klucz API lub limit zapytań.")
         return None
    except requests.exceptions.RequestException as e:
        print(f"Błąd połączenia podczas wyszukiwania drużyny: {e}")
        return None

def generate_ai_commentary(home_team_name, away_team_name, w):
    if not ai_model:
        return "Moduł AI wyłączony. Brak klucza GEMINI_API_KEY w pliku .env."

    fd, fg = w["forma_dom"], w["forma_gosc"]
    n, wygrane, remisy, porazki = w["h2h"]
    prompt = f"""
    Jako ekspert piłkarski przeanalizuj nadchodzący mecz {home_team_name} vs {away_team_name}.
    Mój model uczenia maszynowego wygenerował następujące prawdopodobieństwa:
    - Wygrana {home_team_name}: {w["dom"]*100:.1f}%
    - Remis: {w["remis"]*100:.1f}%
    - Wygrana {away_team_name}: {w["gosc"]*100:.1f}%

    Ranking Elo: {home_team_name} {w["elo_dom"]:.0f}, {away_team_name} {w["elo_gosc"]:.0f}

    Statystyki {home_team_name} z ostatnich 5 meczów:
    Śr. Gole zdobyte: {liczba(fd["goals_scored"])}, Śr. Gole stracone: {liczba(fd["goals_conceded"])}, Śr. xG: {liczba(fd["xg"])}

    Statystyki {away_team_name} z ostatnich 5 meczów:
    Śr. Gole zdobyte: {liczba(fg["goals_scored"])}, Śr. Gole stracone: {liczba(fg["goals_conceded"])}, Śr. xG: {liczba(fg["xg"])}

    H2H (liczba meczów: {n}): Wygrane gospodarzy: {wygrane}, Remisy: {remisy}, Wygrane gości: {porazki}.

    Na podstawie tych danych, napisz krótki (maksymalnie 3 akapity), profesjonalny komentarz analityczny dotyczący tego, jak może przebiegać spotkanie. Nie wymyślaj dodatkowych statystyk. Zwróć uwagę na wskaźnik xG.
    """
    
    try:
        response = ai_model.generate_content(prompt)
        return response.text
    except Exception as e:
        return f"Wystąpił błąd podczas generowania komentarza AI: {str(e)}"

def predict_match(model, historia, home_id, away_id, home_name, away_name):
    try:
        w = prognozuj(model, historia, home_id, away_id, home_name, away_name)
    except ValueError as e:
        print(f"\n{e}")
        return None

    print(f"\n--- {home_name} vs {away_name} ({datetime.now():%Y-%m-%d %H:%M}) ---")
    for ostrzezenie in w["ostrzezenia"]:
        print(f"OSTRZEŻENIE: {ostrzezenie}")

    print("\nFORMA (ostatnie 5 meczów):")
    for nazwa, f, elo in ((home_name, w["forma_dom"], w["elo_dom"]), (away_name, w["forma_gosc"], w["elo_gosc"])):
        print(f"  {nazwa}: Elo {elo:.0f}, Śr. Pkt: {liczba(f['points'])}, Śr. G+: {liczba(f['goals_scored'])}, "
              f"Śr. G-: {liczba(f['goals_conceded'])}, Śr. xG: {liczba(f['xg'])}")

    n, wygrane, remisy, porazki = w["h2h"]
    print(f"\nH2H u gospodarza ({n} meczów): wygrane {wygrane}, remisy {remisy}, porażki {porazki}")

    print("\n--- PREDYKCJA MODELU ---")
    print(f"Wygrana {home_name} (1): {w['dom']*100:.1f}%")
    print(f"Remis (X): {w['remis']*100:.1f}%")
    print(f"Wygrana {away_name} (2): {w['gosc']*100:.1f}%")

    print("\n--- KOMENTARZ AI ---")
    print(generate_ai_commentary(home_name, away_name, w))
    return w


if __name__ == "__main__":
    print("--- Skrypt Predykcyjny z Analizą AI ---")

    if not API_KEY:
        raise SystemExit("BŁĄD: Brak klucza FOOTBALL_API_KEY w pliku .env")
    try:
        model = wczytaj_model()
    except FileNotFoundError:
        raise SystemExit("BŁĄD: Brak pliku modelu. Uruchom najpierw 'analiza_model.py'.")
    historia = Historia.z_meczow(wczytaj_mecze())

    while True:
        home_query = input("\nPodaj nazwę drużyny GOSPODARZY (lub 'q' aby zakończyć): ")
        if home_query.lower() == 'q':
            break
        home = find_team_id_by_name(home_query)
        if not home:
            continue

        away_query = input(f"Podaj nazwę drużyny GOŚCI (grającą z {home[1]}): ")
        if away_query.lower() == 'q':
            break
        away = find_team_id_by_name(away_query)
        if not away:
            continue

        predict_match(model, historia, home[0], away[0], home[1], away[1])

    print("\nZakończono działanie skryptu.")
