#!/usr/bin/env python3
"""
Potentia — Motore Notturno di Distillazione Quotidiana.

Raccoglie articoli da feed RSS multi-categoria, canali YouTube long-form (con filtro
anti-Shorts rigido) e fonti Jolly Serendipità; estrae testo pulito e immagini reali;
seleziona esattamente 10 micro-spunti tramite Gemini API (Free Tier) secondo la
filosofia "potenza e potenzialità" e scrive data/daily.json + data/archive.json.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import random
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import feedparser
import requests
from bs4 import BeautifulSoup
from google import genai
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Configurazione & Costanti
# ---------------------------------------------------------------------------

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config" / "sources_seed.json"
DATA_DIR = ROOT_DIR / "data"
DAILY_PATH = DATA_DIR / "daily.json"
ARCHIVE_PATH = DATA_DIR / "archive.json"

ROME_TZ = ZoneInfo("Europe/Rome")
REQUEST_TIMEOUT = 10
USER_AGENT = (
    "PotentiaCurator/1.0 (+https://github.com/giovanniciaglia1990-cyber/potentia-spunti)"
)

PRIMARY_MODEL = os.environ.get("POTENTIA_GEMINI_MODEL", "gemini-4-hydrogen")
FALLBACK_MODEL = os.environ.get("POTENTIA_GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")

TARGET_CARDS = 10
TARGET_WILDCARDS = 2
MAX_CANDIDATES_FOR_LLM = 38

BLOCKED_SHORT_PATTERNS = (
    "/shorts/",
    "youtube.com/shorts",
    "tiktok.com/",
    "instagram.com/reel",
    "instagram.com/reels",
    "facebook.com/reel",
)

BAD_IMAGE_PATTERNS = (
    "1x1",
    "pixel",
    "spacer",
    "tracking",
    "doubleclick",
    "favicon",
    ".svg",
    "gravatar.com/avatar",
    "feedburner",
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("potentia.pipeline")


# ---------------------------------------------------------------------------
# Modelli Pydantic per Structured Output Gemini
# ---------------------------------------------------------------------------

CategoryType = Literal[
    "AI & Dev",
    "Tech & Android",
    "Making & 3D",
    "Scienza & Sistemi",
    "Filosofia & Psicologia",
    "Jolly Serendipità",
]


class PotentiaCardOutput(BaseModel):
    candidate_index: int = Field(
        description="Indice numerico (0-based) del candidato scelto dalla lista fornita."
    )
    category: CategoryType = Field(
        description="Categoria esatta della carta scelta tra quelle consentite."
    )
    read_seconds: int = Field(
        ge=20,
        le=45,
        description="Stima onesta del tempo di lettura tra 20 e 45 secondi.",
    )
    title: str = Field(
        description="Titolo in italiano chiaro ed evocativo, massimo 9 parole, nessun punto esclamativo."
    )
    core_idea: str = Field(
        description="Sintesi densa e cristallina in italiano (3-5 righe). Spiega il meccanismo, la scoperta o il fatto concreto traducendo con precisione anche da fonti inglesi."
    )
    potentia_angle: str = Field(
        description="1-2 righe in italiano che spiegano perché questo spunto aumenta concretamente la potenza d'azione, comprensione o creatività del lettore."
    )
    svg_diagram: Optional[str] = Field(
        default=None,
        description="Se il candidato non ha un'immagine reale valida (image_url vuota), genera qui un diagramma SVG minimale valido (<svg viewBox='0 0 420 220' ...>...</svg>) con max 4 blocchi/nodi e testo italiano breve; altrimenti null.",
    )
    is_wildcard: bool = Field(
        description="true se è uno dei 2 spunti Jolly/Serendipità fuori schema, false per gli 8 spunti in target."
    )


class DailyDoseResponse(BaseModel):
    cards: list[PotentiaCardOutput] = Field(
        min_length=TARGET_CARDS,
        max_length=TARGET_CARDS,
        description=f"Esattamente {TARGET_CARDS} carte selezionate (8 in target + 2 Jolly).",
    )


# ---------------------------------------------------------------------------
# Strutture Dati Interne
# ---------------------------------------------------------------------------


@dataclass
class CandidateItem:
    source_id: str
    source_name: str
    category: str
    source_type: str
    weight: float
    title: str
    url: str
    published: str
    summary: str
    image_url: Optional[str] = None
    score: float = 1.0


# ---------------------------------------------------------------------------
# Utility & Filtri
# ---------------------------------------------------------------------------


def clean_html_text(raw: str, max_len: int = 1200) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rsplit(" ", 1)[0] + "…"
    return text


def is_valid_image_url(url: Optional[str]) -> bool:
    if not url or not isinstance(url, str):
        return False
    u = url.strip()
    if not (u.startswith("https://") or u.startswith("http://")):
        return False
    lower = u.lower()
    if any(pat in lower for pat in BAD_IMAGE_PATTERNS):
        return False
    return True


def is_blocked_short_url(url: str, title: str = "", summary: str = "") -> bool:
    lower_url = (url or "").lower()
    if any(pat in lower_url for pat in BLOCKED_SHORT_PATTERNS):
        return True
    combined_text = f"{title} {summary}".lower()
    if "#shorts" in combined_text or "#short " in combined_text or combined_text.endswith("#short"):
        return True
    return False


def verify_youtube_not_short(session: requests.Session, video_id: str) -> bool:
    """
    Verifica rigorosa anti-Short:
    Su YouTube, /shorts/<id> risponde 200 (o non redirige a /watch) se il video è uno Short,
    mentre per video long-form standard redirige (303) verso /watch?v=<id>.
    """
    if not video_id:
        return False
    check_url = f"https://www.youtube.com/shorts/{video_id}"
    try:
        resp = session.head(
            check_url,
            allow_redirects=False,
            timeout=5,
            headers={"User-Agent": USER_AGENT},
        )
        # Se 3xx verso /watch?v=, è un video normale long-form
        if resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location", "")
            if "/watch" in location:
                return True
            if "/shorts/" in location:
                return False
        # Se 200 su /shorts/<id>, è uno Short -> scartare tassativamente
        if resp.status_code == 200:
            return False
    except Exception as exc:
        logger.debug("Controllo YouTube Short non riuscito per %s: %s", video_id, exc)
    # In assenza di risposta contraria esplicita (es. 429), accetta solo se URL è /watch?v=
    return True


def normalize_youtube_watch_url(entry: Any, raw_link: str) -> tuple[str, Optional[str]]:
    video_id = getattr(entry, "yt_videoid", None)
    if not video_id and "v=" in raw_link:
        m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", raw_link)
        if m:
            video_id = m.group(1)
    if video_id:
        return f"https://www.youtube.com/watch?v={video_id}", video_id
    return raw_link, None


def extract_image_from_feed_entry(entry: Any) -> Optional[str]:
    # 1. media:thumbnail
    thumbs = getattr(entry, "media_thumbnail", None) or []
    for t in thumbs:
        u = t.get("url")
        if is_valid_image_url(u):
            return u

    # 2. media:content
    media = getattr(entry, "media_content", None) or []
    for m in media:
        u = m.get("url")
        mtype = (m.get("type") or "").lower()
        medium = (m.get("medium") or "").lower()
        if is_valid_image_url(u) and (medium == "image" or mtype.startswith("image/") or not mtype):
            return u

    # 3. enclosures
    enclosures = getattr(entry, "enclosures", None) or []
    for enc in enclosures:
        u = enc.get("href") or enc.get("url")
        etype = (enc.get("type") or "").lower()
        if is_valid_image_url(u) and (etype.startswith("image/") or any(u.lower().endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp"))):
            return u

    # 4. <img> dentro summary/content
    html_blobs = []
    if getattr(entry, "content", None):
        for c in entry.content:
            html_blobs.append(c.get("value", ""))
    html_blobs.append(getattr(entry, "summary", "") or "")
    for blob in html_blobs:
        if "<img" in blob:
            soup = BeautifulSoup(blob, "html.parser")
            for img in soup.find_all("img"):
                src = img.get("src") or img.get("data-src")
                if is_valid_image_url(src):
                    return src
    return None


def fetch_og_image_and_snippet(
    session: requests.Session, url: str
) -> tuple[Optional[str], str]:
    """Scarica la pagina per estrarre og:image/twitter:image e un estratto pulito se utile."""
    try:
        resp = session.get(
            url,
            timeout=REQUEST_TIMEOUT,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml",
            },
        )
        if resp.status_code != 200:
            return None, ""
        content_type = resp.headers.get("Content-Type", "").lower()
        if "html" not in content_type and "xml" not in content_type:
            return None, ""

        soup = BeautifulSoup(resp.text[:250_000], "html.parser")
        image_url: Optional[str] = None
        for attr, key in (
            ("property", "og:image"),
            ("property", "og:image:secure_url"),
            ("name", "twitter:image"),
            ("name", "twitter:image:src"),
        ):
            tag = soup.find("meta", attrs={attr: key})
            if tag and tag.get("content"):
                cand = urljoin(url, tag["content"].strip())
                if is_valid_image_url(cand):
                    image_url = cand
                    break

        desc = ""
        for attr, key in (
            ("property", "og:description"),
            ("name", "description"),
        ):
            tag = soup.find("meta", attrs={attr: key})
            if tag and tag.get("content"):
                desc = tag["content"].strip()
                break

        # Aggiungi i primi paragrafi dell'articolo se presenti per dare contesto ricco a Gemini
        paragraphs = []
        for p in soup.find_all("p"):
            txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
            if len(txt) >= 60:
                paragraphs.append(txt)
            if sum(len(x) for x in paragraphs) >= 900:
                break
        extra = " ".join(paragraphs)
        merged = extra if len(extra) > len(desc) else desc
        return image_url, merged[:1100]
    except Exception as exc:
        logger.debug("Impossibile estrarre og:image da %s: %s", url, exc)
        return None, ""


# ---------------------------------------------------------------------------
# Caricamento Configurazione, Fonti & Feedback
# ---------------------------------------------------------------------------


def load_seed_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_sources_and_feedback(
    session: requests.Session, seed_cfg: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, float], str]:
    """
    Carica le fonti attive (da Apps Script o CSV Sheet se configurati, altrimenti seed)
    e calcola i moltiplicatori per categoria dai feedback recenti.
    """
    sources = list(seed_cfg.get("sources", []))
    category_boosts: dict[str, float] = defaultdict(lambda: 1.0)
    feedback_summary_lines: list[str] = []

    apps_script_url = os.environ.get("APPS_SCRIPT_URL", "").strip()
    pin = os.environ.get("POTENTIA_PIN", "").strip()
    csv_url = os.environ.get("POTENTIA_SOURCES_CSV_URL", "").strip()

    # 1. Tentativo via Google Apps Script (Fonti + Feedback)
    if apps_script_url and pin:
        try:
            resp = session.get(
                apps_script_url,
                params={"pin": pin, "action": "pipeline_sync"},
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code == 200:
                payload = resp.json()
                if payload.get("ok"):
                    remote_sources = payload.get("sources") or []
                    if remote_sources:
                        sources = remote_sources
                        logger.info(
                            "Caricate %d fonti sincronizzate da Google Sheets via Apps Script.",
                            len(sources),
                        )
                    fb_rows = payload.get("recent_feedback") or []
                    up_cats: dict[str, int] = defaultdict(int)
                    down_cats: dict[str, int] = defaultdict(int)
                    saved_titles: list[str] = []
                    for row in fb_rows[-60:]:
                        cat = str(row.get("category") or "").strip()
                        act = str(row.get("action") or "").strip().lower()
                        ttl = str(row.get("title") or "").strip()
                        if not cat:
                            continue
                        if act == "save":
                            category_boosts[cat] += 0.18
                            up_cats[cat] += 1
                            if ttl:
                                saved_titles.append(f"{cat}: {ttl}")
                        elif act == "up":
                            category_boosts[cat] += 0.12
                            up_cats[cat] += 1
                        elif act == "down":
                            category_boosts[cat] -= 0.15
                            down_cats[cat] += 1
                    for cat in list(category_boosts.keys()):
                        category_boosts[cat] = max(0.55, min(1.8, category_boosts[cat]))

                    if up_cats:
                        feedback_summary_lines.append(
                            "Aree apprezzate recentemente: "
                            + ", ".join(f"{k} (+{v})" for k, v in up_cats.items())
                        )
                    if down_cats:
                        feedback_summary_lines.append(
                            "Aree segnate 'Fuori tema' di recente (ridurre priorità): "
                            + ", ".join(f"{k} (-{v})" for k, v in down_cats.items())
                        )
                    if saved_titles:
                        feedback_summary_lines.append(
                            "Esempi recenti salvati dall'utente: "
                            + " | ".join(saved_titles[-5:])
                        )
        except Exception as exc:
            logger.warning("Sincronizzazione Apps Script fallita, uso fallback seed: %s", exc)

    # 2. Alternativa: CSV esportato pubblico del tab Fonti
    elif csv_url:
        try:
            resp = session.get(csv_url, timeout=REQUEST_TIMEOUT)
            if resp.status_code == 200 and resp.text.strip():
                reader = csv.DictReader(io.StringIO(resp.text))
                parsed = []
                for idx, row in enumerate(reader):
                    url = (row.get("url") or "").strip()
                    if not url:
                        continue
                    active_val = str(row.get("active") or "TRUE").strip().lower()
                    parsed.append(
                        {
                            "id": (row.get("id") or f"sheet-{idx}").strip(),
                            "name": (row.get("name") or "Fonte").strip(),
                            "category": (row.get("category") or "Jolly Serendipità").strip(),
                            "type": (row.get("type") or "rss").strip(),
                            "url": url,
                            "active": active_val in ("true", "1", "yes", "si", "sì"),
                            "weight": float(row.get("weight") or 1.0),
                            "notes": (row.get("notes") or "").strip(),
                        }
                    )
                if parsed:
                    sources = parsed
                    logger.info("Caricate %d fonti da CSV pubblico Google Sheets.", len(sources))
        except Exception as exc:
            logger.warning("Lettura CSV fonti fallita, uso fallback seed: %s", exc)

    active_sources = [s for s in sources if s.get("active", True)]
    feedback_text = (
        "\n".join(feedback_summary_lines)
        if feedback_summary_lines
        else "Nessun feedback remoto ancora registrato: usa il profilo interessi bilanciato."
    )
    return active_sources, category_boosts, feedback_text


def load_recent_archive_urls(days: int = 30) -> tuple[set[str], set[str], list[dict[str, Any]]]:
    if not ARCHIVE_PATH.exists():
        return set(), set(), []
    try:
        with ARCHIVE_PATH.open("r", encoding="utf-8") as f:
            archive = json.load(f)
        if not isinstance(archive, list):
            return set(), set(), []
    except Exception:
        return set(), set(), []

    cutoff = (datetime.now(ROME_TZ) - timedelta(days=days)).strftime("%Y-%m-%d")
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    for card in archive:
        if card.get("date", "") >= cutoff:
            if card.get("source_url"):
                seen_urls.add(card["source_url"].strip())
            if card.get("source_title") and card.get("title"):
                seen_titles.add(card["title"].strip().lower())
    return seen_urls, seen_titles, archive


# ---------------------------------------------------------------------------
# Raccolta Candidati da Feed RSS, YouTube & Wikipedia
# ---------------------------------------------------------------------------


def collect_rss_source(
    session: requests.Session, source: dict[str, Any], max_items: int = 5
) -> list[CandidateItem]:
    url = source["url"]
    resp = session.get(url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)
    items: list[CandidateItem] = []

    is_youtube = source.get("type") == "youtube_rss" or "youtube.com/feeds/videos.xml" in url

    for entry in feed.entries[:12]:
        if len(items) >= max_items:
            break
        raw_link = (getattr(entry, "link", "") or "").strip()
        title = clean_html_text(getattr(entry, "title", "") or "", max_len=180)
        if not raw_link or not title:
            continue

        raw_summary = ""
        if getattr(entry, "content", None):
            raw_summary = entry.content[0].get("value", "")
        if not raw_summary:
            raw_summary = getattr(entry, "summary", "") or getattr(entry, "description", "") or ""
        summary = clean_html_text(raw_summary, max_len=950)

        if is_blocked_short_url(raw_link, title, summary):
            logger.info("Scartato contenuto short-form (regola anti-Short): %s", raw_link)
            continue

        final_url = raw_link
        image_url = extract_image_from_feed_entry(entry)

        if is_youtube:
            final_url, video_id = normalize_youtube_watch_url(entry, raw_link)
            if video_id and not verify_youtube_not_short(session, video_id):
                logger.info("Scartato YouTube Short verificato via redirect: %s", final_url)
                continue
            if video_id and not image_url:
                image_url = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
            # I feed YouTube hanno solo media:description in media_group talvolta
            if not summary:
                summary = clean_html_text(
                    getattr(entry, "media_description", "") or title, max_len=850
                )

        published = (
            getattr(entry, "published", "")
            or getattr(entry, "updated", "")
            or datetime.now(ROME_TZ).strftime("%Y-%m-%d")
        )

        items.append(
            CandidateItem(
                source_id=source["id"],
                source_name=source["name"],
                category=source["category"],
                source_type=source.get("type", "rss"),
                weight=float(source.get("weight", 1.0)),
                title=title,
                url=final_url,
                published=published,
                summary=summary,
                image_url=image_url,
            )
        )
    return items


def collect_wikipedia_featured(
    session: requests.Session, source: dict[str, Any], target_date: datetime
) -> list[CandidateItem]:
    base_url = source["url"].rstrip("/")
    items: list[CandidateItem] = []
    # Prova oggi, poi ieri in UTC per sicurezza fuso orario
    for delta in (0, 1):
        d = (target_date.astimezone(timezone.utc) - timedelta(days=delta))
        endpoint = f"{base_url}/{d:%Y}/{d:%m}/{d:%d}"
        try:
            resp = session.get(
                endpoint,
                timeout=REQUEST_TIMEOUT,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            candidates_wiki = []
            if isinstance(data.get("tfa"), dict):
                candidates_wiki.append(("Today's Featured Article", data["tfa"]))
            for mr in (data.get("mostread", {}) or {}).get("articles", [])[:4]:
                # Salta pagine generiche o liste di morti/eventi ripetitivi
                ttl = mr.get("normalizedtitle", "")
                if any(
                    skip in ttl.lower()
                    for skip in ("deaths in", "main page", "special:", "portal:")
                ):
                    continue
                candidates_wiki.append(("Wikipedia Curated", mr))
            for label, art in candidates_wiki:
                page_url = (
                    ((art.get("content_urls") or {}).get("desktop") or {}).get("page")
                    or ""
                )
                title = art.get("normalizedtitle") or art.get("title") or ""
                extract = (art.get("extract") or "").strip()
                thumb = ((art.get("originalimage") or {}).get("source")) or (
                    (art.get("thumbnail") or {}).get("source")
                )
                if not page_url or not title or len(extract) < 120:
                    continue
                items.append(
                    CandidateItem(
                        source_id=source["id"],
                        source_name=f"{source['name']} ({label})",
                        category=source["category"],
                        source_type="wikipedia_featured",
                        weight=float(source.get("weight", 1.1)),
                        title=title,
                        url=page_url,
                        published=d.strftime("%Y-%m-%d"),
                        summary=extract[:950],
                        image_url=thumb if is_valid_image_url(thumb) else None,
                    )
                )
            if items:
                break
        except Exception as exc:
            logger.warning("Errore Wikipedia Featured %s: %s", endpoint, exc)
    return items[:4]


def collect_all_candidates(
    session: requests.Session,
    sources: list[dict[str, Any]],
    category_boosts: dict[str, float],
    seen_urls: set[str],
    seen_titles: set[str],
    target_date: datetime,
) -> list[CandidateItem]:
    all_items: list[CandidateItem] = []

    for src in sources:
        try:
            stype = src.get("type", "rss")
            if stype == "wikipedia_featured":
                batch = collect_wikipedia_featured(session, src, target_date)
            else:
                batch = collect_rss_source(session, src, max_items=4)
            logger.info("Fonte %-26s -> %d candidati", src["name"][:26], len(batch))
            all_items.extend(batch)
        except Exception as exc:
            logger.warning("Fonte fallita (%s - %s): %s", src.get("name"), src.get("url"), exc)
            continue

    # Deduplica URL e titoli recenti
    deduped: list[CandidateItem] = []
    local_urls: set[str] = set()
    for idx, item in enumerate(all_items):
        u = item.url.strip()
        t_norm = item.title.strip().lower()
        if u in seen_urls or u in local_urls or t_norm in seen_titles:
            continue
        if is_blocked_short_url(u, item.title, item.summary):
            continue
        local_urls.add(u)
        boost = category_boosts.get(item.category, 1.0)
        # Piccolo decadimento posizionale dentro lo stesso feed + jitter leggero
        item.score = item.weight * boost + random.uniform(0.0, 0.15)
        deduped.append(item)

    # Bilanciamento per categoria così Gemini riceve un pool ricco e vario
    by_cat: dict[str, list[CandidateItem]] = defaultdict(list)
    for item in deduped:
        by_cat[item.category].append(item)

    balanced: list[CandidateItem] = []
    for cat, cat_items in by_cat.items():
        cat_items.sort(key=lambda x: x.score, reverse=True)
        # Massimo ~7 candidati per singola categoria (almeno 5-6 Jolly inclusi)
        balanced.extend(cat_items[:7])

    balanced.sort(key=lambda x: x.score, reverse=True)
    selected_pool = balanced[:MAX_CANDIDATES_FOR_LLM]

    # Enrich immagini & snippet per i candidati selezionati che non hanno ancora image_url
    for item in selected_pool:
        if item.source_type in ("rss",) and (not item.image_url or len(item.summary) < 160):
            og_img, extra_txt = fetch_og_image_and_snippet(session, item.url)
            if not item.image_url and og_img:
                item.image_url = og_img
            if len(extra_txt) > len(item.summary):
                item.summary = extra_txt

    return selected_pool


# ---------------------------------------------------------------------------
# Curatore Gemini (google-genai Interactions API)
# ---------------------------------------------------------------------------

CURATOR_SYSTEM_PROMPT = """Sei il Curatore Editoriale di "Potentia", un distillatore quotidiano di micro-informazioni ad alta densità.

FILOSOFIA GUIDA ("POTENZA E POTENZIALITÀ"):
Il tuo utente rifiuta il doom scrolling, il gossip tecnologico, la cronaca sterile e il clickbait. Cerca invece idee, tecnologie, scoperte scientifiche, oggetti di design, tecniche di making/stampa 3D/ESP32, lenti psicologiche o concetti filosofici che incarnino il concetto filosofico di "potenza" (potentia): qualcosa che aumenta concretamente la capacità di comprendere la realtà, risolvere un problema, creare qualcosa di nuovo o vedere una possibilità che prima non esisteva.

REGOLE DI SELEZIONE (SU CANDIDATI DEL GIORNO):
1. Seleziona esattamente 10 elementi distinti (candidate_index univoci):
   - 8 elementi allineati alle aree forti e ai feedback positivi recenti (AI pratica e agenti, ecosistema Google/Android/Samsung, stampa 3D/materiali/CAD/ESP32/hardware DIY, design industriale, scienza/sistemi/energia, psicologia applicata e filosofia), con `is_wildcard = false`.
   - 2 elementi "Jolly / Serendipità": fuori dai soliti schemi ma comunque ricchi di potenzialità (es. artigianato insolito, storia della tecnica, biologia sorprendente, urbanistica, voci enciclopediche curiose), con `is_wildcard = true`.
2. Scarta sempre: polemiche politiche quotidiane, rumor su smartphone privi di reale novità concettuale, liste clickbait ("10 cose che..."), contenuti chiaramente promozionali o video brevi/Shorts.
3. Massima varietà: mai più di 2 carte della stessa categoria nello stesso giorno (esclusa eventuale etichetta Jolly Serendipità).

REGOLE DI SCRITTURA PER OGNI CARTA (LINGUA: ITALIANO):
- `title`: max 9 parole, chiaro, evocativo, zero punti esclamativi urlati.
- `core_idea`: 3-5 righe dense e cristalline in italiano. Spiega il meccanismo, la scoperta o il fatto concreto traducendo con precisione anche da fonti inglesi. Non essere vago: inserisci dettagli tecnici, numerici o concettuali reali presenti nella fonte.
- `potentia_angle`: 1-2 righe che rispondono a "Quale nuova capacità o possibilità apre questo spunto?": spiega perché questa informazione amplia la potenza d'azione, di pensiero o creativa del lettore.
- `read_seconds`: stima onesta tra 20 e 45 secondi.
- `svg_diagram`: se `has_image` del candidato è `false`, genera un diagramma SVG minimale valido (`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 220">...</svg>`) con sfondo trasparente o `#F6F3EC`, max 4 blocchi/nodi e frecce pulite, colori caldi sobrii (`#1F3A5F`, `#C86D51`, `#2C3531`, `#E7E0D3`), e testo italiano brevissimo e leggibile. Se `has_image` è `true`, imposta `svg_diagram` a `null`.
- Rispondi esclusivamente in formato JSON valido conforme allo schema richiesto."""


def curate_with_gemini(
    candidates: list[CandidateItem],
    feedback_text: str,
    target_date_str: str,
) -> tuple[DailyDoseResponse, str]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY non impostata. Configura la chiave nei GitHub Secrets o nell'ambiente locale."
        )

    client = genai.Client(api_key=api_key)

    serialized_candidates = []
    for i, c in enumerate(candidates):
        serialized_candidates.append(
            {
                "candidate_index": i,
                "category_hint": c.category,
                "source_title": c.source_name,
                "source_url": c.url,
                "has_image": bool(c.image_url),
                "published": c.published,
                "title": c.title,
                "summary": c.summary,
            }
        )

    user_prompt = (
        f"Data di oggi: {target_date_str}\n\n"
        f"Contesto feedback recente dell'utente:\n{feedback_text}\n\n"
        f"Candidati raccolti oggi ({len(serialized_candidates)} elementi):\n"
        f"{json.dumps(serialized_candidates, ensure_ascii=False, indent=2)}\n\n"
        f"Seleziona esattamente {TARGET_CARDS} candidate_index distinti (8 target con is_wildcard=false + 2 Jolly con is_wildcard=true) "
        f"e restituisci le 10 carte in italiano secondo lo schema."
    )

    models_to_try = [PRIMARY_MODEL]
    if FALLBACK_MODEL and FALLBACK_MODEL != PRIMARY_MODEL:
        models_to_try.append(FALLBACK_MODEL)

    last_error: Optional[Exception] = None
    for model_name in models_to_try:
        try:
            logger.info("Invio %d candidati a Gemini (%s)...", len(candidates), model_name)
            interaction = client.interactions.create(
                model=model_name,
                system_instruction=CURATOR_SYSTEM_PROMPT,
                input=user_prompt,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": DailyDoseResponse.model_json_schema(),
                },
            )
            raw_json = interaction.output_text
            if not raw_json:
                raise ValueError(f"Risposta vuota da {model_name}")
            parsed = DailyDoseResponse.model_validate_json(raw_json)
            logger.info("Curazione completata con successo usando %s.", model_name)
            return parsed, model_name
        except Exception as exc:
            logger.warning("Chiamata a %s fallita: %s", model_name, exc)
            last_error = exc

    raise RuntimeError(f"Tutti i modelli Gemini hanno fallito: {last_error}")


# ---------------------------------------------------------------------------
# Assemblaggio Finale & Persistenza
# ---------------------------------------------------------------------------


def make_fallback_svg(title: str, category: str) -> str:
    safe_cat = (category or "Potentia").replace("&", "&amp;").replace("<", "&lt;")
    words = title.split()
    line1 = " ".join(words[:4]).replace("&", "&amp;").replace("<", "&lt;")
    line2 = " ".join(words[4:9]).replace("&", "&amp;").replace("<", "&lt;")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 220" role="img" '
        'aria-label="Diagramma concettuale">'
        '<rect width="420" height="220" rx="14" fill="#F4EFE6"/>'
        '<rect x="24" y="24" width="150" height="32" rx="16" fill="#E4DDD0"/>'
        f'<text x="99" y="45" text-anchor="middle" font-family="sans-serif" font-size="12" font-weight="600" fill="#5A5347">{safe_cat}</text>'
        '<rect x="24" y="76" width="372" height="76" rx="12" fill="#FFFDF9" stroke="#D9D0C1" stroke-width="1.5"/>'
        f'<text x="42" y="108" font-family="serif" font-size="16" font-weight="600" fill="#1F2421">{line1}</text>'
        f'<text x="42" y="132" font-family="serif" font-size="15" fill="#4A4E4D">{line2}</text>'
        '<path d="M24 182 H380" stroke="#C86D51" stroke-width="2" stroke-dasharray="4 4"/>'
        '<circle cx="386" cy="182" r="5" fill="#C86D51"/>'
        '<text x="24" y="174" font-family="sans-serif" font-size="11" fill="#8C4A32" font-weight="600">POTENZA &amp; POSSIBILITÀ</text>'
        "</svg>"
    )


def sanitize_svg(svg: Optional[str], title: str, category: str) -> str:
    if not svg or "<svg" not in svg.lower():
        return make_fallback_svg(title, category)
    # Rimuove eventuali script o event handler inline per sicurezza XSS
    cleaned = re.sub(r"<script[\s\S]*?</script>", "", svg, flags=re.IGNORECASE)
    cleaned = re.sub(r"\son\w+\s*=\s*(['\"]).*?\1", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def build_final_cards(
    dose: DailyDoseResponse,
    candidates: list[CandidateItem],
    date_str: str,
) -> list[dict[str, Any]]:
    final_cards: list[dict[str, Any]] = []
    used_indices: set[int] = set()

    for idx, item in enumerate(dose.cards):
        c_idx = item.candidate_index
        if c_idx < 0 or c_idx >= len(candidates) or c_idx in used_indices:
            # Trova il primo candidato non ancora usato come fallback sicuro
            c_idx = next(
                (j for j in range(len(candidates)) if j not in used_indices),
                0,
            )
        used_indices.add(c_idx)
        src = candidates[c_idx]

        # Sicurezza assoluta anti-Shorts
        if is_blocked_short_url(src.url, item.title, item.core_idea):
            raise RuntimeError(f"Violazione regola anti-Short rilevata su {src.url}")

        short_hash = hashlib.sha1(f"{date_str}:{src.url}".encode("utf-8")).hexdigest()[:8]
        card_id = f"pot-{date_str.replace('-', '')}-{idx + 1:02d}-{short_hash}"

        image_url = src.image_url if is_valid_image_url(src.image_url) else None
        svg_diagram = None if image_url else sanitize_svg(item.svg_diagram, item.title, item.category)

        final_cards.append(
            {
                "id": card_id,
                "date": date_str,
                "category": item.category,
                "read_seconds": item.read_seconds,
                "title": item.title.strip(),
                "image_url": image_url,
                "svg_diagram": svg_diagram,
                "core_idea": item.core_idea.strip(),
                "potentia_angle": item.potentia_angle.strip(),
                "source_title": src.source_name.strip(),
                "source_url": src.url.strip(),
                "is_wildcard": bool(item.is_wildcard),
            }
        )
    return final_cards


def save_outputs(
    cards: list[dict[str, Any]],
    date_str: str,
    model_used: str,
    existing_archive: list[dict[str, Any]],
) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    daily_payload = {
        "date": date_str,
        "generated_at": datetime.now(ROME_TZ).isoformat(),
        "model_used": model_used,
        "dose_count": len(cards),
        "cards": cards,
    }
    with DAILY_PATH.open("w", encoding="utf-8") as f:
        json.dump(daily_payload, f, ensure_ascii=False, indent=2)

    # Aggiorna archive.json senza duplicati per ID o (date, source_url)
    cutoff = (datetime.now(ROME_TZ) - timedelta(days=90)).strftime("%Y-%m-%d")
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for c in existing_archive:
        if c.get("date", "") >= cutoff and c.get("source_url"):
            by_key[(c.get("date", ""), c["source_url"])] = c
    for c in cards:
        by_key[(c["date"], c["source_url"])] = c

    merged_archive = sorted(
        by_key.values(),
        key=lambda x: (x.get("date", ""), x.get("id", "")),
        reverse=True,
    )
    with ARCHIVE_PATH.open("w", encoding="utf-8") as f:
        json.dump(merged_archive, f, ensure_ascii=False, indent=2)

    logger.info("Salvati %d spunti in %s e aggiornato %s (%d voci).", len(cards), DAILY_PATH, ARCHIVE_PATH, len(merged_archive))


def main() -> int:
    now_rome = datetime.now(ROME_TZ)
    date_str = now_rome.strftime("%Y-%m-%d")
    logger.info("Avvio generazione dose Potentia per %s (%s)", date_str, now_rome.isoformat())

    seed_cfg = load_seed_config()
    session = requests.Session()

    sources, category_boosts, feedback_text = load_sources_and_feedback(session, seed_cfg)
    logger.info("Fonti attive pronte: %d", len(sources))

    seen_urls, seen_titles, existing_archive = load_recent_archive_urls(days=30)
    candidates = collect_all_candidates(
        session=session,
        sources=sources,
        category_boosts=category_boosts,
        seen_urls=seen_urls,
        seen_titles=seen_titles,
        target_date=now_rome,
    )
    logger.info("Pool finale candidati pronti per curazione: %d", len(candidates))

    if len(candidates) < TARGET_CARDS:
        raise RuntimeError(
            f"Candidati insufficienti ({len(candidates)} < {TARGET_CARDS}). Controlla la connettività o le fonti."
        )

    dose, model_used = curate_with_gemini(candidates, feedback_text, date_str)
    cards = build_final_cards(dose, candidates, date_str)
    save_outputs(cards, date_str, model_used, existing_archive)
    return 0


if __name__ == "__main__":
    sys.exit(main())
