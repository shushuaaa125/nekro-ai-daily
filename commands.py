"""AI 前沿速递 · 群订阅自然语言指令。

四个指令（无需斜杠，兼容空格与中英文括号）：
  订阅<群号>AI前沿日报
  订阅<群号>AI前沿周报
  退订<群号>AI前沿日报
  退订<群号>AI前沿周报
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from nekro_agent.api import message as message_api
from nekro_agent.api.schemas import AgentCtx
from nekro_agent.core import config as na_config
from nekro_agent.schemas.signal import MsgSignal

from . import store
from .plugin import get_config, plugin
from .sources import TZ

_DAILY_PATTERN = re.compile(
    r"\s*订阅\s*[（(]?\s*(?P<group_id>\d{5,12})\s*[）)]?\s*"
    r"[Aa][Ii]\s*前沿\s*日报\s*[。.!！]?\s*"
)
_WEEKLY_PATTERN = re.compile(
    r"\s*订阅\s*[（(]?\s*(?P<group_id>\d{5,12})\s*[）)]?\s*"
    r"[Aa][Ii]\s*前沿\s*周报\s*[。.!！]?\s*"
)
_UNSUB_DAILY_PATTERN = re.compile(
    r"\s*退订\s*[（(]?\s*(?P<group_id>\d{5,12})\s*[）)]?\s*"
    r"[Aa][Ii]\s*前沿\s*日报\s*[。.!！]?\s*"
)
_UNSUB_WEEKLY_PATTERN = re.compile(
    r"\s*退订\s*[（(]?\s*(?P<group_id>\d{5,12})\s*[）)]?\s*"
    r"[Aa][Ii]\s*前沿\s*周报\s*[。.!！]?\s*"
)


def _can_manage(message: Any) -> bool:
    if not bool(getattr(get_config(), "SUBSCRIBE_ADMIN_ONLY", True)):
        return True
    uid = str(getattr(message, "platform_userid", None) or getattr(message, "sender_id", "") or "")
    super_users = {str(x) for x in (getattr(na_config, "SUPER_USERS", None) or [])}
    if uid and uid in super_users:
        return True
    try:
        from nekro_agent.services.command.manager import command_manager

        perm = command_manager.get_user_permission(str(getattr(message, "adapter_key", "") or ""), uid)
        return str(getattr(perm, "value", perm)) in ("advanced", "super_user")
    except Exception:
        return False


def _group_chat_key(message: Any, group_id: str) -> str:
    gid = str(group_id or "").strip()
    adapter = str(getattr(message, "adapter_key", "") or "").strip()
    return f"{adapter}-group_{gid}"


def _set_kind(message: Any, group_id: str, kind: str, enabled: bool) -> tuple[bool, bool, bool]:
    """Return (changed, daily, weekly); update subscriptions.json."""
    chat_key = _group_chat_key(message, group_id)
    data = store.load_subscriptions()
    chats = data.setdefault("chats", {})
    now = datetime.now(TZ).isoformat(timespec="seconds")
    rec: dict[str, Any] = chats.get(chat_key) or {
        "chat_key": chat_key,
        "enabled": True,
        "daily": False,
        "weekly": False,
        "chat_type": "group",
        "subscribed_at": now,
        "updated_at": now,
        "subscribed_by": str(getattr(message, "sender_name", "") or getattr(message, "sender_id", "") or ""),
    }
    changed = bool(rec.get(kind, False)) != bool(enabled)
    rec[kind] = bool(enabled)
    rec["enabled"] = bool(rec.get("daily") or rec.get("weekly"))
    rec["updated_at"] = now
    if not rec["enabled"]:
        chats.pop(chat_key, None)
    else:
        chats[chat_key] = rec
    store.save_subscriptions(data)
    return changed, bool(rec.get("daily", False)), bool(rec.get("weekly", False))


def _state_text(daily: bool, weekly: bool) -> str:
    return f"日报：{'已订阅' if daily else '未订阅'}；周报：{'已订阅' if weekly else '未订阅'}"


def _clean_command_text(raw: Any) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"\[@[^\]]+\]\s*", "", text)
    text = re.sub(r"\[CQ:at[^\]]+\]\s*", "", text)
    text = re.sub(r"(?:^|\s)@\S+\s*", " ", text).strip()
    return text


@plugin.mount_on_user_message()
async def on_group_subscription_command(ctx: AgentCtx, message: Any):
    """识别四条自然语言订阅指令并在当前会话回复结果。"""
    text = _clean_command_text(getattr(message, "content_text", ""))
    if not text:
        return None

    kind = ""
    enabled = True
    m = _DAILY_PATTERN.fullmatch(text)
    if m:
        kind, enabled = "daily", True
    else:
        m = _WEEKLY_PATTERN.fullmatch(text)
        if m:
            kind, enabled = "weekly", True
        else:
            m = _UNSUB_DAILY_PATTERN.fullmatch(text)
            if m:
                kind, enabled = "daily", False
            else:
                m = _UNSUB_WEEKLY_PATTERN.fullmatch(text)
                if m:
                    kind, enabled = "weekly", False
    if not m:
        return None

    group_id = m.group("group_id")
    if not _can_manage(message):
        reply = "群订阅仅限高级用户或超级用户操作。"
        try:
            await message_api.send_text(ctx.chat_key, reply, ctx, record=False)
        except Exception:
            pass
        return MsgSignal.BLOCK_TRIGGER

    try:
        changed, daily, weekly = _set_kind(message, group_id, kind, enabled)
        label = "日报" if kind == "daily" else "周报"
        if enabled:
            lead = "已订阅" if changed else "当前已经是订阅状态"
        else:
            lead = "已退订" if changed else "该群本来就没有订阅"
        reply = f"{lead} 群{group_id} 的 AI前沿{label}。\n当前：{_state_text(daily, weekly)}"
    except Exception as exc:  # noqa: BLE001
        plugin.logger.warning(f"[ai_daily] 群订阅指令失败: {type(exc).__name__}: {exc}")
        reply = f"群订阅指令处理失败：{type(exc).__name__}"

    try:
        await message_api.send_text(ctx.chat_key, reply, ctx, record=False)
    except Exception as exc:  # noqa: BLE001
        plugin.logger.warning(f"[ai_daily] 群订阅回执发送失败: {type(exc).__name__}: {exc}")
    return MsgSignal.BLOCK_TRIGGER
