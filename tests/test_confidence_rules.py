from __future__ import annotations

import sys
import unittest
from pathlib import Path


_HERE = Path(__file__).resolve().parents[1]
_ROOT = _HERE if (_HERE / "ai_daily" / "__init__.py").exists() else _HERE.parent
sys.path.insert(0, str(_ROOT))

from ai_daily import card, confidence as conf_mod, report, weekly


OFFICIAL = [
    {
        "ref": "O1",
        "vendor_hint": "OpenAI",
        "source_name": "OpenAI News",
        "title": "Official announcement",
        "url": "https://example.com/official",
        "published": "2026-12-19T00:00:00+00:00",
        "summary": "Official announcement details.",
    }
]
TENCENT = {
    "title": "Tencent AI digest",
    "url": "https://example.com/tencent",
    "date": "2026" "1219",
    "source": "test",
    "text": "Official announcement details. Tencent only item also appears in this digest.",
}


def raw_item(model_name: str, refs: list[str], quote: str) -> dict:
    return {
        "vendor": "OpenAI" if refs else "Other",
        "model_name": model_name,
        "what_it_does": "Test summary.",
        "improvements": [],
        "official_refs": refs,
        "tencent_quote": quote,
        "bucket": "official_tech",
        "event_type": None,
        "version_label": "",
    }


def raw_report(items: list[dict]) -> dict:
    return {"headline": "Test", "overview": "Test", "items": items, "tencent_only": [], "unverified": []}


class ConfidenceTierTests(unittest.TestCase):
    def test_tier_order_and_legacy_alias(self) -> None:
        self.assertGreater(conf_mod.rank("official"), conf_mod.rank("reference"))
        self.assertGreater(conf_mod.rank("reference"), conf_mod.rank("low"))
        self.assertEqual(conf_mod.rank("high"), conf_mod.rank("official"))
        self.assertEqual(conf_mod.label("high"), conf_mod.label("official"))
        self.assertEqual(conf_mod.label("official"), "官方一手 · 最高")
        self.assertEqual(conf_mod.group(None), "other")
        self.assertEqual(conf_mod.rank(None), 0)
        self.assertEqual(conf_mod.label(None), "参考")

    def test_official_is_highest_even_when_tencent_matches(self) -> None:
        valid = report.validate_report(
            raw_report([raw_item("Official announcement", ["O1"], "Official announcement")]),
            OFFICIAL, TENCENT,
        )
        item = valid["items"][0]
        self.assertEqual(item["confidence"], "official")
        self.assertEqual(item["confidence_label"], "官方一手 · 最高")
        self.assertTrue(item["tencent_match"])

    def test_official_without_tencent_is_still_highest(self) -> None:
        valid = report.validate_report(
            raw_report([raw_item("Official announcement", ["O1"], "")]),
            OFFICIAL, None,
        )
        item = valid["items"][0]
        self.assertEqual(item["confidence"], "official")
        self.assertEqual(item["confidence_label"], "官方一手 · 最高")
        self.assertFalse(item["tencent_match"])

    def test_tencent_only_cannot_become_official(self) -> None:
        valid = report.validate_report(
            raw_report([
                raw_item("Tencent only item", ["NOT-A-REF"], "Tencent only item"),
            ]),
            OFFICIAL, TENCENT,
        )
        self.assertEqual(len(valid["items"]), 1)
        item = valid["items"][0]
        self.assertEqual(item["confidence"], "reference")
        self.assertEqual(item["confidence_label"], "仅腾讯研究院 · 中")

    def test_render_has_official_first_and_no_cross_confirmed_tier(self) -> None:
        valid = report.validate_report(
            raw_report([raw_item("Official announcement", ["O1"], "Official announcement")]),
            OFFICIAL, TENCENT,
        )
        text = report.render_report(valid, "2026-12-19", OFFICIAL, TENCENT, "test-group")
        self.assertIn("官方一手 · 最高", text)
        self.assertNotIn("交叉确认", text)
        self.assertIn("腾讯研究院对照", text)

    def test_legacy_high_report_renders_as_official(self) -> None:
        valid = report.validate_report(
            raw_report([raw_item("Official announcement", ["O1"], "Official announcement")]),
            OFFICIAL, TENCENT,
        )
        legacy = valid["items"][0]
        legacy["confidence"] = "high"
        legacy["confidence_label"] = "交叉确认 · 高"
        text = report.render_report(valid, "2026-12-19", OFFICIAL, TENCENT, "test-group")
        self.assertIn("官方一手 · 最高", text)
        self.assertNotIn("交叉确认", text)

    def test_same_item_keeps_official_over_reference(self) -> None:
        raw = [
            raw_item("Official announcement", ["O1"], "Official announcement"),
            raw_item("Official announcement", [], "Official announcement"),
        ]
        raw[1]["vendor"] = "OpenAI"
        valid = report.validate_report(raw_report(raw), OFFICIAL, TENCENT)
        self.assertEqual(len(valid["items"]), 1)
        self.assertEqual(valid["items"][0]["confidence"], "official")


class CrossModuleTests(unittest.TestCase):
    def test_card_maps_legacy_high_to_official_colour_group(self) -> None:
        self.assertEqual(card._confidence_group({"confidence": "high"}), "official")
        self.assertEqual(card._confidence_group({"confidence": "official"}), "official")
        self.assertEqual(card._confidence_group({"confidence": "reference"}), "reference")
        self.assertEqual(card._confidence_group({"confidence": "other"}), "other")
        self.assertEqual(card.ACCENTS, conf_mod.ACCENTS)
        self.assertEqual(card.SOFT, conf_mod.SOFT)
        self.assertIn("官方一手（最高）", conf_mod.LEGEND)

    def test_weekly_validation_and_fallback_use_same_labels(self) -> None:
        valid = report.validate_report(
            raw_report([raw_item("Official announcement", ["O1"], "Official announcement")]),
            OFFICIAL, TENCENT,
        )
        candidate = dict(valid["items"][0])
        candidate.update({"ref": "W1", "last_date": "2026-12-19", "confidence": "high"})
        weekly_data = {
            "headline": "Week", "overview": "Week",
            "themes": [], "watch": [],
            "items": [{
                "candidate_refs": ["W1"], "bucket": "official_tech",
                "event_type": None, "version_label": "",
                "vendor": "OpenAI", "model_name": "Official announcement",
                "what_it_does": "Test summary.", "improvements": [],
            }],
        }
        out = weekly.validate_weekly(weekly_data, [candidate])
        self.assertEqual(out["items"][0]["confidence"], "official")
        self.assertEqual(out["items"][0]["confidence_label"], "官方一手 · 最高")
        for item in weekly.fallback_items([candidate]):
            self.assertEqual(item["confidence_label"], "官方一手 · 最高")
        self.assertEqual(weekly._best_confidence("reference", "official"), "official")
        self.assertEqual(weekly._best_confidence("reference", "high"), "high")


if __name__ == "__main__":
    unittest.main()
