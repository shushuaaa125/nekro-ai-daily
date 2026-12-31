import unittest
from datetime import datetime
from types import SimpleNamespace

from ai_daily.health import snapshot


class PanelHealth(unittest.TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(ENABLED=True, AUTO_GENERATE=True, PUSH_HOUR=8, PUSH_MINUTE=30,
                                   WEEKLY_ENABLED=True, WEEKLY_WEEKDAY=1, WEEKLY_HOUR=9,
                                   WEEKLY_MINUTE=0, ALERT_ENABLED=True)
        self.now = datetime(2026, 12, 29, 2)
        self.history, self.state, self.latest, self.weekly, self.queue = {}, {}, {}, {}, {}

    def check(self):
        return snapshot(self.cfg, self.state, self.latest, self.weekly, self.now, self.history.get, self.queue)

    def test_seven_complete_days(self):
        self.history['2026-12-28'] = {'date': '2026-12-28', 'official_index': True}
        self.state.update(daily_no_news_dates=['2026-12-22'], daily_no_news_date='2026-12-23',
                          daily_failure_date='2026-12-27')
        result = self.check()
        self.assertEqual(result['daily'], '未到时间')
        self.assertEqual(result['suspected'], 4)
        self.assertEqual([d['status'] for d in result['days']],
                         ['无新增', '无新增', '无记录', '无记录', '无记录', '生成失败', '官方索引'])

    def test_sanitized_aggregates(self):
        self.state.update(daily_source_errors=['PRIVATE'], last_alert_error='PRIVATE')
        self.queue.update(failed=[{'reason': '投递超时'}, {'reason': 'PRIVATE'}, {'targets': ['PRIVATE']}])
        result = self.check()
        self.assertEqual(result['reasons'], {'投递超时': 1, '未分类': 2})
        self.assertEqual(result['incomplete'], ['日报'])
        self.assertNotIn('PRIVATE', str(result))

    def test_weekly_failure_and_unknown_queue(self):
        self.state.update(weekly_failure_date='2026-12-28', weekly_failures=3)
        self.queue = None
        result = self.check()
        self.assertEqual(result['weekly'], '生成失败')
        self.assertEqual(result['weekly_failures'], 3)
        self.assertIsNone(result['failed'])
        self.assertEqual(result['period'], '2026-12-27')

    def test_generation_is_not_delivery(self):
        self.latest.update(date='2026-12-29', official_index=True)
        self.weekly.update(period_end='2026-12-27')
        self.state.update(last_weekly_push_error='PRIVATE', daily_outbox=[{'targets':['PRIVATE']}])
        result = self.check()
        self.assertEqual(result['daily'], '官方索引 · 待投递')
        self.assertEqual(result['weekly'], '已生成 · 投递待核实')
        self.assertNotIn('PRIVATE', str(result))

    def test_before_weekly_schedule_across_year(self):
        self.now = datetime(2027, 1, 4, 8)
        self.assertEqual(self.check()['period'], '2026-12-27')
        self.now = self.now.replace(hour=9)
        self.assertEqual(self.check()['period'], '2027-01-03')

    def test_old_queue_not_today(self):
        self.latest.update(date='2026-12-29')
        self.state.update(last_push_date='2026-12-29', daily_outbox=[{'report':{'date':'2026-12-28'}}])
        self.assertEqual(self.check()['daily'], '已生成 · 已推送')
