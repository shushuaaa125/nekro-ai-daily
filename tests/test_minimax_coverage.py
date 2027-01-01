import asyncio
from collections import OrderedDict
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ai_daily import sources


class MiniMaxCoverage(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 29, 12, tzinfo=sources.TZ)
        self.cfg = SimpleNamespace(LOOKBACK_HOURS=48, FETCH_TIMEOUT=2)
        self.origin = 'https://www.minimax.cn'
        self.source = next(s for s in sources.OFFICIAL_SOURCES if s['id'] == 'minimax')
        self.urls = [self.origin + '/blog/' + str(i) for i in range(42)]
        self.pages = {}
        self.seen = []
        self.enterContext(patch.object(sources, '_MINIMAX_CACHE', OrderedDict()))
        self.enterContext(patch.object(sources, '_MINIMAX_VISITS', OrderedDict()))
        self.enterContext(patch.object(sources, '_http_get_text', side_effect=self.fetch))

    def fetch(self, url, timeout):
        self.seen.append(url)
        if url in self.pages:
            return self.pages[url]
        return '<title>News</title><time datetime="2026-12-29T09:30:00+08:00"></time>'

    def sitemap(self, urls):
        return '<urlset>' + ''.join(f'<url><loc>{u}</loc><lastmod>2026-12-29</lastmod></url>' for u in urls) + '</urlset>'

    def scan(self):
        errors = []
        result = sources._fetch_minimax(self.source, self.now, self.cfg, failures=errors)
        return [item['url'] for item in result], errors

    def test_live_source_matches_official_article_host(self):
        self.assertEqual(self.source['url'], self.origin + '/sitemap.xml')
        urls = [self.origin + '/blog/model', self.origin + '/news/launch']
        self.pages[self.source['url']] = self.sitemap(urls)
        self.assertEqual(self.scan(), (urls, []))

    def test_old_articles_are_not_reported_as_link_failures(self):
        self.pages[self.source['url']] = self.sitemap(self.urls[:19]).replace('2026-12-29', '2026-12-04')
        self.assertEqual(self.scan(), ([], []))
        self.assertEqual(self.seen, [self.source['url']])

    def test_cross_batch_and_dedupe(self):
        self.pages[self.source['url']] = self.sitemap(self.urls[:25] + [self.urls[0] + '/#title'])
        self.assertEqual(self.scan(), (self.urls[:25], []))
        self.assertEqual(len(self.seen), 26)

    def test_budget_and_resume(self):
        self.pages[self.source['url']] = self.sitemap(self.urls)
        self.assertEqual(self.scan(), (self.urls[:36], ['minimax:截断']))
        self.assertEqual(self.scan(), (self.urls, []))
        self.assertEqual(len(self.seen), 44)

    def test_broken_first_batch_does_not_starve_tail(self):
        self.pages[self.source['url']] = self.sitemap(self.urls)
        for url in self.urls[:36]:
            self.pages[url] = '<title>Missing date</title>'
        self.assertEqual(self.scan()[0], [])
        self.assertEqual(self.scan()[0], self.urls[36:])

    def test_child_sitemap_and_offsite_rejection(self):
        child = self.origin + '/child.xml'
        offsite = 'https://www.minimax.cn.invalid/blog/a'
        self.pages[self.source['url']] = f'<sitemapindex><sitemap><loc>{child}</loc></sitemap></sitemapindex>'
        self.pages[child] = self.sitemap([offsite, self.urls[1]])
        self.assertEqual(self.scan(), ([self.urls[1]], ['minimax:链接']))
        self.assertNotIn(offsite, self.seen)

    def test_publication_required(self):
        self.pages[self.source['url']] = self.sitemap(self.urls[:3])
        self.pages[self.urls[0]] = '<title>Old</title><time>2021-12-19</time>'
        self.pages[self.urls[1]] = '<title>Undated</title>'
        self.assertEqual(self.scan(), ([self.urls[2]], ['minimax:解析']))

    def test_outer_deadline(self):
        async def timeout(task, timeout):
            task.close()
            raise TimeoutError()
        errors = []
        with patch.object(sources, 'OFFICIAL_SOURCES', [self.source]), patch.object(asyncio, 'wait_for', timeout):
            result = asyncio.run(sources.collect_official(self.cfg, self.now, failed_sources=errors))
        self.assertEqual((result, errors), ([], ['minimax:超时']))
