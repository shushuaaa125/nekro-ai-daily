import asyncio
import unittest
from unittest.mock import patch
import test_daily_recovery as recovery
from ai_daily import service, store


class RecoveryPolicy(unittest.TestCase):
    run_daily = recovery.Recovery.run_daily

    def setUp(self):
        recovery.Recovery.setUp(self)
        self.item = dict(ref='O1', source_id='openai', url='https://openai.com/news/example',
                         title='Official update', published=self.now.isoformat(), summary='PRIVATE')
        self.fetch.return_value = [self.item]
        self.error = RuntimeError('PRIVATE')
        self.error.status_code = 524
        self.model.side_effect = self.error

    def fail_and_advance(self):
        with self.assertRaises(RuntimeError):
            self.run_daily()
        self.assertTrue(self.run_daily()['skipped'])
        self.assertFalse(store.load_latest())
        self.assertFalse(store.load_seen()['urls'])
        self.push.assert_not_called()
        store.save_state({**store.load_state(), 'last_failure_ts': 0})

    def test_statuses(self):
        for status in (408, 429, 500, 502, 503, 504, 524, 400, 401, 403, 404, 422):
            self.error.status_code = status
            self.assertEqual(service._is_transient_model_error(self.error), status >= 500 or status in (408, 429))

    def test_recovered_second_attempt(self):
        self.fail_and_advance()
        self.model.side_effect = None
        self.assertFalse(self.run_daily()['report']['official_index'])
        self.assertTrue(self.run_daily()['skipped'])
        self.assertEqual(self.model.await_count, 2)
        self.assertEqual(self.fetch.await_count, 1)
        self.assertEqual(self.push.await_count, 2)

    def test_index_once_and_only_included_seen(self):
        self.cfg.EVENT_STAMPS_ENABLED = True
        self.fetch.return_value += [dict(self.item, ref='O2', url='https://openai.com.invalid/a'),
                                    dict(self.item, ref='O3', trace_key='t'), dict(self.item, ref='O4', published='')]
        self.fail_and_advance(); self.fail_and_advance()
        with patch.object(service.event_review, 'review_event_types') as review:
            report = self.run_daily()['report']
            review.assert_not_called()
        self.assertTrue(report['official_index'])
        self.assertIn('模型整理未完成', report['text'])
        self.assertIn(self.item['url'], report['text'])
        self.assertNotIn('PRIVATE', str(report))
        self.assertEqual(len(report['official']), 1)
        self.assertIsNone(report['reference'])
        self.assertEqual(len(store.load_seen()['urls']), 1)
        self.assertNotIn('last_success_ts', store.load_state())
        self.assertTrue(self.run_daily()['skipped'])
        self.assertTrue(asyncio.run(service.run_once(push=True))['skipped'])
        self.assertEqual(self.model.await_count, 3)
        self.assertEqual(self.push.await_count, 2)
        self.assertNotIn('daily_retry_input', store.load_state())

    def test_bad_response_repair_never_publishes(self):
        self.model.side_effect = None
        self.model.return_value = ('PRIVATE', 'fake')
        for _ in range(3): self.fail_and_advance()
        self.assertIn('上次输出未通过校验', self.model.await_args.args[0])
        self.assertTrue(self.run_daily()['skipped'])
        self.assertEqual(self.model.await_count, 3)

    def test_no_valid_source_no_index(self):
        self.item['url'] = 'https://openai.com.invalid/a'
        for _ in range(3): self.fail_and_advance()
        self.assertTrue(self.run_daily()['skipped'])

    def test_mixed_failures_do_not_trigger_index(self):
        self.model.side_effect = [self.error, ('PRIVATE', 'fake'), TimeoutError()]
        for _ in range(3): self.fail_and_advance()

    def test_index_outbox_partial_retry(self):
        self.fail_and_advance(); self.fail_and_advance()
        self.push.side_effect = [[], ['err'], []]
        self.assertTrue(self.run_daily()['push_errors'])
        state = store.load_state()
        self.assertEqual(state['daily_outbox'][0]['targets'], ['b'])
        state['daily_outbox'][0]['next_ts'] = 0
        store.save_state(state)
        asyncio.run(service._deliver_daily(self.cfg, self.now))
        self.assertEqual([c.kwargs['keys'] for c in self.push.await_args_list], [['a'], ['b'], ['b']])
        self.assertFalse(store.load_state()['daily_outbox'])
