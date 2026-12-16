# AGENTS.md — Potentia

## Identità del progetto
Potentia è una PWA personale anti-doomscroll a dose finita (default 10 carte/giorno, configurabile).
L'obiettivo è massimizzare il valore informativo e filosofico ("potenza / potenzialità": ciò che aumenta la capacità di comprendere, creare, agire o vedere nuove possibilità) eliminando qualsiasi meccanismo di dipendenza.

## Regole di design e prodotto non negoziabili
- MAI introdurre feed infiniti, caricamenti "mostra altri spunti" dopo la fine della dose, autoplay video o conteggi di streak punitivi.
- MAI includere link a YouTube Shorts (`/shorts/`), Instagram Reels o TikTok come fonte o approfondimento.
- Tutte le carte devono essere restituite in italiano chiaro e denso, con almeno un riferimento visivo (immagine reale verificata della fonte oppure diagramma SVG concettuale pulito).
- Costo operativo target: 0 € (GitHub Pages + GitHub Actions + Gemini API Free Tier + Google Workspace Apps Script).

## Convenzioni tecniche
- Non salvare mai API key di Gemini o credenziali nel frontend (`frontend/`). Le chiavi restano nei GitHub Actions Secrets (`GEMINI_API_KEY`).
- Ogni chiamata di scrittura verso Google Apps Script deve includere il PIN personale configurato dall'utente.
- Se una fonte RSS fallisce o blocca la richiesta, loggare un warning e proseguire con le altre fonti senza far fallire il workflow giornaliero.
- Usare sempre l'SDK `google-genai` (>= 3.8.0) con Interactions API e modelli Free Tier correnti (`gemini-4-hydrogen` con fallback `gemini-3.5-flash-lite`).
