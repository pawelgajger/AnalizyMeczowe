# ⚽ AI Football Predictor (`AnalizyMeczowe`)

A football match prediction and analysis tool combining a **logistic regression** model with **Elo ratings**, historical match data from **API-Football**, and **Google Gemini** AI match commentary, wrapped in an interactive **Streamlit** dashboard.

## Features

- **Data Pipeline (`pobieranie_danych.py`, `szukaj_ligi.py`)** — fetches league & match statistics from API-Football (`v3.football.api-sports.io`) and stores them in a local SQLite database (`sports_data.db`).
- **ML Training (`analiza_model.py`)** — tests the model on the newest 20% of matches (trained only on older ones), prints accuracy, log loss and calibration, then trains on all matches and saves `model_pilka.joblib`. The old file is kept if the new model does not beat the baseline.
- **Match Prediction (`przewidywanie.py`)** — computes match outcome probabilities and generates AI-assisted match analysis using Google Gemini.
- **Web Dashboard (`app.py`)** — Streamlit interface with team search (`streamlit-searchbox`) for interactive predictions.

## Tech Stack

- **Python** — `streamlit`, `streamlit-searchbox`, `scikit-learn`, `pandas`, `numpy`, `joblib`, `requests`, `python-dotenv`, `google-generativeai`
- **Database** — SQLite (`sports_data.db`)
- **APIs** — API-Football (RapidAPI) & Google Gemini

## Setup & Usage

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Configure environment variables:**
   Copy `.env.example` to `.env` and fill in your API keys:
   ```bash
   cp .env.example .env
   ```
   Required keys:
   - `FOOTBALL_API_KEY` — your API-Football key
   - `GEMINI_API_KEY` — your Google Gemini API key

3. **Update the data** (safe to run daily; if the API's daily limit runs out, run it again later to continue):
   ```bash
   python pobieranie_danych.py
   ```

4. **Retrain the model** on the new data:
   ```bash
   python analiza_model.py
   ```

5. **Run the Streamlit app:**
   ```bash
   streamlit run app.py
   ```

Run the tests with `python -m pytest tests`.

## Tennis (work in progress)

`tenis.py` rates ATP and WTA players with overall and per-surface Elo. It has only been tested on synthetic data so far.
Put yearly result files in the tennis-data.co.uk layout (`.xlsx` or `.csv`) into `dane_tenis/`, then:

```bash
python tenis.py ocena
python tenis.py prognoza ATP Clay "Player A." "Player B."
```

`ocena` tests the model on the newest 20% of matches and compares it with rankings and bookmaker odds.

## Limitations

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
| `tenis.py` | Tennis Elo model, evaluation & predictions |
| `szukaj_ligi.py` | Helper script to look up API-Football league IDs |
| `.env.example` | Template for required environment variables |
