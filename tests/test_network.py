import asyncio
import socket
import ssl
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from ai_daily import sources, source_stats


def http(code, after=''):
    return HTTPError('https://example.org/PRIVATE', code, 'PRIVATE', {'Retry-After': after}, None)


class Network(unittest.TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(LOOKBACK_HOURS=48, FETCH_TIMEOUT=20, MAX_OFFICIAL_ENTRIES=50)
        self.feed = dict(id='deepmind', kind='rss', url='https://example.org/', name='mock')
        self.feeds = [self.feed]
        self.enterContext(patch.object(sources, 'OFFICIAL_SOURCES', self.feeds))
        self.enterContext(patch.object(sources, '_SOURCE_COOLDOWNS', {}))
        self.enterContext(patch.object(source_stats, 'cooldowns', return_value={}))
        self.record = self.enterContext(patch.object(source_stats, 'record'))
        self.errors = []

    def scan(self):
        return asyncio.run(sources.collect_official(self.cfg, failed_sources=self.errors))

    def test_error_labels(self):
        for exc, expected in [(URLError(ssl.SSLEOFError()), ('TLS连接中断', True)),
                              (URLError(ssl.SSLCertVerificationError()), ('TLS证书验证失败', False)),
                              (URLError(socket.gaierror()), ('DNS解析失败', True)),
                              (ConnectionResetError(), ('连接重置', True)),
                              (TimeoutError(), ('请求超时', True)),
                              (http(403), ('HTTP请求异常', False)),
                              (http(404), ('HTTP地址失效', False)),
                              (http(503), ('HTTP服务异常', True))]:
            self.assertEqual(sources._source_error(exc), expected)

    def test_backoff_and_redaction(self):
        with patch.object(sources, '_fetch_one', side_effect=URLError(ssl.SSLEOFError('PRIVATE'))) as fetch, \
             patch.object(asyncio, 'sleep') as sleep:
            self.assertEqual(self.scan(), [])
            self.assertEqual(fetch.await_count, 3)
            first, second = [c.args[0] for c in sleep.await_args_list]
            self.assertTrue(3 <= first <= 5 and 10 <= second <= 15)
            self.assertEqual(self.errors, ['deepmind:TLS连接中断'])
            self.assertNotIn('PRIVATE', str(self.record.call_args))

    def test_retry_after_persist_and_skip(self):
        with patch.object(sources, '_fetch_one', side_effect=http(429, '300')) as fetch:
            self.scan()
            sample = self.record.call_args.args[0][0]
            self.assertGreater(sample['retry_at'], sources.time() + 295)
            sources._SOURCE_COOLDOWNS.clear()
            source_stats.cooldowns.return_value = {'deepmind': sample['retry_at']}
            self.errors.clear()
            self.scan()
            self.assertEqual(self.errors, ['deepmind:HTTP限流'])
            self.record.assert_called_once()
            fetch.assert_awaited_once()

    def test_retry_after_header_dates(self):
        date = format_datetime(datetime.now(timezone.utc) + timedelta(minutes=5), usegmt=True)
        self.assertTrue(295 < sources._retry_after(http(503, date)) <= 300)
        self.assertEqual(sources._retry_after(http(429, 'broken')), 0)

    def test_invalid_feed_no_retry(self):
        for xml in ('<rss/>', '<rss><item><title>test</title><link>x</link></item></rss>', '<bad'):
            with patch.object(sources, '_http_get_text', return_value=xml) as fetch:
                self.errors.clear()
                self.scan()
                self.assertEqual(self.errors, ['deepmind:解析失败'])
                fetch.assert_called_once()

    def test_parallel_order_partial_results(self):
        self.feeds[:] = [dict(self.feed, id=str(n)) for n in range(6)]
        active = high = 0
        async def fetch(src, now, cfg, since, issues):
            nonlocal active, high
            active += 1
            high = max(high, active)
            await asyncio.sleep(0.01 if src['id']=='0' else 0)
            active -= 1
            if src['id'] == '1':
                raise http(404)
            if src['id'] == '2':
                issues.append('2:截断')
            return [dict(source_id=src['id'], title='mock')]
        async def run():
            return await asyncio.gather(*(sources.collect_official(self.cfg, failed_sources=self.errors) for _ in range(2)))
        with patch.object(sources, '_fetch_one', fetch):
            for result in asyncio.run(run()):
                self.assertEqual([r['source_id'] for r in result], list('02345'))
                self.assertEqual([r['ref'] for r in result], ['O1','O2','O3','O4','O5'])
        self.assertEqual(high, 3)
        self.assertEqual(self.errors, ['1:HTTP地址失效', '2:截断'])

    def test_telemetry_failure_keeps_result(self):
        self.record.side_effect = OSError('PRIVATE')
        with patch.object(sources, '_fetch_one', return_value=[{'title': 'mock'}]):
            self.assertEqual(len(self.scan()), 1)
            self.assertFalse(self.errors)

    def test_active_time_excludes_backoff(self):
        with patch.object(sources, '_fetch_one', side_effect=[TimeoutError(), []]), \
             patch.object(asyncio, 'sleep'), patch.object(sources, 'monotonic', side_effect=[1, 1.2, 6, 6.1]):
            self.scan()
        sample = self.record.call_args.args[0][0]
        self.assertEqual((sample['ms'], sample['attempts'], sample['ok']), (300, 2, True))

    def test_cancellation_propagates(self):
        with patch.object(sources, '_fetch_one', side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                self.scan()
        self.record.assert_not_called()
