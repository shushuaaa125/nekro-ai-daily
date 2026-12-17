"""AI 前沿速递：抓取 → 整理 → 校验 → 保存 → 推送。"""

from __future__ import annotations

import asyncio
import shutil
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import report as report_mod
from . import card as card_mod
from . import weekly as weekly_mod
from . import sources, store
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
            errors.append(f"{key}: 找不到会话 {type(exc).__name__}: {exc}")
            continue
        for i, chunk in enumerate(chunks, 1):
            try:
                await message_api.send_text(key, chunk, ctx, record=False)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{key} [{i}/{len(chunks)}]: {type(exc).__name__}: {exc}")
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
            errors.append(f"{key}: {type(exc).__name__}: {exc}")
    return errors


async def push_report(report: Dict[str, Any], cfg: Any, keys: Optional[List[str]] = None) -> List[str]:
    style = str(getattr(cfg, "PUSH_STYLE", "card") or "card")
    if keys is None:
        kind = "weekly" if str(report.get("report_type") or "") == "weekly" else "daily"
        keys = chat_keys(cfg, kind)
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
                else:
                    store.save_report(report, str(report.get("date") or ""))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"card: {type(exc).__name__}: {exc}")
        if card_paths and all(p.exists() for p in card_paths):
            card_errors: List[str] = []
            for card_path in card_paths:
                card_errors.extend(await push_card(card_path, cfg, keys=keys))
            errors.extend(card_errors)
            card_ok = not card_errors
    if style in ("text", "both"):
        errors.extend(await push_text(str(report.get("text") or ""), cfg, keys=keys))
    elif style == "card" and not card_ok:
        # Don't lose the report if image generation/sending fails.
        errors.extend(await push_text(str(report.get("text") or ""), cfg, keys=keys))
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


async def run_once(push: bool = False, trigger: str = "manual", ignore_auto_flag: bool = True) -> Dict[str, Any]:
    """Generate a report now (serialized). Raises on unrecoverable errors."""
    async with _RUN_LOCK:
        cfg = get_config()
        now = datetime.now(TZ)
        date_str = now.date().isoformat()
        state = store.load_state()
        state["last_attempt_ts"] = now.timestamp()
        store.save_state(state)
        try:
            seen = _ensure_seen_initialized(store.load_seen())
            last_success = state.get("last_success_ts")
            since = None
            if last_success:
                try:
                    since = datetime.fromtimestamp(float(last_success), TZ)
                except Exception:
                    since = None
            official: List[Dict[str, Any]] = []
            if cfg.ENABLE_OFFICIAL:
                official = await sources.collect_official(cfg, now, since=since)
                seen_urls = seen.get("urls") or {}
                official = [
                    it for it in official
                    if store.official_fingerprint(it.get("url"), it.get("title")) not in seen_urls
                ]
            tencent = None
            if cfg.ENABLE_TENCENT:
                tencent = await sources.find_tencent_article(cfg, now)
            if not official and not tencent:
                raise RuntimeError("官方来源与腾讯研究院对照都没有抓到内容")

            prompt = report_mod.build_prompt(date_str, official, tencent, cfg)
            llm_error = ""
            group_name = ""
            raw_json = ""
            try:
                raw_json, group_name = await asyncio.wait_for(report_mod.call_llm(prompt, cfg), timeout=240)
                data = report_mod._extract_json(raw_json)
                validated = report_mod.validate_report(data, official, tencent)
                if not validated["items"] and not validated["tencent_only"] and not validated["unverified"]:
                    raise ValueError("模型没有产出可验证的条目")
            except Exception as exc:  # noqa: BLE001
                llm_error = f"{type(exc).__name__}: {exc}"
                plugin.logger.warning(f"[ai_daily] 模型整理失败，降级为官方链接索引: {llm_error}")
                validated = report_mod.fallback_report(official, tencent, llm_error)
                group_name = "fallback"

            # A Tencent article can repeat yesterday's items; drop anything whose
            # title fingerprint was already reported.
            seen_titles = seen.get("titles") or {}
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

            text = report_mod.render_report(validated, date_str, official, tencent, group_name)
            text = report_mod.truncate(text, int(cfg.MAX_REPORT_CHARS))
            report = {
                "ok": True,
                "date": date_str,
                "report_title": f"AI 前沿速递 · {date_str}",
                "generated_at": now.isoformat(),
                "trigger": trigger,
                "model_group": group_name,
                "llm_error": llm_error,
                "headline": validated.get("headline") or "",
                "overview": validated.get("overview") or "",
                "items": validated.get("items") or [],
                "tencent_only": validated.get("tencent_only") or [],
                "unverified": validated.get("unverified") or [],
                "official": official,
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
                card_paths = card_mod.render_cards(report, store.data_dir())
                report["card_files"] = [str(p.relative_to(store.data_dir())) for p in card_paths]
                report["card_file"] = report["card_files"][0] if report["card_files"] else ""
            except Exception as exc:  # noqa: BLE001
                report["card_file"] = ""
                report["card_files"] = []
                plugin.logger.warning(f"[ai_daily] 卡片渲染失败，将只发文字: {type(exc).__name__}: {exc}")
            _mark_report_seen(seen, report, date_str)
            seen["updated_at"] = now.isoformat()
            store.save_seen(seen)
            store.save_report(report, date_str)
            state.update(
                {
                    "last_run_date": date_str,
                    "last_success_ts": now.timestamp(),
                    "last_error": llm_error,
                    "last_report_date": date_str,
                }
            )
            push_errors: List[str] = []
            if push:
                push_errors = await push_report(report, cfg)
                state["last_push_ts"] = time.time()
                if push_errors:
                    state["last_push_error"] = "; ".join(push_errors)[:600]
                else:
                    state["last_push_date"] = date_str
                    state.pop("last_push_error", None)
            store.save_state(state)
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
            state["last_error"] = f"{type(exc).__name__}: {exc}"
            state["last_failure_ts"] = time.time()
            store.save_state(state)
            plugin.logger.warning(f"[ai_daily] 日报生成失败: {state['last_error']}")
            raise


async def run_weekly_once(push: bool = False, trigger: str = "manual") -> Dict[str, Any]:
    """Aggregate the previous completed calendar week (Mon-Sun) into a weekly report."""
    async with _RUN_LOCK:
        cfg = get_config()
        now = datetime.now(TZ)
        today = now.date()
        # Weekly is always the last completed Monday-Sunday week, never "this
        # partial week"; this keeps weekly and same-day daily from overlapping.
        this_monday = today - timedelta(days=today.isoweekday() - 1)
        end_day = this_monday - timedelta(days=1)
        start_day = end_day - timedelta(days=6)
        dates = [(start_day + timedelta(days=i)).isoformat() for i in range(7)]
        state = store.load_state()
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
            try:
                raw_json, group_name = await asyncio.wait_for(weekly_mod.call_llm(prompt, cfg), timeout=240)
                data = report_mod._extract_json(raw_json)
                validated = weekly_mod.validate_weekly(data, candidates)
            except Exception as exc:  # noqa: BLE001
                llm_error = f"{type(exc).__name__}: {exc}"
                plugin.logger.warning(f"[ai_daily] 周报模型整理失败，降级为候选索引: {llm_error}")
                validated = weekly_mod.fallback_report(candidates, llm_error)
                group_name = "fallback"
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
                push_errors = await push_report(weekly_report, cfg)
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
            state["last_weekly_error"] = f"{type(exc).__name__}: {exc}"
            state["last_weekly_failure_ts"] = time.time()
            store.save_state(state)
            plugin.logger.warning(f"[ai_daily] 周报生成失败: {state['last_weekly_error']}")
            raise


ALERT_PROMPT = """你是严谨的中文 AI 快讯编辑。下面是从厂家官网 / 官方 RSS / 官方更新日志刚抓到的官方条目（不是传闻，不是普通评测）。
请只挑出值得立即通知读者的高信号事件，最多 3 条；宁缺毋滥，没有就返回空数组。

只有以下四类才可入选：
- new_model：全新模型、全新模型系列首次发布，或官方开启新模型内测
- major_version：现有模型的大版本升级
- major_capability：重大能力或重要功能上线（不是小优化）
- price_change：API 定价、订阅或计费变化

普通研究博客、评测、观点、招聘、活动、小修小补、没有明确新模型/重大能力/价格变化的内容都不要选。
严格只依据候选的标题和摘要，不要编造数字、链接或事实；不要选“传闻/据悉/爆料”类。

只能填这些 event_type 英文枚举值。每条必须给 ref，并在候选里存在；不能重复 ref。
title 用简短中文标题（≤34字）；summary 用一句话说明发生了什么、为什么重要（≤85字）。
严格输出 JSON（不要 Markdown 代码块、不要解释）：
{"items": [{"ref": "O1", "event_type": "new_model", "title": "短标题", "summary": "快讯摘要"}]}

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


async def _select_alert_items(cfg: Any, candidates: List[Dict[str, Any]]) -> tuple[List[Dict[str, Any]], str]:
    prompt = ALERT_PROMPT + _alert_candidate_block(candidates)
    raw_json, group_name = await asyncio.wait_for(report_mod.call_llm(prompt, cfg), timeout=180)
    data = report_mod._extract_json(raw_json)
    by_ref = {str(c.get("ref")): c for c in candidates}
    chosen: List[Dict[str, Any]] = []
    used_refs: set[str] = set()
    for raw in data.get("items") or []:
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
        if not title or not summary:
            continue
        used_refs.add(ref)
        chosen.append(
            {
                "bucket": "new_model" if event_type == "new_model" else "upgrade" if event_type == "major_version" else "official_tech",
                "event_type": event_type,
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
                "confidence": "official",
                "confidence_label": "官方一手 · 高",
            }
        )
        if len(chosen) >= 3:
            break
    return chosen, group_name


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
    lines.append("说明：官方来源快讯，尚未与腾讯研究院交叉确认。")
    return "\n".join(lines).strip()


async def check_alerts_once(cfg: Any = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Check official increments since the last alert scan and push only high-signal items.

    This uses its own watermark/check state and never changes the daily reporter's
    last_success_ts or seen.json. Daily and weekly scheduling stay unchanged.
    """
    async with _ALERT_LOCK:
        cfg = cfg or get_config()
        now = now or datetime.now(TZ)
        now_ts = now.timestamp()
        state = store.load_state()
        state["last_alert_attempt_ts"] = now_ts
        store.save_state(state)
        try:
            last_scan = float(state.get("last_alert_scan_ts") or 0)
            daily_ts = float(state.get("last_success_ts") or 0)
            since_ts = max(last_scan, daily_ts)
            if since_ts:
                since = datetime.fromtimestamp(since_ts, TZ)
            else:
                since = now - timedelta(hours=int(getattr(cfg, "LOOKBACK_HOURS", 48) or 48))
            official = await sources.collect_official(cfg, now, since=since)
            seen_urls = store.load_seen().get("urls") or {}
            alert_state = store.load_alert_state()
            checked = alert_state["checked"]
            candidates: List[Dict[str, Any]] = []
            for i, it in enumerate(official, 1):
                key = store.official_fingerprint(it.get("url"), it.get("title"))
                if not key or key in seen_urls or key in checked:
                    continue
                c = dict(it)
                c["ref"] = str(c.get("ref") or f"O{i}")
                candidates.append(c)

            if not candidates:
                state = store.load_state()
                state.update(
                    last_alert_scan_ts=now_ts,
                    last_alert_error="",
                    last_alert_checked_at=now.isoformat(),
                )
                store.save_state(state)
                return {"ok": True, "candidates": 0, "alerts": 0, "errors": []}

            alerts, group_name = await _select_alert_items(cfg, candidates)
            alert_state = store.load_alert_state()
            checked = alert_state["checked"]
            for c in candidates:
                key = store.official_fingerprint(c.get("url"), c.get("title"))
                if key:
                    checked[key] = now.isoformat()
            report: Optional[Dict[str, Any]] = None
            push_errors: List[str] = []
            if alerts:
                label = report_mod.EVENT_LABELS.get(str(alerts[0].get("event_type") or ""), "")
                headline = alerts[0]["model_name"] if len(alerts) == 1 else f"{len(alerts)} 条官方新动态"
                if label and len(alerts) == 1:
                    headline = f"{label}｜{headline}"
                report = {
                    "ok": True,
                    "report_type": "alert",
                    "date": now.date().isoformat(),
                    "report_title": f"AI 前沿速递 · 快讯 · {now:%Y-%m-%d %H:%M}",
                    "generated_at": now.isoformat(),
                    "trigger": "alert",
                    "model_group": group_name,
                    "headline": report_mod._short(headline, 62),
                    "overview": f"官方来源刚发布 · {now:%m-%d %H:%M} · 尚未与腾讯研究院 AI 速递对照",
                    "items": alerts,
                    "official": candidates,
                    "tencent_only": [],
                    "unverified": [],
                }
                report["text"] = _render_alert_text(report)
                try:
                    card_paths = card_mod.render_cards(report, store.data_dir())
                    report["card_files"] = [str(p.relative_to(store.data_dir())) for p in card_paths]
                    report["card_file"] = report["card_files"][0] if report["card_files"] else ""
                except Exception as exc:  # noqa: BLE001
                    push_errors.append(f"card: {type(exc).__name__}: {exc}")
                store.save_alert_report(report)
                keys = chat_keys(cfg, "daily")
                push_errors.extend(await push_report(report, cfg, keys=keys))
                if not push_errors:
                    for it in alerts:
                        for s in it.get("official_sources") or []:
                            key = store.official_fingerprint(s.get("url"), s.get("title"))
                            if key:
                                alert_state["sent"][key] = now.isoformat()

            store.save_alert_state(alert_state)
            state = store.load_state()
            state.update(
                last_alert_scan_ts=now_ts,
                last_alert_checked_at=now.isoformat(),
                last_alert_error="; ".join(push_errors)[:600],
            )
            if report is not None and not push_errors:
                state["last_alert_sent_ts"] = now_ts
                state["last_alert_titles"] = [it.get("model_name") or "" for it in report.get("items") or []][:3]
            store.save_state(state)
            plugin.logger.info(
                f"[ai_daily] 快讯检查：候选 {len(candidates)}，选中 {len(alerts)}，发送错误 {len(push_errors)}"
            )
            return {
                "ok": not bool(push_errors),
                "candidates": len(candidates),
                "alerts": len(alerts),
                "errors": push_errors,
                "titles": [it.get("model_name") for it in alerts],
            }
        except Exception as exc:  # noqa: BLE001
            state = store.load_state()
            state.update(last_alert_attempt_ts=now_ts, last_alert_error=f"{type(exc).__name__}: {exc}"[:600])
            store.save_state(state)
            plugin.logger.warning(f"[ai_daily] 快讯检查异常: {type(exc).__name__}: {exc}")
            return {"ok": False, "candidates": 0, "alerts": 0, "errors": [f"{type(exc).__name__}: {exc}"], "titles": []}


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
                last_fail = float(state.get("last_failure_ts") or 0)
                if (
                    now >= scheduled
                    and state.get("last_run_date") != today
                    and (not last_fail or time.time() - last_fail >= 1800)
                ):
                    await run_once(push=bool(cfg.AUTO_PUSH), trigger="auto")
            if (
                cfg.ENABLED
                and bool(getattr(cfg, "ALERT_ENABLED", False))
                and bool(getattr(plugin, "is_enabled", False))
            ):
                now = datetime.now(TZ)
                state = store.load_state()
                interval = max(15, int(getattr(cfg, "ALERT_INTERVAL_MINUTES", 60) or 60)) * 60
                last_attempt = float(state.get("last_alert_attempt_ts") or 0)
                if (
                    (not last_attempt or time.time() - last_attempt >= interval)
                    and not _alert_quiet(now, cfg)
                ):
                    await check_alerts_once(cfg=cfg, now=now)
            if (
                cfg.ENABLED
                and bool(getattr(cfg, "WEEKLY_ENABLED", False))
                and bool(getattr(plugin, "is_enabled", False))
            ):
                now = datetime.now(TZ)
                today = now.date().isoformat()
                state = store.load_state()
                if now.isoweekday() == int(cfg.WEEKLY_WEEKDAY):
                    scheduled_weekly = now.replace(
                        hour=int(cfg.WEEKLY_HOUR), minute=int(cfg.WEEKLY_MINUTE), second=0, microsecond=0
                    )
                    last_fail = float(state.get("last_weekly_failure_ts") or 0)
                    if (
                        now >= scheduled_weekly
                        and state.get("last_weekly_run_date") != today
                        and (not last_fail or time.time() - last_fail >= 1800)
                    ):
                        await run_weekly_once(push=bool(getattr(cfg, "WEEKLY_AUTO_PUSH", True)), trigger="auto")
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
