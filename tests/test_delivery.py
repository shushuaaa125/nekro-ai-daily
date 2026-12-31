import unittest
import asyncio
from pathlib import Path
from types import SimpleNamespace
from datetime import timedelta
from unittest.mock import patch
import test_alert_flow as base
from ai_daily import service, store


class DeliveryParts(unittest.TestCase):
    def test_partial_success_resume(self):
        cfg = SimpleNamespace(PUSH_STYLE='both', PUSH_CHUNK_CHARS=500)
        report = {'card_file': str(Path(__file__).resolve()), 'text': 'A'*500+'B'*100}
        job = {'report': report}
        with patch.object(service, 'push_card', return_value=[]) as card, patch.object(
                service, 'push_text', side_effect=[[], ['网络异常'], []]) as text:
            self.assertTrue(asyncio.run(service._push_queued(job, cfg, 'a', lambda: None)))
            self.assertEqual(job['delivery_progress']['a'], ['card:0', 'text:0'])
            self.assertFalse(asyncio.run(service._push_queued(job, cfg, 'a', lambda: None)))
            card.assert_awaited_once()
            self.assertEqual([c.args[0] for c in text.await_args_list], ['A'*500, 'B'*100, 'B'*100])
            self.assertNotIn('_delivery', report)

    def test_no_targets_never_counts_as_sent(self):
        cfg = SimpleNamespace(PUSH_STYLE='both')
        self.assertEqual(asyncio.run(service.push_report({}, cfg, keys=[])), ['无目标'])


class Delivery(unittest.TestCase):
    tick = base.AlertFlowTests.tick

    def setUp(self):
        base.AlertFlowTests.setUp(self)
        self.enterContext(patch.object(service.sources, 'collect_official', return_value=[]))
        self.push = self.enterContext(patch.object(service, 'push_report', return_value=[]))
        store.save_alert_state({'qualified': [base.make_qualified(1)]})

    def test_timeout_redacted_and_only_failed_retried(self):
        self.push.side_effect = [[], TimeoutError('SECRET'), []]
        result = self.tick()
        entry = store.load_alert_state()['outbox'][0]
        self.assertEqual(entry['targets'], ['group-b'])
        self.assertEqual(entry['reason'], '投递超时')
        self.assertNotIn('SECRET', str([result, entry, store.load_state()]))
        self.assertEqual(self.tick(2)['alerts'], 1)
        self.assertEqual([c.kwargs['keys'] for c in self.push.await_args_list], [['group-a'], ['group-b'], ['group-b']])

    def test_expired_before_retry(self):
        self.push.side_effect = [[], ['ConnectionError: SECRET']]
        self.tick()
        self.assertEqual(store.load_alert_state()['outbox'][0]['reason'], '网络异常')
        self.tick(1440)
        q = store.load_alert_state()
        self.assertFalse(q['outbox'])
        self.assertFalse(q['sent'])
        self.assertEqual(q['failed'][0]['reason'], '快讯已过期')
        self.assertNotIn('SECRET', str(q))
        self.assertEqual(self.push.await_count, 2)

    def test_unsubscribed_no_resend(self):
        self.push.side_effect = [[], ['failure']]
        self.tick()
        self.cfg.PUSH_CHAT_KEYS = 'group-a'
        self.tick(2)
        self.cfg.PUSH_CHAT_KEYS = 'group-a,group-b'
        self.tick(20)
        self.assertEqual(self.push.await_count, 2)
        self.assertEqual(store.load_alert_state()['failed'][0]['reason'], '订阅已取消')

    def test_stale_qualified_and_pending(self):
        old = (self.now - timedelta(hours=30)).isoformat()
        store.save_alert_state({'pending': {'old': {'queued_at': old}},
                                'qualified': [dict(base.make_qualified(1), queued_at=old)]})
        self.tick()
        self.push.assert_not_called()
        self.assertEqual(len(store.load_alert_state()['checked']), 2)

    def test_categories(self):
        for exc, reason in [(PermissionError(), '权限不足'), (ConnectionError(), '网络异常'),
                            (RuntimeError('PRIVATE'), '投递失败')]:
            self.assertEqual(service._delivery_reason(exc), reason)
        err = Exception('PRIVATE')
        err.status_code = 429
        self.assertEqual(service._delivery_reason(err), '消息限流')

    def test_invalid_time_never_sends(self):
        store.save_alert_state({'outbox': [{'report': {}, 'targets': ['group-a']}]})
        self.tick()
        self.push.assert_not_called()
        self.assertEqual(store.load_alert_state()['failed'][0]['reason'], '时间无效')
