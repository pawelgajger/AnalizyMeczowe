import os
import requests
from dotenv import load_dotenv

# Ładujemy Twój klucz z pliku .env
load_dotenv()
API_KEY = os.environ.get("FOOTBALL_API_KEY")
API_HOST = "v3.football.api-sports.io"

headers = {
    'x-rapidapi-host': API_HOST,
    'x-rapidapi-key': API_KEY
}

# Szukamy słowa kluczowego "U21"
szukana_fraza = "U21"
url = f"https://{API_HOST}/leagues"
params = {'search': szukana_fraza}

print(f"Szukam lig zawierających: '{szukana_fraza}'...\n")
response = requests.get(url, headers=headers, params=params)

if response.status_code == 200:
    dane = response.json().get('response', [])
    for element in dane:
        liga = element['league']
        kraj = element['country']
        print(f"ID Ligi: {liga['id']} | Nazwa: {liga['name']} | Kraj/Region: {kraj['name']}")
else:
    print("Błąd połączenia z API.")