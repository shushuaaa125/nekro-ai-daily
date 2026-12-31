"""AI 前沿速递面板与接口。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Body
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from . import health, service, source_stats, sources, store
from .panel_auth import panel_page, protected_router
from .plugin import get_config, plugin


@plugin.mount_router()
def create_router() -> APIRouter:
    shell = APIRouter()
    router = protected_router()

    @shell.get("/", include_in_schema=False)
    async def entry():
        return RedirectResponse(url=f"/plugins/{plugin.key}/panel")

    @shell.get("/panel", include_in_schema=False)
    async def panel():
        return panel_page('webui.html')

    @router.get("/api/status")
    async def api_status():
        cfg = get_config()
        state = store.load_state()
        latest = store.load_latest() or {}
        latest_weekly = store.load_latest_weekly() or {}
        subs = store.load_subscriptions().get("chats") or {}
        try:
            queue = store.load_alert_state()
        except (OSError, ValueError, AttributeError):
            queue = None
        return {
            "ok": True,
            "health": health.snapshot(cfg, state, latest, latest_weekly, datetime.now(service.TZ),
                                      store.find_report, queue),
            "source_health": source_stats.summary(sources.OFFICIAL_SOURCES, state, queue),
            "enabled": bool(cfg.ENABLED),
            "daily_pending_targets": sum(len(j.get('targets', [])) for j in state.get('daily_outbox', [])),
            "daily_failed_targets": len((state.get('daily_failed_delivery') or {}).get('targets', [])),
            "daily_failed_date": (state.get('daily_failed_delivery') or {}).get('date'),
            "auto_generate": bool(cfg.AUTO_GENERATE),
            "auto_push": bool(cfg.AUTO_PUSH),
            "push_style": str(cfg.PUSH_STYLE),
            "push_time": f"{int(cfg.PUSH_HOUR):02d}:{int(cfg.PUSH_MINUTE):02d}",
            "alert_enabled": bool(cfg.ALERT_ENABLED),
            "alert_interval_minutes": int(cfg.ALERT_INTERVAL_MINUTES),
            "alert_quiet_start": int(cfg.ALERT_QUIET_START),
            "alert_quiet_end": int(cfg.ALERT_QUIET_END),
            "push_chat_keys": service.chat_keys(cfg),
            "review_model_group": str(getattr(cfg, "REVIEW_MODEL_GROUP", "") or ""),
            "review_attempts": int(getattr(cfg, "REVIEW_ATTEMPTS", 3) or 3),
            "event_stamps_enabled": bool(getattr(cfg, "EVENT_STAMPS_ENABLED", False)),
            "lookback_hours": int(cfg.LOOKBACK_HOURS),
            "tencent_enabled": bool(cfg.ENABLE_TENCENT),
            "official_enabled": bool(cfg.ENABLE_OFFICIAL),
            "latest_date": latest.get("date") or "",
            "latest_generated_at": latest.get("generated_at") or "",
            "latest_headline": latest.get("headline") or "",
            "latest_model_group": latest.get("model_group") or "",
            "latest_llm_error": latest.get("llm_error") or "",
            "latest_item_count": len(latest.get("items") or []),
            "latest_event_review_model": latest.get("event_review_model") or "",
            "latest_event_review_error": latest.get("event_review_error") or "",
            "latest_event_review_pending_count": int(latest.get("event_review_pending_count") or 0),
            "latest_event_review_uncovered_count": int(latest.get("event_review_uncovered_count") or 0),
            "weekly_enabled": bool(cfg.WEEKLY_ENABLED),
            "weekly_weekday": int(cfg.WEEKLY_WEEKDAY),
            "weekly_time": f"{int(cfg.WEEKLY_HOUR):02d}:{int(cfg.WEEKLY_MINUTE):02d}",
            "latest_weekly_period": latest_weekly.get("period_label") or "",
            "latest_weekly_headline": latest_weekly.get("headline") or "",
            "subscription_count": len(subs),
            "state": {
                k: state.get(k)
                for k in (
                    "last_run_date",
                    "last_success_ts",
                    "last_attempt_ts",
                    "last_failure_ts",
                    "daily_failures",
                    "daily_no_news_date",
                    "daily_source_errors",
                    "last_alert_source_errors",
                    "last_error",
                    "last_push_date",
                    "last_push_ts",
                    "last_push_error",
                    "last_alert_attempt_ts",
                    "last_alert_scan_ts",
                    "last_alert_scan_success_ts",
                    "last_alert_checked_at",
                    "last_alert_model_ok_ts",
                    "last_alert_error",
                    "last_alert_sent_ts",
                    "last_alert_titles",
                    "last_alert_pending_count",
                    "last_alert_qualified_count",
                    "last_alert_outbox_count",
                    "last_alert_failed_count",
                    "last_weekly_run_date",
                    "last_weekly_success_ts",
                    "last_weekly_error",
                    "last_weekly_period",
                    "last_weekly_push_date",
                    "last_weekly_push_ts",
                    "last_weekly_push_error",
                )
                if k in state
            },
        }

    @router.get("/api/subscriptions")
    async def api_subscriptions():
        chats = (store.load_subscriptions().get("chats") or {})
        rows = []
        for k, v in chats.items():
            if not isinstance(v, dict):
                continue
            rows.append(
                {
                    "chat_key": k,
                    "enabled": bool(v.get("enabled", True)),
                    "daily": bool(v.get("daily", True)),
                    "weekly": bool(v.get("weekly", True)),
                    "chat_type": v.get("chat_type") or ("group" if "group" in k.lower() else "private"),
                    "subscribed_at": v.get("subscribed_at") or "",
                    "subscribed_by": v.get("subscribed_by") or "",
                }
            )
        rows.sort(key=lambda x: x.get("subscribed_at") or "", reverse=True)
        return {"ok": True, "subscriptions": rows}

    @router.post("/api/subscriptions/remove")
    async def api_unsubscribe(chat_key: str):
        data = store.load_subscriptions()
        chats = data.setdefault("chats", {})
        if chat_key not in chats:
            return JSONResponse(status_code=404, content={"ok": False, "error": "没有这个订阅"})
        chats.pop(chat_key, None)
        store.save_subscriptions(data)
        return {"ok": True}


    @router.get("/api/latest")
    async def api_latest():
        report = store.load_latest()
        if not report:
            return {"ok": False, "error": "还没有日报。点“立即生成”或等定时任务。"}
        return {"ok": True, "report": report}

    @router.get("/api/card")
    async def api_card(date: str = ""):
        report = store.find_report(date) if date else store.load_latest()
        if not report:
            return JSONResponse(status_code=404, content={"ok": False, "error": "还没有日报"})
        rel = str(report.get("card_file") or "").strip()
        if not rel:
            return JSONResponse(status_code=404, content={"ok": False, "error": "这份日报没有卡片图"})
        path = Path(rel)
        if not path.is_absolute():
            path = store.data_dir() / path
        if not path.exists():
            return JSONResponse(status_code=404, content={"ok": False, "error": "卡片文件不存在"})
        return FileResponse(str(path), media_type="image/png", headers={"Cache-Control": "no-store"})

    @router.get("/api/history")
    async def api_history(limit: int = 14):
        return {"ok": True, "history": store.list_history(max(1, min(limit, 60)))}

    @router.post("/api/run")
    async def api_run(push: int = 0, trigger: str = "panel"):
        try:
            result = await service.run_once(push=bool(push), trigger=trigger)
            report = result.get("report") or {}
            return {
                "ok": True,
                "date": result.get("date"),
                "skipped": bool(result.get("skipped")),
                "official_count": result.get("official_count"),
                "reference_date": result.get("reference_date"),
                "model_group": result.get("model_group"),
                "llm_error": result.get("llm_error") or "",
                "push_errors": result.get("push_errors") or [],
                "text": report.get("text") or "",
                "headline": report.get("headline") or "",
            }
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=500, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    @router.get("/api/alert/latest")
    async def api_alert_latest():
        report = store.load_latest_alert()
        if not report:
            return {"ok": False, "error": "还没有快讯"}
        return {"ok": True, "report": report}

    @router.post("/api/alert/push")
    async def api_alert_push(chat_key: str = ""):
        report = store.load_latest_alert()
        if not report:
            return JSONResponse(status_code=404, content={"ok": False, "error": "还没有快讯"})
        try:
            errors = await service.push_report(report, get_config(), keys=[chat_key] if chat_key else None)
            return {"ok": not errors, "push_errors": errors}
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=500, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    @router.post("/api/push")
    async def api_push(date: str = "", chat_key: str = ""):
        try:
            keys = [chat_key] if chat_key else None
            if date:
                report = store.find_report(date)
                if not report:
                    return JSONResponse(status_code=404, content={"ok": False, "error": f"找不到日报 {date}"})
                errors = await service.push_report(report, get_config(), keys=keys)
                return {"ok": not errors, "push_errors": errors, "date": date}
            if chat_key:
                report = store.load_latest()
                if not report:
                    return JSONResponse(status_code=404, content={"ok": False, "error": "还没有日报"})
                errors = await service.push_report(report, get_config(), keys=keys)
                return {"ok": not errors, "push_errors": errors, "date": report.get("date") or ""}
            errors = await service.push_latest_now()
            return {"ok": not errors, "push_errors": errors}
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=500, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    @router.post("/api/send_text")
    async def api_send_text(chat_key: str, text: str):
        if not chat_key or not text:
            return JSONResponse(status_code=400, content={"ok": False, "error": "chat_key 和 text 不能为空"})
        try:
            from nekro_agent.api import message as message_api
            from nekro_agent.schemas.agent_ctx import AgentCtx

            ctx = await AgentCtx.create_by_chat_key(chat_key=chat_key)
            await message_api.send_text(chat_key, text, ctx, record=False)
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=500, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    @router.get("/api/weekly/latest")
    async def api_weekly_latest():
        report = store.load_latest_weekly()
        if not report:
            return {"ok": False, "error": "还没有周报。点“生成周报”或等周一 09:00 自动任务。"}
        return {"ok": True, "report": report}

    @router.get("/api/weekly/history")
    async def api_weekly_history(limit: int = 12):
        return {"ok": True, "history": store.list_weekly_history(max(1, min(limit, 52)))}

    @router.get("/api/weekly/card")
    async def api_weekly_card(date: str = ""):
        report = store.find_weekly(date) if date else store.load_latest_weekly()
        if not report:
            return JSONResponse(status_code=404, content={"ok": False, "error": "还没有周报"})
        rel = str(report.get("card_file") or "").strip()
        if not rel:
            return JSONResponse(status_code=404, content={"ok": False, "error": "这份周报没有卡片图"})
        path = Path(rel)
        if not path.is_absolute():
            path = store.data_dir() / path
        if not path.exists():
            return JSONResponse(status_code=404, content={"ok": False, "error": "周报卡片文件不存在"})
        return FileResponse(str(path), media_type="image/png", headers={"Cache-Control": "no-store"})

    @router.post("/api/weekly/run")
    async def api_weekly_run(push: int = 0, trigger: str = "panel"):
        try:
            result = await service.run_weekly_once(push=bool(push), trigger=trigger)
            rep = result.get("report") or {}
            return {
                "ok": True,
                "period_label": rep.get("period_label") or "",
                "candidate_count": result.get("candidate_count"),
                "daily_report_days": result.get("daily_report_days"),
                "model_group": result.get("model_group"),
                "llm_error": result.get("llm_error") or "",
                "push_errors": result.get("push_errors") or [],
                "text": rep.get("text") or "",
                "headline": rep.get("headline") or "",
            }
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=500, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    @router.post("/api/weekly/push")
    async def api_weekly_push(chat_key: str = ""):
        try:
            if chat_key:
                report = store.load_latest_weekly()
                if not report:
                    return JSONResponse(status_code=404, content={"ok": False, "error": "还没有周报"})
                errors = await service.push_report(report, get_config(), keys=[chat_key])
                return {"ok": not errors, "push_errors": errors, "period": report.get("period_label") or ""}
            errors = await service.push_latest_weekly_now()
            return {"ok": not errors, "push_errors": errors}
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=500, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    shell.include_router(router)
    return shell
