# Potentia — Micro-Spunti senza Doomscroll

PWA personale anti-doomscroll a dose finita (**10 carte al giorno**, riducibile a 5 o 7 dalle impostazioni), filtrata sul concetto filosofico di **potenza e potenzialità**: idee, tecnologie, scoperte scientifiche, making, design e pensiero critico che aumentano la capacità di comprendere, creare o agire.

## Architettura (Costo 0 €)
- **`frontend/`**: PWA statica mobile-first (GitHub Pages) con Service Worker per lettura offline, tema chiaro/scuro caldo, navigazione 1 carta alla volta, schermo finale anti-scroll e archivio **Salvati** ricercabile.
- **`pipeline/generate_daily.py`**: motore Python notturno eseguito via GitHub Actions alle `05:30 UTC` (`06:30/07:30` Europe/Rome) che raccoglie RSS multi-categoria, canali YouTube **solo long-form** (filtro anti-Shorts rigido) e fonti Jolly Serendipità, estrae testo e `og:image`, e distilla 10 carte in italiano con Gemini API Free Tier (`google-genai`).
- **`apps_script/Code.gs`**: ponte Google Apps Script verso il Google Sheet `Potentia - Memoria & Fonti` e il Google Doc `Potentia - Quaderno delle Idee Salvate`.
- **`config/sources_seed.json`**: seed iniziale delle fonti curate.
- **`data/daily.json` & `data/archive.json`**: dose giornaliera e storico recente deduplicato.
