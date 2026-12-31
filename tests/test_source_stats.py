import asyncio
import json
import ssl
import urllib.error
from datetime import datetime
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_daily import source_stats as stats, sources, store


class Stats(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, 'data_dir', return_value=self.path))
        self.time = self.enterContext(patch.object(stats.time, 'time', return_value=1_800_000_000))
        self.source = next(s for s in sources.OFFICIAL_SOURCES if s['id'] == 'deepmind')

    def log(self, ok=False, error='TLS连接中断', ms=200, **kw):
        stats.record([dict(id='deepmind', ok=ok, error=error, ms=ms, **kw)])

    def status(self, state=None, queue=None):
        return stats.summary([self.source], state or {}, queue)[0]

    def test_recovery_and_rolling_window(self):
        self.assertEqual(self.status()['status'], '暂无样本')
        for _ in range(3):
            self.log()
            self.time.return_value += 600
        self.assertEqual(self.status()['status'], '持续异常')
        self.log(True, ms=400)
        row = self.status()
        self.assertEqual((row['streak'], row['recovery_s'], row['avg_ms']), (0, 1800, 250))
        self.assertEqual((row['failed'], row['total'], row['error']), (3, 4, 'TLS连接中断'))
        self.time.return_value += 86400 - 1800
        self.assertEqual(self.status()['failed'], 2)
        self.time.return_value += 1800
        self.assertEqual(self.status()['total'], 0)

    def test_pending_independent(self):
        self.log(True)
        self.assertTrue(self.status({'daily_source_pending':['deepmind']})['pending'])
        self.assertTrue(self.status(queue={'source_pending':['deepmind']})['pending'])
        self.assertFalse(self.status({'last_alert_source_errors':['seed:正文']})['pending'])

    def test_unknown_details_not_stored(self):
        self.log(error='PRIVATE', url='PRIVATE', targets=['PRIVATE'])
        self.assertNotIn('PRIVATE', (self.path/'source_health.json').read_text(encoding='utf8'))
        self.assertEqual(self.status()['error'], '采集异常')

    def test_cooldown_expires(self):
        until = self.time.return_value + 900
        self.log(error='HTTP限流', retry_at=until)
        self.assertEqual(stats.cooldowns(), {'deepmind':until})
        self.assertEqual(self.status()['status'], '限流等待')
        self.time.return_value = until
        self.assertEqual(stats.cooldowns(), {})

    def test_bad_stats_do_not_break_panel(self):
        (self.path/'source_health.json').write_text(json.dumps({'deepmind': {'points': [None, 3, [], ['bad', True, 2]], 'error':['PRIVATE']}}))
        self.assertEqual(self.status()['total'], 0)
        self.assertNotIn('PRIVATE', str(self.status()))
        self.log(True)
        self.assertEqual(self.status()['total'], 1)

    def test_deepmind_failure_then_real_parser_recovers(self):
        now = datetime(2026, 12, 31, 18, tzinfo=sources.TZ)
        cfg = SimpleNamespace(LOOKBACK_HOURS=48, FETCH_TIMEOUT=20)
        rss = ('<rss><channel><item><title>Example</title><link>https://example.org/a</link>'
               '<pubDate>Thu, 31 Dec 2026 09:00:00 GMT</pubDate></item></channel></rss>')
        self.enterContext(patch.object(sources, 'OFFICIAL_SOURCES', [self.source]))
        self.enterContext(patch.object(sources, '_SOURCE_COOLDOWNS', {}))
        self.enterContext(patch.object(asyncio, 'sleep', return_value=None))
        error = urllib.error.URLError(ssl.SSLEOFError('PRIVATE'))
        http = self.enterContext(patch.object(sources, '_http_get_text', side_effect=[error]*3+[rss]))
        failures = []
        self.assertFalse(asyncio.run(sources.collect_official(cfg, now, failed_sources=failures)))
        self.assertEqual(http.call_count, 3)
        self.assertEqual(self.status()['error'], 'TLS连接中断')
        self.assertTrue(failures[0].startswith('deepmind'))
        self.time.return_value += 640
        rows = asyncio.run(sources.collect_official(cfg, now, failed_sources=[]))
        self.assertEqual(rows[0]['source_id'], 'deepmind')
        self.assertEqual((self.status()['recovery_s'], self.status()['total']), (640, 2))
        self.assertNotIn('PRIVATE', str(stats._load()))
