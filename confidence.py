"""Single source of truth for source-confidence tiers.

Official first-party sources are the highest tier. A Tencent Research
reference is a secondary mirror and does not raise the tier; it is only shown
as an extra cross-reference. ``high`` is a legacy alias for official items
that matched Tencent, kept so old stored reports render consistently.
"""

from __future__ import annotations

from typing import Any, Iterable

OFFICIAL = "official"
REFERENCE = "reference"
LOW = "low"
LEGACY_HIGH = "high"
OTHER = "other"

RANK = {OFFICIAL: 3, LEGACY_HIGH: 3, REFERENCE: 1, LOW: 0, OTHER: 0}
LABELS = {
    OFFICIAL: "官方一手 · 最高",
    LEGACY_HIGH: "官方一手 · 最高",
    REFERENCE: "仅腾讯研究院 · 中",
    LOW: "未找到官方原文 · 低",
}
GROUPS = {
    OFFICIAL: "official",
    LEGACY_HIGH: "official",
    REFERENCE: "reference",
    LOW: "other",
    OTHER: "other",
}
ACCENTS = {
    "official": "#8DB3DF",
    "reference": "#D2AD70",
    "other": "#A0ADB3",
}
SOFT = {
    "official": "#1D2C3D",
    "reference": "#332A1B",
    "other": "#242E32",
}
OFFICIAL_SECTION = "━━━━━━ 官方一手 · 最高 ━━━━━━"
LEGEND = "色标：蓝=官方一手（最高）｜金=仅腾讯研究院二手线索｜灰=未证实/观察。官方不需要二手认证，腾讯线索需向官方追溯。"
WEEKLY_LEGEND = "口径：官方一手=厂家官方来源，最高；腾讯研究院仅作对照，不抬高来源层级；未找到官方原文的仅列为二手参考。"
DESCRIPTION = "口径：官方来源=厂家官网/RSS/官方更新日志，是最高层级的官方一手；腾讯研究院=AI 速递公开镜像，仅作对照，不抬高来源层级；仅腾讯条目为二手参考；传闻待确认。"
ALERT_NOTE = "说明：官方一手独立成立，最高；腾讯研究院只是二手线索，需向官方追溯，不是官方认证环节。"


def normalize(value: Any) -> str:
    return str(value or "").strip().lower()


def canonical(value: Any) -> str:
    v = normalize(value)
    return OFFICIAL if v == LEGACY_HIGH else v


def is_official(value: Any) -> bool:
    return canonical(value) == OFFICIAL


def rank(value: Any) -> int:
    return RANK.get(normalize(value), 0)


def group(value: Any) -> str:
    return GROUPS.get(normalize(value), "other")


def label(value: Any, fallback: str = "参考") -> str:
    return LABELS.get(normalize(value), fallback)


def best(values: Iterable[Any]) -> str:
    return max((normalize(v) for v in values if normalize(v)), key=rank, default=OTHER)
