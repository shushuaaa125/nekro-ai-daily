from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


_HERE = Path(__file__).resolve().parents[1]
_ROOT = _HERE if (_HERE / "ai_daily" / "__init__.py").exists() else _HERE.parent
sys.path.insert(0, str(_ROOT))

from ai_daily import service, store
from ai_daily.sources import TZ


def make_official(i: int) -> dict:
    return {
        "title": f"Official item {i}",
        "url": f"https://example.com/{i}",
        "summary": f"summary {i}",
        "published": "2026-12-19T11:59:00+08:00",
        "vendor_hint": "OpenAI",
        "source_name": "OpenAI News",
    }


def make_qualified(i: int) -> dict:
    c = make_official(i)
    return {
        "bucket": "official_tech",
        "event_type": "new_model",
        "version_label": "",
        "vendor": "OpenAI",
        "model_name": f"Qualified {i}",
        "what_it_does": "A test alert.",
        "improvements": [],
        "official_refs": [],
        "official_sources": [{
            "source_name": c["source_name"],
            "title": c["title"],
            "url": c["url"],
            "published": c["published"],
        }],
        "tencent_quote": "",
        "tencent_match": False,
        "confidence": "official",
        "confidence_label": "官方一手 · 最高",
    }


def cfg_for_alert() -> SimpleNamespace:
    return SimpleNamespace(
        LOOKBACK_HOURS=48,
        ALERT_QUIET_START=23,
        ALERT_QUIET_END=7,
        PUSH_CHAT_KEYS="group-a,group-b",
        EVENT_STAMPS_ENABLED=False,
        ALERT_INTERVAL_MINUTES=10,
    )


class AlertFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir_patch = patch.object(store, "data_dir", lambda: Path(self.temp.name))
        self.dir_patch.start()
        self.addCleanup(self.dir_patch.stop)
        self.card_patch = patch.object(service.card_mod, "render_cards", return_value=[])
        self.card_patch.start()
        self.addCleanup(self.card_patch.stop)
        store.save_state({})
        store.save_seen({"initialized": True, "urls": {}, "titles": {}})
        store.save_alert_state({})
        self.cfg = cfg_for_alert()
        self.now = datetime(2026, 12, 19, 12, 0, tzinfo=TZ)

    def test_push_failure_stays_in_outbox_and_retries_without_rescan_loss(self) -> None:
        self.cfg.PUSH_CHAT_KEYS = "group-a"
        push_mock = AsyncMock(return_value=["group-a: boom"])
        collect_mock = AsyncMock(return_value=[make_official(1)])
        select_mock = AsyncMock(return_value=([make_qualified(1)], "test-group", set()))
        with (
            patch.object(service, "push_report", push_mock),
            patch.object(service.sources, "collect_official", collect_mock),
            patch.object(service, "_select_alert_items", select_mock),
        ):
            res = asyncio.run(service.check_alerts_once(self.cfg, self.now))
            state = store.load_alert_state()
            self.assertFalse(res["ok"])
            self.assertEqual(len(state["outbox"]), 1)
            self.assertEqual(state["outbox"][0]["targets"], ["group-a"])
            fp = store.official_fingerprint("https://example.com/1", "Official item 1")
            self.assertNotIn(fp, state["sent"])
            self.assertNotIn(fp, state["checked"])

            push_mock.return_value = []
            res2 = asyncio.run(service.check_alerts_once(self.cfg, self.now + timedelta(seconds=61)))
            state2 = store.load_alert_state()
            self.assertTrue(res2["ok"])
            self.assertEqual(state2["outbox"], [])
            self.assertIn(fp, state2["sent"])
            self.assertIn(fp, state2["checked"])

    def test_model_failure_keeps_pending_then_retries(self) -> None:
        collect_mock = AsyncMock(return_value=[make_official(2)])
        select_mock = AsyncMock(side_effect=RuntimeError("model busy"))
        push_mock = AsyncMock(return_value=[])
        with (
            patch.object(service, "push_report", push_mock),
            patch.object(service.sources, "collect_official", collect_mock),
            patch.object(service, "_select_alert_items", select_mock),
        ):
            res = asyncio.run(service.check_alerts_once(self.cfg, self.now))
            state = store.load_alert_state()
            self.assertFalse(res["ok"])
            self.assertEqual(len(state["pending"]), 1)
            self.assertEqual(len(state["outbox"]), 0)
            self.assertEqual(res["titles"], [])

            select_mock.side_effect = None
            select_mock.return_value = ([make_qualified(2)], "test-group", set())
            res2 = asyncio.run(service.check_alerts_once(self.cfg, self.now + timedelta(minutes=2)))
            state2 = store.load_alert_state()
            self.assertTrue(res2["ok"])
            self.assertEqual(state2["pending"], {})
            self.assertEqual(state2["outbox"], [])
            self.assertEqual(len(state2["sent"]), 1)

    def test_scan_watermark_is_independent_of_daily_success(self) -> None:
        old_scan = (self.now - timedelta(hours=3)).timestamp()
        self.assertLess(old_scan, self.now.timestamp())
        store.save_state({"last_alert_scan_ts": old_scan, "last_success_ts": self.now.timestamp()})
        collect_mock = AsyncMock(return_value=[])
        with patch.object(service.sources, "collect_official", collect_mock):
            asyncio.run(service.check_alerts_once(self.cfg, self.now))
        since_arg = collect_mock.call_args.kwargs["since"]
        self.assertEqual(since_arg.timestamp(), old_scan)

    def test_max_three_defers_remaining_qualified_and_sends_later(self) -> None:
        self.cfg.PUSH_CHAT_KEYS = "group-a"
        candidates = [make_official(i) for i in range(1, 6)]
        qualified = [make_qualified(i) for i in range(1, 6)]
        collect_mock = AsyncMock(return_value=candidates)
        select_mock = AsyncMock(return_value=(qualified, "test-group", set()))
        push_mock = AsyncMock(return_value=[])
        with (
            patch.object(service, "push_report", push_mock),
            patch.object(service.sources, "collect_official", collect_mock),
            patch.object(service, "_select_alert_items", select_mock),
        ):
            asyncio.run(service.check_alerts_once(self.cfg, self.now))
            state = store.load_alert_state()
            self.assertEqual(len(state["sent"]), 3)
            self.assertEqual(len(state["qualified"]), 2)
            self.assertEqual(len(state["pending"]), 0)

            asyncio.run(service.check_alerts_once(self.cfg, self.now + timedelta(minutes=1)))
            state2 = store.load_alert_state()
            self.assertEqual(len(state2["sent"]), 5)
            self.assertEqual(state2["qualified"], [])

    def test_quiet_hours_scan_and_qualify_then_send_after_quiet(self) -> None:
        quiet = datetime(2026, 12, 19, 23, 30, tzinfo=TZ)
        after = datetime(2026, 12, 20, 7, 5, tzinfo=TZ)
        collect_mock = AsyncMock(return_value=[make_official(3)])
        select_mock = AsyncMock(return_value=([make_qualified(3)], "test-group", set()))
        push_mock = AsyncMock(return_value=[])
        with (
            patch.object(service, "push_report", push_mock),
            patch.object(service.sources, "collect_official", collect_mock),
            patch.object(service, "_select_alert_items", select_mock),
        ):
            asyncio.run(service.check_alerts_once(self.cfg, quiet))
            state = store.load_alert_state()
            self.assertEqual(len(state["qualified"]), 1)
            self.assertEqual(state["outbox"], [])
            self.assertEqual(len(state["sent"]), 0)
            self.assertEqual(push_mock.await_count, 0)

            asyncio.run(service.check_alerts_once(self.cfg, after))
            state2 = store.load_alert_state()
            self.assertEqual(state2["qualified"], [])
            self.assertEqual(len(state2["sent"]), 1)
            self.assertGreaterEqual(push_mock.await_count, 1)


    def tick(self, minutes=0):
        return asyncio.run(service.check_alerts_once(self.cfg, self.now + timedelta(minutes=minutes)))

    def test_invalid_style_never_counts_as_sent(self):
        self.cfg.PUSH_STYLE = 'invalid'
        self.assertTrue(asyncio.run(service.push_report({'report_type': 'alert'}, self.cfg, keys=['group-a'])))

    def test_twelve_eligible_across_batches(self):
        def answer(prompt, cfg):
            rows = [{"ref": f"A{i}", "event_type": "new_model"} for i in range(1, 9) if f"[A{i}]" in prompt]
            return json.dumps({"items": rows}), "test"
        with (patch.object(service.sources, 'collect_official', return_value=[make_official(i) for i in range(12)]),
              patch.object(service.report_mod, 'call_llm', side_effect=answer) as model,
              patch.object(service, 'push_report', return_value=[])):
            for minute in (0, 10, 20, 30):
                self.assertTrue(self.tick(minute)['ok'])
            self.assertEqual(model.await_count, 2)
            self.assertEqual(len(store.load_alert_state()['sent']), 12)

    def test_missing_ref_is_not_rejected_and_daily_seen_does_not_suppress(self):
        fp = store.official_fingerprint('https://example.com/2', 'Official item 2')
        store.save_seen({'urls': {fp: 'today'}})
        with (patch.object(service.sources, 'collect_official', return_value=[make_official(1), make_official(2)]),
              patch.object(service.report_mod, 'call_llm', return_value=('{"items":[],"rejected":["A1"]}', 'test')),
              patch.object(service, 'push_report', return_value=[])):
            self.tick()
            q = store.load_alert_state()
            self.assertIn(fp, q['pending'])
            self.assertNotIn(fp, q['checked'])
            self.assertEqual(len(q['checked']), 1)

    def test_permanent_target_failure_does_not_block_next_report(self):
        received = []
        async def send(report, cfg, keys):
            if keys == ['group-b']:
                return ['failed']
            received.append(report['headline'])
            return []
        with (patch.object(service.sources, 'collect_official', return_value=[]),
              patch.object(service, 'push_report', side_effect=send)):
            store.save_alert_state({'qualified': [make_qualified(i) for i in range(4)]})
            for minute in (0, 10, 20, 40, 80, 120):
                self.tick(minute)
            q = store.load_alert_state()
            self.assertEqual(len(set(received)), 2)
            self.assertEqual(len(received), 2)
            self.assertEqual([x['targets'] for x in q['failed']], [['group-b'], ['group-b']])
            self.assertFalse(q['sent'])
            self.assertFalse(q['outbox'])

    def test_partial_scan_retains_cursor_and_existing_queue(self):
        old = self.now.timestamp() - 600
        store.save_alert_state({'scan_ts': old, 'qualified': [make_qualified(1)]})
        async def partial(cfg, now, since, failed_sources, source_starts):
            failed_sources.append('deepmind')
            return [make_official(2)]
        with (patch.object(service.sources, 'collect_official', side_effect=partial) as fetch,
              patch.object(service, '_select_alert_items', side_effect=RuntimeError()),
              patch.object(service, 'push_report', return_value=[])):
            self.assertFalse(self.tick()['ok'])
            q = store.load_alert_state()
            self.assertEqual(q['scan_ts'], old)
            self.assertNotIn('deepmind', q['source_cursors'])
            self.assertEqual(q['source_cursors']['openai'], self.now.timestamp())
            self.assertEqual(len(q['pending']), 1)
            self.assertEqual(len(q['sent']), 1)
            fetch.side_effect = None
            fetch.return_value = []
            self.tick(10)
            self.assertEqual(fetch.call_args.kwargs['since'].timestamp(), old)
            self.assertEqual(store.load_alert_state()['scan_ts'], self.now.timestamp()+600)

    def test_queue_commit_failure_does_not_advance_progress(self):
        with (patch.object(service.sources, 'collect_official', return_value=[make_official(1)]),
              patch.object(store, 'save_alert_state', side_effect=OSError('disk full')),
              patch.object(service, 'push_report', return_value=[])):
            self.assertFalse(self.tick()['ok'])
            self.assertNotIn('last_alert_scan_ts', store.load_state())
            self.assertNotIn('scan_ts', store.load_alert_state())


if __name__ == "__main__":
    unittest.main()
