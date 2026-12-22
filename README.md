# ⚽ AI Football Predictor (`AnalizyMeczowe`)

A football match prediction and analysis tool combining **XGBoost** machine learning models, historical match data from **API-Football**, and **Google Gemini** AI match commentary, wrapped in an interactive **Streamlit** dashboard.

## Features

- **Data Pipeline (`pobieranie_danych.py`, `szukaj_ligi.py`)** — fetches league & match statistics from API-Football (`v3.football.api-sports.io`) and stores them in a local SQLite database (`sports_data.db`).
- **ML Training (`analiza_model.py`)** — trains an `XGBClassifier` model with `StandardScaler` and balanced class weights, saving artifacts to `xgboost_model.joblib` and `scaler.joblib`.
- **Match Prediction (`przewidywanie.py`)** — computes match outcome probabilities and generates AI-assisted match analysis using Google Gemini.
- **Web Dashboard (`app.py`)** — Streamlit interface with team search (`streamlit-searchbox`) for interactive predictions.

## Tech Stack

- **Python** — `streamlit`, `streamlit-searchbox`, `xgboost`, `scikit-learn`, `pandas`, `numpy`, `joblib`, `requests`, `python-dotenv`, `google-generativeai`
- **Database** — SQLite (`sports_data.db`)
- **APIs** — API-Football (RapidAPI) & Google Gemini

## Setup & Usage

1. **Install dependencies:**
   ```bash
   pip install streamlit streamlit-searchbox xgboost scikit-learn pandas numpy joblib requests python-dotenv google-generativeai
   ```

2. **Configure environment variables:**
   Copy `.env.example` to `.env` and fill in your API keys:
   ```bash
   cp .env.example .env
   ```
   Required keys:
   - `FOOTBALL_API_KEY` — your API-Football key
   - `GEMINI_API_KEY` — your Google Gemini API key

3. **Run the Streamlit app:**
   ```bash
   streamlit run app.py
   ```

## Repository Structure

| File | Description |
|---|---|
| `app.py` | Main Streamlit web application |
| `analiza_model.py` | Feature engineering & XGBoost model training |
| `pobieranie_danych.py` | Fetches historical match data into SQLite |
| `przewidywanie.py` | Prediction logic & Gemini commentary |
| `szukaj_ligi.py` | Helper script to look up API-Football league IDs |
| `.env.example` | Template for required environment variables |
