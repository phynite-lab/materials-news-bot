#!/usr/bin/env python3
"""
Unit tests for Materials News Digest Bot (Academic Edition)
-----------------------------------------------------------
Tests scoring algorithm, text cleaners, RSS parsing, deduplication, and Discord payload builders.
"""

import datetime
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from materials_digest import (
    build_discord_embed,
    calculate_impact_score,
    clean_text,
    clean_url,
    detect_journal_from_doi,
    detect_premier_journal,
    extract_article_type_from_html,
    extract_venue_and_doi_from_html,
    fetch_article_type,
    fetch_feed,
    get_journal_tier,
    is_qualifying_candidate,
    is_secondary_article_type,
    load_history,
    parse_date,
    publish_saved_candidates,
    run_digest,
    save_history,
    send_discord_webhook,
)


class TestTextAndUrlCleaning(unittest.TestCase):
    def test_clean_text_html_stripping(self):
        raw = "<p>This is a <b>major breakthrough</b> in <a href='https://example.com'>batteries</a>.</p>"
        self.assertEqual(clean_text(raw), "This is a major breakthrough in batteries.")

    def test_clean_text_entities(self):
        raw = "Li-ion &amp; solid-state &quot;miracle&quot; &#39;alloy&#39;"
        self.assertEqual(clean_text(raw), 'Li-ion & solid-state "miracle" \'alloy\'')

    def test_clean_text_abstract_prefix(self):
        raw = "Abstract: First-principles calculations explore the novel monolayer."
        self.assertEqual(clean_text(raw), "First-principles calculations explore the novel monolayer.")

    def test_clean_text_arxiv_prefix(self):
        raw = "arXiv:2610.12345v1 Announce Type: new \n Abstract: Novel 2D perovskite discovered."
        self.assertEqual(clean_text(raw), "Novel 2D perovskite discovered.")

    def test_clean_text_latex_formulas(self):
        raw = "monolayer ${\\mathrm{CuPdBr}}_{3}$ and machine-learned $\\mathrm{DFT}+U$ in ${\\mathrm{Bi}}_{0.5}{\\mathrm{Sb}}_{1.5}{\\mathrm{Te}}_{3}$"
        self.assertEqual(clean_text(raw), "monolayer CuPdBr3 and machine-learned DFT+U in Bi0.5Sb1.5Te3")

    def test_clean_url_utm_stripping(self):
        url = "https://example.com/article/123?utm_source=rss&utm_medium=feed&ref=sciencedaily"
        cleaned = clean_url(url)
        self.assertNotIn("utm_source", cleaned)
        self.assertNotIn("utm_medium", cleaned)
        self.assertIn("ref=sciencedaily", cleaned)


class TestDateParsing(unittest.TestCase):
    def test_parse_rfc2822_date(self):
        date_str = "Wed, 27 Oct 2026 12:00:00 GMT"
        dt = parse_date(date_str)
        self.assertIsNotNone(dt)
        self.assertEqual(dt.year, 2026)
        self.assertEqual(dt.month, 10)
        self.assertEqual(dt.day, 27)

    def test_parse_iso_date(self):
        date_str = "2026-10-27T14:30:00Z"
        dt = parse_date(date_str)
        self.assertIsNotNone(dt)
        self.assertEqual(dt.hour, 14)
        self.assertEqual(dt.minute, 30)

    def test_parse_invalid_date(self):
        self.assertIsNone(parse_date("not-a-date"))
        self.assertIsNone(parse_date(""))
        self.assertIsNone(parse_date(None))


class TestJournalDetection(unittest.TestCase):
    def test_detect_premier_journal(self):
        text = "This breakthrough was published in Nature Materials yesterday."
        self.assertEqual(detect_premier_journal(text), "Nature Materials")

    def test_detect_prl(self):
        text = "Researchers report novel spin states in Physical Review Letters."
        self.assertEqual(detect_premier_journal(text), "Physical Review Letters")

    def test_detect_nature_disambiguation_false_positives(self):
        text1 = "We analyze the excitonic states, identifying their bright or dark nature for each stacking."
        text2 = "Understanding the quantum nature of topological insulators in high magnetic fields."
        text3 = "These interactions are by nature non-local and dependent on temperature."
        self.assertIsNone(detect_premier_journal(text1))
        self.assertIsNone(detect_premier_journal(text2))
        self.assertIsNone(detect_premier_journal(text3))

    def test_detect_nature_disambiguation_true_citations(self):
        text1 = "Accepted in Nature (2026). Here we show room-temperature superconductivity."
        text2 = "This discovery was published in Nature, vol. 630, pages 123-128."
        self.assertEqual(detect_premier_journal(text1), "Nature")
        self.assertEqual(detect_premier_journal(text2), "Nature")

    def test_detect_compound_journals_beat_single_word_parent(self):
        text1 = "A research team at HKUST published the perovskite study in the journal Nature Photonics."
        text2 = "A recent study published in Nature Electronics and carried out by nanoGUNE researchers."
        text3 = "The findings were published in Science Advances yesterday."
        self.assertEqual(detect_premier_journal(text1), "Nature Photonics")
        self.assertEqual(detect_premier_journal(text2), "Nature Electronics")
        self.assertEqual(detect_premier_journal(text3), "Science Advances")

    def test_detect_science_matter_joule_disambiguation(self):
        # False positives from institution names, physics phenomena, and sister/compound journals
        fp1 = "Jun Nishida, assistant professor at the Institute for Molecular Science (IMS), Japan, published in Phys. Rev. A."
        fp2 = "Researchers at The Hong Kong University of Science and Technology studied perovskite films."
        fp3 = "Our approach enables magnon modulation without Joule heating."
        fp4 = "Matter starts to behave differently at extremely low temperatures in condensed matter."
        fp5 = "The study was published in Journal of Materials Science (2026)."
        fp6 = "Their results were published in Nature Chemistry."
        fp7 = "The work was published in Science Robotics."
        fp8 = "Synthesizing novel advanced materials at Center for Advanced Materials."
        for text in (fp1, fp2, fp3, fp4, fp5, fp6, fp7, fp8):
            self.assertIsNone(detect_premier_journal(text), f"False positive on: {text}")

        # True citations
        self.assertEqual(detect_premier_journal("The study, published in Science, provides a new view."), "Science")
        self.assertEqual(detect_premier_journal("Accepted in Matter (2026) for battery electrolytes."), "Matter")
        self.assertEqual(detect_premier_journal("The paper appeared in Joule, vol. 10."), "Joule")
        self.assertEqual(detect_premier_journal("Published in Advanced Materials."), "Advanced Materials")

    def test_detect_arxiv_reference_citations_excluded(self):
        # Citing prior Science paper inside arXiv abstract must NOT promote preprint
        ref_cite = "This clarifies the enhanced mobility reported by Pham et al. [Science 384, 307-312 (2024)]."
        self.assertIsNone(detect_premier_journal(ref_cite, source_name="arXiv"))

        # Explicit self-publication notice IS accepted
        self_pub = "Accepted in PRL. Here we demonstrate room-temperature kagome magnetism."
        self.assertEqual(detect_premier_journal(self_pub, source_name="arXiv"), "PRL")

    def test_detect_canonical_casing_preserved_for_tiers(self):
        self.assertEqual(detect_premier_journal("Published in ACS Nano yesterday."), "ACS Nano")
        self.assertEqual(get_journal_tier("ACS Nano"), 2)
        self.assertEqual(detect_premier_journal("Published in APL Materials yesterday."), "APL Materials")
        self.assertEqual(get_journal_tier("APL Materials"), 3)


class TestImpactScoring(unittest.TestCase):
    def test_scoring_title_multiplier(self):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        score_title, badges_title, _, _ = calculate_impact_score(
            title="Breakthrough in room temperature superconductor",
            description="A novel observation is reported.",
            pub_date=pub_now,
        )

        score_desc, _, _, _ = calculate_impact_score(
            title="Observation in physics",
            description="Breakthrough in room temperature superconductor reported.",
            pub_date=pub_now,
        )

        self.assertGreater(score_title, score_desc)
        self.assertIn("Breakthrough Discovery", badges_title)
        self.assertIn("Quantum & Superconductors", badges_title)

    def test_scoring_journal_boost(self):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        score_nature, _, journal_name, _ = calculate_impact_score(
            title="Observation in high-Tc superconductor",
            description="The study was published in Science and demonstrates novel phases in cuprate crystals.",
            pub_date=pub_now,
        )
        score_plain, _, _, _ = calculate_impact_score(
            title="Observation in high-Tc superconductor",
            description="The study demonstrates novel phases in cuprate crystals.",
            pub_date=pub_now,
        )
        self.assertEqual(journal_name, "Science")
        self.assertGreater(score_nature, score_plain)

    def test_scoring_recency_boost(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        yesterday = now - datetime.timedelta(hours=10)
        old = now - datetime.timedelta(days=15)

        score_fresh, _, _, _ = calculate_impact_score(
            title="Solid-state battery research",
            description="Testing new electrolyte",
            pub_date=yesterday,
        )

        score_old, _, _, _ = calculate_impact_score(
            title="Solid-state battery research",
            description="Testing new electrolyte",
            pub_date=old,
        )

        self.assertGreater(score_fresh, score_old)

    def test_scoring_quantum_computing_disqualification(self):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        score, _, _, breakdown = calculate_impact_score(
            title="Quantum gates set speed record at 6.8 nanoseconds with over 99.98% accuracy",
            description="Researchers from Jülich perform quantum operation on a qubit. The paper was published in Nature Communications.",
            pub_date=pub_now,
        )
        # Must be disqualified (< 50.0 pts) and never cross the 115.0 quality gate
        self.assertLessEqual(score, 45.0)
        self.assertLess(breakdown["negative_penalty"], 0.0)

    def test_scoring_material_anchor_required(self):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        score, _, _, breakdown = calculate_impact_score(
            title="Breakthrough milestone discovery sets speed record",
            description="Researchers achieve unprecedented results in physical sciences. Published in Science.",
            pub_date=pub_now,
        )
        self.assertFalse(breakdown["has_material_anchor"])
        self.assertLessEqual(score, 50.0)

    def test_scoring_pure_materials_breakthrough(self):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        score, _, journal, breakdown = calculate_impact_score(
            title="Sapphire-grown semiconductor film sets bandgap record",
            description="Adding silicon to thin films of aluminum gallium oxide achieves record bandgap. Published in Nature.",
            pub_date=pub_now,
        )
        self.assertTrue(breakdown["has_material_anchor"])
        self.assertEqual(journal, "Nature")
        self.assertGreaterEqual(score, 140.0)

    def test_scoring_tier1_materials_journal(self):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        score, _, journal, breakdown = calculate_impact_score(
            title="Single-crystal growth and physical properties of the antiferromagnetic double perovskite Ba2CoMoO6",
            description="Magnetic and thermodynamic measurements on high-purity single crystals reveal phase transitions.",
            source_name="Nature Materials",
            pub_date=pub_now,
        )
        self.assertTrue(breakdown["has_material_anchor"])
        self.assertEqual(breakdown["journal_boost"], 70.0)
        self.assertGreaterEqual(score, 100.0)

    def test_scoring_journal_tier_calibration(self):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        _, _, _, b_tier1 = calculate_impact_score(
            title="Breakthrough in superconductor crystals",
            description="High pressure synthesis.",
            source_name="Nature Materials",
            pub_date=pub_now,
        )
        _, _, _, b_tier2 = calculate_impact_score(
            title="Breakthrough in superconductor crystals",
            description="High pressure synthesis.",
            source_name="Advanced Materials",
            pub_date=pub_now,
        )
        _, _, _, b_tier3 = calculate_impact_score(
            title="Breakthrough in superconductor crystals",
            description="High pressure synthesis.",
            source_name="Physical Review Materials",
            pub_date=pub_now,
        )
        # Tier 1 (+70) > Tier 2 (+45) > Tier 3 (+25)
        self.assertEqual(b_tier1["journal_boost"], 70.0)
        self.assertEqual(b_tier2["journal_boost"], 45.0)
        self.assertEqual(b_tier3["journal_boost"], 25.0)
        self.assertGreater(b_tier1["journal_boost"], b_tier2["journal_boost"])
        self.assertGreater(b_tier2["journal_boost"], b_tier3["journal_boost"])

    def test_scoring_arxiv_unvetted_hard_cap(self):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        # Even with many computational and 2D keywords, unvetted arXiv must be capped at 75.0
        score, _, journal, _ = calculate_impact_score(
            title="First-Principles Investigation of Irida-Graphane: A Wide-Band-Gap Semiconductor Derived from Irida-Graphene",
            description="We perform density functional theory DFT calculations, ab initio molecular dynamics, and electronic bandgap simulations to explore device applications.",
            source_name="arXiv",
            pub_date=pub_now,
        )
        self.assertIsNone(journal)
        self.assertLessEqual(score, 75.0)

    def test_scoring_arxiv_with_premier_journal_not_hard_capped(self):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        score, _, journal, _ = calculate_impact_score(
            title="Observation of fractional quantum hall effect in moiré graphene",
            description="Published in Nature. We demonstrate quantum phase transitions using high-field transport.",
            source_name="arXiv",
            pub_date=pub_now,
        )
        self.assertEqual(journal, "Nature")
        self.assertGreater(score, 115.0)

    def test_scoring_editorial_correction_disqualification(self):
        score, _, _, breakdown = calculate_impact_score(
            title="Author Correction: Perovskite lattice compliance enables efficient and stable bifacial perovskite/silicon tandem photovoltaics",
            description="Author Correction: Perovskite lattice compliance...",
            pub_date=None,
            source_name="Nature Energy",
            curated_boost=20.0,
        )
        self.assertEqual(score, 0.0)
        self.assertEqual(breakdown.get("disqualified"), "editorial_notice")

    def test_scoring_erratum_disqualification(self):
        score, _, _, breakdown = calculate_impact_score(
            title="Erratum: Topological phase transition in magnetic monolayer crystals",
            description="Errata details...",
            pub_date=None,
        )
        self.assertEqual(score, 0.0)
        self.assertEqual(breakdown.get("disqualified"), "editorial_notice")

    def test_scoring_editorial_and_news_views_title_disqualification(self):
        for title in (
            "News & Views: Encoding information into topological defects",
            "Editorial: A funder for Europe",
            "Perspective: Future solid-state battery electrolytes",
            "Research Highlight: New 2D superconductor",
        ):
            score, _, _, breakdown = calculate_impact_score(
                title=title,
                description="Materials summary",
                pub_date=None,
                source_name="Nature Materials",
                curated_boost=20.0,
            )
            self.assertEqual(score, 0.0, f"Expected disqualification for: {title}")
            self.assertEqual(breakdown.get("disqualified"), "editorial_notice")


class TestHistoryTracking(unittest.TestCase):
    def test_load_and_save_history(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            hist_path = os.path.join(tmpdir, "history.json")
            
            seen = load_history(hist_path)
            self.assertEqual(len(seen), 0)

            seen.add("item-1")
            seen.add("item-2")
            seen.add("https://example.com/item-1")
            save_history(hist_path, seen, max_entries=10)

            reloaded = load_history(hist_path)
            self.assertEqual(len(reloaded), 3)
            self.assertIn("item-1", reloaded)
            self.assertIn("https://example.com/item-1", reloaded)

    def test_save_history_truncation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            hist_path = os.path.join(tmpdir, "history.json")
            seen = {f"item-{i}" for i in range(100)}
            save_history(hist_path, seen, max_entries=10)

            with open(hist_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(len(data), 10)


class TestDiscordEmbed(unittest.TestCase):
    def test_build_discord_embed_structure(self):
        article = {
            "id": "guid-999",
            "title": "Novel 2D MXene with High Energy Density for Fast-Charging Batteries",
            "link": "https://example.com/article/mxene",
            "description": "Researchers developed a new scalable synthesis technique.",
            "source": "ScienceDaily",
            "category": "Materials Science",
            "score": 115.5,
            "premier_journal": "Science",
            "doi_link": "https://doi.org/10.1126/science.12345",
            "badges": ["Energy Storage & Batteries", "2D & Advanced Materials"],
        }
        embed = build_discord_embed(article)

        self.assertIn("MXene", embed["title"])
        self.assertNotIn("🔥", embed["title"])
        self.assertEqual(embed["url"], "https://example.com/article/mxene")
        self.assertEqual(embed["color"], 0x1E3A8A)  # Classic Academic Blue
        self.assertEqual(embed["author"]["name"], "ScienceDaily · Materials Science")
        self.assertEqual(len(embed["fields"]), 3)
        self.assertEqual(embed["fields"][0]["name"], "Published In")
        self.assertIn("Science", embed["fields"][0]["value"])
        self.assertEqual(embed["fields"][1]["name"], "Original Paper")
        self.assertIn("https://doi.org/10.1126/science.12345", embed["fields"][1]["value"])
        self.assertEqual(embed["fields"][2]["name"], "Focus Areas")
        self.assertIn("Energy Storage & Batteries", embed["fields"][2]["value"])
        self.assertNotIn("footer", embed)
        self.assertNotIn("timestamp", embed)

    @patch("urllib.request.urlopen")
    def test_send_discord_webhook_with_mention(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 204
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        article = {
            "id": "test-1",
            "title": "Quantum Breakthrough",
            "link": "https://example.com/test",
            "description": "Novel state discovered.",
            "source": "ScienceDaily",
            "category": "Physics",
            "score": 120.0,
            "badges": ["Quantum & Superconductors"],
        }
        res = send_discord_webhook("https://discord.com/api/webhooks/123/xyz", article, mention_everyone=True)
        self.assertTrue(res)

        req_called = mock_urlopen.call_args[0][0]
        payload = json.loads(req_called.data.decode("utf-8"))
        self.assertEqual(payload.get("content"), "@everyone")
        self.assertEqual(payload.get("allowed_mentions"), {"parse": ["everyone"]})
        self.assertEqual(len(payload.get("embeds", [])), 1)

    @patch("urllib.request.urlopen")
    def test_send_discord_webhook_without_mention(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 204
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        article = {
            "id": "test-2",
            "title": "Quantum Breakthrough",
            "link": "https://example.com/test",
            "description": "Novel state discovered.",
            "source": "ScienceDaily",
            "category": "Physics",
            "score": 120.0,
            "badges": ["Quantum & Superconductors"],
        }
        res = send_discord_webhook("https://discord.com/api/webhooks/123/xyz", article, mention_everyone=False)
        self.assertTrue(res)

        req_called = mock_urlopen.call_args[0][0]
        payload = json.loads(req_called.data.decode("utf-8"))
        self.assertNotIn("content", payload)
        self.assertNotIn("allowed_mentions", payload)


class TestFeedFetching(unittest.TestCase):
    @patch("urllib.request.urlopen")
    def test_fetch_feed_rss(self, mock_urlopen):
        sample_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0">
            <channel>
                <title>Test Science Feed</title>
                <item>
                    <title>Breakthrough in Perovskite Solar Cells</title>
                    <link>https://example.com/perovskite?utm_source=rss</link>
                    <guid>perov-101</guid>
                    <description>Record efficiency achieved in Nature Energy using novel chemical passivation.</description>
                    <pubDate>Wed, 27 Oct 2026 10:00:00 GMT</pubDate>
                </item>
            </channel>
        </rss>"""

        mock_resp = MagicMock()
        mock_resp.read.return_value = sample_xml
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        feed_cfg = {
            "name": "TestFeed",
            "category": "Energy",
            "url": "https://example.com/feed.xml",
            "curated_boost": 15.0,
        }

        articles = fetch_feed(feed_cfg)
        self.assertEqual(len(articles), 1)
        art = articles[0]
        self.assertEqual(art["id"], "perov-101")
        self.assertEqual(art["title"], "Breakthrough in Perovskite Solar Cells")
        self.assertEqual(art["link"], "https://example.com/perovskite")
        self.assertGreater(art["score"], 80.0)
        self.assertEqual(art["premier_journal"], "Nature Energy")
        self.assertIn("Breakthrough Discovery", art["badges"])
        self.assertIn("Energy Storage & Batteries", art["badges"])

    @patch("urllib.request.urlopen")
    def test_fetch_feed_dublin_core_date(self, mock_urlopen):
        # Simulates APS / Nature RDF feed with <dc:date>
        sample_rdf = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                 xmlns="http://purl.org/rss/1.0/"
                 xmlns:dc="http://purl.org/dc/elements/1.1/">
            <item rdf:about="http://link.aps.org/doi/10.1103/abc">
                <title>Carrier-driven magnetic behavior in CuPdBr3</title>
                <link>http://link.aps.org/doi/10.1103/abc</link>
                <description>Monolayer study</description>
                <dc:date>2026-10-30T10:00:00+00:00</dc:date>
            </item>
        </rdf:RDF>"""

        mock_resp = MagicMock()
        mock_resp.read.return_value = sample_rdf
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        feed_cfg = {
            "name": "Physical Review Materials",
            "category": "Materials Physics",
            "url": "https://example.com/prmaterials.xml",
            "curated_boost": 20.0,
        }

        articles = fetch_feed(feed_cfg)
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["pub_date"], "2026-10-30T10:00:00+00:00")


class TestRunDigest(unittest.TestCase):
    @patch("materials_digest.fetch_feed")
    def test_run_digest_dry_run(self, mock_fetch):
        mock_fetch.return_value = [
            {
                "id": "art-1",
                "title": "Quantum Spin Liquid Candidate Discovered",
                "link": "https://example.com/spin-liquid",
                "description": "Magnetic measurements in Nature reveal topological states.",
                "source": "Phys.org",
                "category": "Physics",
                "score": 110.0,
                "premier_journal": "Nature",
                "badges": ["Quantum & Superconductors"],
                "breakdown": {"matched_keywords": ["quantum", "topological"]},
            }
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = os.path.join(tmpdir, "history.json")
            code = run_digest(
                history_file=hist_file,
                limit=1,
                min_score=75.0,
                dry_run=True,
                verbose=False,
            )
            self.assertEqual(code, 0)

    @patch("materials_digest.fetch_feed")
    def test_run_digest_days_window(self, mock_fetch):
        now = datetime.datetime.now(datetime.timezone.utc)
        fresh_date = (now - datetime.timedelta(days=2)).isoformat()
        stale_date = (now - datetime.timedelta(days=25)).isoformat()

        mock_fetch.return_value = [
            {
                "id": "stale-paper",
                "title": "Stale 25-day old paper with huge score",
                "link": "https://example.com/stale",
                "source": "Physical Review Materials",
                "category": "Materials Physics",
                "pub_date": stale_date,
                "score": 210.0,
                "badges": ["Quantum & Superconductors"],
            },
            {
                "id": "fresh-paper",
                "title": "Fresh 2-day old breakthrough paper",
                "link": "https://example.com/fresh",
                "source": "Nature Materials",
                "category": "Materials Science",
                "pub_date": fresh_date,
                "score": 160.0,
                "badges": ["Quantum & Superconductors"],
            },
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = os.path.join(tmpdir, "history.json")
            cand_file = os.path.join(tmpdir, "candidate.json")
            code = run_digest(
                history_file=hist_file,
                limit=1,
                min_score=115.0,
                days_window=7,
                staging=True,
                save_candidate=cand_file,
                dry_run=True,
                verbose=False,
            )
            self.assertEqual(code, 0)
            self.assertTrue(os.path.exists(cand_file))
            with open(cand_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            # The 25-day old paper was filtered out despite higher score; fresh paper won
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["id"], "fresh-paper")

    @patch("materials_digest.fetch_feed")
    @patch("materials_digest.send_discord_webhook")
    def test_run_digest_staging_mode(self, mock_webhook, mock_fetch):
        mock_webhook.return_value = True
        mock_fetch.return_value = [
            {
                "id": "art-staging-1",
                "title": "Novel Perovskite Breakthrough in Solar Cells",
                "link": "https://example.com/perovskite-staging",
                "description": "Researchers synthesize perovskite thin films. Published in Nature Energy.",
                "source": "Nature Energy",
                "category": "Energy Materials",
                "score": 150.0,
                "premier_journal": "Nature Energy",
                "badges": ["Energy Storage & Batteries"],
                "breakdown": {},
            }
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = os.path.join(tmpdir, "history.json")
            cand_file = os.path.join(tmpdir, "candidate.json")

            code = run_digest(
                history_file=hist_file,
                webhook_url="https://discord.com/api/webhooks/staging/123",
                limit=1,
                min_score=115.0,
                staging=True,
                save_candidate=cand_file,
                verbose=False,
            )
            self.assertEqual(code, 0)
            self.assertTrue(os.path.exists(cand_file))

            # Candidate was saved
            with open(cand_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["id"], "art-staging-1")

            # History was NOT updated (remains empty in staging)
            self.assertEqual(len(load_history(hist_file)), 0)

            # Webhook was called with review required notice
            mock_webhook.assert_called_once()
            args, kwargs = mock_webhook.call_args
            self.assertIn("REVIEW REQUIRED", kwargs.get("content_override", ""))
            self.assertFalse(kwargs.get("mention_everyone", True))

    @patch("materials_digest.send_discord_webhook")
    def test_publish_saved_candidates(self, mock_webhook):
        mock_webhook.return_value = True

        candidate_data = [
            {
                "id": "approved-art-1",
                "title": "Superconducting Hydride Record",
                "link": "https://example.com/hydride",
                "description": "High pressure synthesis in Nature Materials.",
                "source": "Nature Materials",
                "category": "Materials Science",
                "score": 180.0,
                "premier_journal": "Nature Materials",
                "badges": ["Quantum & Superconductors"],
            }
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = os.path.join(tmpdir, "history.json")
            cand_file = os.path.join(tmpdir, "candidate.json")

            with open(cand_file, "w", encoding="utf-8") as f:
                json.dump(candidate_data, f)

            code = publish_saved_candidates(
                candidate_file=cand_file,
                history_file=hist_file,
                webhook_url="https://discord.com/api/webhooks/public/xyz",
                mention_everyone=True,
            )
            self.assertEqual(code, 0)

            # History NOW contains the approved article
            history = load_history(hist_file)
            self.assertIn("approved-art-1", history)
            self.assertIn("https://example.com/hydride", history)

            # Webhook was called with mention_everyone=True
            mock_webhook.assert_called_once()
            _, kwargs = mock_webhook.call_args
            self.assertTrue(kwargs.get("mention_everyone"))


class TestTieredQualityGate(unittest.TestCase):
    def test_get_journal_tier(self):
        # Tier 1 Flagships
        self.assertEqual(get_journal_tier("Nature Materials"), 1)
        self.assertEqual(get_journal_tier("Nature Energy"), 1)
        self.assertEqual(get_journal_tier("Nature"), 1)
        self.assertEqual(get_journal_tier("Science"), 1)
        self.assertEqual(get_journal_tier("Physical Review Letters"), 1)
        self.assertEqual(get_journal_tier("PRX"), 1)

        # Tier 2 Specialized Materials
        self.assertEqual(get_journal_tier("Advanced Materials"), 2)
        self.assertEqual(get_journal_tier("ACS Nano"), 2)
        self.assertEqual(get_journal_tier("JACS"), 2)

        # Tier 3 Specialized Solid-State & Materials
        self.assertEqual(get_journal_tier("Physical Review Materials"), 3)
        self.assertEqual(get_journal_tier("Physical Review B"), 3)
        self.assertEqual(get_journal_tier("Acta Materialia"), 3)

        # Unindexed / Preprint
        self.assertEqual(get_journal_tier(None, "arXiv"), 0)
        self.assertEqual(get_journal_tier(None, "Unknown Blog"), 0)

    def test_is_qualifying_candidate_tier1(self):
        # Tier 1 qualifies at standard 115.0 pts
        qualifies, reason = is_qualifying_candidate(
            score=120.0,
            detected_journal="Nature Materials",
            source_name="Nature Materials",
            tier1_min_score=115.0,
            specialized_min_score=145.0,
        )
        self.assertTrue(qualifies)
        self.assertIn("Tier-1 Flagship", reason)

        # Tier 1 below standard threshold fails
        qualifies, reason = is_qualifying_candidate(
            score=95.0,
            detected_journal="Nature Energy",
            source_name="Nature Energy",
            tier1_min_score=115.0,
            specialized_min_score=145.0,
        )
        self.assertFalse(qualifies)

    def test_is_qualifying_candidate_tier2_and_tier3(self):
        # Routine paper in PRMaterials (score 121.0) fails specialized breakthrough threshold (145.0)
        qualifies, reason = is_qualifying_candidate(
            score=121.0,
            detected_journal="Physical Review Materials",
            source_name="Physical Review Materials",
            tier1_min_score=115.0,
            specialized_min_score=145.0,
        )
        self.assertFalse(qualifies)
        self.assertIn("Specialized/Tier-3", reason)

        # Exceptional breakthrough in PRMaterials (score 155.0) passes
        qualifies, reason = is_qualifying_candidate(
            score=155.0,
            detected_journal="Physical Review Materials",
            source_name="Physical Review Materials",
            tier1_min_score=115.0,
            specialized_min_score=145.0,
        )
        self.assertTrue(qualifies)

        # Routine paper in Advanced Materials (score 125.0) fails specialized threshold
        qualifies, _ = is_qualifying_candidate(
            score=125.0,
            detected_journal="Advanced Materials",
            source_name="Phys.org",
            tier1_min_score=115.0,
            specialized_min_score=145.0,
        )
        self.assertFalse(qualifies)

    def test_is_qualifying_candidate_preprints(self):
        # Preprint without flagship journal capped at 75 fails 145 threshold
        qualifies, _ = is_qualifying_candidate(
            score=75.0,
            detected_journal=None,
            source_name="arXiv",
            tier1_min_score=115.0,
            specialized_min_score=145.0,
        )
        self.assertFalse(qualifies)


class TestSecondaryArticleFiltering(unittest.TestCase):
    def test_extract_article_type_from_html_meta_and_datalayer(self):
        html_meta = '<meta name="citation_article_type" content="News &amp; Views"/>'
        self.assertEqual(extract_article_type_from_html(html_meta), "News & Views")

        html_reversed = '<meta content="Editorial" name="citation_article_type"/>'
        self.assertEqual(extract_article_type_from_html(html_reversed), "Editorial")

        html_datalayer = 'window.dataLayer = [{"content":{"contentType":"why it matters"}}];'
        self.assertEqual(extract_article_type_from_html(html_datalayer), "why it matters")

        html_primary = '<meta name="citation_article_type" content="Article"/>'
        self.assertEqual(extract_article_type_from_html(html_primary), "Article")

        self.assertIsNone(extract_article_type_from_html("<html><head></head></html>"))

    def test_is_secondary_article_type(self):
        for sec in ("News & Views", "news & views", "Editorial", "Why it matters", "Perspective", "Author Correction", "Comment"):
            self.assertTrue(is_secondary_article_type(sec), f"Should reject {sec}")

        for pri in ("Article", "Letter", "Brief Communication", None, ""):
            self.assertFalse(is_secondary_article_type(pri), f"Should allow {pri}")

    @patch("urllib.request.build_opener")
    def test_fetch_article_type_supported_and_non_publisher_hosts(self, mock_build_opener):
        # Non-publisher hosts must skip HTTP check
        self.assertIsNone(fetch_article_type("https://phys.org/news/2026-11-excitons.html"))
        mock_build_opener.assert_not_called()

        # Supported Nature URL inspects HTML metadata
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'<meta name="citation_article_type" content="News &amp; Views"/>'
        mock_resp.__enter__.return_value = mock_resp
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_build_opener.return_value = mock_opener

        art_type = fetch_article_type("https://www.nature.com/articles/s41563-026-02798-x")
        self.assertEqual(art_type, "News & Views")
        mock_opener.open.assert_called_once()

    @patch("materials_digest.fetch_article_type")
    @patch("materials_digest.fetch_feed")
    def test_run_digest_skips_news_and_views_and_promotes_primary_article(self, mock_fetch, mock_fetch_type):
        mock_fetch.return_value = [
            {
                "id": "nv-1",
                "title": "Encoding information into an embroidery of topological defects in liquid crystals",
                "link": "https://www.nature.com/articles/s41563-026-02798-x",
                "description": "Photopatterned alignment layer in liquid crystals.",
                "source": "Nature Materials",
                "category": "Materials Science",
                "score": 132.0,
                "premier_journal": "Nature Materials",
                "doi_link": "https://doi.org/10.1038/s41563-026-02798-x",
                "badges": [],
            },
            {
                "id": "art-1",
                "title": "Contouring mitigates voiding at the lithium/ceramic electrolyte interface",
                "link": "https://www.nature.com/articles/s41560-026-02172-w",
                "description": "Primary research article on solid-state batteries.",
                "source": "Nature Energy",
                "category": "Energy Materials",
                "score": 126.0,
                "premier_journal": "Nature Energy",
                "doi_link": "https://doi.org/10.1038/s41560-026-02172-w",
                "badges": ["Energy Storage & Batteries"],
            },
        ]
        mock_fetch_type.side_effect = (
            lambda url: "News & Views" if "02798-x" in url else "Article"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = os.path.join(tmpdir, "history.json")
            cand_file = os.path.join(tmpdir, "candidate.json")
            code = run_digest(
                history_file=hist_file,
                limit=1,
                min_score=115.0,
                staging=True,
                save_candidate=cand_file,
                dry_run=True,
                verbose=False,
            )
            self.assertEqual(code, 0)
            with open(cand_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["id"], "art-1")
            self.assertEqual(saved[0]["article_type"], "Article")

    @patch("materials_digest.fetch_article_type")
    @patch("materials_digest.fetch_feed")
    def test_run_digest_returns_empty_when_only_news_and_views_qualifies(self, mock_fetch, mock_fetch_type):
        mock_fetch.return_value = [
            {
                "id": "nv-only",
                "title": "Improving compatibility in mixed-matrix membranes",
                "link": "https://www.nature.com/articles/s41560-026-02174-8",
                "description": "Commentary on mixed-matrix membranes.",
                "source": "Nature Energy",
                "category": "Energy Materials",
                "score": 128.0,
                "premier_journal": "Nature Energy",
                "doi_link": "https://doi.org/10.1038/s41560-026-02174-8",
                "badges": ["Energy Storage & Batteries"],
            }
        ]
        mock_fetch_type.return_value = "News & Views"

        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = os.path.join(tmpdir, "history.json")
            cand_file = os.path.join(tmpdir, "candidate.json")
            code = run_digest(
                history_file=hist_file,
                limit=1,
                min_score=115.0,
                staging=True,
                save_candidate=cand_file,
                dry_run=True,
                verbose=False,
            )
            self.assertEqual(code, 0)
            with open(cand_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved, [])


class TestAggregatorVenueEnrichment(unittest.TestCase):
    def test_extract_venue_and_doi_from_physorg_html(self):
        html_phys = """
        <div class="article-main">
            <p>Zheng Wu et al., Topological piezoelectricity in bulk ferroelectrics, <i>Nature Materials</i> (2026).
            <a data-doi="1" href="https://dx.doi.org/10.1038/s41563-026-02677-5">DOI: 10.1038/s41563-026-02677-5</a></p>
            <p><strong>Journal information:</strong> <a href="https://phys.org/journals/nature-materials/"><cite>Nature Materials</cite></a></p>
        </div>
        """
        journal, doi = extract_venue_and_doi_from_html(html_phys)
        self.assertEqual(journal, "Nature Materials")
        self.assertEqual(doi, "https://doi.org/10.1038/s41563-026-02677-5")

    def test_extract_venue_does_not_false_positive_from_body_when_structured_venue_exists(self):
        html_jpcb = """
        <div class="article-main">
            <p>Unlike the previous mechanism published in Nature (2020), we measured electron transport.</p>
            <p><a href="https://dx.doi.org/10.1021/acs.jpcb.6c07114">DOI: 10.1021/acs.jpcb.6c07114</a></p>
            <p><strong>Journal information:</strong> <a href="https://phys.org/journals/jpcb/"><cite>Journal of Physical Chemistry B</cite></a></p>
        </div>
        """
        journal, doi = extract_venue_and_doi_from_html(html_jpcb)
        self.assertIsNone(journal)
        self.assertEqual(doi, "https://doi.org/10.1021/acs.jpcb.6c07114")

    def test_extract_venue_and_doi_from_sciencedaily_html(self):
        html_sd = """
        <ol class="journal">
            <li>Y. Lee et al. <strong>High-Tc nickelate</strong>. <em>Nature</em>, 2026 DOI:
            <a href="http://dx.doi.org/10.1038/s41586-026-11385-8">10.1038/s41586-026-11385-8</a></li>
        </ol>
        """
        journal, doi = extract_venue_and_doi_from_html(html_sd)
        self.assertEqual(journal, "Nature")
        self.assertEqual(doi, "https://doi.org/10.1038/s41586-026-11385-8")

        html_sd_non_indexed = """
        <ol class="journal">
            <li>M. Elliott. <em>Journal of Chemical Education</em>, 2026 DOI: 10.1021/acs.jchemed.6c00141</li>
        </ol>
        """
        journal2, _ = extract_venue_and_doi_from_html(html_sd_non_indexed)
        self.assertIsNone(journal2)

    def test_detect_journal_from_doi_abbreviation_fallback(self):
        html_abbrev = """
        <ol class="journal">
            <li>Authors. <em>Nat. Mater.</em>, 2026 DOI:
            <a href="https://doi.org/10.1038/s41563-026-02677-5">10.1038/s41563-026-02677-5</a></li>
        </ol>
        """
        journal, doi = extract_venue_and_doi_from_html(html_abbrev)
        self.assertEqual(journal, "Nature Materials")
        self.assertEqual(detect_journal_from_doi(doi), "Nature Materials")

    @patch("materials_digest.fetch_article_type")
    @patch("materials_digest.fetch_aggregator_venue_and_doi")
    @patch("materials_digest.fetch_feed")
    def test_run_digest_enriches_truncated_physorg_flagship_and_deduplicates_doi(
        self, mock_fetch, mock_enrich, mock_fetch_type
    ):
        pub_now = datetime.datetime.now(datetime.timezone.utc)
        score, badges, premier_j, breakdown = calculate_impact_score(
            title="Pressure pushes nickelate superconductivity close to liquid nitrogen",
            description="A Stanford team compressed ultrathin nickelate films to boost superconductivity.",
            pub_date=pub_now,
            source_name="Phys.org",
            curated_boost=15.0,
        )
        self.assertIsNone(premier_j)
        self.assertLess(score, 115.0)

        mock_fetch.side_effect = lambda feed_cfg: (
            [
                {
                    "id": "phys-nickelate",
                    "title": "Pressure pushes nickelate superconductivity close to liquid nitrogen",
                    "link": "https://phys.org/news/2026-12-nickelate.html",
                    "description": "A Stanford team compressed ultrathin nickelate films to boost superconductivity.",
                    "source": "Phys.org",
                    "category": "Materials Science",
                    "pub_date": pub_now.isoformat(),
                    "score": score,
                    "badges": badges,
                    "premier_journal": premier_j,
                    "curated_boost": 15.0,
                    "breakdown": breakdown,
                }
            ]
            if feed_cfg["name"] == "Phys.org"
            else []
        )
        mock_enrich.return_value = ("Nature", "https://doi.org/10.1038/s41586-026-11385-8")
        mock_fetch_type.return_value = "Article"

        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = os.path.join(tmpdir, "history.json")
            cand_file = os.path.join(tmpdir, "candidate.json")

            code = run_digest(
                history_file=hist_file,
                limit=1,
                min_score=115.0,
                staging=True,
                save_candidate=cand_file,
                dry_run=True,
                verbose=False,
            )
            self.assertEqual(code, 0)
            with open(cand_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["premier_journal"], "Nature")
            self.assertEqual(saved[0]["doi_link"], "https://doi.org/10.1038/s41586-026-11385-8")
            self.assertGreaterEqual(saved[0]["score"], 145.0)

            # Now record the Nature URL directly in history and confirm Phys.org item is deduplicated by DOI
            save_history(hist_file, {"https://www.nature.com/articles/s41586-026-11385-8"})
            code2 = run_digest(
                history_file=hist_file,
                limit=1,
                min_score=115.0,
                staging=True,
                save_candidate=cand_file,
                dry_run=True,
                verbose=False,
            )
            self.assertEqual(code2, 0)
            with open(cand_file, "r", encoding="utf-8") as f:
                saved2 = json.load(f)
            self.assertEqual(saved2, [])


if __name__ == "__main__":
    unittest.main()
