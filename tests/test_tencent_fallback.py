from __future__ import annotations

import asyncio
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


_HERE = Path(__file__).resolve().parents[1]
_ROOT = _HERE if (_HERE / "ai_daily" / "__init__.py").exists() else _HERE.parent
sys.path.insert(0, str(_ROOT))

from ai_daily import sources


DAY_15, DAY_17, DAY_18, DAY_19 = [datetime(2026, 12, d).strftime('%Y%m%d') for d in (15, 17, 18, 19)]


class TencentAuthorFallbackTests(unittest.TestCase):
    def test_author_links_are_parsed_by_title_date_and_site(self) -> None:
        page = f"""
        <a href="https://www.x-techcon.com/article/218954.html">腾讯研究院AI速递 {DAY_18}</a>
        <a href="/article/218622.html">腾讯研究院AI速递 {DAY_17}</a>
        <a href="https://www.x-techcon.com/article/1.html">腾讯研究院AI速递 {DAY_15}</a>
        <a href="https://evil.example/article/2.html">腾讯研究院AI速递 {DAY_18}</a>
        <a href="https://www.x-techcon.com/article/3.html">普通文章</a>
        """
        rows = sources._tencent_author_candidates(
            page, "https://www.x-techcon.com/author/322.html",
            {DAY_19, DAY_18, DAY_17},
        )
        self.assertEqual([(x["date"], x["url"]) for x in rows], [
            (DAY_18, "https://www.x-techcon.com/article/218954.html"),
            (DAY_17, "https://www.x-techcon.com/article/218622.html"),
        ])

    def test_bing_empty_falls_back_to_author_page(self) -> None:
        now = datetime(2026, 12, 19, 11, 30, tzinfo=sources.TZ)
        cfg = SimpleNamespace(
            TENCENT_QUERY="腾讯研究院AI速递",
            TENCENT_LOOKBACK_DAYS=2,
            TENCENT_AUTHOR_URL="https://www.x-techcon.com/author/322.html",
            FETCH_TIMEOUT=5,
        )
        author_page = (
            f'<a href="https://www.x-techcon.com/article/218954.html">腾讯研究院AI速递 {DAY_18}</a>'
        )
        article_text = f"腾讯研究院AI速递 {DAY_18}\n" + ("正文内容" * 100)

        def fake_http(url: str, timeout: int = 20) -> str:
            if url == cfg.TENCENT_AUTHOR_URL:
                return author_page
            return article_text

        with (
            patch.object(sources, "_bing_search_sync", return_value=[]),
            patch.object(sources, "_http_get_text", side_effect=fake_http),
        ):
            result = asyncio.run(sources.find_tencent_article(cfg, now))
        self.assertIsNotNone(result)
        self.assertEqual(result["date"], DAY_18)
        self.assertEqual(result["url"], "https://www.x-techcon.com/article/218954.html")

    def test_older_bing_hit_does_not_preempt_author_today_candidate(self) -> None:
        now = datetime(2026, 12, 19, 11, 30, tzinfo=sources.TZ)
        cfg = SimpleNamespace(
            TENCENT_QUERY="腾讯研究院AI速递",
            TENCENT_LOOKBACK_DAYS=2,
            TENCENT_AUTHOR_URL="https://www.x-techcon.com/author/322.html",
            FETCH_TIMEOUT=5,
        )
        author_page = (
            f'<a href="https://www.x-techcon.com/article/219001.html">腾讯研究院AI速递 {DAY_19}</a>'
        )
        bad_today = "https://www.x-techcon.com/article/219000.html"
        yesterday = "https://www.x-techcon.com/article/218954.html"
        good_today = "https://www.x-techcon.com/article/219001.html"
        good_text = "腾讯研究院AI速递\n" + ("正文内容" * 100)
        author_calls: list[str] = []

        def fake_http(url: str, timeout: int = 20) -> str:
            if url == cfg.TENCENT_AUTHOR_URL:
                author_calls.append(url)
                return author_page
            if url == bad_today:
                return "not an article"
            return good_text

        def fake_bing(query: str, timeout: int) -> list[dict]:
            if DAY_19 in query:
                return [{"title": f"腾讯研究院AI速递 {DAY_19}", "url": bad_today}]
            if DAY_18 in query:
                return [{"title": f"腾讯研究院AI速递 {DAY_18}", "url": yesterday}]
            return []

        with (
            patch.object(sources, "_bing_search_sync", side_effect=fake_bing),
            patch.object(sources, "_http_get_text", side_effect=fake_http),
        ):
            result = asyncio.run(sources.find_tencent_article(cfg, now))
        self.assertIsNotNone(result)
        self.assertEqual(result["date"], DAY_19)
        self.assertEqual(result["url"], good_today)
        self.assertEqual(author_calls, [cfg.TENCENT_AUTHOR_URL])

    def test_valid_bing_today_hit_does_not_probe_author(self) -> None:
        now = datetime(2026, 12, 19, 11, 30, tzinfo=sources.TZ)
        cfg = SimpleNamespace(
            TENCENT_QUERY="腾讯研究院AI速递",
            TENCENT_LOOKBACK_DAYS=2,
            TENCENT_AUTHOR_URL="https://www.x-techcon.com/author/322.html",
            FETCH_TIMEOUT=5,
        )
        good_today = "https://www.x-techcon.com/article/219001.html"
        author_calls: list[str] = []

        def fake_http(url: str, timeout: int = 20) -> str:
            if url == cfg.TENCENT_AUTHOR_URL:
                author_calls.append(url)
                return ""
            return "腾讯研究院AI速递\n" + ("正文内容" * 100)

        with (
            patch.object(
                sources, "_bing_search_sync",
                return_value=[{"title": f"腾讯研究院AI速递 {DAY_19}", "url": good_today}],
            ),
            patch.object(sources, "_http_get_text", side_effect=fake_http),
        ):
            result = asyncio.run(sources.find_tencent_article(cfg, now))
        self.assertIsNotNone(result)
        self.assertEqual(result["url"], good_today)
        self.assertEqual(author_calls, [])


if __name__ == "__main__":
    unittest.main()
