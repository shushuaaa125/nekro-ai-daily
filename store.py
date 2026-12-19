"""AI 前沿速递的本地状态与历史存储。"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .plugin import plugin


def data_dir() -> Path:
    p = Path(str(plugin.get_plugin_data_dir()))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, default=str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def load_state() -> Dict[str, Any]:
    path = data_dir() / 'state.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def save_state(state: Dict[str, Any]) -> None:
    _write_json(data_dir() / "state.json", state)


def history_dir() -> Path:
    p = data_dir() / "history"
    p.mkdir(parents=True, exist_ok=True)
    return p


def save_report(report: Dict[str, Any], report_date: str) -> Path:
    _write_json(data_dir() / "latest.json", report)
    path = history_dir() / f"{report_date}.json"
    _write_json(path, report)
    return path


def load_latest() -> Optional[Dict[str, Any]]:
    p = data_dir() / "latest.json"
    if not p.exists():
        return None
    return _read_json(p, None)


def list_history(limit: int = 30) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for p in sorted(history_dir().glob("*.json"), reverse=True)[: max(1, min(limit, 90))]:
        d = _read_json(p, None)
        if isinstance(d, dict):
            rows.append(
                {
                    "date": p.stem,
                    "title": d.get("report_title") or "",
                    "generated_at": d.get("generated_at") or "",
                    "text": d.get("text") or "",
                    "model_group": d.get("model_group") or "",
                    "reference_date": (d.get("reference") or {}).get("date") or "",
                }
            )
    return rows


def find_report(report_date: str) -> Optional[Dict[str, Any]]:
    return _read_json(history_dir() / f"{report_date}.json", None)


def weekly_dir() -> Path:
    p = data_dir() / "weekly"
    p.mkdir(parents=True, exist_ok=True)
    return p


def weekly_history_dir() -> Path:
    p = weekly_dir() / "history"
    p.mkdir(parents=True, exist_ok=True)
    return p


def save_weekly(report: Dict[str, Any], period_end: str) -> Path:
    _write_json(weekly_dir() / "latest.json", report)
    path = weekly_history_dir() / f"{period_end}.json"
    _write_json(path, report)
    return path


def load_latest_weekly() -> Optional[Dict[str, Any]]:
    return _read_json(weekly_dir() / "latest.json", None)


def list_weekly_history(limit: int = 12) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for p in sorted(weekly_history_dir().glob("*.json"), reverse=True)[: max(1, min(limit, 52))]:
        d = _read_json(p, None)
        if isinstance(d, dict):
            rows.append(
                {
                    "period_start": d.get("period_start") or "",
                    "period_end": d.get("period_end") or p.stem,
                    "title": d.get("report_title") or "",
                    "headline": d.get("headline") or "",
                    "generated_at": d.get("generated_at") or "",
                    "text": d.get("text") or "",
                }
            )
    return rows


def find_weekly(period_end: str) -> Optional[Dict[str, Any]]:
    return _read_json(weekly_history_dir() / f"{period_end}.json", None)


def _norm_key(s: Any) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(s or "").lower())


def official_fingerprint(url: Any, title: Any) -> str:
    """Stable identity for an official item; URL alone repeats for changelog pages."""
    u = str(url or "").strip().lower().split("#", 1)[0].split("?", 1)[0].rstrip("/")
    t = _norm_key(title)
    return f"{u}|{t}"


def title_fingerprint(title: Any) -> str:
    return _norm_key(title)


def load_seen() -> Dict[str, Any]:
    path = data_dir() / 'seen.json'
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError('去重数据格式异常')
    if not isinstance(data.get("urls"), dict):
        data["urls"] = {}
    if not isinstance(data.get("titles"), dict):
        data["titles"] = {}
    return data


def save_seen(seen: Dict[str, Any]) -> None:
    _write_json(data_dir() / "seen.json", seen)


def load_alert_state() -> Dict[str, Any]:
    path = data_dir() / "alerts_state.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for field, kind in (("checked", dict), ("sent", dict), ("pending", dict),
                        ("qualified", list), ("outbox", list), ("failed", list)):
        if not isinstance(data.setdefault(field, kind()), kind):
            raise ValueError(f"快讯状态异常，停止写入：{field}")
    return data


def save_alert_state(data: Dict[str, Any]) -> None:
    _write_json(data_dir() / "alerts_state.json", data)


def save_alert_report(report: Dict[str, Any]) -> None:
    _write_json(data_dir() / "alerts" / "latest.json", report)


def load_latest_alert() -> Optional[Dict[str, Any]]:
    return _read_json(data_dir() / "alerts" / "latest.json", None)


def load_subscriptions() -> Dict[str, Any]:
    data = _read_json(data_dir() / "subscriptions.json", None)
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("chats"), dict):
        data["chats"] = {}
    return data


def save_subscriptions(data: Dict[str, Any]) -> None:
    _write_json(data_dir() / "subscriptions.json", data)


def subscribed_chat_keys(kind: Optional[str] = None) -> List[str]:
    data = load_subscriptions()
    return [
        str(k)
        for k, v in (data.get("chats") or {}).items()
        if isinstance(v, dict)
        and v.get("enabled", True)
        and (kind is None or bool(v.get(kind, True)))
    ]


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
