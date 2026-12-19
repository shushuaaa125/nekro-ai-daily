"""Daily-only provenance. Search is a URL locator, never a source of article text."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from html.parser import HTMLParser

from . import sources, store

# A positive allowlist for both query generation and article paths. No arbitrary
# report text, chat data, credentials, or user-provided URLs go into searches.
_ROUTES = {
    'Google': {'deepmind.google': '/blog/', 'blog.google': '/innovation-and-ai/'},
    'Meta': {'about.fb.com': '/news/', 'ai.meta.com': '/blog/'},
    'ByteDance': {'seed.bytedance.com': '/blog/', 'www.volcengine.com': '/docs/'},
    'Tencent': {'hy.tencent.com': '/research/', 'hunyuan.tencent.com': '/research/'},
    'OpenAI': {'openai.com': '/index/'},
    'Anthropic': {'www.anthropic.com': '/news/'},
    'DeepSeek': {'api-docs.deepseek.com': '/news/'},
}
_FAMILIES = {
    'Google': r'Lyria|Gemini(?:[ -]+(?:Decision|Live(?:[ -]+Duplex)?))?',
    'Meta': r'Muse[ -]+(?:Video|Image)', 'ByteDance': r'Seedance|Seedream',
    'Tencent': r'Hy[ -]?(?:Image|Video|ASR)', 'OpenAI': r'GPT(?:[ -]+Live)?',
    'Anthropic': r'Claude[ -]+(?:Sonnet|Opus|Haiku)', 'DeepSeek': r'DeepSeek',
}
_MODELS = {vendor: re.compile(
    rf'(?<![a-z0-9])(?:{family})[ -]*v?\d+(?:\.\d+)*(?:[ -]+(?:flash|pro|max|preview|mini|nano|astra|lite|ultra|turbo))*(?![a-z0-9]|[.\-]\d)', re.I
) for vendor, family in _FAMILIES.items()}
_TITANIUM = re.compile(r'(?<![a-z0-9])Gemini[ -]+Titanium(?![a-z0-9]|[ -]+(?:v?\d|pro|preview|mini|flash))', re.I)
_SECTION = re.compile(r'(?m)^(?=[ \t]*[一二三四五六七八九十百]+、)')
_NEW = re.compile(r'发布|推出|首发|上线|升级至|升级到|正式亮相|introducing|launch(?:es|ed)?|unveil|announcing|release', re.I)
_FOLLOW = re.compile(r'降价|涨价|调价|价格调整|定价公布|公布价格|限免|免费开放|开放|开源|权重|停用|下线|退役|新增|修复|实测|测评|评测|榜单|满分|登顶|基准|漏洞披露|安全事故|训练报告|技术报告|论文|预告|传闻|据传|计划|即将|API|pricing|price|benchmark|open weights|deprecat|retir|availability', re.I)


def models(text):
    found = [(vendor, m.group()) for vendor, pattern in _MODELS.items() for m in pattern.finditer(text or '')]
    found.extend(('Google', m.group()) for m in _TITANIUM.finditer(text or ''))
    return {(vendor, re.sub(r'v(?=\d)', '', re.sub('[ -]', '', name.lower()))): name for vendor, name in found}


def release_keys(text):
    # Use the event headline, not an incidental benchmark or price in the body.
    text = re.split('[，,；;。\\n]', text or '', maxsplit=1)[0]
    return set(models(text)) if _NEW.search(text) and not _FOLLOW.search(text) else set()


def supports(raw, source):
    """A search-discovered launch is not evidence for other versions or benchmarks."""
    identity = tuple(source['trace_key'])
    name = raw.get('model_name') or raw.get('title') or ''
    if identity not in models(str(name)):
        return False
    evidence = source['title'] + ' ' + source['summary'][:650]
    claims = ' '.join(str(x) for x in (name, raw.get('what_it_does'), raw.get('improvements')))
    if set(models(claims)) - set(models(evidence)) or re.search(r'满分|登顶|榜首|评分|跑分|ARC-AGI|benchmark|%', claims, re.I):
        return False
    # Numeric performance/price claims need stronger evidence than a launch page.
    for matched in models(claims).values():
        claims = claims.replace(matched, '')
    return not re.search(r'\d|百分之|翻倍|美元|人民币', claims)


def filter_reprints(report, known):
    """Never remove a new official source merely because its product appeared before."""
    known = set(known)
    for item in report['items']:
        if item.get('official_refs') and item.get('event_type') in ('new_model', 'major_version'):
            known.update(models(item.get('model_name')))

    def keep(item):
        if item.get('official_refs'):
            return True
        title = item.get('title') or item.get('model_name') or ''
        keys = release_keys(title)
        return not (keys and set(models(title)) <= known and not _FOLLOW.search(title))

    for bucket in ('items', 'tencent_only', 'unverified'):
        report[bucket] = [item for item in report[bucket] if keep(item)]


def reported(now):
    keys = set()
    for age in range(8):
        day = (now.date() - timedelta(days=age)).isoformat()
        old = store.find_report(day) or {}
        if old.get('llm_error') or old.get('model_group') == 'fallback' or not old.get('ok', True):
            continue
        for item in old.get('items') or []:
            if not item.get('official_sources'):
                continue
            name = item.get('model_name') or ''
            if item.get('event_type') in ('new_model', 'major_version') or item.get('bucket') == 'new_model':
                keys.update(models(name))
            for src in item['official_sources']:
                keys.update(release_keys(src.get('title')))
    return keys


def filter_issue(reference, known):
    """Keep the original archive intact. Only suppress complete numbered release sections."""
    if not reference or not known:
        return reference, 0
    text = reference.get('text') or ''
    parts = _SECTION.split(text)
    kept = []
    for part in parts:
        heading = part.strip().split('\n', 1)[0]
        keys = release_keys(heading)
        if (re.match(r'^[一二三四五六七八九十百]+、', heading) and keys and keys <= known
                and set(models(heading)) <= known and not re.search(r'另行|另推|同时发布|并发布|降价|开源|开放\s*API|API\s*开放|下线|新增|涨价|公布价格', heading, re.I)):
            continue
        kept.append(part)
    removed = len(parts) - len(kept)
    if not removed:
        return reference, 0
    if not any(re.match(r'^[一二三四五六七八九十百]+、', p.strip()) for p in kept):
        return None, removed
    return dict(reference, text=''.join(kept)), removed


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(url, key='', payload=None):
    headers = {'User-Agent': sources.UA, 'Accept-Encoding': 'identity'}
    body = None
    if payload is not None:
        headers.update({'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
        body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.build_opener(_NoRedirect()).open(req, timeout=5) as response:
        raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError('response too large')
        return raw.decode('utf8', 'replace')


def _urls(key, vendor, name):
    raw = _request('https://api.tavily.com/search', key, {
        'query': name + ' official launch', 'search_depth': 'basic', 'max_results': 5,
        'include_domains': list(_ROUTES[vendor]), 'include_answer': False, 'include_raw_content': False,
    })
    return [item.get('url') for item in json.loads(raw)['results'] if isinstance(item, dict)]


def allowed(url, vendor):
    if not isinstance(url, str) or not re.fullmatch(r'https://[a-z0-9.\-]+/[a-zA-Z0-9._/\-]+', url):
        return False
    parsed = urllib.parse.urlsplit(url)
    prefix = _ROUTES[vendor].get(parsed.netloc)
    return bool(prefix and parsed.path.startswith(prefix) and len(parsed.path)>len(prefix)
                and '..' not in parsed.path and '//' not in parsed.path and not parsed.path.rstrip('/').endswith('/rss'))


def _fetch_article(url, vendor):
    # Never follow arbitrary redirects. Validate each destination before fetching,
    # including the common canonical slash and DeepMind → Google Blog cases.
    for _ in range(3):
        if not allowed(url, vendor):
            break
        try:
            return url, _request(url)
        except urllib.error.HTTPError as exc:
            if exc.code not in (301, 302, 303, 307, 308) or not exc.headers.get('Location'):
                raise
            url = urllib.parse.urljoin(url, exc.headers['Location'])
            exc.close()
    raise ValueError('invalid official redirect')


class _Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.head = []
        self.body = []
        self.tag = ''

    def handle_starttag(self, tag, attrs):
        if tag == 'meta':
            data = dict(attrs)
            self.meta[data.get('property') or data.get('name')] = data.get('content') or ''
        elif tag in ('h1','p'):
            self.tag = tag

    def handle_endtag(self, tag):
        if self.tag == tag:
            self.tag = ''

    def handle_data(self, data):
        if self.tag:
            (self.head if self.tag == 'h1' else self.body).append(data.strip())


def verify(url, page, identity, now, since):
    vendor, _ = identity
    if not allowed(url, vendor):
        return None
    article = _Article()
    article.feed(page)
    title = article.meta.get('og:title') or ' '.join(article.head)
    lead = article.meta.get('og:description') or ''
    body = ' '.join(' '.join(article.body).split())
    date = article.meta.get('article:published_time') or article.meta.get('datePublished')
    if not date:
        match = re.search(r'"datePublished"\s*:\s*"([0-9T:+.Z-]+)"',page)
        date = match[1] if match else ''
    dt = sources._parse_dt(date)
    if not dt or not since <= dt <= now or _FOLLOW.search(title):
        return None
    # Some official headlines omit the version. Require it in both the URL slug
    # and the publisher's lead, as well as the page body, before accepting it.
    if identity not in models(title) and not (
        identity in models(lead) and identity in models(urllib.parse.urlsplit(url).path.replace('-', ' '))
    ):
        return None
    mention = models(body[:2500]).get(identity)
    if len(body) < 100 or not mention:
        return None
    start = max(0, body.index(mention) - 100)
    excerpt = (lead[:260] + ' ' + body[start:start+1200]).strip()
    if identity not in models(excerpt[:650]) or not _NEW.search(title+' '+excerpt[:650]):
        return None
    return dict(source_id='trace', source_name=vendor+' 官方原文', vendor_hint=vendor, title=title[:180],
                url=url, published=dt.isoformat(), summary=excerpt[:1200], platform='', trace_key=list(identity))


def _reserve(identity):
    # Called only under the daily run lock, before any network I/O. Count even failed calls.
    today = datetime.now(sources.TZ).date().isoformat()
    path = store.data_dir() / 'trace_budget.json'
    ledger = json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
    month = today[:7]
    token = hashlib.sha256(repr(identity).encode()).hexdigest()
    if path.exists() and (not ledger or not isinstance(ledger,dict) or any(not isinstance(v,list) for v in ledger.values())):
        raise ValueError('missing ledger')
    attempts = ledger.setdefault(today, [])
    if token in attempts or len(attempts) >= 8 or sum(len(v) for k,v in ledger.items() if k.startswith(month)) >= 300:
        return False
    attempts.append(token)
    store._write_json(path, ledger)
    return True


async def enrich(cfg, now, since, reference, official, seen, stats):
    key = str(getattr(cfg, 'TAVILY_API_KEY', '') or '').strip()
    if not key or not reference or not cfg.ENABLE_OFFICIAL:
        return official
    existing = {k for it in official for k in models(it.get('title'))}
    for it in official:
        if it.get('source_id') == 'meta':
            existing.update(models(it.get('summary')))
    seen_urls = seen.get('urls') or {}
    cutoff = since or now - timedelta(hours=getattr(cfg,'LOOKBACK_HOURS', 24))
    cache_path = store.data_dir() / 'trace_cache.json'
    cache = store._read_json(cache_path, {})
    if not isinstance(cache, dict):
        cache = {}
    result = list(official)
    async def run():
        for part in _SECTION.split(reference.get('text') or ''):
            heading = part.strip().split('\n', 1)[0]
            identities = models(re.split('[，,；;。]', heading, maxsplit=1)[0])
            for identity in sorted(release_keys(heading)):
                if len(result) >= cfg.MAX_OFFICIAL_ENTRIES:
                    return
                if identity in existing:
                    continue
                token = '|'.join(identity)
                today = datetime.now(sources.TZ).date().isoformat()
                cached = cache.get(token)
                if isinstance(cached,dict) and cached.get('date') == today:
                    urls = cached.get('urls', [])
                else:
                    if not _reserve(identity):
                        continue
                    stats['requests'] += 1
                    try:
                        urls = await asyncio.to_thread(_urls, key, identity[0], identities[identity])
                    except Exception:
                        stats['errors'] += 1
                        return
                    cache[token] = {'date': today, 'urls': [u for u in urls if allowed(u, identity[0])][:5]}
                    store._write_json(cache_path, {k:v for k,v in cache.items() if isinstance(v,dict) and v.get('date')==today})
                checked = 0
                for url in urls:
                    if checked >= 2 or not allowed(url, identity[0]):
                        continue
                    if any(x['url'].rstrip('/') == url.rstrip('/') for x in result):
                        continue
                    checked += 1
                    try:
                        url, page = await asyncio.to_thread(_fetch_article, url, identity[0])
                        if any(x['url'].rstrip('/') == url.rstrip('/') for x in result):
                            continue
                        row = verify(url, page, identity, now, cutoff)
                    except Exception:
                        stats['errors'] += 1
                        continue
                    if row and store.official_fingerprint(url,row['title']) not in seen_urls:
                        index = 1
                        while any(x.get('ref') == f'O{index}' for x in result):
                            index += 1
                        row['ref'] = f'O{index}'
                        result.append(row)
                        existing.add(identity)
                        existing.update(models(row['title']))
                        stats['verified'] += 1
                        break
    try:
        await asyncio.wait_for(run(), timeout=18)
    except Exception:
        stats['errors'] += 1
    return result
