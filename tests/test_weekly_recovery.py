import asyncio
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch
import test_daily_recovery as recovery
from ai_daily import service, store


class WeeklyRecovery(unittest.TestCase):
    def setUp(self):
        recovery.Recovery.setUp(self)
        self.cfg.WEEKLY_WEEKDAY = 1
        self.cfg.WEEKLY_HOUR = 9
        self.cfg.WEEKLY_MINUTE = 0
        self.cfg.WEEKLY_AUTO_PUSH = True
        self.mon = datetime(2026, 12, 28, 9, tzinfo=service.TZ)
        self.tue = self.mon + timedelta(days=1)
        self.fetch.return_value = []
        self.model.return_value = ('{"items":[{"candidate_refs":["W1"],"model_name":"Example"}]}', 'fake')
        candidates = patch.object(service.weekly_mod, 'build_candidates', return_value=[{'ref':'W1'}])
        candidates.start()
        self.addCleanup(candidates.stop)

    def tick(self, now):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now
        with patch.object(service, 'datetime', Clock), patch.object(service.time, 'time', return_value=now.timestamp()):
            return asyncio.run(service.run_weekly_once(trigger='auto', scheduled=True))

    def fail(self, now):
        self.model.side_effect = TimeoutError()
        with self.assertRaisesRegex(RuntimeError, '未发布'):
            self.tick(now)
        self.model.side_effect = None

    def test_monday_failures_tuesday_recovery_restart(self):
        for minute in (0, 30, 60):
            self.fail(self.mon + timedelta(minutes=minute))
        for now in (self.mon + timedelta(hours=2), self.tue - timedelta(minutes=1)):
            self.assertTrue(self.tick(now)['skipped'])
        report = self.tick(self.tue)['report']
        self.assertEqual(report['period_label'], '2026-12-21 ~ 2026-12-27')
        self.assertEqual(store.load_state()['weekly_failures'], 0)
        self.assertNotIn('weekly_retry_period', store.load_state())
        self.assertTrue(self.tick(self.tue)['skipped'])
        store.save_state({'weekly_retry_period': '2026-12-27'})
        self.assertTrue(self.tick(self.tue)['skipped'])
        self.push.assert_awaited_once()
        self.assertEqual(self.model.await_count, 4)

    def test_no_backfill_on_upgrade(self):
        store.save_state({'weekly_failure_date': '2026-12-28', 'weekly_failures': 3})
        self.assertTrue(self.tick(self.tue)['skipped'])
        self.model.assert_not_called()

    def test_cooldown_and_expiry(self):
        self.fail(self.mon)
        self.assertTrue(self.tick(self.mon + timedelta(minutes=29))['skipped'])
        self.fail(self.tue)
        self.assertTrue(self.tick(self.tue + timedelta(hours=1))['skipped'])
        self.assertTrue(self.tick(self.tue + timedelta(days=1))['skipped'])
        self.assertEqual(self.tick(self.mon + timedelta(days=7))['report']['period_end'], '2027-01-03')

    def test_sunday_to_monday_preserves_period(self):
        self.cfg.WEEKLY_WEEKDAY = 7
        self.fail(self.mon - timedelta(days=1))
        self.assertEqual(self.tick(self.mon)['report']['period_end'], '2026-12-20')

    def test_no_auto_push(self):
        self.fail(self.mon)
        store.save_state({**store.load_state(), 'last_weekly_push_error': 'older period'})
        self.cfg.WEEKLY_AUTO_PUSH = False
        self.tick(self.tue)
        self.assertNotIn('last_weekly_push_error', store.load_state())
        self.push.assert_not_called()
        self.assertTrue(store.find_weekly('2026-12-27'))

    def test_delivery_exception_is_not_generation_failure(self):
        self.push.side_effect = RuntimeError('PRIVATE')
        self.assertTrue(self.tick(self.mon)['push_errors'])
        state = store.load_state()
        self.assertEqual(state['weekly_failures'], 0)
        self.assertNotIn('PRIVATE', state['last_weekly_push_error'])
        self.assertTrue(self.tick(self.tue)['skipped'])
        self.push.assert_awaited_once()

    def test_abort_after_delivery_started(self):
        self.push.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            self.tick(self.mon)
        self.assertIn('待确认', store.load_state()['last_weekly_push_error'])
        self.assertTrue(self.tick(self.mon)['skipped'])
        self.push.assert_awaited_once()
