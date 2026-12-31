import asyncio
import unittest
from datetime import timedelta
from unittest.mock import patch

import test_daily_recovery as base
from ai_daily import service, sources, store


class CursorTests(unittest.TestCase):
    run_daily = base.Recovery.run_daily

    def setUp(self):
        base.Recovery.setUp(self)
        self.cfg.LOOKBACK_HOURS = 48
        self.fetch.return_value[0]['source_id'] = 'openai'

    def test_partial_success_keeps_failed_source_and_overlap(self):
        old = self.now.timestamp() - 86400
        store.save_state({'daily_source_cursors': {'deepmind': old}, 'last_success_ts': old})
        items = self.fetch.return_value
        def partial(*args, failed_sources, **kwargs):
            failed_sources.extend(['deepmind:TLS', 'minimax:截断'])
            return items
        self.fetch.side_effect = partial
        self.run_daily()
        state = store.load_state()
        self.assertEqual(state['daily_source_pending'], ['deepmind', 'minimax'])
        self.assertEqual(state['daily_source_cursors']['deepmind'], old)
        self.assertNotIn('minimax', state['daily_source_cursors'])
        self.assertEqual(state['daily_source_cursors']['openai'], state['last_success_ts'])
        self.fetch.side_effect = None
        self.fetch.return_value = []
        asyncio.run(service.run_once())
        starts = self.fetch.call_args.kwargs['source_starts']
        self.assertEqual(starts['deepmind'].timestamp(), old - 21600)
        self.assertEqual(starts['openai'].timestamp(), state['last_success_ts'] - 21600)
        self.assertEqual(starts['minimax'].timestamp(), state['daily_source_floors']['minimax'])

    def test_initial_failure_no_anchor_creep(self):
        def missing(*args, failed_sources, **kwargs):
            failed_sources.append('deepmind')
            return []
        self.fetch.side_effect = missing
        with self.assertRaises(RuntimeError): self.run_daily()
        state = store.load_state()
        self.assertFalse(state['daily_source_cursors'])
        self.assertEqual(state['daily_source_pending'], ['deepmind'])
        self.assertNotIn('daily_no_news_date', state)
        _, starts = service._daily_scan_plan(state, self.now + timedelta(days=2), self.cfg, None)
        self.assertEqual(starts['deepmind'].timestamp(), state['daily_source_floors']['deepmind'])

    def test_no_news_commits_and_clears_pending(self):
        store.save_state({'daily_source_pending':['deepmind'], 'daily_source_floors':{'deepmind': self.now.timestamp()-3600}})
        self.fetch.return_value = []
        self.assertTrue(self.run_daily()['skipped'])
        state = store.load_state()
        self.assertEqual(set(state['daily_source_cursors']), {s['id'] for s in sources.OFFICIAL_SOURCES})
        self.assertEqual(state['daily_source_pending'], [])
        self.assertFalse(state['daily_source_floors'])
        self.assertNotIn('last_success_ts', state)
        self.model.assert_not_awaited()

    def test_limit_retains_unranked_source(self):
        self.cfg.MAX_OFFICIAL_ENTRIES = 1
        self.fetch.return_value.append(dict(ref='O2', source_id='deepmind', title='Opinion', url='https://example.org/b'))
        self.run_daily()
        state = store.load_state()
        self.assertEqual(state['daily_source_pending'], ['deepmind'])
        self.assertNotIn('deepmind', state['daily_source_cursors'])

    def test_model_failure_reuses_frozen_plan(self):
        old = self.now.timestamp() - 86400
        store.save_state({'daily_source_cursors': {'openai': old}})
        self.model.side_effect = TimeoutError()
        with self.assertRaises(RuntimeError): self.run_daily()
        state = store.load_state()
        self.assertEqual(state['daily_source_cursors'], {'openai': old})
        end = state['daily_retry_input']['source_scan']['end']
        store.save_state({**state, 'last_failure_ts': 0})
        self.model.side_effect = None
        self.run_daily()
        self.fetch.assert_awaited_once()
        self.assertEqual(store.load_state()['daily_source_cursors']['openai'], end)

    def test_index_not_complete(self):
        item = self.fetch.return_value[0]
        item.update(url='https://openai.com/news/example', published=self.now.isoformat())
        self.model.side_effect = TimeoutError()
        for _ in range(2):
            with self.assertRaises(RuntimeError): self.run_daily()
            store.save_state({**store.load_state(), 'last_failure_ts':0})
        self.assertTrue(self.run_daily()['report']['official_index'])
        state = store.load_state()
        self.assertFalse(state['daily_source_cursors'])
        self.assertIn('openai', state['daily_source_pending'])

    def test_replay_commit_after_interruption(self):
        with patch.object(store, 'save_seen', side_effect=OSError()):
            with self.assertRaises(OSError): self.run_daily()
        state = store.load_state()
        self.assertNotIn('daily_source_cursors', state)
        end = state['daily_commit']['source_scan']['end']
        service._commit_daily()
        service._commit_daily()
        state = store.load_state()
        self.assertEqual(state['daily_source_cursors']['openai'], end)
        self.assertNotIn('source_scan', state['daily_outbox'][0])

    def test_bound_and_legacy_partial(self):
        state = {'daily_source_cursors': {'deepmind': self.now.timestamp()-30*86400}}
        _, starts = service._daily_scan_plan(state, self.now, self.cfg, None)
        self.assertEqual(starts['deepmind'], self.now - timedelta(days=7))
        since = self.now - timedelta(hours=30)
        _, starts = service._daily_scan_plan({'daily_source_errors':['minimax:截断']}, self.now, self.cfg, since)
        self.assertEqual(starts['minimax'], self.now - timedelta(hours=48))
        self.assertEqual(starts['openai'], since)
