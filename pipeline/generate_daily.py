#!/usr/bin/env python3
"""
Potentia — Motore Notturno di Distillazione Quotidiana.

Raccoglie articoli da feed RSS multi-categoria, Hacker News (Show HN / Front Page),
creator YouTube long-form (con filtro anti-Shorts rigido) e Wikipedia Featured;
impone un bilanciamento 50/50 tra fonti bottom-up ed editoriali con tetti rigidi
anti-concentrazione (max 1 carta per fonte, max 2 per categoria); distilla 10 carte
in italiano tramite Gemini API Free Tier e scrive data/daily.json + data/archive.json.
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
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import feedparser
import requests
from bs4 import BeautifulSoup
from google import genai

# ---------------------------------------------------------------------------
# Configurazione & Costanti
# ---------------------------------------------------------------------------

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config" / "sources_seed.json"
DATA_DIR = ROOT_DIR / "data"
DAILY_PATH = DATA_DIR / "daily.json"
ARCHIVE_PATH = DATA_DIR / "archive.json"

ROME_TZ = ZoneInfo("Europe/Rome")
FEED_TIMEOUT = 6
HTML_TIMEOUT = 4
MAX_FEED_BYTES = 450_000
MAX_HTML_BYTES = 240_000
USER_AGENT = (
    "PotentiaCurator/1.0 (+https://github.com/giovanniciaglia1990-cyber/potentia-spunti)"
)

PRIMARY_MODEL = os.environ.get("POTENTIA_GEMINI_MODEL", "gemini-3.5-flash-lite")
FALLBACK_MODEL = os.environ.get("POTENTIA_GEMINI_FALLBACK_MODEL", "gemini-4-hydrogen")

TARGET_CARDS = 10
TARGET_BOTTOM_UP = 5
TARGET_EDITORIAL = 5
MAX_PER_SOURCE_IN_POOL = 2
MAX_PER_SOURCE_FINAL = 1
MAX_PER_CATEGORY_FINAL = 2
MAX_CANDIDATES_FOR_LLM = 30

ALLOWED_CATEGORIES = [
    "AI & Dev",
    "Tech & Android",
    "Making & 3D",
    "Scienza & Sistemi",
    "Filosofia & Psicologia",
    "Jolly Serendipità",
]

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
# JSON Schema piatto per Structured Output Gemini
# ---------------------------------------------------------------------------

DAILY_DOSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "cards": {
            "type": "array",
            "description": f"Esattamente {TARGET_CARDS} carte selezionate (5 bottom_up + 5 editorial, 8 target + 2 Jolly).",
            "items": {
                "type": "object",
                "properties": {
                    "candidate_index": {
                        "type": "integer",
                        "description": "Indice numerico (0-based) del candidato scelto dalla lista.",
                    },
                    "category": {
                        "type": "string",
                        "enum": ALLOWED_CATEGORIES,
                        "description": "Categoria esatta della carta.",
                    },
                    "read_seconds": {
                        "type": "integer",
                        "description": "Stima onesta del tempo di lettura tra 45 e 90 secondi.",
                    },
                    "title": {
                        "type": "string",
                        "description": "Titolo in italiano chiaro ed evocativo, max 9 parole, senza punti esclamativi.",
                    },
                    "core_idea": {
                        "type": "string",
                        "description": "Sviluppo approfondito e cristallino in italiano (90-140 parole, diviso in 2 o 3 paragrafi brevi separati da doppio a capo \\n\\n). Spiega il contesto, il meccanismo tecnico/concettuale e i dettagli concreti.",
                    },
                    "potentia_angle": {
                        "type": "string",
                        "description": "2-3 righe in italiano su quale nuova capacità pratica di comprendere, progettare, decidere o creare apre questo spunto.",
                    },
                    "svg_diagram": {
                        "type": "string",
                        "description": "Se has_image è false, diagramma SVG minimale valido (<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 420 220'>...</svg>); altrimenti stringa vuota.",
                    },
                    "is_wildcard": {
                        "type": "boolean",
                        "description": "true per i 2 spunti Jolly/Serendipità, false per gli 8 spunti in target.",
                    },
                },
                "required": [
                    "candidate_index",
                    "category",
                    "read_seconds",
                    "title",
                    "core_idea",
                    "potentia_angle",
                    "svg_diagram",
                    "is_wildcard",
                ],
            },
        }
    },
    "required": ["cards"],
}


# ---------------------------------------------------------------------------
# Strutture Dati Interne
# ---------------------------------------------------------------------------


@dataclass
class CandidateItem:
    source_id: str
    source_name: str
    category: str
    source_type: str
    origin: str  # "bottom_up" | "editorial"
    weight: float
    title: str
    url: str
    published: str
    summary: str
    image_url: Optional[str] = None
    score: float = 1.0


# ---------------------------------------------------------------------------
# Utility & HTTP Sicuro con Limite Byte
# ---------------------------------------------------------------------------


def gha_annotate(level: str, msg: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        safe = str(msg).replace("\n", " ")[:400]
        print(f"::{level}::{safe}", flush=True)


def normalize_origin(val: Optional[str]) -> str:
    raw = str(val or "").strip().lower()
    if raw in ("bottom_up", "bottom-up", "indie", "community"):
        return "bottom_up"
    return "editorial"


def read_limited(resp: requests.Response, max_bytes: int, max_seconds: float = 6.0) -> bytes:
    chunks: list[bytes] = []
    total = 0
    started = datetime.now(timezone.utc).timestamp()
    try:
        for chunk in resp.iter_content(chunk_size=16384):
            if not chunk:
                continue
            chunks.append(chunk)
            total += len(chunk)
            if total >= max_bytes:
                break
            if (datetime.now(timezone.utc).timestamp() - started) > max_seconds:
                break
    finally:
        resp.close()
    return b"".join(chunks)


def clean_html_text(raw: str, max_len: int = 1600) -> str:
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


def verify_youtube_not_short(video_id: str) -> bool:
    """
    Su YouTube, /shorts/<id> risponde 200 se il video è uno Short,
    mentre per video long-form standard redirige (303) verso /watch?v=<id>.
    """
    if not video_id:
        return False
    check_url = f"https://www.youtube.com/shorts/{video_id}"
    try:
        resp = requests.head(
            check_url,
            allow_redirects=False,
            timeout=4,
            headers={"User-Agent": USER_AGENT},
        )
        if resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location", "")
            if "/watch" in location:
                return True
            if "/shorts/" in location:
                return False
        if resp.status_code == 200:
            return False
    except Exception:
        pass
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
    thumbs = getattr(entry, "media_thumbnail", None) or []
    for t in thumbs:
        u = t.get("url")
        if is_valid_image_url(u):
            return u

    media = getattr(entry, "media_content", None) or []
    for m in media:
        u = m.get("url")
        mtype = (m.get("type") or "").lower()
        medium = (m.get("medium") or "").lower()
        if is_valid_image_url(u) and (medium == "image" or mtype.startswith("image/") or not mtype):
            return u

    enclosures = getattr(entry, "enclosures", None) or []
    for enc in enclosures:
        u = enc.get("href") or enc.get("url")
        etype = (enc.get("type") or "").lower()
        if is_valid_image_url(u) and (
            etype.startswith("image/")
            or any(u.lower().endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp"))
        ):
            return u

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


def enrich_candidate_from_page(item: CandidateItem) -> CandidateItem:
    if item.source_type not in ("rss", "hn_api"):
        return item
    if item.image_url and len(item.summary) >= 600:
        return item
    try:
        resp = requests.get(
            item.url,
            timeout=HTML_TIMEOUT,
            stream=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml",
            },
        )
        if resp.status_code != 200:
            return item
        content_type = resp.headers.get("Content-Type", "").lower()
        if "html" not in content_type and "xml" not in content_type:
            return item

        raw_bytes = read_limited(resp, MAX_HTML_BYTES)
        html = raw_bytes.decode(resp.encoding or "utf-8", errors="ignore")
        soup = BeautifulSoup(html, "html.parser")

        if not item.image_url:
            for attr, key in (
                ("property", "og:image"),
                ("property", "og:image:secure_url"),
                ("name", "twitter:image"),
                ("name", "twitter:image:src"),
            ):
                tag = soup.find("meta", attrs={attr: key})
                if tag and tag.get("content"):
                    cand = urljoin(item.url, tag["content"].strip())
                    if is_valid_image_url(cand):
                        item.image_url = cand
                        break

        if len(item.summary) < 600:
            paragraphs = []
            for p in soup.find_all("p"):
                txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
                if len(txt) >= 55:
                    paragraphs.append(txt)
                if sum(len(x) for x in paragraphs) >= 1900:
                    break
            extra = " ".join(paragraphs)
            if not extra:
                for attr, key in (("property", "og:description"), ("name", "description")):
                    mtag = soup.find("meta", attrs={attr: key})
                    if mtag and mtag.get("content"):
                        extra = mtag["content"].strip()
                        break
            if len(extra) > len(item.summary):
                item.summary = extra[:2000]
    except Exception:
        pass
    return item


# ---------------------------------------------------------------------------
# Caricamento Configurazione, Fonti & Feedback
# ---------------------------------------------------------------------------


def load_seed_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_sources_and_feedback(
    seed_cfg: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, float], str]:
    seed_sources = list(seed_cfg.get("sources", []))
    seed_origin_by_id = {
        s["id"]: normalize_origin(s.get("origin")) for s in seed_sources if s.get("id")
    }
    sources = seed_sources
    category_boosts: dict[str, float] = defaultdict(lambda: 1.0)
    feedback_summary_lines: list[str] = []

    apps_script_url = os.environ.get("APPS_SCRIPT_URL", "").strip()
    pin = os.environ.get("POTENTIA_PIN", "").strip()
    csv_url = os.environ.get("POTENTIA_SOURCES_CSV_URL", "").strip()

    if apps_script_url and pin:
        try:
            resp = requests.get(
                apps_script_url,
                params={"pin": pin, "action": "pipeline_sync"},
                timeout=FEED_TIMEOUT,
            )
            if resp.status_code == 200:
                payload = resp.json()
                if payload.get("ok"):
                    remote_sources = payload.get("sources") or []
                    if remote_sources:
                        for rs in remote_sources:
                            if not rs.get("origin"):
                                rs["origin"] = seed_origin_by_id.get(rs.get("id", ""), "editorial")
                            else:
                                rs["origin"] = normalize_origin(rs.get("origin"))
                        sources = remote_sources
                        logger.info("Caricate %d fonti da Apps Script.", len(sources))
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
                            "Aree apprezzate: "
                            + ", ".join(f"{k} (+{v})" for k, v in up_cats.items())
                        )
                    if down_cats:
                        feedback_summary_lines.append(
                            "Aree segnate 'Fuori tema' (ridurre priorità): "
                            + ", ".join(f"{k} (-{v})" for k, v in down_cats.items())
                        )
                    if saved_titles:
                        feedback_summary_lines.append(
                            "Esempi recenti salvati: " + " | ".join(saved_titles[-5:])
                        )
        except Exception as exc:
            logger.warning("Sincronizzazione Apps Script fallita, uso seed: %s", exc)

    elif csv_url:
        try:
            resp = requests.get(csv_url, timeout=FEED_TIMEOUT)
            if resp.status_code == 200 and resp.text.strip():
                reader = csv.DictReader(io.StringIO(resp.text))
                parsed = []
                for idx, row in enumerate(reader):
                    url = (row.get("url") or "").strip()
                    if not url:
                        continue
                    sid = (row.get("id") or f"sheet-{idx}").strip()
                    active_val = str(row.get("active") or "TRUE").strip().lower()
                    raw_origin = (row.get("origin") or "").strip()
                    parsed.append(
                        {
                            "id": sid,
                            "name": (row.get("name") or "Fonte").strip(),
                            "category": (row.get("category") or "Jolly Serendipità").strip(),
                            "type": (row.get("type") or "rss").strip(),
                            "url": url,
                            "active": active_val in ("true", "1", "yes", "si", "sì"),
                            "weight": float(row.get("weight") or 1.0),
                            "origin": normalize_origin(
                                raw_origin or seed_origin_by_id.get(sid, "editorial")
                            ),
                            "notes": (row.get("notes") or "").strip(),
                        }
                    )
                if parsed:
                    sources = parsed
                    logger.info("Caricate %d fonti da CSV Sheet.", len(sources))
        except Exception as exc:
            logger.warning("Lettura CSV fallita, uso seed: %s", exc)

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
            if card.get("title"):
                seen_titles.add(card["title"].strip().lower())
    return seen_urls, seen_titles, archive


# ---------------------------------------------------------------------------
# Raccolta Candidati Parallela (RSS, YouTube Long-Form, Wikipedia, HN API)
# ---------------------------------------------------------------------------


def collect_hn_api(source: dict[str, Any], max_items: int = 4) -> list[CandidateItem]:
    resp = requests.get(
        source["url"],
        timeout=FEED_TIMEOUT,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    resp.raise_for_status()
    data = resp.json()
    hits = data.get("hits") or []
    items: list[CandidateItem] = []

    for hit in hits:
        if len(items) >= max_items:
            break
        ext_url = (hit.get("url") or "").strip()
        title = clean_html_text(hit.get("title") or "", max_len=180)
        if not ext_url or not title:
            continue
        if not (ext_url.startswith("https://") or ext_url.startswith("http://")):
            continue
        if "news.ycombinator.com" in ext_url.lower() or ext_url.lower().endswith(".pdf"):
            continue
        if is_blocked_short_url(ext_url, title):
            continue

        points = int(hit.get("points") or 0)
        comments = int(hit.get("num_comments") or 0)
        story_text = clean_html_text(hit.get("story_text") or "", max_len=1200)
        summary = (
            story_text
            if story_text
            else f"Progetto/articolo discusso su Hacker News ({points} punti, {comments} commenti): {title}"
        )
        created_at = (hit.get("created_at") or "")[:10] or datetime.now(ROME_TZ).strftime("%Y-%m-%d")

        items.append(
            CandidateItem(
                source_id=source["id"],
                source_name=source["name"],
                category=source["category"],
                source_type="hn_api",
                origin=normalize_origin(source.get("origin", "bottom_up")),
                weight=float(source.get("weight", 1.2)),
                title=title,
                url=ext_url,
                published=created_at,
                summary=summary,
                image_url=None,
            )
        )
    return items


def collect_rss_source(source: dict[str, Any], max_items: int = 3) -> list[CandidateItem]:
    url = source["url"]
    resp = requests.get(
        url,
        timeout=FEED_TIMEOUT,
        stream=True,
        headers={"User-Agent": USER_AGENT},
    )
    resp.raise_for_status()
    raw_feed = read_limited(resp, MAX_FEED_BYTES)
    feed = feedparser.parse(raw_feed)
    items: list[CandidateItem] = []

    is_youtube = source.get("type") == "youtube_rss" or "youtube.com/feeds/videos.xml" in url
    origin = normalize_origin(source.get("origin"))

    for entry in feed.entries[:10]:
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
        summary = clean_html_text(raw_summary, max_len=1600)

        if is_blocked_short_url(raw_link, title, summary):
            continue

        final_url = raw_link
        image_url = extract_image_from_feed_entry(entry)

        if is_youtube:
            final_url, video_id = normalize_youtube_watch_url(entry, raw_link)
            if video_id and not verify_youtube_not_short(video_id):
                logger.info("Scartato YouTube Short: %s", final_url)
                continue
            if video_id and not image_url:
                image_url = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
            if not summary:
                summary = clean_html_text(
                    getattr(entry, "media_description", "") or title, max_len=1200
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
                origin=origin,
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
    source: dict[str, Any], target_date: datetime
) -> list[CandidateItem]:
    base_url = source["url"].rstrip("/")
    items: list[CandidateItem] = []
    origin = normalize_origin(source.get("origin"))
    for delta in (0, 1):
        d = target_date.astimezone(timezone.utc) - timedelta(days=delta)
        endpoint = f"{base_url}/{d:%Y}/{d:%m}/{d:%d}"
        try:
            resp = requests.get(
                endpoint,
                timeout=FEED_TIMEOUT,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            candidates_wiki = []
            if isinstance(data.get("tfa"), dict):
                candidates_wiki.append(("Today's Featured Article", data["tfa"]))
            for mr in (data.get("mostread", {}) or {}).get("articles", [])[:4]:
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
                        origin=origin,
                        weight=float(source.get("weight", 1.1)),
                        title=title,
                        url=page_url,
                        published=d.strftime("%Y-%m-%d"),
                        summary=extract[:1600],
                        image_url=thumb if is_valid_image_url(thumb) else None,
                    )
                )
            if items:
                break
        except Exception as exc:
            logger.warning("Errore Wikipedia Featured %s: %s", endpoint, exc)
    return items[:2]


def fetch_one_source(src: dict[str, Any], target_date: datetime) -> list[CandidateItem]:
    try:
        stype = src.get("type", "rss")
        if stype == "wikipedia_featured":
            batch = collect_wikipedia_featured(src, target_date)
        elif stype == "hn_api":
            batch = collect_hn_api(src, max_items=4)
        else:
            batch = collect_rss_source(src, max_items=3)
        logger.info("Fonte %-26s (%s) -> %d candidati", src["name"][:26], src.get("origin", "editorial"), len(batch))
        return batch
    except Exception as exc:
        logger.warning("Fonte fallita (%s): %s", src.get("name"), exc)
        return []


def select_balanced_pool(
    deduped: list[CandidateItem],
    max_per_source: int = MAX_PER_SOURCE_IN_POOL,
    total_cap: int = MAX_CANDIDATES_FOR_LLM,
) -> list[CandidateItem]:
    """
    Costruisce un pool equilibrato 50/50 (~18 bottom_up + ~18 editorial),
    limitando tassativamente a max_per_source elementi per singola fonte
    e bilanciando le categorie.
    """
    # 1. Cap rigoroso per singola fonte
    by_source: dict[str, list[CandidateItem]] = defaultdict(list)
    for item in deduped:
        by_source[item.source_id].append(item)

    capped: list[CandidateItem] = []
    for src_items in by_source.values():
        src_items.sort(key=lambda x: x.score, reverse=True)
        capped.extend(src_items[:max_per_source])

    def pick_half(pool_items: list[CandidateItem], limit: int) -> list[CandidateItem]:
        by_cat: dict[str, list[CandidateItem]] = defaultdict(list)
        for it in pool_items:
            by_cat[it.category].append(it)
        for cat_list in by_cat.values():
            cat_list.sort(key=lambda x: x.score, reverse=True)

        picked: list[CandidateItem] = []
        # Round-robin tra categorie per evitare che una sola categoria saturi la metà
        round_idx = 0
        while len(picked) < limit:
            added_this_round = False
            cats = sorted(by_cat.keys(), key=lambda c: len(by_cat[c]), reverse=True)
            for c in cats:
                if round_idx < len(by_cat[c]) and len(picked) < limit:
                    picked.append(by_cat[c][round_idx])
                    added_this_round = True
            if not added_this_round:
                break
            round_idx += 1
        return picked

    bottom_items = [x for x in capped if x.origin == "bottom_up"]
    editorial_items = [x for x in capped if x.origin != "bottom_up"]

    half = total_cap // 2
    picked_bottom = pick_half(bottom_items, half)
    picked_editorial = pick_half(editorial_items, total_cap - len(picked_bottom))

    # Se una metà ha meno elementi disponibili, riempi con l'altra
    if len(picked_bottom) + len(picked_editorial) < total_cap:
        used_urls = {x.url for x in picked_bottom + picked_editorial}
        remainder = [x for x in capped if x.url not in used_urls]
        remainder.sort(key=lambda x: x.score, reverse=True)
        needed = total_cap - (len(picked_bottom) + len(picked_editorial))
        picked_editorial.extend(remainder[:needed])

    merged = picked_bottom + picked_editorial
    merged.sort(key=lambda x: x.score, reverse=True)
    return merged


def collect_all_candidates(
    sources: list[dict[str, Any]],
    category_boosts: dict[str, float],
    seen_urls: set[str],
    seen_titles: set[str],
    target_date: datetime,
) -> list[CandidateItem]:
    all_items: list[CandidateItem] = []

    pool = ThreadPoolExecutor(max_workers=12)
    try:
        futures = [pool.submit(fetch_one_source, src, target_date) for src in sources]
        try:
            for fut in as_completed(futures, timeout=30):
                try:
                    all_items.extend(fut.result(timeout=1))
                except Exception:
                    pass
        except TimeoutError:
            logger.warning("Timeout raccolta feed (30s): procedo con %d candidati raccolti.", len(all_items))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    deduped: list[CandidateItem] = []
    local_urls: set[str] = set()
    for item in all_items:
        u = item.url.strip()
        t_norm = item.title.strip().lower()
        if u in seen_urls or u in local_urls or t_norm in seen_titles:
            continue
        if is_blocked_short_url(u, item.title, item.summary):
            continue
        local_urls.add(u)
        boost = category_boosts.get(item.category, 1.0)
        item.score = item.weight * boost + random.uniform(0.0, 0.15)
        deduped.append(item)

    selected_pool = select_balanced_pool(deduped)
    msg = (
        f"Pool bilanciato pronto: {len(selected_pool)} candidati "
        f"({sum(1 for x in selected_pool if x.origin == 'bottom_up')} bottom_up, "
        f"{sum(1 for x in selected_pool if x.origin != 'bottom_up')} editorial)"
    )
    logger.info(msg)
    gha_annotate("notice", msg)

    epool = ThreadPoolExecutor(max_workers=10)
    enriched_map: dict[int, CandidateItem] = {i: item for i, item in enumerate(selected_pool)}
    try:
        fut_to_idx = {
            epool.submit(enrich_candidate_from_page, item): i
            for i, item in enumerate(selected_pool)
        }
        try:
            for fut in as_completed(fut_to_idx, timeout=25):
                idx = fut_to_idx[fut]
                try:
                    enriched_map[idx] = fut.result(timeout=1)
                except Exception:
                    pass
        except TimeoutError:
            logger.warning("Timeout enrichment HTML (25s): procedo con i risultati pronti.")
    finally:
        epool.shutdown(wait=False, cancel_futures=True)

    gha_annotate("notice", "Enrichment completato, avvio curazione Gemini.")
    return [enriched_map[i] for i in range(len(selected_pool))]


# ---------------------------------------------------------------------------
# Curatore Gemini (google-genai Interactions API) & Validazione Rigida
# ---------------------------------------------------------------------------

CURATOR_SYSTEM_PROMPT = """Sei il Curatore Editoriale di "Potentia", un distillatore quotidiano di micro-informazioni ad alta densità.

FILOSOFIA GUIDA ("POTENZA E POTENZIALITÀ"):
Il tuo utente rifiuta il doom scrolling, il gossip tecnologico, la cronaca sterile e il clickbait. Cerca invece idee, progetti costruiti dal basso, scoperte scientifiche, oggetti di design, tecniche di making/stampa 3D/ESP32, lenti psicologiche o concetti filosofici che incarnino il concetto di "potenza" (potentia): qualcosa che aumenta concretamente la capacità di comprendere la realtà, risolvere un problema, creare qualcosa di nuovo o vedere una possibilità che prima non esisteva.

REGOLE DI SELEZIONE TASSATIVE (SU CANDIDATI DEL GIORNO):
1. Seleziona esattamente 10 elementi con `candidate_index` univoci:
   - Esattamente 5 elementi con `origin = "bottom_up"` (progetti indie, Show HN, Hackster, creator YouTube maker/laboratorio) e 5 elementi con `origin = "editorial"` (riviste/blog tecnici).
   - Di questi 10: 8 in target (`is_wildcard = false`) + 2 "Jolly / Serendipità" (`is_wildcard = true`, fuori schema ma ricchi di potenzialità).
2. TASSO DI DIVERSITÀ OBBLIGATORIO:
   - MAI più di 1 carta dalla stessa fonte (`source_title` / `source_id`) nello stesso giorno.
   - MAI più di 2 carte della stessa `category` nello stesso giorno (su tutte le categorie, inclusa Jolly Serendipità).
3. Scarta sempre: polemiche politiche quotidiane, rumor su smartphone privi di reale novità concettuale, liste clickbait, comunicati promozionali vuoti o video brevi/Shorts.

REGOLE DI SCRITTURA PER OGNI CARTA (LINGUA: ITALIANO):
- `title`: max 9 parole, chiaro, evocativo, zero punti esclamativi urlati.
- `core_idea`: sviluppo approfondito ma denso e cristallino in italiano (90–140 parole, circa 7–10 righe, diviso in 2 o 3 paragrafi brevi separati da `\n\n`). Nel primo paragrafo inquadra il problema o il contesto; nel secondo spiega il meccanismo concreto, l'esperimento, i numeri o la soluzione tecnica nella fonte; nell'eventuale terzo paragrafo chiarisci limiti o implicazioni pratiche. Zero fuffa, alta densità informativa, traducendo con precisione anche da fonti inglesi.
- `potentia_angle`: 2-3 righe incisive che rispondono a "Quale nuova capacità o possibilità apre questo spunto?": spiega perché questa idea o tecnica amplia la potenza d'azione, di progettazione o di comprensione critica del lettore.
- `read_seconds`: stima onesta tra 45 e 90 secondi.
- `svg_diagram`: se `has_image` del candidato è `false`, genera un diagramma SVG minimale valido (`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 220">...</svg>`) con sfondo `#F6F3EC`, max 4 blocchi/nodi e frecce pulite, colori caldi sobrii (`#1F3A5F`, `#C86D51`, `#2C3531`, `#E7E0D3`), e testo italiano brevissimo e leggibile. Se `has_image` è `true`, imposta `svg_diagram` a stringa vuota `""`.
- Rispondi esclusivamente in formato JSON valido conforme allo schema richiesto."""


def check_selection_constraints(
    raw_cards: list[dict[str, Any]], candidates: list[CandidateItem]
) -> list[str]:
    """Verifica i vincoli di diversità sulla selezione proposta da Gemini."""
    errors: list[str] = []
    if len(raw_cards) != TARGET_CARDS:
        errors.append(f"Numero carte diverso da {TARGET_CARDS}: {len(raw_cards)}")

    used_indices: set[int] = set()
    source_counts: Counter[str] = Counter()
    cat_counts: Counter[str] = Counter()
    origin_counts: Counter[str] = Counter()

    for item in raw_cards:
        try:
            c_idx = int(item.get("candidate_index", -1))
        except (TypeError, ValueError):
            errors.append("candidate_index non valido")
            continue
        if c_idx < 0 or c_idx >= len(candidates):
            errors.append(f"candidate_index fuori range: {c_idx}")
            continue
        if c_idx in used_indices:
            errors.append(f"candidate_index duplicato: {c_idx}")
            continue
        used_indices.add(c_idx)
        cand = candidates[c_idx]
        cat = str(item.get("category") or cand.category).strip()
        if cat not in ALLOWED_CATEGORIES:
            cat = cand.category
        source_counts[cand.source_id] += 1
        cat_counts[cat] += 1
        origin_counts[cand.origin] += 1

    for sid, cnt in source_counts.items():
        if cnt > MAX_PER_SOURCE_FINAL:
            errors.append(f"Troppi elementi dalla fonte '{sid}': {cnt} (max {MAX_PER_SOURCE_FINAL})")

    for cat, cnt in cat_counts.items():
        if cnt > MAX_PER_CATEGORY_FINAL:
            errors.append(f"Troppi elementi nella categoria '{cat}': {cnt} (max {MAX_PER_CATEGORY_FINAL})")

    bottom_avail = len({c.source_id for c in candidates if c.origin == "bottom_up"})
    editorial_avail = len({c.source_id for c in candidates if c.origin != "bottom_up"})
    if bottom_avail >= TARGET_BOTTOM_UP and editorial_avail >= TARGET_EDITORIAL:
        if origin_counts["bottom_up"] != TARGET_BOTTOM_UP or origin_counts["editorial"] != TARGET_EDITORIAL:
            errors.append(
                f"Bilanciamento origin non rispettato: {origin_counts['bottom_up']} bottom_up e "
                f"{origin_counts['editorial']} editorial (richiesti {TARGET_BOTTOM_UP} + {TARGET_EDITORIAL})"
            )

    return errors


def curate_with_gemini(
    candidates: list[CandidateItem],
    feedback_text: str,
    target_date_str: str,
) -> tuple[list[dict[str, Any]], str]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY non impostata. Configura la chiave nei GitHub Secrets o nell'ambiente locale."
        )

    client = genai.Client(api_key=api_key, http_options={"timeout": 55_000})

    serialized_candidates = []
    for i, c in enumerate(candidates):
        serialized_candidates.append(
            {
                "candidate_index": i,
                "origin": c.origin,
                "category_hint": c.category,
                "source_id": c.source_id,
                "source_title": c.source_name,
                "source_url": c.url,
                "has_image": bool(c.image_url),
                "published": c.published,
                "title": c.title,
                "summary": c.summary[:950],
            }
        )

    base_prompt = (
        f"Data di oggi: {target_date_str}\n\n"
        f"Contesto feedback recente dell'utente:\n{feedback_text}\n\n"
        f"Candidati raccolti oggi ({len(serialized_candidates)} elementi):\n"
        f"{json.dumps(serialized_candidates, ensure_ascii=False, indent=2)}\n\n"
        f"Seleziona esattamente {TARGET_CARDS} candidate_index distinti rispettando TASSATIVAMENTE: "
        f"{TARGET_BOTTOM_UP} con origin='bottom_up' + {TARGET_EDITORIAL} con origin='editorial', "
        f"MAX {MAX_PER_SOURCE_FINAL} per singolo source_id, MAX {MAX_PER_CATEGORY_FINAL} per category, "
        f"8 target (is_wildcard=false) + 2 Jolly (is_wildcard=true)."
    )

    models_to_try = [PRIMARY_MODEL]
    if FALLBACK_MODEL and FALLBACK_MODEL != PRIMARY_MODEL:
        models_to_try.append(FALLBACK_MODEL)

    last_error: Optional[Exception] = None
    best_partial: Optional[tuple[list[dict[str, Any]], str]] = None

    for model_name in models_to_try:
        prompt_to_send = base_prompt
        for attempt in (1, 2):
            try:
                logger.info(
                    "Invio %d candidati a Gemini (%s, tentativo %d)...",
                    len(candidates),
                    model_name,
                    attempt,
                )
                interaction = client.interactions.create(
                    model=model_name,
                    system_instruction=CURATOR_SYSTEM_PROMPT,
                    input=prompt_to_send,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": DAILY_DOSE_SCHEMA,
                    },
                )
                raw_json = interaction.output_text
                if not raw_json:
                    raise ValueError(f"Risposta vuota da {model_name}")
                parsed = json.loads(raw_json)
                cards = parsed.get("cards") if isinstance(parsed, dict) else None
                if not isinstance(cards, list) or len(cards) < TARGET_CARDS:
                    raise ValueError(
                        f"Numero carte insufficiente da {model_name}: {len(cards) if isinstance(cards, list) else 'non-list'}"
                    )

                best_partial = (cards[:TARGET_CARDS], model_name)
                violations = check_selection_constraints(best_partial[0], candidates)
                if not violations:
                    msg = f"Curazione valida completata con {model_name} (tentativo {attempt})."
                    logger.info(msg)
                    gha_annotate("notice", msg)
                    return best_partial

                warn_msg = f"Vincoli violati da {model_name} (t{attempt}): {'; '.join(violations)}"
                logger.warning(warn_msg)
                gha_annotate("warning", warn_msg)
                prompt_to_send = (
                    base_prompt
                    + "\n\nCORREZIONE OBBLIGATORIA rispetto al tentativo precedente: "
                    + " | ".join(violations)
                    + ". Riscrivi la selezione rispettando tutti i vincoli numerici."
                )
            except Exception as exc:
                err_msg = f"Chiamata {model_name} (t{attempt}) fallita: {exc}"
                logger.warning(err_msg)
                gha_annotate("warning", err_msg)
                last_error = exc
                break

    if best_partial is not None:
        logger.warning("Uso miglior output parziale + riparazione deterministica Python.")
        return best_partial

    gha_annotate("error", f"Tutti i modelli Gemini hanno fallito: {last_error}")
    raise RuntimeError(f"Tutti i modelli Gemini hanno fallito: {last_error}")


# ---------------------------------------------------------------------------
# Assemblaggio Finale & Riparazione Deterministica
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
    cleaned = re.sub(r"<script[\s\S]*?</script>", "", svg, flags=re.IGNORECASE)
    cleaned = re.sub(r"\son\w+\s*=\s*(['\"]).*?\1", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def build_final_cards(
    raw_cards: list[dict[str, Any]],
    candidates: list[CandidateItem],
    date_str: str,
) -> list[dict[str, Any]]:
    """
    Costruisce le 10 carte finali applicando enforcement deterministico su:
    - max 1 carta per source_id
    - max 2 carte per category
    - bilanciamento 5 bottom_up + 5 editorial (quando disponibili nel pool)
    - zero URL short-form
    """
    used_indices: set[int] = set()
    source_counts: Counter[str] = Counter()
    cat_counts: Counter[str] = Counter()
    origin_counts: Counter[str] = Counter()

    bottom_avail = len({c.source_id for c in candidates if c.origin == "bottom_up"})
    editorial_avail = len({c.source_id for c in candidates if c.origin != "bottom_up"})
    enforce_origin = bottom_avail >= TARGET_BOTTOM_UP and editorial_avail >= TARGET_EDITORIAL

    accepted: list[tuple[int, Optional[dict[str, Any]], str]] = []

    # Pass 1: accetta le scelte di Gemini che rispettano tutti i vincoli
    for item in raw_cards:
        try:
            c_idx = int(item.get("candidate_index", -1))
        except (TypeError, ValueError):
            continue
        if c_idx < 0 or c_idx >= len(candidates) or c_idx in used_indices:
            continue
        src = candidates[c_idx]
        if is_blocked_short_url(src.url, src.title, src.summary):
            continue

        cat = str(item.get("category") or src.category).strip()
        if cat not in ALLOWED_CATEGORIES:
            cat = src.category if src.category in ALLOWED_CATEGORIES else "Jolly Serendipità"

        origin_cap = TARGET_BOTTOM_UP if src.origin == "bottom_up" else TARGET_EDITORIAL
        if source_counts[src.source_id] >= MAX_PER_SOURCE_FINAL:
            continue
        if cat_counts[cat] >= MAX_PER_CATEGORY_FINAL:
            continue
        if enforce_origin and origin_counts[src.origin] >= origin_cap:
            continue

        used_indices.add(c_idx)
        source_counts[src.source_id] += 1
        cat_counts[cat] += 1
        origin_counts[src.origin] += 1
        accepted.append((c_idx, item, cat))

    # Pass 2: ripara eventuali slot mancanti scegliendo i migliori candidati compatibili
    if len(accepted) < TARGET_CARDS:
        sorted_pool = sorted(
            [(i, c) for i, c in enumerate(candidates) if i not in used_indices],
            key=lambda x: (len(x[1].summary) >= 80, x[1].score),
            reverse=True,
        )
        while len(accepted) < TARGET_CARDS:
            needed_origin: Optional[str] = None
            if enforce_origin:
                if origin_counts["bottom_up"] < TARGET_BOTTOM_UP:
                    needed_origin = "bottom_up"
                elif origin_counts["editorial"] < TARGET_EDITORIAL:
                    needed_origin = "editorial"

            chosen_pair: Optional[tuple[int, CandidateItem]] = None
            for i, c in sorted_pool:
                if i in used_indices or is_blocked_short_url(c.url, c.title, c.summary):
                    continue
                if needed_origin and c.origin != needed_origin:
                    continue
                if source_counts[c.source_id] >= MAX_PER_SOURCE_FINAL:
                    continue
                if cat_counts[c.category] >= MAX_PER_CATEGORY_FINAL:
                    continue
                chosen_pair = (i, c)
                break

            if chosen_pair is None:
                for i, c in sorted_pool:
                    if i in used_indices or is_blocked_short_url(c.url, c.title, c.summary):
                        continue
                    if source_counts[c.source_id] >= MAX_PER_SOURCE_FINAL:
                        continue
                    if cat_counts[c.category] >= MAX_PER_CATEGORY_FINAL:
                        continue
                    chosen_pair = (i, c)
                    break

            if chosen_pair is None:
                for i, c in sorted_pool:
                    if i not in used_indices and not is_blocked_short_url(c.url, c.title, c.summary):
                        chosen_pair = (i, c)
                        break

            if chosen_pair is None:
                break

            c_idx, src = chosen_pair
            used_indices.add(c_idx)
            source_counts[src.source_id] += 1
            cat_counts[src.category] += 1
            origin_counts[src.origin] += 1
            accepted.append((c_idx, None, src.category))

    # Se ci sono slot riparati in Python (item is None) e abbiamo GEMINI_API_KEY,
    # distilla quei singoli candidati in italiano così nessuna carta resta grezza.
    repaired_slots = [c_idx for c_idx, item, _ in accepted[:TARGET_CARDS] if item is None]
    repaired_map: dict[int, dict[str, Any]] = {}
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if repaired_slots and api_key:
        try:
            client = genai.Client(api_key=api_key, http_options={"timeout": 45_000})
            rep_payload = [
                {
                    "candidate_index": idx_c,
                    "category_hint": candidates[idx_c].category,
                    "source_title": candidates[idx_c].source_name,
                    "source_url": candidates[idx_c].url,
                    "has_image": bool(candidates[idx_c].image_url),
                    "title": candidates[idx_c].title,
                    "summary": candidates[idx_c].summary[:1200],
                }
                for idx_c in repaired_slots
            ]
            rep_schema = {
                "type": "object",
                "properties": {
                    "cards": DAILY_DOSE_SCHEMA["properties"]["cards"],
                },
                "required": ["cards"],
            }
            rep_interaction = client.interactions.create(
                model=PRIMARY_MODEL,
                system_instruction=CURATOR_SYSTEM_PROMPT,
                input=(
                    "Distilla in italiano esattamente tutti questi candidati di completamento "
                    "(mantieni gli stessi candidate_index, scrivi titolo, core_idea in 90-140 parole divise in 2-3 paragrafi e potentia_angle):\n"
                    + json.dumps(rep_payload, ensure_ascii=False, indent=2)
                ),
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": rep_schema,
                },
            )
            rep_parsed = json.loads(rep_interaction.output_text or "{}")
            for rc in rep_parsed.get("cards") or []:
                repaired_map[int(rc["candidate_index"])] = rc
            logger.info("Distillate in italiano %d carte riparate.", len(repaired_map))
        except Exception as exc:
            logger.warning("Distillazione carte riparate non riuscita: %s", exc)

    final_cards: list[dict[str, Any]] = []
    for idx, (c_idx, item, cat) in enumerate(accepted[:TARGET_CARDS]):
        src = candidates[c_idx]
        if item is None:
            item = repaired_map.get(c_idx)
        if item is not None:
            title = str(item.get("title") or src.title).strip()
            core_idea = str(item.get("core_idea") or src.summary).strip()
            potentia_angle = str(item.get("potentia_angle") or "").strip()
            read_seconds = max(45, min(95, int(item.get("read_seconds") or 60)))
            is_wildcard = bool(item.get("is_wildcard", cat == "Jolly Serendipità"))
            raw_svg = item.get("svg_diagram")
        else:
            title = src.title.strip()
            core_idea = src.summary.strip()
            potentia_angle = (
                "Spunto selezionato per ampliare il repertorio pratico e concettuale oltre il feed tradizionale."
            )
            read_seconds = 60
            is_wildcard = cat == "Jolly Serendipità"
            raw_svg = None

        if is_blocked_short_url(src.url, title, core_idea):
            raise RuntimeError(f"Violazione regola anti-Short rilevata su {src.url}")

        short_hash = hashlib.sha1(f"{date_str}:{src.url}".encode("utf-8")).hexdigest()[:8]
        card_id = f"pot-{date_str.replace('-', '')}-{idx + 1:02d}-{short_hash}"

        image_url = src.image_url if is_valid_image_url(src.image_url) else None
        svg_diagram = None if image_url else sanitize_svg(raw_svg, title, cat)

        final_cards.append(
            {
                "id": card_id,
                "date": date_str,
                "category": cat,
                "read_seconds": read_seconds,
                "title": title,
                "image_url": image_url,
                "svg_diagram": svg_diagram,
                "core_idea": core_idea,
                "potentia_angle": potentia_angle,
                "source_title": src.source_name.strip(),
                "source_url": src.url.strip(),
                "is_wildcard": is_wildcard,
                "origin": src.origin,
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

    logger.info(
        "Salvati %d spunti in %s e aggiornato %s (%d voci).",
        len(cards),
        DAILY_PATH,
        ARCHIVE_PATH,
        len(merged_archive),
    )


def main() -> int:
    now_rome = datetime.now(ROME_TZ)
    date_str = now_rome.strftime("%Y-%m-%d")
    logger.info("Avvio generazione dose Potentia per %s", date_str)

    seed_cfg = load_seed_config()
    sources, category_boosts, feedback_text = load_sources_and_feedback(seed_cfg)
    logger.info("Fonti attive pronte: %d", len(sources))

    seen_urls, seen_titles, existing_archive = load_recent_archive_urls(days=30)
    candidates = collect_all_candidates(
        sources=sources,
        category_boosts=category_boosts,
        seen_urls=seen_urls,
        seen_titles=seen_titles,
        target_date=now_rome,
    )
    logger.info("Pool finale candidati pronti per curazione: %d", len(candidates))

    if len(candidates) < TARGET_CARDS:
        raise RuntimeError(
            f"Candidati insufficienti ({len(candidates)} < {TARGET_CARDS})."
        )

    raw_cards, model_used = curate_with_gemini(candidates, feedback_text, date_str)
    cards = build_final_cards(raw_cards, candidates, date_str)
    save_outputs(cards, date_str, model_used, existing_archive)
    return 0


if __name__ == "__main__":
    sys.exit(main())
