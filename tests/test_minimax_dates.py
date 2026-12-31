"""MiniMax 的 sitemap lastmod 会被站点改版整体刷新，不能当作发布时间。"""
import datetime
import unittest

from ai_daily import sources


class MinimaxPublishedDateTests(unittest.TestCase):
    def test_old_article_with_today_lastmod_is_rejected(self):
        now = datetime.datetime(2026, 12, 21, 18, 30, tzinfo=sources.TZ)
        page = '<title>旧文章</title><script type="application/ld+json">{"datePublished":"2026-12-04T10:00:00.000Z"}</script>'
        item = sources._parse_minimax_page('https://www.minimax.cn/blog/old', page, now.isoformat())
        self.assertTrue(item['published'].startswith('2026-12-04'))
        self.assertFalse(sources._inside_window(sources._parse_dt(item['published']), now, 48,
                                                 now - datetime.timedelta(hours=48)))

    def test_escaped_date_published_is_read(self):
        page = r'<title>旧文章</title><script>{\"datePublished\":\"2026-10-19T00:00:00.000Z\"}</script>'
        item = sources._parse_minimax_page('https://www.minimax.cn/blog/old', page, '2026-12-21T00:00:00+08:00')
        self.assertTrue(item['published'].startswith('2026-10-19'))

    def test_no_published_date_is_skipped(self):
        self.assertIsNone(sources._parse_minimax_page('https://www.minimax.cn/blog/no-date', '<title>无日期</title>', '2026-12-21'))


if __name__ == '__main__':
    unittest.main()
