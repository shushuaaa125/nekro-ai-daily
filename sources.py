"""官方信源与腾讯研究院对照文章的抓取/解析。

只使用标准库，便于在 NA 容器里直接运行。网络请求通过 asyncio.to_thread 执行。
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from threading import Lock
from time import monotonic, time
import gzip
import html as html_lib
import json
import random
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from http.client import IncompleteRead, RemoteDisconnected
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple
from xml.etree import ElementTree as ET

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
)
TZ = timezone(timedelta(hours=8))


def clean_text(s: Any) -> str:
    s = str(s or "")
    s = re.sub(r"<script\b.*?</script>", " ", s, flags=re.I | re.S)
    s = re.sub(r"<style\b.*?</style>", " ", s, flags=re.I | re.S)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</p\s*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def _http_get_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        enc = resp.headers.get("Content-Encoding", "") or ""
        if "gzip" in enc.lower():
            raw = gzip.decompress(raw)
        # Some Chinese sites declare gb18030/k. Try UTF-8 then gb18030.
        charset = resp.headers.get_content_charset() or ""
        for cs in (charset, "utf-8", "gb18030"):
            if not cs:
                continue
            try:
                return raw.decode(cs)
            except Exception:
                continue
        return raw.decode("utf-8", "replace")


def _parse_dt(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        pass
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=TZ)
        except Exception:
            continue
    return None


def _inside_window(
    dt: Optional[datetime],
    now: datetime,
    hours: int,
    since: Optional[datetime] = None,
    date_only: bool = False,
) -> bool:
    if dt is None:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if since is not None:
        if date_only:
            # Date-only sources are treated by calendar day. Seen/dedupe prevents
            # replaying an item that was already reported on the same day.
            return since.astimezone(TZ).date() <= dt.astimezone(TZ).date() <= now.astimezone(TZ).date()
        return dt >= since and dt <= now + timedelta(hours=2)
    return dt >= now - timedelta(hours=hours) and dt <= now + timedelta(hours=2)


# ---------------------------------------------------------------- RSS


def _parse_rss(xml_text: str, source_id: str, source_name: str, vendor: str) -> List[Dict[str, Any]]:
    root = ET.fromstring(xml_text)
    items = []
    for el in root.iter():
        tag = str(el.tag).split("}")[-1].lower()
        if tag not in ("item", "entry"):
            continue
        values: Dict[str, str] = {}
        for child in list(el):
            ctag = str(child.tag).split("}")[-1].lower()
            if ctag in ("link",):
                href = child.attrib.get("href")
                if href:
                    values[ctag] = href
                elif child.text:
                    values[ctag] = child.text.strip()
            elif ctag in ("title", "description", "summary", "pubdate", "published", "updated", "content"):
                if ctag not in values and child.text:
                    values[ctag] = child.text.strip()
        title = clean_text(values.get("title", ""))
        link = (values.get("link") or "").strip()
        if not title or not link:
            continue
        dt = _parse_dt(values.get("pubdate") or values.get("published") or values.get("updated"))
        desc = clean_text(values.get("description") or values.get("summary") or values.get("content") or "")
        items.append(
            {
                "source_id": source_id,
                "source_name": source_name,
                "vendor_hint": vendor,
                "title": title,
                "url": link,
                "published": dt.isoformat() if dt else "",
                "summary": desc[:1200],
                "platform": "",
            }
        )
    return items


def _fetch_rss(source: Dict[str, Any], now: datetime, cfg: Any, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
    xml_text = _http_get_text(source["url"], timeout=cfg.FETCH_TIMEOUT)
    items = _parse_rss(xml_text, source["id"], source["name"], source.get("vendor", ""))
    if not items or not any(it.get('published') for it in items):
        raise ValueError('RSS 缺少可用条目或发布日期')
    if source['id'] == 'meta':
        items = [x for x in items if x['url'].startswith('https://about.fb.com/news/') and
                 re.search(r'\b(?:AI|Llama|Muse|models?|agents?|reasoning)\b', x['title']+' '+x['summary'], re.I)]
    return [it for it in items if _inside_window(_parse_dt(it.get("published")), now, cfg.LOOKBACK_HOURS, since)]


# ---------------------------------------------------------------- Anthropic HTML


def _parse_anthropic(html_text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    # News index list rows carry title link, description and <time> together.
    rows = re.split(r'<li[^>]*class="[^"]*bxgyUW_row[^"]*"[^>]*>', html_text, flags=re.I)
    for block in rows[1:]:
        m = re.search(
            r'<a[^>]+class="[^"]*bxgyUW_title-link[^"]*"[^>]+href="([^"]+)"[^>]*>.*?<h3[^>]*>(.*?)</h3>',
            block,
            re.I | re.S,
        )
        if not m:
            continue
        href = html_lib.unescape(m.group(1)).strip()
        title = clean_text(m.group(2))
        date_m = re.search(r"<time[^>]*>([^<]+)</time>", block, re.I)
        date_text = date_m.group(1).strip() if date_m else ""
        desc_m = re.search(
            r'<div[^>]*class="[^"]*bxgyUW_description[^"]*"[^>]*>.*?<p[^>]*>(.*?)</p>',
            block,
            re.I | re.S,
        )
        if href.startswith("http"):
            url = href
        else:
            url = urllib.parse.urljoin("https://www.anthropic.com", href)
        try:
            dt = datetime.strptime(date_text, "%b %d, %Y").replace(tzinfo=timezone.utc)
        except Exception:
            dt = None
        out.append(
            {
                "source_id": "anthropic",
                "source_name": "Anthropic News",
                "vendor_hint": "Anthropic",
                "title": title,
                "url": url,
                "published": dt.isoformat() if dt else "",
                "summary": clean_text(desc_m.group(1))[:1200] if desc_m else "",
                "platform": "",
            }
        )
    return out


def _fetch_anthropic(source: Dict[str, Any], now: datetime, cfg: Any, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
    html_text = _http_get_text(source["url"], timeout=cfg.FETCH_TIMEOUT)
    return [it for it in _parse_anthropic(html_text) if _inside_window(_parse_dt(it.get("published")), now, cfg.LOOKBACK_HOURS, since, True)]


# ---------------------------------------------------------------- More vendor blogs


def _meta_map(html_text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for tag in re.findall(r"<meta\b[^>]*>", html_text, re.I | re.S):
        nm = re.search(r'(?:name|property)=["\']([^"\']+)["\']', tag, re.I)
        ct = re.search(r'content=["\'](.*?)["\']', tag, re.I | re.S)
        if nm and ct:
            out.setdefault(nm.group(1).lower(), html_lib.unescape(ct.group(1)).strip())
    return out


def _parse_kimi_list(html_text: str) -> List[Dict[str, Any]]:
    """Kimi's /blog page embeds article cards as escaped RSC JSON."""
    out: List[Dict[str, Any]] = []
    seen = set()
    pat = re.compile(
        r'\\?"href\\?":\\?"(/en/blog/[^"\\]+)\\?",(?:(?!\\?"href\\?").){0,400}?\\?"date\\?":\\?"(\d{4}-\d{2}-\d{2})',
        re.S,
    )
    for m in pat.finditer(html_text):
        href, date_text = m.group(1), m.group(2)
        if href in seen:
            continue
        pre = html_text[max(0, m.start() - 1800):m.start()]
        titles = list(re.finditer(r'\\?"title\\?":\\?"([^"\\]{1,180})\\?"', pre))
        if not titles:
            continue
        title = html_lib.unescape(titles[-1].group(1)).strip()
        seen.add(href)
        out.append(
            {
                "source_id": "kimi",
                "source_name": "Kimi 研究博客",
                "vendor_hint": "月之暗面 Kimi",
                "title": title,
                "url": "https://www.kimi.com" + href,
                "published": date_text + "T00:00:00+08:00",
                "summary": "",
                "platform": "Kimi 官方博客",
            }
        )
    return out


def _fetch_kimi(source: Dict[str, Any], now: datetime, cfg: Any, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
    html_text = _http_get_text(source["url"], timeout=cfg.FETCH_TIMEOUT)
    items = _parse_kimi_list(html_text)
    selected = [it for it in items if _inside_window(_parse_dt(it.get("published")), now, cfg.LOOKBACK_HOURS, since, True)]
    for it in selected:
        try:
            article = _http_get_text(it["url"], timeout=cfg.FETCH_TIMEOUT)
            meta = _meta_map(article)
            summary = meta.get("description") or meta.get("og:description") or ""
            if summary:
                it["summary"] = clean_text(summary)[:1500]
        except Exception:
            pass
    return selected


def _parse_minimax_page(url: str, html_text: str, published: str) -> Optional[Dict[str, Any]]:
    meta = _meta_map(html_text)
    title = meta.get("og:title") or meta.get("twitter:title") or ""
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.I | re.S)
        title = clean_text(m.group(1)) if m else ""
    title = title.split(" | ")[0].strip()
    title = re.sub(r"\s+-\s+MiniMax Research\s*$", "", title).strip()
    if not title:
        return None
    summary = clean_text(meta.get("og:description") or meta.get("description") or "")
    # sitemap 的 lastmod 是“站点最后修改时间”，MiniMax 的旧文章会被站点
    # 改版/迁移整体刷新为今天；不能把它当发布时间。优先读文章页 JSON-LD 的
    # datePublished（转义/未转义两种内嵌形式），其次读可见的 <time>。
    actual_published = ""
    for pattern in (
        r'"datePublished"\s*:\s*"([^"]+)"',
        r'\\"datePublished\\"\s*:\s*\\"([^\\"]+)\\"',
        r'''<time\b[^>]*\bdatetime\s*=\s*["']([^"']+)["']''',
        r'<time[^>]*>\s*(\d{4}-\d{2}-\d{2})\s*</time>',
    ):
        match = re.search(pattern, html_text, re.I)
        if match:
            parsed = _parse_dt(match.group(1))
            if parsed is not None:
                actual_published = parsed.isoformat()
                break
    if not actual_published:
        # 没有可核验的发布时间就不发，绝不能用 lastmod 冒充 newly published。
        return None
    return {
        "source_id": "minimax",
        "source_name": "MiniMax 官方研究/新闻",
        "vendor_hint": "MiniMax",
        "title": title,
        "url": url,
        "published": actual_published,
        "summary": summary[:1800],
        "platform": "MiniMax 官方",
    }


_MINIMAX_BATCH = 12
_MINIMAX_LIMIT = 36
_MINIMAX_CACHE = OrderedDict()
_MINIMAX_VISITS = OrderedDict()
_MINIMAX_LOCK = Lock()
_MINIMAX_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix='mini-news')


def _fetch_minimax(source: Dict[str, Any], now: datetime, cfg: Any, since: Optional[datetime] = None,
                   failures: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    deadline = monotonic() + min(45, max(5, cfg.FETCH_TIMEOUT * 3))
    xml_text = _http_get_text(source["url"], timeout=cfg.FETCH_TIMEOUT)
    root = ET.fromstring(xml_text)
    def warn(reason):
        marker = 'minimax:' + reason
        if failures is not None and marker not in failures:
            failures.append(marker)

    origin = urllib.parse.urlsplit(source['url']).netloc.lower()
    rows = {}
    if root.tag.split('}')[-1].lower() == 'sitemapindex':
        children = list(dict.fromkeys((el.text or '').strip() for el in root.iter()
                                      if el.tag.split('}')[-1].lower() == 'loc'))
        if len(children) > 4 or not children:
            warn('子站点地图未覆盖')
        for child in children[:4]:
            remaining = deadline - monotonic()
            if remaining <= 0:
                warn('超时')
                break
            if not child.startswith('https://' + origin + '/') or re.search(r'[\s\\]', child):
                warn('链接')
                continue
            try:
                sub = ET.fromstring(_http_get_text(child, timeout=min(cfg.FETCH_TIMEOUT, remaining)))
                if sub.tag.split('}')[-1].lower() != 'urlset':
                    warn('子站点地图未覆盖')
                    continue
                root.append(sub)
            except Exception:
                warn('子站点地图未覆盖')
    elif root.tag.split('}')[-1].lower() != 'urlset':
        warn('解析')
    for el in root.iter():
        if str(el.tag).split("}")[-1].lower() != "url":
            continue
        loc = ""
        lastmod = ""
        for ch in list(el):
            tag = str(ch.tag).split("}")[-1].lower()
            if tag == "loc" and ch.text:
                loc = ch.text.strip()
            elif tag == "lastmod" and ch.text:
                lastmod = ch.text.strip()
        if not loc or ("/blog/" not in loc and "/news/" not in loc):
            continue
        try:
            parts = urllib.parse.urlsplit(loc)
        except ValueError:
            warn('链接')
            continue
        if (parts.scheme != 'https' or parts.netloc.lower() != origin or parts.username is not None
                or re.search(r'[\s\\]', loc) or not re.search(r'/(blog|news)/[^/]', parts.path)):
            warn('链接')
            continue
        changed = _parse_dt(lastmod)
        if changed and not _inside_window(changed, now, cfg.LOOKBACK_HOURS, since, len(lastmod) == 10):
            continue
        # No lastmod is not proof of age: verify the article rather than silently drop it.
        loc = parts._replace(fragment='', query='', path=parts.path.rstrip('/')).geturl()
        rank = changed.timestamp() if changed else 0
        if loc not in rows or rows[loc][0] < rank:
            rows[loc] = (rank, lastmod)

    found, pending = {}, []
    ordered = sorted(rows, key=lambda url: rows[url][0], reverse=True)
    with _MINIMAX_LOCK:
        for loc in ordered:
            key = (loc, rows[loc][1])
            cached = _MINIMAX_CACHE.get(key)
            if cached and monotonic() - cached[0] < 1800:
                found[loc] = dict(cached[1])
            else:
                pending.append(key)
        # A broken first batch must not permanently starve the unseen tail.
        pending.sort(key=lambda key: _MINIMAX_VISITS.get(key, 0))

    def fetch(key):
        loc, lastmod = key
        try:
            remaining = deadline - monotonic()
            if remaining <= 0:
                return key, None, '超时'
            page = _http_get_text(loc, timeout=min(cfg.FETCH_TIMEOUT, remaining))
            it = _parse_minimax_page(loc, page, lastmod)
            return key, it, '解析'
        except Exception:
            return key, None, '正文'

    # Cache successfully parsed pages (including old articles), never failures.
    # On the next overlapping scan the budget goes to the unvisited tail.
    if len(pending) > _MINIMAX_LIMIT:
        warn('截断')
    for start in range(0, min(len(pending), _MINIMAX_LIMIT), _MINIMAX_BATCH):
        batch = pending[start:min(start + _MINIMAX_BATCH, _MINIMAX_LIMIT)]
        with _MINIMAX_LOCK:
            for key in batch:
                _MINIMAX_VISITS[key] = monotonic()
                _MINIMAX_VISITS.move_to_end(key)
                if len(_MINIMAX_VISITS) > 512:
                    _MINIMAX_VISITS.popitem(last=False)
        futures = [_MINIMAX_POOL.submit(fetch, key) for key in batch]
        done, late = wait(futures, timeout=max(0, deadline - monotonic()))
        for future in done:
            key, item, reason = future.result()
            if not item:
                warn(reason)
                continue
            found[key[0]] = item
            with _MINIMAX_LOCK:
                _MINIMAX_CACHE[key] = (monotonic(), dict(item))
                _MINIMAX_CACHE.move_to_end(key)
                if len(_MINIMAX_CACHE) > 512:
                    _MINIMAX_CACHE.popitem(last=False)
        if late:
            for future in late:
                future.cancel()
            warn('超时')
            break
    return [found[url] for url in ordered if url in found and
            _inside_window(_parse_dt(found[url]['published']), now, cfg.LOOKBACK_HOURS, since)]


_SEED_CACHE: Dict[Tuple[str, str], Dict[str, Any]] = {}


def _parse_seed_article(url: str, html_text: str) -> Optional[Dict[str, Any]]:
    meta = _meta_map(html_text)
    title = clean_text(meta.get("description") or "")
    if not title:
        m = re.search(r"<h1[^>]*>(.*?)</h1>", html_text, re.I | re.S)
        title = clean_text(m.group(1)) if m else ""
    dm = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", html_text)
    if not title or not dm:
        return None
    date_text = f"{int(dm.group(1)):04d}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}"
    # Plain-text body after the title; enough for the LLM to judge what shipped.
    body = re.sub(r"<script\b.*?</script>|<style\b.*?</style>", " ", html_text, flags=re.I | re.S)
    plain = clean_text(body)
    idx = plain.find(title)
    summary = plain[idx + len(title): idx + len(title) + 2200] if idx >= 0 else plain[:1500]
    return {
        "source_id": "seed",
        "source_name": "字节跳动 Seed 官方博客",
        "vendor_hint": "字节跳动 Seed",
        "title": title,
        "url": url,
        "published": date_text + "T00:00:00+08:00",
        "summary": clean_text(summary)[:1800],
        "platform": "Seed 官方博客",
    }


def _fetch_seed(source: Dict[str, Any], now: datetime, cfg: Any, since: Optional[datetime] = None,
                failures: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    xml_text = _http_get_text(source["url"], timeout=cfg.FETCH_TIMEOUT)
    root = ET.fromstring(xml_text)
    rows: List[Tuple[str, str]] = []
    for el in root.iter():
        if str(el.tag).split("}")[-1].lower() != "url":
            continue
        loc, lastmod = "", ""
        for ch in list(el):
            tag = str(ch.tag).split("}")[-1].lower()
            if tag == "loc" and ch.text:
                loc = ch.text.strip()
            elif tag == "lastmod" and ch.text:
                lastmod = ch.text.strip()
        if loc and "/blog/" in loc and lastmod:
            rows.append((lastmod, loc))
    rows.sort(reverse=True)
    out: List[Dict[str, Any]] = []
    # Seeded sitemap lastmod was reset by a site migration (all 2026-12-16),
    # so fetch the newest changed URLs and use the real Chinese date from the article.
    for lastmod, loc in rows[:18]:
        rec = _SEED_CACHE.get((loc, lastmod))
        if rec is None:
            try:
                page = _http_get_text(loc, timeout=cfg.FETCH_TIMEOUT)
                rec = _parse_seed_article(loc, page)
            except Exception:
                rec = None
            if rec:
                _SEED_CACHE[(loc, lastmod)] = rec
            elif failures is not None:
                failures.append('seed:正文或解析')
        if rec and _inside_window(_parse_dt(rec.get("published")), now, cfg.LOOKBACK_HOURS, since, True):
            out.append(dict(rec))
    return out


def _parse_ernie_list(html_text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen = set()
    for m in re.finditer(
        r'<a[^>]+href="(/(?:research/posts|release)/[^"]+)"[^>]*>(.*?)</a>',
        html_text,
        re.I | re.S,
    ):
        href, block = html_lib.unescape(m.group(1)), m.group(2)
        tm = re.search(r'<time[^>]+datetime="(\d{4}-\d{2}-\d{2})"', block, re.I)
        hm = re.search(r"<h[23][^>]*>(.*?)</h[23]>", block, re.I | re.S)
        if not tm or not hm or href in seen:
            continue
        title = clean_text(hm.group(1))
        if not title:
            continue
        data_m = re.search(r'data-text="([^"]*)"', m.group(0), re.I)
        desc_m = re.search(r'<p[^>]+class="[^"]*description[^"]*"[^>]*>(.*?)</p>', block, re.I | re.S)
        summary = clean_text(data_m.group(1)) if data_m else (clean_text(desc_m.group(1)) if desc_m else "")
        if not summary:
            summary = clean_text(block) if len(clean_text(block)) > len(title) + 10 else title
        seen.add(href)
        out.append(
            {
                "source_id": "ernie",
                "source_name": "百度 ERNIE Research 官方",
                "vendor_hint": "百度 · 文心",
                "title": title,
                "url": "https://ernie.baidu.com" + href,
                "published": tm.group(1) + "T00:00:00+08:00",
                "summary": summary[:1800],
                "platform": "ERNIE 官方博客",
            }
        )
    return out


def _fetch_ernie(source: Dict[str, Any], now: datetime, cfg: Any, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
    html_text = _http_get_text(source["url"], timeout=cfg.FETCH_TIMEOUT)
    items = _parse_ernie_list(html_text)
    return [it for it in items if _inside_window(_parse_dt(it.get("published")), now, cfg.LOOKBACK_HOURS, since, True)]


# ---------------------------------------------------------------- Markdown / structured pages


def _strip_md(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"[*_`>#]", " ", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    return clean_text(s)


def _parse_deepseek_md(text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    base_url = "https://api-docs.deepseek.com/zh-cn/updates/"
    # update sections have "## 时间: 2026-12-14" headings
    sections = re.split(r"(?m)^##\s*时间\s*[:：]\s*(\d{4}-\d{2}-\d{2})\s*$", text)
    # sections: prefix, date, body, date, body ...
    for i in range(1, len(sections) - 1, 2):
        date_text, body = sections[i], sections[i + 1]
        parts = re.split(r"(?m)^###\s+(.+?)\s*$", body)
        if len(parts) >= 3:
            for j in range(1, len(parts) - 1, 2):
                title = _strip_md(parts[j]).strip()
                detail = _strip_md(parts[j + 1])
                if title:
                    out.append(
                        {
                            "source_id": "deepseek",
                            "source_name": "DeepSeek 官方更新日志",
                            "vendor_hint": "DeepSeek",
                            "title": title,
                            "url": base_url,
                            "published": date_text + "T00:00:00+08:00",
                            "summary": detail[:2500],
                            "platform": "DeepSeek 官方",
                        }
                    )
        else:
            detail = _strip_md(body)
            if detail:
                out.append(
                    {
                        "source_id": "deepseek",
                        "source_name": "DeepSeek 官方更新日志",
                        "vendor_hint": "DeepSeek",
                        "title": f"DeepSeek 更新（{date_text}）",
                        "url": base_url,
                        "published": date_text + "T00:00:00+08:00",
                        "summary": detail[:2500],
                        "platform": "DeepSeek 官方",
                    }
                )
    return out


def _guess_vendor(model_name: str) -> str:
    low = (model_name or "").lower()
    candidates = [
        ("deepseek", "DeepSeek"),
        ("qwen", "阿里 · 千问"),
        ("wan", "阿里 · 通义万相"),
        ("ling", "蚂蚁 · Ling"),
        ("kimi", "月之暗面 Kimi"),
        ("moonshot", "月之暗面 Kimi"),
        ("doubao", "字节 · 豆包"),
        ("seed", "字节 · Seed"),
        ("pixverse", "PixVerse"),
        ("minimax", "MiniMax"),
        ("zhipu", "智谱"),
        ("glm", "智谱"),
        ("ernie", "百度 · 文心"),
        ("hunyuan", "腾讯 · 混元"),
        ("llama", "Meta"),
        ("mistral", "Mistral"),
        ("gpt", "OpenAI"),
        ("claude", "Anthropic"),
        ("gemini", "Google"),
        ("imagen", "Google"),
        ("veo", "Google"),
    ]
    for key, name in candidates:
        if key in low:
            return name
    return ""


def _parse_aliyun_md(text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    base_url = "https://help.aliyun.com/zh/model-studio/newly-released-models"
    # Each entry is <div class="rkb-update" id="..."> ... </div> (nested divs make
    # generic HTML parsing hard; split on known record markers instead).
    parts = re.split(r'<div\s+(?:class|className)="rkb-update"\s+id="([^"]+)"\s*>', text)
    for i in range(1, len(parts) - 1, 2):
        anchor, body = parts[i], parts[i + 1]
        date_m = re.search(r"###\s*(\d{4}-\d{2}-\d{2})", body)
        if not date_m:
            continue
        date_text = date_m.group(1)
        for chunk in re.split(r"<hr\s*/?>", body):
            model_m = re.search(r"####\s+([^\n<]+)", chunk)
            if not model_m:
                continue
            model = _strip_md(model_m.group(1)).strip()
            paragraphs = re.findall(r"<p[^>]*>(.*?)</p>", chunk, re.I | re.S)
            summary = _strip_md(" ".join(paragraphs)) if paragraphs else _strip_md(chunk)
            tags = re.findall(r'<span[^>]*(?:class|className)="[^"]*rkb-update-tag[^"]*"[^>]*>(.*?)</span>', chunk, re.I | re.S)
            tags = [_strip_md(t) for t in tags if _strip_md(t)]
            vendor = _guess_vendor(model) or "阿里云百炼"
            out.append(
                {
                    "source_id": "aliyun",
                    "source_name": "阿里云百炼 · 模型上架与更新",
                    "vendor_hint": vendor,
                    "title": model,
                    "url": base_url + "#" + anchor,
                    "published": date_text + "T00:00:00+08:00",
                    "summary": summary[:2200],
                    "platform": "阿里云百炼",
                    "tags": tags,
                }
            )
    return out


def _parse_zhipu_docs(text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    base_url = "https://docs.bigmodel.cn/cn/update/new-releases"
    parts = re.split(r"(?m)^\*\*(\d{4}-\d{2}-\d{2})\*\*\s*$", text)
    for i in range(1, len(parts) - 1, 2):
        date_text, block = parts[i], parts[i + 1].strip()
        lines = block.splitlines()
        while lines and not lines[0].strip():
            lines.pop(0)
        if not lines:
            continue
        title = _strip_md(lines[0]).strip()
        title = re.sub(r"^[^\w\u4e00-\u9fff]+", "", title).strip()
        detail = _strip_md("\n".join(lines[1:]))
        if not title:
            continue
        out.append(
            {
                "source_id": "zhipu",
                "source_name": "智谱AI开放文档 · 模型与产品发布记录",
                "vendor_hint": "智谱",
                "title": title,
                "url": base_url,
                "published": date_text + "T00:00:00+08:00",
                "summary": detail[:2200],
                "platform": "智谱AI开放文档",
            }
        )
    return out


def _dedupe_entries(items: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    out: List[Dict[str, Any]] = []
    for it in items:
        key = (
            str(it.get("source_id") or ""),
            re.sub(r"[\s\-_/]+", "", str(it.get("title", "")).lower())[:160],
            str(it.get("published", ""))[:10],
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


async def _fetch_md_source(source: Dict[str, Any], now: datetime, cfg: Any, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
    text = await asyncio.to_thread(_http_get_text, source["url"], cfg.FETCH_TIMEOUT)
    if source["id"] == "deepseek":
        items = _parse_deepseek_md(text)
    elif source["id"] == "aliyun":
        items = _parse_aliyun_md(text)
    elif source["id"] == "zhipu":
        items = _parse_zhipu_docs(text)
    else:
        items = []
    return [it for it in items if _inside_window(_parse_dt(it.get("published")), now, cfg.LOOKBACK_HOURS, since, True)]


# ---------------------------------------------------------------- Orchestration


OFFICIAL_SOURCES: List[Dict[str, Any]] = [
    {"id": "meta", "kind": "rss", "name": "Meta Newsroom", "vendor": "Meta", "url": "https://about.fb.com/news/feed/"},
    {"id": "openai", "kind": "rss", "name": "OpenAI News", "vendor": "OpenAI", "url": "https://openai.com/news/rss.xml"},
    {"id": "deepmind", "kind": "rss", "name": "Google DeepMind Blog", "vendor": "Google DeepMind", "url": "https://deepmind.google/blog/rss.xml"},
    {"id": "anthropic", "kind": "anthropic", "name": "Anthropic News", "vendor": "Anthropic", "url": "https://www.anthropic.com/news"},
    {"id": "deepseek", "kind": "md", "name": "DeepSeek 官方更新日志", "vendor": "DeepSeek", "url": "https://api-docs.deepseek.com/zh-cn/updates.md"},
    {"id": "aliyun", "kind": "md", "name": "阿里云百炼 · 模型上架与更新", "vendor": "阿里云百炼 / 各模型厂商", "url": "https://help.aliyun.com/zh/model-studio/newly-released-models.md"},
    {"id": "msr", "kind": "rss", "name": "Microsoft Research Blog", "vendor": "Microsoft Research", "url": "https://www.microsoft.com/en-us/research/feed/"},
    {"id": "kimi", "kind": "kimi", "name": "Kimi 研究博客", "vendor": "月之暗面 Kimi", "url": "https://www.kimi.com/blog"},
    {"id": "minimax", "kind": "minimax", "name": "MiniMax 官方研究/新闻", "vendor": "MiniMax", "url": "https://www.minimaxi.com/sitemap.xml"},
    {"id": "zhipu", "kind": "md", "name": "智谱AI开放文档 · 模型与产品发布记录", "vendor": "智谱", "url": "https://docs.bigmodel.cn/cn/update/new-releases.md"},
    {"id": "seed", "kind": "seed", "name": "字节跳动 Seed 官方博客", "vendor": "字节跳动 Seed", "url": "https://seed.bytedance.com/sitemap.xml"},
    {"id": "ernie", "kind": "ernie", "name": "百度 ERNIE Research 官方", "vendor": "百度 · 文心", "url": "https://ernie.baidu.com/research"},
]


def _rank_entries(items: List[Dict[str, Any]], max_n: int) -> List[Dict[str, Any]]:
    # Prefer items that look like model releases; then newest; still keep non-model
    # official items so the model can decide, but limited.
    kw = re.compile(
        r"model|release|launch|introduc|unveil|preview|update|upgrade|benchmark|agent|reasoning|"
        r"multimodal|image|video|audio|voice|code|coding|开源|发布|模型|升级|更新|推理|多模态|视频|图像|语音|智能体|基准",
        re.I,
    )
    def score(it: Dict[str, Any]) -> Tuple[int, float]:
        txt = (it.get("title", "") + " " + it.get("summary", "")).lower()
        return (1 if kw.search(txt) else 0, _parse_dt(it.get("published")) and _parse_dt(it.get("published")).timestamp() or 0)
    return sorted(items, key=score, reverse=True)[:max_n]


def _source_error(exc):
    """Only fixed labels leave the fetcher. Do not log transport exception text."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 429:
            return 'HTTP限流', True
        if exc.code in (404, 410):
            return 'HTTP地址失效', False
        if exc.code == 408:
            return '请求超时', True
        if 500 <= exc.code < 600:
            return 'HTTP服务异常', exc.code in (500, 502, 503, 504, 524)
        return 'HTTP请求异常', False
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, ssl.SSLCertVerificationError):
        return 'TLS证书验证失败', False
    if isinstance(reason, ssl.SSLEOFError) or 'EOF occurred in violation of protocol' in str(reason):
        return 'TLS连接中断', True
    if isinstance(reason, ssl.SSLError):
        return 'TLS异常', False
    if isinstance(reason, socket.gaierror):
        return 'DNS解析失败', True
    if isinstance(reason, TimeoutError):
        return '请求超时', True
    if isinstance(reason, (ConnectionResetError, RemoteDisconnected, IncompleteRead, BrokenPipeError)):
        return '连接重置', True
    if isinstance(reason, (ValueError, ET.ParseError, gzip.BadGzipFile)):
        return '解析失败', False
    if isinstance(exc, urllib.error.URLError) or isinstance(reason, ConnectionError):
        return '网络异常', True
    return '采集异常', False


def _retry_after(exc):
    if not isinstance(exc, urllib.error.HTTPError) or exc.code not in (429, 503):
        return 0
    value = str((exc.headers or {}).get('Retry-After', '')).strip()
    try:
        if value.isascii() and value.isdigit():
            return min(int(value), 253_402_300_799)
        when = parsedate_to_datetime(value)
        return max(0, (when - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, OverflowError, TypeError):
        return 0


_SOURCE_COOLDOWNS = {}
_SOURCE_GATE = None


async def _fetch_one(source, now, cfg, since, issues):
    kind = source['kind']
    if kind == 'md':
        return await _fetch_md_source(source, now, cfg, since)
    if kind == 'minimax':
        local = []
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(_fetch_minimax, source, now, cfg, since, local),
                timeout=min(45, max(5, cfg.FETCH_TIMEOUT * 3)) + 1,
            )
        except TimeoutError:
            issues.append('minimax:超时')
            return []
        issues.extend(local)
        return result
    if kind == 'seed':
        return await asyncio.to_thread(_fetch_seed, source, now, cfg, since, issues)
    fetch = {'rss': _fetch_rss, 'anthropic': _fetch_anthropic, 'kimi': _fetch_kimi, 'ernie': _fetch_ernie}[kind]
    return await asyncio.to_thread(fetch, source, now, cfg, since)


async def _scan_one(source, now, cfg, since, gate):
    name = source['id']
    active_seconds = 0.0
    attempts = 0
    got = []
    while True:
        issues = []
        try:
            async with gate:
                deadline, error = _SOURCE_COOLDOWNS.get(name, (0, ''))
                if deadline > time():
                    issues.append(name + ':' + error)
                    break
                _SOURCE_COOLDOWNS.pop(name, None)
                attempts += 1
                started = monotonic()
                try:
                    got = await _fetch_one(source, now, cfg, since, issues)
                finally:
                    active_seconds += monotonic() - started
            error = ('请求超时' if 'minimax:超时' in issues else '采集不完整') if issues else ''
            break
        except Exception as exc:
            error, retry = _source_error(exc)
            delay = _retry_after(exc)
            if delay:
                _SOURCE_COOLDOWNS[name] = (time() + delay, error)
        if not retry or attempts >= 3 or delay > 15:
            issues = [name + ':' + error]
            break
        # Let other sources run during backoff. Long Retry-After defers to a later scan.
        await asyncio.sleep(max(delay, random.uniform(3, 5) if attempts == 1 else random.uniform(10, 15)))
    sample = dict(id=name, ok=not issues, error=error, attempts=attempts,
                  ms=round(1000 * active_seconds))
    if name in _SOURCE_COOLDOWNS:
        sample['retry_at'] = _SOURCE_COOLDOWNS[name][0]
    return got, issues, sample


async def collect_official(cfg: Any, now: Optional[datetime] = None, since: Optional[datetime] = None,
                           *, failed_sources: Optional[List[str]] = None,
                           source_starts: Optional[Dict[str, datetime]] = None) -> List[Dict[str, Any]]:
    now = now or datetime.now(TZ)
    results: List[Dict[str, Any]] = []
    global _SOURCE_GATE
    try:
        from .source_stats import cooldowns
        for name, until in cooldowns().items():
            if until > _SOURCE_COOLDOWNS.get(name, (0, ''))[0]:
                _SOURCE_COOLDOWNS[name] = (until, 'HTTP限流')
    except Exception:
        pass
    loop = asyncio.get_running_loop()
    if _SOURCE_GATE is None or _SOURCE_GATE[0] is not loop:
        _SOURCE_GATE = (loop, asyncio.Semaphore(3))
    scans = await asyncio.gather(*(_scan_one(source, now, cfg,
        (source_starts or {}).get(source['id'], since), _SOURCE_GATE[1]) for source in OFFICIAL_SOURCES))
    for got, issues, sample in scans:
        if failed_sources is not None:
            failed_sources.extend(issues)
        results.extend(got)
    try:
        from .source_stats import record
        samples = [sample for _, _, sample in scans if sample['attempts']]
        if samples:
            record(samples)
    except Exception:
        pass  # Optional telemetry must not invalidate collected evidence.
    try:
        from .plugin import plugin
        for _, issues, sample in scans:
            if issues and sample['attempts']:
                plugin.logger.warning(f"[ai_daily] 官方源 {sample['id']} 抓取失败：{sample['error']}，尝试 {sample['attempts']} 次")
    except Exception:
        pass
    results = _dedupe_entries(results)
    # Alerts buffer before limiting model input. The daily cap must not drop events.
    if failed_sources is None:
        results = _rank_entries(results, cfg.MAX_OFFICIAL_ENTRIES)
    else:
        failed_sources[:] = list(dict.fromkeys(failed_sources))
    # stable IDs for model refs
    for i, it in enumerate(results, 1):
        it["ref"] = f"O{i}"
    return results


# ---------------------------------------------------------------- Bing / Tencent Research Institute


def _bing_search_sync(query: str, timeout: int) -> List[Dict[str, str]]:
    url = "https://www.bing.com/search?" + urllib.parse.urlencode({"q": query, "setlang": "zh-Hans"})
    page = _http_get_text(url, timeout=timeout)
    out: List[Dict[str, str]] = []
    # Bing commonly wraps organic results in <li class="b_algo">...</li>.
    blocks = re.findall(r'<li[^>]+class="[^"]*\bb_algo\b[^"]*"[^>]*>(.*?)</li>', page, re.I | re.S)
    if not blocks:
        blocks = re.findall(r'<li[^>]*class="[^"]*b_algo[^"]*"[^>]*>(.*?)</li>', page, re.I | re.S)
    for block in blocks:
        m = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.I | re.S)
        if not m:
            continue
        link = html_lib.unescape(m.group(1)).strip()
        title = clean_text(m.group(2))
        if not link or not title:
            continue
        out.append({"title": title, "url": link})
    # Fallback for Bing layouts without b_algo wrappers.
    if not out:
        for m in re.finditer(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, re.I | re.S):
            link = html_lib.unescape(m.group(1)).strip()
            title = clean_text(m.group(2))
            if link.startswith("http"):
                out.append({"title": title, "url": link})
    seen = set()
    uniq = []
    for row in out:
        if row["url"] in seen:
            continue
        seen.add(row["url"])
        uniq.append(row)
    return uniq


def _extract_article_text(html_text: str, url: str) -> str:
    low = url.lower()
    body = html_text
    if "x-techcon.com" in low:
        m = re.search(r'<div\s+class="article-content"[^>]*>', body, re.I)
        if m:
            tail = body[m.end():]
            end = re.search(r'<div[^>]+id="gradient"', tail, re.I)
            if end:
                tail = tail[:end.start()]
            body = tail
    elif "mp.weixin.qq.com" in low:
        m = re.search(r'<div[^>]+id="js_content"[^>]*>', body, re.I)
        if m:
            body = body[m.end():]
    elif "sohu.com" in low:
        for pat in (r'<article[^>]*>', r'<div[^>]+id="mp-editor"[^>]*>'):
            m = re.search(pat, body, re.I)
            if m:
                body = body[m.end():]
                break
    text = clean_text(body)
    # Keep meaningful Chinese paragraphs; strip common page furniture/url noise.
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if len(line) <= 2 and not re.search(r"[\u4e00-\u9fff]", line):
            continue
        if line in ("腾讯研究院AI速递", "科技区角", "分享到", "声明：本文来自科技区角"):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


_TENCENT_DAILY_RE = re.compile(r"腾讯研究院\s*AI\s*速递\s*[-—:：]?\s*(\d{8})(?!\d)")


def _tencent_author_candidates(page: str, author_url: str, allowed_dates: set[str]) -> List[Dict[str, str]]:
    """Pull dated Tencent AI Daily links from the mirrored author page."""
    out: List[Dict[str, str]] = []
    for m in re.finditer(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', page, re.I | re.S):
        href = html_lib.unescape(m.group(1)).strip()
        title = re.sub(r"\s+", " ", clean_text(m.group(2)))
        dm = _TENCENT_DAILY_RE.search(title)
        if not dm:
            continue
        day = dm.group(1)
        if day not in allowed_dates:
            continue
        url = urllib.parse.urljoin(author_url, href)
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https"):
            continue
        if not (host == "x-techcon.com" or host.endswith(".x-techcon.com")):
            continue
        if "/article/" not in parsed.path:
            continue
        out.append({"title": title, "url": url, "date": day})
    return out


async def find_tencent_article(cfg: Any, now: Optional[datetime] = None, *,
                               failures: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Find the latest Tencent Research Institute AI Daily article.

    Bing is the primary discovery path. Its Chinese query can degrade to
    generic Tencent homepage links, so the public x-techcon author page is a
    single-request fallback. Candidate dates, not page order, determine which
    article we try first.
    """
    now = now or datetime.now(TZ)
    today = now.strftime("%Y%m%d")
    allowed_dates = {
        (now - timedelta(days=back)).strftime("%Y%m%d")
        for back in range(0, max(0, int(cfg.TENCENT_LOOKBACK_DAYS)) + 1)
    }
    candidates: Dict[str, Dict[str, str]] = {}
    errors = []

    def add_candidate(title: str, url: str, day: str) -> None:
        if day not in allowed_dates or not url:
            return
        key = url.split("#", 1)[0].rstrip("/")
        if key and key not in candidates:
            candidates[key] = {"title": title, "url": url, "date": day}

    # 1) Bing first. Keep the original query/filter behavior, but collect all
    # candidates before fetching bodies so an older Bing hit cannot hide a
    # newer article from the author page.
    for back in range(0, max(0, int(cfg.TENCENT_LOOKBACK_DAYS)) + 1):
        day = (now - timedelta(days=back)).strftime("%Y%m%d")
        q = f"{cfg.TENCENT_QUERY} {day}"
        try:
            results = await asyncio.to_thread(_bing_search_sync, q, cfg.FETCH_TIMEOUT)
        except Exception:
            errors.append('bing')
            results = []
        for r in results:
            t = re.sub(r"\s+", " ", r.get("title", ""))
            if "腾讯研究院" not in t and "AI速递" not in t:
                continue
            if day not in t:
                continue
            url = str(r.get("url") or "")
            if "x-techcon.com/article/" in url or "sohu.com/a/" in url or "mp.weixin.qq.com" in url:
                add_candidate(t, url, day)

    async def add_author_page() -> None:
        author_url = str(getattr(cfg, "TENCENT_AUTHOR_URL", "") or "").strip()
        if not author_url:
            return
        try:
            page = await asyncio.to_thread(_http_get_text, author_url, cfg.FETCH_TIMEOUT)
        except Exception:
            errors.append('author')
            return
        for cand in _tencent_author_candidates(page, author_url, allowed_dates):
            add_candidate(cand["title"], cand["url"], cand["date"])

    # 2) No Bing hit, or Bing only found an older issue: one author-page probe.
    author_probed = False

    async def ensure_author_probed() -> None:
        nonlocal author_probed
        if author_probed:
            return
        author_probed = True
        await add_author_page()

    if not candidates or max(c["date"] for c in candidates.values()) < today:
        await ensure_author_probed()

    tried: set[str] = set()

    async def try_candidates() -> Optional[Dict[str, Any]]:
        # Before moving from today's candidates to any older issue, probe the
        # author page once. Bing may have one broken today link while the
        # author page lists a different, valid today link.
        while True:
            pending = next(
                (
                    c for c in sorted(candidates.values(), key=lambda c: (c["date"], c["url"]), reverse=True)
                    if c["url"].split("#", 1)[0].rstrip("/") not in tried
                ),
                None,
            )
            if pending is None:
                return None
            if pending["date"] < today and not author_probed:
                await ensure_author_probed()
                continue
            key = pending["url"].split("#", 1)[0].rstrip("/")
            tried.add(key)
            try:
                page = await asyncio.to_thread(_http_get_text, pending["url"], cfg.FETCH_TIMEOUT)
            except Exception:
                continue
            text = _extract_article_text(page, pending["url"])
            if len(text) < 200:
                continue
            return {
                "title": f"{cfg.TENCENT_QUERY} {pending['date']}",
                "url": pending["url"],
                "date": pending["date"],
                "text": text,
                "source": "腾讯研究院 AI速递（公开镜像）",
            }

    found = await try_candidates()
    if found:
        return found
    # 3) Bing candidates all failed body validation: still give the author
    # page one chance if it was not already probed.
    if not author_probed:
        await ensure_author_probed()
        found = await try_candidates()
        if found:
            return found
    if failures is not None and (errors or candidates):
        failures.append('tencent:正文无效' if candidates else 'tencent:检索异常')
    return None
