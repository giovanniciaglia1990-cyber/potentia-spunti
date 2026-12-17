import sys
import types
import unittest
from collections import Counter
from pathlib import Path

# Stub light external deps only if missing in sandbox test env
for mod_name in ("feedparser", "requests", "bs4"):
    if mod_name not in sys.modules:
        stub = types.ModuleType(mod_name)
        if mod_name == "bs4":
            stub.BeautifulSoup = object
        if mod_name == "requests":
            stub.Response = object
        sys.modules[mod_name] = stub

if "google" not in sys.modules:
    google_pkg = types.ModuleType("google")
    google_pkg.genai = types.ModuleType("google.genai")
    sys.modules["google"] = google_pkg
    sys.modules["google.genai"] = google_pkg.genai

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import generate_daily as gd  # noqa: E402


def make_mock_candidates():
    items = []
    # 6 items from Bambu Lab (editorial, Making & 3D) -> should be capped!
    for i in range(6):
        items.append(
            gd.CandidateItem(
                source_id="bambu-lab-blog",
                source_name="Bambu Lab Blog",
                category="Making & 3D",
                source_type="rss",
                origin="editorial",
                weight=1.3,
                title=f"Bambu Article {i}",
                url=f"https://blog.bambulab.com/p-{i}",
                published="2026-12-17",
                summary="Dettaglio tecnico stampa 3D " * 8,
                score=1.5 - i * 0.01,
            )
        )

    editorial_specs = [
        ("quanta-magazine", "Quanta Magazine", "Scienza & Sistemi"),
        ("ars-science", "Ars Technica Science", "Scienza & Sistemi"),
        ("aeon-ideas", "Aeon Essays", "Filosofia & Psicologia"),
        ("psyche-co", "Psyche", "Filosofia & Psicologia"),
        ("simon-willison", "Simon Willison", "AI & Dev"),
        ("android-dev-blog", "Android Developers", "Tech & Android"),
        ("wiki-featured", "Wikipedia Featured", "Jolly Serendipità"),
    ]
    for sid, sname, cat in editorial_specs:
        for i in range(2):
            items.append(
                gd.CandidateItem(
                    source_id=sid,
                    source_name=sname,
                    category=cat,
                    source_type="rss",
                    origin="editorial",
                    weight=1.1,
                    title=f"{sname} {i}",
                    url=f"https://example.com/{sid}/{i}",
                    published="2026-12-17",
                    summary="Contenuto editoriale dettagliato " * 8,
                    score=1.2 - i * 0.05,
                )
            )

    bottom_specs = [
        ("hackernews-show", "Hacker News — Show HN", "AI & Dev"),
        ("lobsters", "Lobste.rs", "AI & Dev"),
        ("hackster-projects", "Hackster.io", "Making & 3D"),
        ("cnc-kitchen-yt", "CNC Kitchen", "Making & 3D"),
        ("andreas-spiess-yt", "Andreas Spiess", "Making & 3D"),
        ("applied-science-yt", "Applied Science", "Scienza & Sistemi"),
        ("technology-connections-yt", "Technology Connections", "Scienza & Sistemi"),
        ("branch-education-yt", "Branch Education", "Tech & Android"),
        ("hackernews-front", "Hacker News — Front Page", "Jolly Serendipità"),
    ]
    for sid, sname, cat in bottom_specs:
        for i in range(2):
            items.append(
                gd.CandidateItem(
                    source_id=sid,
                    source_name=sname,
                    category=cat,
                    source_type="rss",
                    origin="bottom_up",
                    weight=1.2,
                    title=f"{sname} {i}",
                    url=f"https://indie.example.com/{sid}/{i}",
                    published="2026-12-17",
                    summary="Progetto dal basso con dettagli concreti " * 8,
                    score=1.25 - i * 0.05,
                )
            )
    return items


class DiversityTest(unittest.TestCase):
    def test_pool_caps_single_source_and_balances_origins(self):
        pool = gd.select_balanced_pool(make_mock_candidates(), max_per_source=2, total_cap=24)
        src_counts = Counter(c.source_id for c in pool)
        origin_counts = Counter(c.origin for c in pool)
        self.assertLessEqual(src_counts["bambu-lab-blog"], 2)
        self.assertEqual(origin_counts["bottom_up"], 12)
        self.assertEqual(origin_counts["editorial"], 12)

    def test_build_final_cards_repairs_skewed_llm_output(self):
        pool = gd.select_balanced_pool(make_mock_candidates(), max_per_source=2, total_cap=30)
        # Simula una risposta Gemini sbilanciata: prende entrambi i Bambu Lab + troppi editoriali
        bambu_indices = [i for i, c in enumerate(pool) if c.source_id == "bambu-lab-blog"]
        ed_indices = [i for i, c in enumerate(pool) if c.origin == "editorial"]
        skewed_indices = (bambu_indices + ed_indices)[:10]

        raw_cards = [
            {
                "candidate_index": idx,
                "category": pool[idx].category,
                "read_seconds": 60,
                "title": f"Titolo {idx}",
                "core_idea": "Spiegazione tecnica densa in italiano.",
                "potentia_angle": "Nuova capacità pratica.",
                "svg_diagram": "",
                "is_wildcard": pool[idx].category == "Jolly Serendipità",
            }
            for idx in skewed_indices
        ]

        # check_selection_constraints deve segnalare errori
        errors = gd.check_selection_constraints(raw_cards, pool)
        self.assertTrue(len(errors) > 0)

        # build_final_cards deve riparare deterministicamente:
        cards = gd.build_final_cards(raw_cards, pool, "2026-12-17")
        self.assertEqual(len(cards), 10)
        self.assertEqual(sum(1 for c in cards if c["origin"] == "bottom_up"), 5)
        self.assertEqual(sum(1 for c in cards if c["origin"] == "editorial"), 5)
        self.assertTrue(all(cnt <= 1 for cnt in Counter(c["source_title"] for c in cards).values()))
        self.assertTrue(all(cnt <= 2 for cnt in Counter(c["category"] for c in cards).values()))

    def test_anti_short_filter(self):
        self.assertTrue(gd.is_blocked_short_url("https://www.youtube.com/shorts/abc123"))
        self.assertTrue(gd.is_blocked_short_url("https://www.youtube.com/watch?v=abc", "Titolo #shorts"))
        self.assertFalse(gd.is_blocked_short_url("https://www.youtube.com/watch?v=abc", "ESP32 deep dive"))


if __name__ == "__main__":
    unittest.main()
