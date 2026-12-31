"""AI 前沿速递：抓取 → 整理 → 校验 → 保存 → 推送。"""

from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit
import shutil
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import report as report_mod
from . import card as card_mod
from . import weekly as weekly_mod
from . import sources, store, traceback_news as trace
from . import event_review
from . import confidence as conf_mod
from .plugin import get_config, plugin
from .sources import TZ

_RUN_LOCK = asyncio.Lock()
_ALERT_LOCK = asyncio.Lock()
_LOOP_TASK: asyncio.Task | None = None


def chat_keys(cfg: Any, kind: str = "daily") -> List[str]:
    raw = str(getattr(cfg, "PUSH_CHAT_KEYS", "") or "")
    keys = [x.strip() for x in re.split(r"[,，;；\n]+", raw) if x.strip()]
    try:
        keys.extend(store.subscribed_chat_keys(kind))
    except Exception:
        pass
    return list(dict.fromkeys(keys))


ALERT_REASONS = (
    '投递超时', '网络异常', '权限不足', '会话不可用', '消息限流',
    '卡片异常', '投递失败', '订阅已取消', '无目标', '快讯已过期', '时间无效',
)


def _delivery_reason(exc: Any = None, error_text: str = '') -> str:
    if error_text in ALERT_REASONS:
        return error_text
    status = getattr(exc, 'status_code', None)
    if type(status) is int and status in (401, 403, 408, 429, 504, 524):
        return '权限不足' if status in (401, 403) else '消息限流' if status == 429 else '投递超时'
    text = f'{type(exc).__name__ if exc else ""} {error_text}'.lower()
    if 'timeout' in text or 'timed out' in text or '超时' in text:
        return '投递超时'
    if any(x in text for x in ('permission', 'forbidden', 'unauthorized', '权限')):
        return '权限不足'
    if any(x in text for x in ('ratelimit', 'rate limit', '429', '限流')):
        return '消息限流'
    if any(x in text for x in ('session', 'chat', '会话')):
        return '会话不可用'
    if any(x in text for x in ('network', 'connection', 'dns', '网络')):
        return '网络异常'
    if any(x in text for x in ('card', 'image', 'upload', '卡片')):
        return '卡片异常'
    if any(x in text for x in ('cancel', 'unsubscribe', '取消订阅')):
        return '订阅已取消'
    return '投递失败'


async def push_text(text: str, cfg: Any, keys: Optional[List[str]] = None) -> List[str]:
    """Push report text to configured chats. Returns a list of error strings."""
    keys = list(keys) if keys is not None else chat_keys(cfg)
    if not keys:
        return ["PUSH_CHAT_KEYS 为空，没有推送目标"]
    from nekro_agent.api import message as message_api
    from nekro_agent.schemas.agent_ctx import AgentCtx

    chunks = report_mod.split_for_push(text, int(cfg.PUSH_CHUNK_CHARS))
    errors: List[str] = []
    for key in keys:
        try:
            ctx = await AgentCtx.create_by_chat_key(chat_key=key)
        except Exception as exc:  # noqa: BLE001
            reason = _delivery_reason(exc)
            errors.append('会话不可用' if reason == '投递失败' else reason)
            continue
        for i, chunk in enumerate(chunks, 1):
            try:
                await message_api.send_text(key, chunk, ctx, record=False)
            except Exception as exc:  # noqa: BLE001
                errors.append(_delivery_reason(exc))
                break
    return errors


def _card_paths(report: Dict[str, Any]) -> List[Path]:
    rels = report.get("card_files") or []
    if not rels and report.get("card_file"):
        rels = [report["card_file"]]
    paths: List[Path] = []
    for rel in rels:
        p = Path(str(rel))
        paths.append(p if p.is_absolute() else (store.data_dir() / p))
    return paths


def _mark_report_seen(seen: Dict[str, Any], report: Dict[str, Any], date_str: str) -> None:
    """Remember official evidence + published titles so later dailies don't replay them."""
    urls = seen.setdefault("urls", {})
    titles = seen.setdefault("titles", {})
    for it in report.get("items") or []:
        for s in it.get("official_sources") or []:
            k = store.official_fingerprint(s.get("url"), s.get("title"))
            if k:
                urls[k] = date_str
        tk = store.title_fingerprint(it.get("model_name"))
        if tk:
            titles[tk] = date_str
    for x in report.get("tencent_only") or []:
        tk = store.title_fingerprint(x.get("title"))
        if tk:
            titles[tk] = date_str
    for x in report.get("unverified") or []:
        tk = store.title_fingerprint(x.get("title"))
        if tk:
            titles[tk] = date_str


def _ensure_seen_initialized(seen: Dict[str, Any]) -> Dict[str, Any]:
    if seen.get("initialized"):
        return seen
    for p in sorted(store.history_dir().glob("*.json")):
        rep = store.find_report(p.stem)
        if rep:
            _mark_report_seen(seen, rep, p.stem)
    seen["initialized"] = True
    store.save_seen(seen)
    return seen


async def push_card(card_path: Any, cfg: Any, keys: Optional[List[str]] = None) -> List[str]:
    """Copy the card into each chat's uploads directory and send it as an image."""
    from nekro_agent.api import message as message_api
    from nekro_agent.core.os_env import USER_UPLOAD_DIR
    from nekro_agent.schemas.agent_ctx import AgentCtx

    keys = list(keys) if keys is not None else chat_keys(cfg)
    if not keys:
        return ["PUSH_CHAT_KEYS 为空，没有推送目标"]
    src = Path(card_path)
    if not src.exists():
        return ["卡片文件不存在"]
    errors: List[str] = []
    upload_root = Path(str(USER_UPLOAD_DIR))
    for key in keys:
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", key) or "chat"
        try:
            dest_dir = upload_root / safe
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / src.name
            shutil.copy2(src, dest)
            ctx = await AgentCtx.create_by_chat_key(chat_key=key)
            # The upload path convention used by NA: /app/uploads/<name> maps
            # to USER_UPLOAD_DIR/<chat_key>/<name>.
            await message_api.send_image(key, f"/app/uploads/{dest.name}", ctx, record=False)
        except Exception as exc:  # noqa: BLE001
            errors.append(_delivery_reason(exc))
    return errors


async def _push_queued(job, cfg, target, persist):
    # Keep acknowledgements outside the public report, separated by recipient.
    progress = job.setdefault('delivery_progress', {})
    done = progress.setdefault(target, [])
    payload = dict(job['report'], _delivery=(done, persist))
    errors = await push_report(payload, cfg, keys=[target])
    if not errors:
        progress.pop(target, None)
    return errors


async def push_report(report: Dict[str, Any], cfg: Any, keys: Optional[List[str]] = None) -> List[str]:
    done, persist = report.pop('_delivery', ([], lambda: None))
    def ack(part):
        done.append(part)
        persist()
    style = str(getattr(cfg, "PUSH_STYLE", "card") or "card")
    if style not in ("card", "text", "both"):
        return ["无效的推送形式，未发送"]
    if report.get('official_index'):
        style = 'text'
    if keys is None:
        kind = "weekly" if str(report.get("report_type") or "") == "weekly" else "daily"
        keys = chat_keys(cfg, kind)
    if not keys:
        return ['无目标']
    errors: List[str] = []
    card_paths = _card_paths(report)
    card_ok = False
    if style in ("card", "both"):
        if not card_paths or not all(p.exists() for p in card_paths):
            try:
                card_paths = card_mod.render_cards(report, store.data_dir())
                report["card_files"] = [str(p.relative_to(store.data_dir())) for p in card_paths]
                report["card_file"] = report["card_files"][0] if report["card_files"] else ""
                if report.get("report_type") == "weekly":
                    store.save_weekly(report, str(report.get("period_end") or report.get("date") or ""))
            except Exception as exc:  # noqa: BLE001
                errors.append('卡片异常')
        if card_paths and all(p.exists() for p in card_paths):
            card_errors: List[str] = []
            for i, card_path in enumerate(card_paths):
                part = f'card:{i}'
                if part in done:
                    continue
                result = await push_card(card_path, cfg, keys=keys)
                if not result:
                    ack(part)
                card_errors.extend(result)
            errors.extend(card_errors)
            card_ok = not card_errors
    if style in ('text', 'both') or not card_ok:
        text = str(report.get('text') or '')
        if not text.strip():
            return errors or ['投递失败']
        chunks = report_mod.split_for_push(text, int(getattr(cfg, 'PUSH_CHUNK_CHARS', 1400)))
        text_errors = []
        for i, chunk in enumerate(chunks):
            part = f'text:{i}'
            if part in done:
                continue
            result = await push_text(chunk, cfg, keys=keys)
            if result:
                text_errors.extend(result)
                break
            ack(part)
        if style == 'card' and not text_errors:
            return []
        errors.extend(text_errors)
    return errors


async def push_latest_now() -> List[str]:
    """Re-push the latest saved report without regenerating it."""
    report = store.load_latest()
    if not report:
        raise RuntimeError("还没有日报可推送")
    cfg = get_config()
    errors = await push_report(report, cfg)
    state = store.load_state()
    state["last_push_ts"] = time.time()
    if errors:
        state["last_push_error"] = "; ".join(errors)[:600]
    else:
        state["last_push_date"] = str(report.get("date") or "")
        state.pop("last_push_error", None)
    store.save_state(state)
    return errors


async def push_latest_weekly_now() -> List[str]:
    """Re-push the latest saved weekly report without regenerating it."""
    report = store.load_latest_weekly()
    if not report:
        raise RuntimeError("还没有周报可推送")
    cfg = get_config()
    errors = await push_report(report, cfg)
    state = store.load_state()
    state["last_weekly_push_ts"] = time.time()
    if errors:
        state["last_weekly_push_error"] = "; ".join(errors)[:600]
    else:
        state["last_weekly_push_date"] = str(report.get("period_end") or report.get("date") or "")
        state.pop("last_weekly_push_error", None)
    store.save_state(state)
    return errors


def _issue_already_used(reference, day):
    """Only earlier successful daily issues count, not today's own reruns."""
    issue = str((reference or {}).get('date') or '')
    if not re.fullmatch(r'[0-9]{8}', issue):
        return False
    try:
        first = datetime.strptime(issue, '%Y%m%d').date().isoformat()
    except ValueError:
        return False
    for path in store.history_dir().glob('????-??-??.json'):
        if first <= path.stem < day:
            old = store.find_report(path.stem) or {}
            if (old.get('ok', True) and not old.get('llm_error') and old.get('model_group') != 'fallback'
                    and str((old.get('reference') or {}).get('date')) == issue):
                return True
    return False


def _merge_today(previous, validated, official, reference):
    """Append the delta without renumbering the previous edition's evidence."""
    if not previous:
        return official, reference
    old_sources = previous.get('official') or []
    used = {str(o['ref']) for o in old_sources}
    mapping = {}
    number = len(used)
    for src in official:
        number += 1
        while f'O{number}' in used:
            number += 1
        mapping[str(src['ref'])] = f'O{number}'
        src['ref'] = f'O{number}'
    for item in validated['items']:
        item['official_refs'] = [mapping[str(ref)] for ref in item['official_refs']]
        for src in item['official_sources']:
            src['ref'] = mapping[str(src['ref'])]
    for section in ('items', 'tencent_only', 'unverified'):
        validated[section] = (previous.get(section) or []) + validated[section]
    validated['overview'] = '本次更新：' + (validated.get('overview') or validated.get('headline') or '')
    return old_sources + official, reference or previous.get('reference')


def _generation_due(state, day, ts):
    if state.get('last_run_date') == day or state.get('daily_no_news_date') == day or state.get('daily_commit'):
        return False
    return state.get('daily_failure_date') != day or (
        state.get('daily_failures', 0) < 3 and ts >= state.get('last_failure_ts', 0) + 1800
    )


def _daily_scan_plan(state, now, cfg, since):
    """Freeze per-source UTC instants with the input, not the eventual retry time."""
    floor = now - timedelta(days=7)
    initial = now - timedelta(hours=min(168, max(6, int(getattr(cfg, 'LOOKBACK_HOURS', 48)))))
    default = max(floor, since) if since and since <= now else initial
    cursors = state.get('daily_source_cursors') or {}
    floors = state.get('daily_source_floors') or {}
    pending = set(state.get('daily_source_pending') or [])
    # Before the upgrade a partially successful report could advance the global
    # cursor past a failed source. Recover the original lookback on first use.
    legacy_errors = {str(v).split(':')[0] for v in state.get('daily_source_errors') or []}
    starts = {}
    for source in sources.OFFICIAL_SOURCES:
        name = source['id']
        start = default
        if name in pending or name in legacy_errors or cursors:
            start = min(default, initial)
        try:
            if name in cursors:
                cursor = datetime.fromtimestamp(float(cursors[name]), TZ)
                if cursor <= now:
                    start = cursor - timedelta(hours=6)
            elif name in floors:
                anchor = datetime.fromtimestamp(float(floors[name]), TZ)
                if anchor <= now:
                    start = anchor
        except (OverflowError, TypeError, ValueError, OSError):
            pass
        starts[name] = max(floor, start)
    plan = {'starts': {k: dt.timestamp() for k, dt in starts.items()},
            'end': now.timestamp(), 'blocked': list(starts)}
    return plan, starts


def _record_daily_scan(state, plan, complete):
    if not plan:
        return
    # Preserve any missing first-ever cursor as a separate recovery floor. A
    # model failure/index is not a successful scan commit, even for healthy feeds.
    cursors = state.setdefault('daily_source_cursors', {})
    floors = state.setdefault('daily_source_floors', {})
    pending = set(plan['blocked'])
    if not complete:
        pending.update(state.get('daily_source_pending') or [])
        pending.update(plan.get('with_items', []))
    for name, start in plan['starts'].items():
        if complete and name not in pending:
            cursors[name] = plan['end']
            floors.pop(name, None)
        elif name not in cursors:
            floors[name] = start
    state['daily_source_pending'] = sorted(pending.intersection(plan['starts']))


def _commit_daily():
    # Replayable after interruption: publish history before marking any evidence seen.
    state = store.load_state()
    job = state.get('daily_commit')
    if not job:
        return
    report = job['report']
    day = report['date']
    store.save_report(report, day)
    seen = store.load_seen()
    _mark_report_seen(seen, report, day)
    seen['updated_at'] = report['generated_at']
    store.save_seen(seen)
    state.update(last_run_date=day, last_report_date=day, last_error='', daily_failures=0)
    # The index may omit candidates. Keep the previous full scan watermark.
    if not report.get('official_index'):
        state['last_success_ts'] = datetime.fromisoformat(report['generated_at']).timestamp()
    _record_daily_scan(state, job.pop('source_scan', None), not report.get('official_index'))
    for key in ('daily_commit', 'daily_retry_input', 'last_failure_ts', 'daily_failure_date'):
        state.pop(key, None)
    if job['push']:
        if job['targets']:
            state.setdefault('daily_outbox', []).append(job)
        else:
            state['last_push_error'] = '没有推送目标'
    store.save_state(state)


async def _deliver_daily(cfg, now):
    errors = []
    queue = store.load_state().get('daily_outbox', [])
    for job in list(queue):
        if job.get('next_ts', 0) > now.timestamp():
            continue
        day = job['report']['date']
        for key in list(job['targets']):
            if day != now.date().isoformat() or key not in chat_keys(cfg, 'daily'):
                continue
            try:
                result = await asyncio.wait_for(_push_queued(job, cfg, key, lambda: store.save_state(
                    {**store.load_state(), 'daily_outbox': queue})), 90)
            except Exception:
                result = ['投递异常']
            if not result:
                job['targets'].remove(key)
                if job['targets']:
                    store.save_state({**store.load_state(), 'daily_outbox': queue})
        state = store.load_state()
        state['last_push_ts'] = time.time()
        if not job['targets']:
            queue.remove(job)
            state['last_push_date'] = day
            state.pop('last_push_error', None)
        else:
            job['attempts'] = job.get('attempts', 0) + 1
            exhausted = job['attempts'] >= 3 or day != now.date().isoformat()
            if exhausted:
                queue.remove(job)
                state['daily_failed_delivery'] = {'date': day, 'targets': job['targets']}
            else:
                job['next_ts'] = time.time() + (300 if job['attempts'] == 1 else 900)
            state['last_push_error'] = f"{day} 有 {len(job['targets'])} 个目标未送达，" + ('需人工处理' if exhausted else '等待重试')
            errors.append(state['last_push_error'])
        state['daily_outbox'] = queue
        store.save_state(state)
    return errors


def _failure_reason(stage: str, exc: Exception) -> str:
    # Only emit controlled labels and validated HTTP status codes, never provider text.
    if stage == '模型接口':
        status = getattr(exc, 'status_code', None)
        if type(status) is int and 400 <= status <= 599:
            label = '接口超时' if status in (408, 504, 524) else stage
            return f'{label} HTTP {status}'
        if isinstance(exc, TimeoutError) or type(exc).__name__ == 'APITimeoutError':
            return '接口超时'
        return '模型接口调用失败'
    if stage == 'JSON 提取':
        return 'JSON 语法错误' if isinstance(exc, json.JSONDecodeError) else '未提取到完整 JSON 对象'
    if isinstance(exc, weekly_mod.NoVerifiedRefs):
        return '周报无有效候选引用'
    return stage


def _is_transient_model_error(exc: Exception) -> bool:
    status = getattr(exc, 'status_code', None)
    return (
        type(status) is int and status in (408, 429, 500, 502, 503, 504, 524)
    ) or isinstance(exc, TimeoutError) or type(exc).__name__ == 'APITimeoutError'


def _index_entries(official, now, limit):
    hosts = {s['id']: urlsplit(s['url']).hostname for s in sources.OFFICIAL_SOURCES}
    selected = []
    text = f'AI 前沿速递 · {now:%Y-%m-%d} · 官方索引（模型整理未完成）'
    for item in official:
        host = hosts.get(item.get('source_id'))
        url = str(item.get('url') or '')
        title = sources.clean_text(item.get('title'))
        published = sources._parse_dt(item.get('published'))
        if not host or item.get('trace_key') or not title or not item.get('ref'):
            continue
        if not published or published > now or not url.startswith(f'https://{host}/'):
            continue
        if re.search(r'[\s\\\[\]]', url) or '[cq:' in title.lower():
            continue
        block = f'\n\n{title[:120]}\n{url}'
        if len(text + block) <= limit:
            selected.append({**item, 'summary': '', 'title': title[:120]})
            text += block
        if len(selected) == 10:
            break
    return selected, text


async def run_once(push: bool = False, trigger: str = "manual", ignore_auto_flag: bool = True) -> Dict[str, Any]:
    """Generate a report now (serialized). Raises on unrecoverable errors."""
    async with _RUN_LOCK:
        cfg = get_config()
        now = datetime.now(TZ)
        date_str = now.date().isoformat()
        _commit_daily()
        state = store.load_state()
        if trigger == 'auto' and not _generation_due(state, date_str, now.timestamp()):
            return {'ok': True, 'date': date_str, 'skipped': True}
        if any(j['report']['date'] == date_str for j in state.get('daily_outbox', [])):
            raise RuntimeError('本期日报仍有待投递目标，暂不重复生成')
        state["last_attempt_ts"] = now.timestamp()
        store.save_state(state)
        scan = None
        try:
            seen = _ensure_seen_initialized(store.load_seen())
            previous = store.find_report(date_str) or {}
            if previous.get('official_index'):
                return {'ok': True, 'date': date_str, 'skipped': True, 'report': previous}
            if previous.get('llm_error') or previous.get('model_group') == 'fallback':
                previous = {}
            saved = state.get('daily_retry_input') or {}
            if saved.get('date') != date_str:
                saved = {}
            last_success = state.get("last_success_ts")
            since = None
            if last_success:
                try:
                    since = datetime.fromtimestamp(float(last_success), TZ)
                except Exception:
                    since = None
            official = saved.get('official', []) if cfg.ENABLE_OFFICIAL else []
            if saved:
                now = datetime.fromisoformat(saved['started_at'])
                if cfg.ENABLE_OFFICIAL:
                    scan = saved.get('source_scan')
            if cfg.ENABLE_OFFICIAL and not saved:
                failed_sources: List[str] = []
                if since and since <= now:
                    since = max(now - timedelta(days=7), since - timedelta(hours=6))
                else:
                    since = None
                scan, starts = _daily_scan_plan(state, now, cfg, since)
                has_source_state = state.get('daily_source_cursors') or state.get('daily_source_floors')
                per_source = {}
                if has_source_state or (since and any(v != since for v in starts.values())):
                    per_source['source_starts'] = starts
                official = await sources.collect_official(cfg, now, since=since, failed_sources=failed_sources, **per_source)
                blocked = {str(e).split(':')[0] for e in failed_sources}
                scan['blocked'] = sorted(blocked.intersection(starts))
                state['daily_source_errors'] = failed_sources
                if not official and failed_sources:
                    raise RuntimeError('官方来源未完整获取且无官方候选，暂缓发布')
                seen_urls = seen.get("urls") or {}
                official = [
                    it for it in official
                    if store.official_fingerprint(it.get("url"), it.get("title")) not in seen_urls
                ]
                scan['with_items'] = sorted({it.get('source_id') for it in official if it.get('source_id') in starts})
                ranked = sources._rank_entries(official, cfg.MAX_OFFICIAL_ENTRIES)
                if len(ranked) < len(official):
                    selected = {id(it) for it in ranked}
                    blocked.update(it.get('source_id') for it in official if id(it) not in selected)
                    scan['blocked'] = sorted(blocked.intersection(starts))
                official = ranked
            tencent = saved.get('reference') if cfg.ENABLE_TENCENT else None
            if cfg.ENABLE_TENCENT and not saved:
                if not cfg.ENABLE_OFFICIAL:
                    state['daily_source_errors'] = []
                tencent = await sources.find_tencent_article(cfg, now, failures=state['daily_source_errors'])
            def no_news():
                if state.get('daily_source_errors'):
                    raise RuntimeError('来源未完整获取，暂缓发布')
                if trigger == 'auto':
                    current = store.load_state()
                    dates = list(current.get('daily_no_news_dates') or [])
                    current['daily_no_news_dates'] = list(dict.fromkeys(dates + [date_str]))[-14:]
                    current.update(daily_no_news_date=date_str, daily_source_errors=[], last_error='', daily_failures=0)
                    _record_daily_scan(current, scan, True)
                    for key in ('daily_retry_input', 'last_failure_ts', 'daily_failure_date'):
                        current.pop(key, None)
                    store.save_state(current)
                return {'ok': True, 'date': date_str, 'skipped': True, 'official_count': 0,
                        'reference_date': (tencent or {}).get('date'), 'report': {'headline': '本期暂无新增动态',
                        'text': '本期暂无新增动态，未推送，原有日报保留。'}}

            reused = _issue_already_used(tencent, date_str) or bool(
                tencent and tencent.get('date') and tencent['date'] == (previous.get('reference') or {}).get('date'))
            if not official and (not tencent or reused):
                return no_news()
            if previous.get('reference'):
                for item in previous.get('items', []):
                    if item.get('tencent_match'):
                        item.setdefault('comparison_url', previous['reference'].get('url', ''))
            known = trace.reported(now) if tencent and not reused else set()
            editorial, removed = trace.filter_issue(None if reused else tencent, known)
            if removed:
                plugin.logger.info(f'[ai_daily] 腾讯跨来源去重 {removed} 条')
            if not official and not editorial:
                return no_news()
            stats = dict(requests=0, verified=0, errors=0, duplicates=removed)
            if not saved:
                official = await trace.enrich(cfg, now, since, editorial, official, seen, stats)
                if stats['requests'] or stats['errors'] or stats['verified']:
                    plugin.logger.info(f"[ai_daily] 溯源：搜索 {stats['requests']}，回源通过 {stats['verified']}，异常 {stats['errors']}")
            prompt = report_mod.build_prompt(date_str, official, editorial, cfg)
            if saved.get('repair'):
                prompt += ('\n上次输出未通过校验。仅返回完整 JSON 对象，items、tencent_only、unverified 均为数组。'
                           '官方引用只能使用本次候选的编号；不确定的条目不要编造。')
            llm_error = ""
            group_name = ""
            raw_json = ""
            index_text = ''
            stage = '模型接口'
            try:
                raw_json, group_name = await asyncio.wait_for(report_mod.call_llm(prompt, cfg), timeout=240)
                stage = 'JSON 提取'
                data = report_mod._extract_json(raw_json)
                stage = '缺少条目数组'
                if not any(isinstance(data.get(k), list) for k in ('items','tencent_only','unverified')):
                    raise ValueError('日报缺少条目数组')
                stage = '条目校验异常'
                if reused or (removed and not editorial):
                    data['tencent_only'] = []
                    data['unverified'] = []
                    for item in data.get('items') or []:
                        if isinstance(item, dict):
                            item['tencent_quote'] = ''
                validated = report_mod.validate_report(data, official, tencent if reused else editorial)
                if reused or (removed and not editorial):
                    validated['items'] = [it for it in validated['items'] if it.get('official_refs')]
                if not any(validated[k] for k in ('items','tencent_only','unverified')) and (
                    any(data.get(k) for k in ('items','tencent_only','unverified')) or
                    not all(data.get(k) == [] for k in ('items','tencent_only','unverified'))
                ):
                    stage = ('无可核验条目或引用' if any(data.get(k) for k in ('items','tencent_only','unverified'))
                             else '空结果缺少完整数组')
                    raise ValueError("模型没有产出可验证的条目")
            except Exception as exc:  # noqa: BLE001
                transient = stage == '模型接口' and _is_transient_model_error(exc)
                streak = saved.get('transient', 0) + 1 if transient and trigger == 'auto' else 0
                entries = []
                if (streak == 3 and state.get('daily_failures') == 2 and not previous
                        and state.get('daily_failure_date') == date_str and cfg.ENABLE_OFFICIAL):
                    entries, index_text = _index_entries(official, now, int(cfg.MAX_REPORT_CHARS))
                if entries:
                    llm_error = _failure_reason(stage, exc)
                    group_name = 'fallback'
                    official, tencent = entries, None
                    validated = report_mod.fallback_report(entries, None)
                    validated['overview'] = '模型整理未完成，仅列出官方原始标题及链接。'
                    plugin.logger.warning(f'[ai_daily] 模型不可用，使用官方索引降级：{llm_error}')
                else:
                    state['daily_retry_input'] = dict(date=date_str, started_at=now.isoformat(), official=official,
                                                     reference=tencent, transient=streak, repair=stage != '模型接口',
                                                     source_scan=scan)
                    raise RuntimeError(f'日报整理失败（{_failure_reason(stage, exc)}），未发布') from None

            # A Tencent article can repeat yesterday's items; drop anything whose
            # title fingerprint was already reported.
            seen_titles = seen.get("titles") or {}
            trace.filter_reprints(validated, known)
            validated["items"] = [
                it for it in (validated.get("items") or [])
                if it.get("official_refs") or store.title_fingerprint(it.get("model_name")) not in seen_titles
            ]
            validated["tencent_only"] = [
                x for x in (validated.get("tencent_only") or [])
                if store.title_fingerprint(x.get("title")) not in seen_titles
            ]
            validated["unverified"] = [
                x for x in (validated.get("unverified") or [])
                if store.title_fingerprint(x.get("title")) not in seen_titles
            ]
            if not any(validated.get(k) for k in ('items', 'tencent_only', 'unverified')):
                return no_news()

            if not index_text and bool(getattr(cfg, "EVENT_STAMPS_ENABLED", False)):
                review_model, review_error = await event_review.review_event_types(
                    validated.get("items") or [], official, cfg
                )
                review_uncovered = event_review.uncovered_event_candidates(
                    official, validated.get("items") or []
                )
            else:
                review_model, review_error = "", ""
                review_uncovered = []
                for it in validated.get("items") or []:
                    it["event_type"] = ""
                    it["version_label"] = ""
            official, tencent = _merge_today(previous, validated, official, tencent)
            text = index_text or report_mod.render_report(validated, date_str, official, tencent, group_name)
            text = report_mod.truncate(text, int(cfg.MAX_REPORT_CHARS))
            report = {
                "ok": True,
                "date": date_str,
                "report_title": f"AI 前沿速递 · {date_str}",
                "generated_at": now.isoformat(),
                "trigger": trigger,
                "model_group": group_name,
                "llm_error": llm_error,
                "official_index": bool(index_text),
                "event_review_model": review_model,
                "event_review_error": review_error,
                "event_review_pending_count": 0 if not bool(getattr(cfg, "EVENT_STAMPS_ENABLED", False)) else sum(
                    1 for it in validated.get("items") or [] if it.get("event_review_status") == "needs_review"
                ),
                "event_review_uncovered_count": len(review_uncovered),
                "event_review_uncovered": review_uncovered,
                "headline": validated.get("headline") or "",
                "overview": validated.get("overview") or "",
                "items": validated.get("items") or [],
                "tencent_only": validated.get("tencent_only") or [],
                "unverified": validated.get("unverified") or [],
                "official": official,
                "provenance": stats,
                "reference": (
                    {
                        "title": tencent.get("title") or "",
                        "url": tencent.get("url") or "",
                        "date": tencent.get("date") or "",
                        "source": tencent.get("source") or "",
                        "text": tencent.get("text") or "",
                    }
                    if tencent
                    else None
                ),
                "text": text,
            }
            try:
                card_paths = [] if index_text else card_mod.render_cards(report, store.data_dir())
                report["card_files"] = [str(p.relative_to(store.data_dir())) for p in card_paths]
                report["card_file"] = report["card_files"][0] if report["card_files"] else ""
            except Exception as exc:  # noqa: BLE001
                report["card_file"] = ""
                report["card_files"] = []
                plugin.logger.warning(f"[ai_daily] 卡片渲染失败，将只发文字: {type(exc).__name__}: {exc}")
            targets = chat_keys(cfg, 'daily') if push else []
            current = store.load_state()
            current['daily_commit'] = dict(report=report, push=push, targets=targets, source_scan=scan)
            current['daily_source_errors'] = state.get('daily_source_errors', [])
            store.save_state(current)
            _commit_daily()
            push_errors = await _deliver_daily(cfg, datetime.now(TZ)) if push and targets else []
            if push and not targets:
                push_errors = ['没有推送目标']
            plugin.logger.info(
                f"[ai_daily] 日报完成 date={date_str} official={len(official)} "
                f"items={len(report['items'])} tencent={bool(tencent)} group={group_name} "
                f"llm_error={bool(llm_error)} push_errors={len(push_errors)}"
            )
            return {
                "ok": True,
                "date": date_str,
                "report": report,
                "push_errors": push_errors,
                "official_count": len(official),
                "reference_date": (tencent or {}).get("date") or "",
                "model_group": group_name,
                "llm_error": llm_error,
                "card_file": report.get("card_file") or "",
            }
        except Exception as exc:  # noqa: BLE001
            current = store.load_state()
            if current.get('daily_commit') or current.get('last_success_ts') != state.get('last_success_ts'):
                raise
            _record_daily_scan(current, scan, False)
            if trigger == 'auto':
                current['daily_failures'] = 1 + (current.get('daily_failures', 0) if current.get('daily_failure_date') == date_str else 0)
                current['daily_failure_date'] = date_str
                current['last_failure_ts'] = time.time()
            for key in ('daily_retry_input', 'daily_source_errors'):
                if key in state:
                    current[key] = state[key]
            current['last_error'] = str(exc)[:160] if isinstance(exc, RuntimeError) else type(exc).__name__
            store.save_state(current)
            plugin.logger.warning(f"[ai_daily] 日报生成失败: {current['last_error']}")
            raise


def _weekly_due(cfg, now, state):
    """Return the target Sunday. Only new, explicitly recorded failures carry over."""
    offset = (now.isoweekday() - int(cfg.WEEKLY_WEEKDAY)) % 7
    scheduled = now.replace(hour=int(cfg.WEEKLY_HOUR), minute=int(cfg.WEEKLY_MINUTE),
                            second=0, microsecond=0)
    if offset > 1 or now < scheduled:
        return None
    run_day = now.date() - timedelta(days=offset)
    end = run_day - timedelta(days=run_day.isoweekday())
    period = end.isoformat()
    if offset and state.get('weekly_retry_period') != period:
        return None
    if (state.get('weekly_completed_period') == period or state.get('last_weekly_push_date') == period
            or state.get('last_weekly_run_date') == run_day.isoformat() and not state.get('weekly_completed_period')):
        return None
    failed = state.get('weekly_failure_date')
    if failed in (run_day.isoformat(), now.date().isoformat()):
        if now.timestamp() - float(state.get('last_weekly_failure_ts') or 0) < 1800:
            return None
        if failed == now.date().isoformat() and state.get('weekly_failures', 0) >= (1 if offset else 3):
            return None
    return end


async def run_weekly_once(push: bool = False, trigger: str = "manual", *, scheduled=False) -> Dict[str, Any]:
    """Aggregate the previous completed calendar week (Mon-Sun) into a weekly report."""
    async with _RUN_LOCK:
        cfg = get_config()
        now = datetime.now(TZ)
        today = now.date()
        # Weekly is always the last completed Monday-Sunday week, never "this
        # partial week"; this keeps weekly and same-day daily from overlapping.
        this_monday = today - timedelta(days=today.isoweekday() - 1)
        end_day = this_monday - timedelta(days=1)
        state = store.load_state()
        if scheduled:
            end_day = _weekly_due(cfg, now, state)
            if not end_day:
                return {'ok': True, 'skipped': True}
            push = bool(getattr(cfg, 'WEEKLY_AUTO_PUSH', True))
        period = end_day.isoformat()
        if trigger == 'auto' and (state.get('weekly_completed_period') == period
                                  or state.get('last_weekly_push_date') == period
                                  or store.find_weekly(period)):
            return {'ok': True, 'skipped': True}
        start_day = end_day - timedelta(days=6)
        dates = [(start_day + timedelta(days=i)).isoformat() for i in range(7)]
        state["last_weekly_attempt_ts"] = now.timestamp()
        store.save_state(state)
        try:
            daily_reports = []
            for d in dates:
                rep = store.find_report(d)
                if rep:
                    daily_reports.append(rep)
            candidates = weekly_mod.build_candidates(daily_reports)
            fresh_added = 0
            # Daily reports for the target week may be missing (new install);
            # fetch official sources over a window covering that whole week.
            if len(daily_reports) < 3 or len(candidates) < 6:
                period_dt = datetime.combine(start_day, datetime.min.time(), tzinfo=TZ)
                lookback = max(168, int((now - period_dt).total_seconds() / 3600) + 24)
                try:
                    wcfg = cfg.model_copy(update={"LOOKBACK_HOURS": lookback, "MAX_OFFICIAL_ENTRIES": 120})
                except Exception:
                    import copy

                    wcfg = copy.copy(cfg)
                    try:
                        wcfg.LOOKBACK_HOURS = lookback
                        wcfg.MAX_OFFICIAL_ENTRIES = 120
                    except Exception:
                        pass
                official = await sources.collect_official(wcfg, now)
                official = [
                    it for it in official
                    if (sources._parse_dt(it.get("published")) is not None
                        and start_day <= sources._parse_dt(it.get("published")).astimezone(TZ).date() <= end_day)
                ]
                before = len(candidates)
                weekly_mod.add_official_candidates(candidates, official)
                fresh_added = max(0, len(candidates) - before)
            if not candidates:
                raise RuntimeError("没有找到本周可汇总的日报或官方候选")
            prompt = weekly_mod.build_prompt(candidates)
            llm_error = ""
            group_name = ""
            stage = '模型接口'
            try:
                raw_json, group_name = await asyncio.wait_for(weekly_mod.call_llm(prompt, cfg), timeout=240)
                stage = 'JSON 提取'
                data = report_mod._extract_json(raw_json)
                stage = '缺少条目数组' if not isinstance(data.get('items'), list) else '条目数组为空'
                if not isinstance(data.get('items'), list) or not data['items']:
                    raise ValueError('周报缺少有效条目')
                stage = '条目校验异常'
                validated = weekly_mod.validate_weekly(data, candidates, allow_fallback=False)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f'周报整理失败（{_failure_reason(stage, exc)}），未发布') from None
            if bool(getattr(cfg, "EVENT_STAMPS_ENABLED", False)):
                review_model, review_error = await event_review.review_event_types(
                    validated.get("items") or [], [], cfg
                )
            else:
                review_model, review_error = "", ""
                for it in validated.get("items") or []:
                    it["event_type"] = ""
                    it["version_label"] = ""
            text = weekly_mod.render_weekly_text(validated, start_day.isoformat(), end_day.isoformat(), group_name)
            text = report_mod.truncate(text, int(cfg.MAX_REPORT_CHARS))
            weekly_report: Dict[str, Any] = {
                "ok": True,
                "report_type": "weekly",
                "date": end_day.isoformat(),
                "period_start": start_day.isoformat(),
                "period_end": end_day.isoformat(),
                "period_label": f"{start_day.isoformat()} ~ {end_day.isoformat()}",
                "report_title": f"AI 前沿速递 · 周报（{start_day.isoformat()} ~ {end_day.isoformat()}）",
                "generated_at": now.isoformat(),
                "trigger": trigger,
                "model_group": group_name,
                "llm_error": llm_error,
                "event_review_model": review_model,
                "event_review_error": review_error,
                "event_review_pending_count": 0 if not bool(getattr(cfg, "EVENT_STAMPS_ENABLED", False)) else sum(
                    1 for it in validated.get("items") or [] if it.get("event_review_status") == "needs_review"
                ),
                "headline": validated.get("headline") or "",
                "overview": validated.get("overview") or "",
                "themes": validated.get("themes") or [],
                "watch": validated.get("watch") or [],
                "items": validated.get("items") or [],
                "tencent_only": [],
                "unverified": [],
                "text": text,
                "candidate_count": len(candidates),
                "daily_report_days": len(daily_reports),
                "fresh_official_added": fresh_added,
            }
            try:
                card_paths = card_mod.render_cards(weekly_report, store.data_dir())
                weekly_report["card_files"] = [str(p.relative_to(store.data_dir())) for p in card_paths]
                weekly_report["card_file"] = weekly_report["card_files"][0] if weekly_report["card_files"] else ""
            except Exception as exc:  # noqa: BLE001
                weekly_report["card_file"] = ""
                weekly_report["card_files"] = []
                plugin.logger.warning(f"[ai_daily] 周报卡片渲染失败: {type(exc).__name__}: {exc}")
            store.save_weekly(weekly_report, end_day.isoformat())
            state = store.load_state()
            state.pop('last_weekly_failure_ts', None)
            state.pop('weekly_failure_date', None)
            state.pop('weekly_retry_period', None)
            state['weekly_completed_period'] = period
            state.pop('last_weekly_push_error', None)
            state['weekly_failures'] = 0
            state.update(
                {
                    "last_weekly_run_date": today.isoformat(),
                    "last_weekly_success_ts": now.timestamp(),
                    "last_weekly_error": llm_error,
                    "last_weekly_period": weekly_report["period_label"],
                }
            )
            push_errors: List[str] = []
            if push:
                # Persist before sending: an interrupted delivery needs manual reconciliation.
                state['last_weekly_push_error'] = f'{period} 投递结果待确认'
                store.save_state(state)
                try:
                    push_errors = await push_report(weekly_report, cfg)
                except Exception:
                    push_errors = ['周报投递异常，需人工确认']
                state = store.load_state()
                state["last_weekly_push_ts"] = time.time()
                if push_errors:
                    state["last_weekly_push_error"] = "; ".join(push_errors)[:600]
                else:
                    state["last_weekly_push_date"] = end_day.isoformat()
                    state.pop("last_weekly_push_error", None)
            store.save_state(state)
            plugin.logger.info(
                f"[ai_daily] 周报完成 period={start_day}..{end_day} candidates={len(candidates)} "
                f"daily_days={len(daily_reports)} fresh={fresh_added} group={group_name} "
                f"llm_error={bool(llm_error)} push_errors={len(push_errors)}"
            )
            return {
                "ok": True,
                "report": weekly_report,
                "push_errors": push_errors,
                "candidate_count": len(candidates),
                "daily_report_days": len(daily_reports),
                "model_group": group_name,
                "llm_error": llm_error,
                "card_file": weekly_report.get("card_file") or "",
            }
        except Exception as exc:  # noqa: BLE001
            state = store.load_state()
            state['last_weekly_error'] = str(exc)[:160] if isinstance(exc, RuntimeError) else type(exc).__name__
            if trigger == 'auto':
                state['weekly_retry_period'] = period
                state['weekly_failures'] = 1 + (state.get('weekly_failures', 0) if state.get('weekly_failure_date') == today.isoformat() else 0)
                state['weekly_failure_date'] = today.isoformat()
                state['last_weekly_failure_ts'] = time.time()
            store.save_state(state)
            plugin.logger.warning(f"[ai_daily] 周报生成失败: {state['last_weekly_error']}")
            raise


ALERT_PROMPT = """你是严谨的中文 AI 快讯编辑。下面是从厂家官网 / 官方 RSS / 官方更新日志刚抓到的官方条目（不是传闻，不是普通评测）。
逐条评估全部候选。入选项按重要性排序放入 items，明确不合格的编号放入 rejected。每个编号只出现一次，不能遗漏。无法判断的编号不填入 rejected。

只有以下八类才可入选：
- new_model：全新模型、全新模型系列首次发布，或官方开启新模型内测
- major_version：现有模型的大版本升级
- minor_update：同一正式版本号内的 checkpoint/构建号或小版本迭代（如 v4.1 1017→v4.1 1214、v4.1→v4.2），有可感知能力更新但不是大版本
- major_capability：重大能力或重要功能上线（不是小优化）
- price_change：API 定价、订阅或计费变化
- retirement：官方宣布模型/API 下线、停用或退役
- open_weights：官方开源模型权重、代码或许可
- security：安全漏洞、数据泄露、服务中断或重大安全事故

普通研究博客、评测、观点、招聘、活动、例行小修小补、没有明确新模型/迭代/重大能力/价格变化/下线退役/开源/安全事件的内容都不要选。
严格只依据候选的标题和摘要，不要编造数字、链接或事实；不要选“传闻/据悉/爆料”类。

只能填这些 event_type 英文枚举值。每条必须给 ref，并在候选里存在；不能重复 ref。
当 event_type=major_version 时，必须从候选标题/摘要中确认并填写 version_label（只写短版本号，如 5.0、v4.1；找不到明确版本号就不要选 major_version）；其他类型 version_label 留空。
严格区分 new_model 和 major_version：既有模型系列的新一代/带版本号升级（如 Lyria 4、PixVerse V7、Gemini Decision 2）归 major_version，version_label 填版本号（如 4、v7、2）；只有全新命名的模型或系列首次发布（如 Gemini Titanium、MiniMax MIM）才归 new_model。
title 用简短中文标题（≤34字）；summary 用一句话说明发生了什么、为什么重要（≤85字）。
严格输出 JSON（不要 Markdown 代码块、不要解释）：
{"items": [{"ref": "A1", "event_type": "new_model", "version_label": "", "title": "短标题", "summary": "快讯摘要"}], "rejected": ["A2"]}

===== 候选官方条目 =====
"""


def _alert_quiet(now: datetime, cfg: Any) -> bool:
    start = int(getattr(cfg, "ALERT_QUIET_START", 23) or 0)
    end = int(getattr(cfg, "ALERT_QUIET_END", 7) or 0)
    if start == end:
        return False
    h = now.hour
    return start <= h < end if start < end else (h >= start or h < end)


def _alert_candidate_block(candidates: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for it in candidates:
        lines.append(
            f"[{it.get('ref')}] {it.get('vendor_hint') or '未知厂家'} | {it.get('source_name') or '官方'} | "
            f"{it.get('title') or ''} | {str(it.get('published') or '')[:19]} | {it.get('url') or ''}\n"
            f"摘要：{report_mod._short(it.get('summary') or '', 700)}"
        )
    return "\n\n".join(lines)


async def _select_alert_items(cfg: Any, candidates: List[Dict[str, Any]]) -> tuple[List[Dict[str, Any]], str, set[str]]:
    prompt = ALERT_PROMPT + _alert_candidate_block(candidates)
    raw_json, group_name = await asyncio.wait_for(report_mod.call_llm(prompt, cfg), timeout=180)
    data = report_mod._extract_json(raw_json)
    rows = data.get("items")
    if not isinstance(rows, list):
        raise ValueError("快讯筛选结果没有 items 数组")
    by_ref = {str(c.get("ref")): c for c in candidates}
    rejected = data.get("rejected", [])
    if not isinstance(rejected, list):
        raise ValueError("快讯 rejected 格式异常")
    refs = [str(x).strip().strip("[]") for x in rejected]
    refs += [str(row.get("ref") or "").strip().strip("[]") for row in rows if isinstance(row, dict)]
    if len(refs) != len(set(refs)) or not set(refs).issubset(by_ref):
        raise ValueError("快讯编号重复、冲突或越界")
    chosen: List[Dict[str, Any]] = []
    used_refs: set[str] = set()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        ref = str(raw.get("ref") or "").strip().strip("[]")
        cand = by_ref.get(ref)
        if cand is None or ref in used_refs:
            continue
        event_type = report_mod.normalize_event_type(raw.get("event_type"))
        if not event_type:
            continue
        title = report_mod._short(raw.get("title") or cand.get("title") or "", 80)
        summary = report_mod._short(raw.get("summary") or cand.get("summary") or "", 170)
        version_label = report_mod.normalize_version_label(raw.get("version_label"))
        if event_type == "major_version" and not version_label:
            version_label = report_mod.extract_version_label(title, summary, cand.get("title") or "")
        if event_type != "major_version":
            version_label = ""
        if not title or not summary:
            continue
        used_refs.add(ref)
        chosen.append(
            {
                "bucket": "new_model" if event_type == "new_model" else "upgrade" if event_type == "major_version" else "official_tech",
                "event_type": event_type,
                "version_label": version_label,
                "vendor": report_mod._short(cand.get("vendor_hint") or "官方", 40),
                "model_name": title,
                "what_it_does": summary,
                "improvements": [],
                "official_refs": [ref],
                "official_sources": [
                    {
                        "ref": ref,
                        "source_name": cand.get("source_name") or "官方",
                        "title": cand.get("title") or "",
                        "url": cand.get("url") or "",
                        "published": cand.get("published") or "",
                    }
                ],
                "tencent_quote": "",
                "tencent_match": False,
                "confidence": conf_mod.OFFICIAL,
                "confidence_label": conf_mod.label(conf_mod.OFFICIAL),
            }
        )
        if len(chosen) >= 8:
            break
    if chosen and bool(getattr(cfg, "EVENT_STAMPS_ENABLED", False)):
        await event_review.review_event_types(chosen, candidates, cfg)
        chosen = [it for it in chosen if it.get("event_type")]
    return chosen, group_name, {str(x).strip().strip("[]") for x in rejected}


def _render_alert_text(report: Dict[str, Any]) -> str:
    gdt = datetime.fromisoformat(str(report.get("generated_at") or ""))
    lines = [f"⚡ {report.get('report_title') or 'AI 前沿速递 · 快讯'}", f"{gdt:%m-%d %H:%M} · 官方来源"]
    for idx, it in enumerate(report.get("items") or [], 1):
        label = report_mod.EVENT_LABELS.get(str(it.get("event_type") or ""), "")
        lines.append("")
        lines.append(
            f"{idx}. " + (f"【{label}】" if label else "") + f"{it.get('vendor') or '官方'} · {it.get('model_name') or ''}"
        )
        if it.get("what_it_does"):
            lines.append(f"   {it['what_it_does']}")
        for s in (it.get("official_sources") or [])[:1]:
            lines.append(f"   官方：{s.get('source_name') or '官方'} · {s.get('url') or ''}")
    lines.append("")
    lines.append(conf_mod.ALERT_NOTE)
    return "\n".join(lines).strip()


_ALERT_BACKOFF_SECONDS = (60, 300, 900, 1800)
_ALERT_TTL = timedelta(hours=24)


def _alert_expiry(value, now):
    stamp = sources._parse_dt(value)
    if not stamp or stamp > now + timedelta(minutes=5):
        return '时间无效'
    return '快讯已过期' if now - stamp >= _ALERT_TTL else ''


async def check_alerts_once(cfg: Any = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Scan official increments and keep a durable alert outbox.

    The alert pipeline has its own scan watermark and does not advance it from
    the daily report's last_success_ts. Candidates go pending -> qualified or
    checked(ignored); a selected alert batch lives in the outbox until every
    target has received it. Outbox retries use their own backoff.
    """
    async with _ALERT_LOCK:
        cfg = cfg or get_config()
        now = now or datetime.now(TZ)
        scan_started_ts = now.timestamp()
        started = time.monotonic()
        is_quiet = _alert_quiet(now, cfg)
        state = store.load_state()
        state["last_alert_attempt_ts"] = scan_started_ts
        store.save_state(state)
        errors: List[str] = []
        delivered_titles: List[str] = []
        new_count = 0
        def save_status() -> None:
            current = store.load_state()
            current.update({k: v for k, v in state.items() if k.startswith("last_alert_")})
            store.save_state(current)

        try:
            alert_state = store.load_alert_state()
            checked = alert_state["checked"]
            sent = alert_state["sent"]
            pending = alert_state["pending"]
            qualified = alert_state["qualified"]
            outbox = alert_state["outbox"]
            failed = alert_state["failed"]

            # Do not let a long outage turn yesterday's queue into new alerts.
            for key, rec in list(pending.items()):
                if _alert_expiry(rec.get('queued_at'), now):
                    checked[key] = now.isoformat()
                    pending.pop(key)
                    errors.append('快讯待判定候选超期或时间无效')
            for item in list(qualified):
                src = (item.get('official_sources') or [{}])[0]
                if _alert_expiry(item.get('queued_at') or src.get('published'), now):
                    qualified.remove(item)
                    checked[store.official_fingerprint(src.get('url'), src.get('title'))] = now.isoformat()
                    errors.append('快讯候选超期或时间无效')
            for entry in list(outbox):
                reason = _alert_expiry((entry.get('report') or {}).get('generated_at'), now)
                if reason:
                    entry.update(reason=reason, last_error=reason)
                    failed.append(entry)
                    outbox.remove(entry)
                    errors.append(reason)
            store.save_alert_state(alert_state)

            async def deliver_outbox() -> None:
                for entry in list(outbox):
                    if float(entry.get("next_try_ts") or 0) > scan_started_ts:
                        continue
                    targets = list(entry.get("targets") or [])
                    if not targets:
                        entry.update(reason='无目标', last_error='无目标')
                        failed.append(entry)
                        outbox.remove(entry)
                        errors.append("快讯目标为空，转待人工处理")
                        store.save_alert_state(alert_state)
                        continue
                    entry_errors: List[str] = []
                    for target in targets:
                        if _alert_quiet(now + timedelta(seconds=time.monotonic() - started), cfg):
                            return
                        if target not in chat_keys(cfg, "daily"):
                            entry_errors.append('订阅已取消')
                            entry['targets'].remove(target)
                            entry['cancelled'] = int(entry.get('cancelled', 0)) + 1
                            store.save_alert_state(alert_state)
                            continue
                        try:
                            errs = await asyncio.wait_for(_push_queued(entry, cfg, target,
                                lambda: store.save_alert_state(alert_state)), timeout=60)
                        except Exception as exc:  # noqa: BLE001
                            errs = [_delivery_reason(exc)]
                        if errs:
                            entry_errors.append(_delivery_reason(error_text=str(errs[-1])))
                        else:
                            entry["targets"].remove(target)
                            if entry["targets"]:
                                store.save_alert_state(alert_state)
                    entry["attempts"] = int(entry.get("attempts") or 0) + 1
                    if entry["targets"]:
                        entry['reason'] = next((r for r in entry_errors if r != '订阅已取消'), '投递失败')
                        entry["last_error"] = "; ".join(dict.fromkeys(entry_errors))[:400]
                        idx = min(int(entry["attempts"]) - 1, len(_ALERT_BACKOFF_SECONDS) - 1)
                        entry["next_try_ts"] = scan_started_ts + _ALERT_BACKOFF_SECONDS[idx]
                        errors.extend(entry_errors)
                        if entry["attempts"] > len(_ALERT_BACKOFF_SECONDS):
                            failed.append(entry)
                            outbox.remove(entry)
                            plugin.logger.warning("[ai_daily] 快讯重试耗尽，未送达目标已保留待处理")
                    elif entry.get('cancelled'):
                        entry.update(reason='订阅已取消', last_error='订阅已取消')
                        failed.append(entry)
                        outbox.remove(entry)
                        errors.append('订阅已取消')
                    else:
                        outbox.remove(entry)
                        for fp in entry.get("fingerprints") or []:
                            checked[fp] = now.isoformat()
                            sent[fp] = now.isoformat()
                        items = (entry.get("report") or {}).get("items") or []
                        delivered_titles.extend(str(it.get("model_name") or "") for it in items[:3])
                        state["last_alert_sent_ts"] = scan_started_ts
                        state["last_alert_titles"] = [it.get("model_name") or "" for it in items[:3]]
                    store.save_alert_state(alert_state)

            if not is_quiet:
                await deliver_outbox()
                save_status()

            # Queue snapshot is authoritative. Use the old progress only on migration.
            last_scan = float(alert_state.get("scan_ts", state.get("last_alert_scan_ts")) or 0)
            since = (
                datetime.fromtimestamp(last_scan, TZ)
                if last_scan
                else now - timedelta(hours=int(getattr(cfg, "LOOKBACK_HOURS", 48) or 48))
            )
            # Do not replay earlier issues on upgrade. Grow overlap from the cutover.
            floor = alert_state.setdefault('overlap_floor', since.timestamp())
            cursors = alert_state.setdefault('source_cursors', {})
            starts = {s['id']: max(datetime.fromtimestamp(cursors.get(s['id'], last_scan or floor), TZ)
                                    - timedelta(hours=6), datetime.fromtimestamp(floor, TZ),
                                    now - timedelta(hours=max(48, int(cfg.LOOKBACK_HOURS))))
                      for s in sources.OFFICIAL_SOURCES}
            failed_sources: List[str] = []
            try:
                official = await sources.collect_official(cfg, now, since=since, failed_sources=failed_sources,
                                                          source_starts=starts)
            except Exception as exc:
                official = []
                failed_sources.extend(starts)
            else:
                failed_ids = {v.split(':')[0] for v in failed_sources}
                for name in starts:
                    if name not in failed_ids:
                        cursors[name] = scan_started_ts
            state['last_alert_source_errors'] = failed_sources
            alert_state['source_pending'] = sorted({v.partition(':')[0] for v in failed_sources})
            queued_in_outbox = {
                fp for entry in outbox + failed for fp in (entry.get("fingerprints") or [])
            }
            for item in qualified:
                src = (item.get("official_sources") or [{}])[0]
                fp = store.official_fingerprint(src.get("url"), src.get("title"))
                if fp:
                    queued_in_outbox.add(fp)
            for it in official:
                key = store.official_fingerprint(it.get("url"), it.get("title"))
                if not key or key in sent or key in checked or key in pending or key in queued_in_outbox:
                    continue
                candidate = {k: v for k, v in it.items() if k != "ref"}
                if not candidate.get("url") or not candidate.get("title"):
                    continue
                pending[key] = {
                    "candidate": candidate,
                    "queued_at": now.isoformat(),
                    "model_attempts": 0,
                    "last_error": "",
                }
                new_count += 1
            if failed_sources:
                errors.append("快讯部分来源失败：" + ",".join(failed_sources))
                alert_state["scan_ts"] = since.timestamp()
            else:
                alert_state["scan_ts"] = scan_started_ts
                state["last_alert_scan_success_ts"] = scan_started_ts
            store.save_alert_state(alert_state)
            state["last_alert_scan_ts"] = alert_state["scan_ts"]
            state["last_alert_checked_at"] = now.isoformat()
            save_status()

            pending_keys = list(pending)[:8]
            if pending_keys:
                model_candidates: List[Dict[str, Any]] = []
                for idx, key in enumerate(pending_keys, 1):
                    cand = dict(pending[key].get("candidate") or {})
                    cand["ref"] = f"A{idx}"
                    model_candidates.append(cand)
                try:
                    qualified_items, group_name, rejected = await _select_alert_items(cfg, model_candidates)
                except Exception as exc:  # noqa: BLE001
                    error = type(exc).__name__
                    errors.append(f"alert select: {error}")
                    for key in pending_keys:
                        rec = pending.pop(key)
                        pending[key] = rec
                        rec["model_attempts"] = int(rec.get("model_attempts") or 0) + 1
                        rec["last_error"] = error[:200]
                else:
                    alert_state["last_model_group"] = group_name
                    qualified_by_fp: Dict[str, Dict[str, Any]] = {}
                    for item in qualified_items:
                        src = (item.get("official_sources") or [{}])[0]
                        fp = store.official_fingerprint(src.get("url"), src.get("title"))
                        if fp in pending_keys:
                            qualified_by_fp[fp] = item
                    if qualified_items and not qualified_by_fp:
                        errors.append("alert select: 返回的候选 ref 都无法对应到待处理条目")
                    else:
                        for idx, key in enumerate(pending_keys, 1):
                            if f"A{idx}" in rejected:
                                checked[key] = now.isoformat()
                                pending.pop(key, None)
                            elif key not in qualified_by_fp:
                                rec = pending.pop(key)
                                rec["model_attempts"] = rec.get("model_attempts", 0) + 1
                                rec["last_error"] = "缺少有效判定"
                                pending[key] = rec
                                errors.append(f"快讯 A{idx} 未判定，保留候选")
                        for fp, item in qualified_by_fp.items():
                            item['queued_at'] = pending.pop(fp)['queued_at']
                            qualified.append(item)
                        state["last_alert_model_ok_ts"] = scan_started_ts
                store.save_alert_state(alert_state)
                save_status()

            if not is_quiet and qualified:
                batch = [dict(it) for it in qualified[:3]]
                label = report_mod.EVENT_LABELS.get(str(batch[0].get("event_type") or ""), "")
                headline = batch[0]["model_name"] if len(batch) == 1 else f"{len(batch)} 条官方新动态"
                if label and len(batch) == 1:
                    headline = f"{label}｜{headline}"
                report = {
                    "ok": True,
                    "report_type": "alert",
                    "date": now.date().isoformat(),
                    "report_title": f"AI 前沿速递 · 快讯 · {now:%Y-%m-%d %H:%M}",
                    "generated_at": now.isoformat(),
                    "trigger": "alert",
                    "model_group": str(alert_state.get("last_model_group") or ""),
                    "headline": report_mod._short(headline, 62),
                    "overview": f"官方来源刚发布 · {now:%m-%d %H:%M} · 官方一手独立成立，不等待二手日报对照",
                    "items": batch,
                    "official": batch,
                    "tencent_only": [],
                    "unverified": [],
                }
                report["text"] = _render_alert_text(report)
                if not bool(getattr(cfg, "EVENT_STAMPS_ENABLED", False)):
                    for it in report["items"]:
                        it["event_type"] = ""
                        it["version_label"] = ""
                try:
                    paths = card_mod.render_cards(report, store.data_dir())
                    report["card_files"] = [str(p.relative_to(store.data_dir())) for p in paths]
                    report["card_file"] = report["card_files"][0] if report["card_files"] else ""
                except Exception as exc:  # noqa: BLE001
                    errors.append('卡片异常')
                store.save_alert_report(report)
                targets = chat_keys(cfg, "daily")
                if not targets:
                    errors.append("alert: 没有推送目标")
                else:
                    fps: List[str] = []
                    for item in batch:
                        src = (item.get("official_sources") or [{}])[0]
                        fp = store.official_fingerprint(src.get("url"), src.get("title"))
                        if fp:
                            fps.append(fp)
                    outbox.append({
                        "id": f"{int(scan_started_ts)}-{len(outbox) + 1}",
                        "report": report,
                        "targets": targets,
                        "fingerprints": fps,
                        "attempts": 0,
                        "next_try_ts": 0,
                        "last_error": "",
                    })
                    qualified = qualified[3:]
                    alert_state["qualified"] = qualified
                    store.save_alert_state(alert_state)

            if not is_quiet:
                await deliver_outbox()

            store.save_alert_state(alert_state)
            final_error = "; ".join(errors)
            if not final_error and outbox:
                final_error = _delivery_reason(error_text=str(outbox[0].get('reason') or ''))
            state.update(
                last_alert_checked_at=now.isoformat(),
                last_alert_error=final_error[:600],
                last_alert_pending_count=len(pending),
                last_alert_qualified_count=len(qualified),
                last_alert_outbox_count=len(outbox),
                last_alert_failed_count=len(failed),
            )
            save_status()
            plugin.logger.info(
                f"[ai_daily] 快讯检查：新候选 {new_count}，本轮送达 {len(delivered_titles)}，"
                f"pending {len(pending)}，qualified {len(qualified)}，outbox {len(outbox)}，错误 {len(errors)}"
            )
            return {
                "ok": not bool(errors),
                "candidates": new_count,
                "alerts": len(delivered_titles),
                "errors": errors,
                "titles": delivered_titles,
                "pending": len(pending),
                "qualified": len(qualified),
                "outbox": len(outbox),
            }
        except Exception as exc:  # noqa: BLE001
            err = '快讯状态读写或扫描异常'
            state = store.load_state()
            state.update(last_alert_attempt_ts=scan_started_ts, last_alert_error=err[:600])
            store.save_state(state)
            plugin.logger.warning(f"[ai_daily] 快讯检查异常: {err}")
            return {"ok": False, "candidates": 0, "alerts": 0, "errors": [err], "titles": []}


async def daily_loop() -> None:
    """Check every five minutes; run once after the configured local time."""
    await asyncio.sleep(20)
    while True:
        try:
            cfg = get_config()
            if cfg.ENABLED and cfg.AUTO_GENERATE and bool(getattr(plugin, "is_enabled", False)):
                now = datetime.now(TZ)
                today = now.date().isoformat()
                state = store.load_state()
                scheduled = now.replace(hour=int(cfg.PUSH_HOUR), minute=int(cfg.PUSH_MINUTE), second=0, microsecond=0)
                try:
                    if state.get('daily_commit') or state.get('daily_outbox'):
                        async with _RUN_LOCK:
                            _commit_daily()
                            if cfg.AUTO_PUSH:
                                await _deliver_daily(cfg, now)
                        state = store.load_state()
                    if now >= scheduled and _generation_due(state, today, now.timestamp()):
                        await run_once(push=bool(cfg.AUTO_PUSH), trigger="auto")
                except Exception as exc:
                    plugin.logger.warning(f'[ai_daily] 日报任务未完成：{type(exc).__name__}')
            if (
                cfg.ENABLED
                and bool(getattr(cfg, "ALERT_ENABLED", False))
                and bool(getattr(plugin, "is_enabled", False))
            ):
                now = datetime.now(TZ)
                state = store.load_state()
                interval = max(5, int(getattr(cfg, "ALERT_INTERVAL_MINUTES", 10) or 10)) * 60
                last_attempt = float(state.get("last_alert_attempt_ts") or 0)
                now_ts = time.time()
                due_outbox = (
                    not _alert_quiet(now, cfg)
                    and any(
                        float(entry.get("next_try_ts") or 0) <= now_ts
                        for entry in (store.load_alert_state().get("outbox") or [])
                    )
                )
                if (
                    not last_attempt
                    or now_ts - last_attempt >= interval
                    or due_outbox
                ):
                    await check_alerts_once(cfg=cfg, now=now)
            if (
                cfg.ENABLED
                and bool(getattr(cfg, "WEEKLY_ENABLED", False))
                and bool(getattr(plugin, "is_enabled", False))
            ):
                now = datetime.now(TZ)
                if _weekly_due(cfg, now, store.load_state()):
                    await run_weekly_once(trigger='auto', scheduled=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            try:
                plugin.logger.warning(f"[ai_daily] 自动日报循环异常: {type(exc).__name__}: {exc}")
            except Exception:
                pass
        await asyncio.sleep(300)


def start_loop() -> asyncio.Task:
    global _LOOP_TASK
    if _LOOP_TASK is None or _LOOP_TASK.done():
        _LOOP_TASK = asyncio.create_task(daily_loop())
    return _LOOP_TASK


async def stop_loop() -> None:
    global _LOOP_TASK
    t = _LOOP_TASK
    _LOOP_TASK = None
    if t and not t.done():
        t.cancel()
        try:
            await t
        except BaseException:  # noqa: BLE001
            pass
