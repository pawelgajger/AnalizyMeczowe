# ⚽ AI Football Predictor (`AnalizyMeczowe`)

A football match prediction and analysis tool combining a **logistic regression** model with **Elo ratings**, historical match data from **API-Football**, and **Google Gemini** AI match commentary, wrapped in an interactive **Streamlit** dashboard.

## Features

- **Data Pipeline (`pobieranie_danych.py`, `szukaj_ligi.py`)** — fetches league & match statistics from API-Football (`v3.football.api-sports.io`) and stores them in a local SQLite database (`dane/sports_data.db`).
- **ML Training (`analiza_model.py`)** — tests the model on the newest 20% of matches (trained only on older ones), prints accuracy, log loss and calibration, softens overconfident predictions, then trains on all matches and saves `dane/model_pilka.joblib`. It also evaluates each league; the app warns about leagues where the model does not help. The old file is kept if the new model does not beat the baseline.
- **Match Prediction (`przewidywanie.py`)** — computes match outcome probabilities and generates AI-assisted match analysis using Google Gemini.
- **Web Dashboard (`app.py`)** — Streamlit app with single-match analysis, matches of the day, tennis and the prediction journal. It uses `backend.py` directly, so the API server is not needed.

## Tech Stack

- **Python** — `streamlit`, `streamlit-searchbox`, `scikit-learn`, `pandas`, `numpy`, `joblib`, `requests`, `python-dotenv`, `google-genai`
- **Database** — SQLite (`dane/sports_data.db`)
- **APIs** — API-Football (RapidAPI) & Google Gemini

## Setup & Usage

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Add API keys** on the ⚙️ Ustawienia page of the app, or copy `.env.example` to `.env` and fill them in:
   - `FOOTBALL_API_KEY` — your API-Football key
   - `TENNIS_API_KEY` — your API-Tennis key from api-tennis.com (optional)
   - `GEMINI_API_KEY` — your Google Gemini API key (optional)

   Both ways use the same local `.env` file, which git ignores. The app accepts connections only from this computer (`.streamlit/config.toml`), because anyone who can open it could replace the keys. Optional: `GEMINI_MODEL` selects another Gemini model.

3. **Run the Streamlit app:**
   ```bash
   streamlit run app.py
   ```

4. **Update the data and the model** daily with the button on the ⚙️ Ustawienia page, or from the console:
   ```bash
   python aktualizacja.py
   ```
   If the API's daily limit runs out, the model is trained on what was downloaded and the next run continues. The last 20 requests of the day are kept for the matches of the day, odds and results. The same run also settles the journal and saves predictions with odds for today and tomorrow.

Run the tests with `python -m pytest tests`.

## Backend (REST API)

```bash
uvicorn backend:app
```

Open http://127.0.0.1:8000/docs to see and try every endpoint. There is no login, so run it only locally.

| Endpoint | Needs API key | Purpose |
|---|---|---|
| `GET /stan` | no | What is configured and how fresh the data is |
| `GET /pilka/prognoza` | no | Football prediction by team IDs |
| `GET /pilka/druzyny` | only for teams not in the database | Team search |
| `GET /pilka/mecze` | yes | Matches of the day with predictions |
| `GET /tenis/gracze`, `GET /tenis/prognoza` | no, but needs tennis data | Tennis players and predictions |
| `GET /tenis/mecze`, `POST /tenis/kursy` | API-Tennis | ATP and WTA singles of the day, odds |
| `GET /tenis/ocena` | no, but needs tennis data | Accuracy on the newest 20% of matches |
| `POST /pilka/nieobecni`, `GET /pilka/sklady` | yes | Injuries and suspensions of the day, line-ups of one match |
| `POST /dziennik/tenis/dzien`, `POST /dziennik/tenis/rozlicz` | API-Tennis | Save the day's tennis predictions, fetch results |
| `POST /pilka/kursy` | yes | Fetch the day's odds (about one request per league) |
| `POST /dziennik/pilka/dzien` | yes | Save predictions and odds for the day's matches |
| `POST /dziennik/pilka/rozlicz` | yes | Fetch results of saved matches |
| `POST /dziennik/pilka`, `POST /dziennik/tenis` | no | Save one prediction manually |
| `PUT /dziennik/{id}/wynik`, `PUT /dziennik/{id}/kursy` | no | Enter a result or pre-match odds |
| `GET /dziennik`, `GET /dziennik/podsumowanie` | no | Saved predictions and real accuracy |
| `GET /dziennik/szczegoly` | no | Accuracy over time and by competition |

Predictions can be saved only before kick-off and never change. The journal lives in `dziennik.db`, which git ignores.
Football results in the journal are after 90 minutes. Optional `.env` setting: `STREFA_CZASOWA` (default `Europe/Warsaw`).

## Tennis

`tenis.py` rates ATP and WTA players with overall and per-surface Elo. It has only been tested on synthetic data so far.

With a `TENNIS_API_KEY`, the update downloads up to three years of ATP and WTA singles and tournament surfaces into `dane/tenis.db` (about 300 requests plus one per tournament the first time, a few per day later). An interrupted download continues next time.
Without the key, put yearly result files in the tennis-data.co.uk layout (`.xlsx` or `.csv`) into `dane_tenis/`; matches of the day are then unavailable. Retirements and walkovers count neither in training nor in the journal.

```bash
python tenis.py ocena
python tenis.py prognoza ATP Clay "Player A." "Player B."
```

`ocena` tests the model on the newest 20% of matches and compares it with rankings and bookmaker odds.

## Data files

The working database, model and evaluation live in `dane/`, which git ignores, so updating data never conflicts with `git pull`. The copies in the main folder are only the starting point: they are copied to `dane/` on first use and never changed.

## Limitations

- Injuries and line-ups are shown for information; the model does not use them.
- A prediction needs at least 5 matches of each team in the database; otherwise the app refuses instead of guessing.
- Results include extra time, so cup matches decided there count as a win, not a draw.
- Beating the baseline does not mean beating bookmaker odds; the model has not been compared with them.

## Repository Structure

| File | Description |
|---|---|
| `app.py` | Main Streamlit web application |
| `cechy.py` | Shared features (form, H2H, Elo) and prediction, used by training and the app |
| `analiza_model.py` | Model evaluation & training |
| `pobieranie_danych.py` | Fetches historical match data into SQLite |
| `przewidywanie.py` | Prediction logic & Gemini commentary |
| `aktualizacja.py` | Updates data and model, also in the background from the app |
| `backend.py` | REST API |
| `kursy.py` | Market odds without the bookmaker's margin |
| `dziennik.py` | Prediction journal (SQLite) |
| `ustawienia.py` | Local API keys |
| `wyszukiwarka.py` | Team search |
| `gemini.py` | AI commentary |
| `tenis.py` | Tennis Elo model, evaluation & predictions |
| `tenis_api.py` | Tennis history, fixtures and odds from API-Tennis |
| `szukaj_ligi.py` | Helper script to look up API-Football league IDs |
| `.env.example` | Template for required environment variables |
