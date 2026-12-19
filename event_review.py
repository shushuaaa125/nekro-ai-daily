"""Independent event-stamp review (default: GPT-6.3 Astra model group)."""

from __future__ import annotations

import asyncio
import copy
import html as html_lib
import re
from collections import defaultdict
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

from . import report as report_mod
from . import sources
from . import store
from .plugin import plugin


REVIEW_SYSTEM = (
    "你是严谨的中文 AI 新闻事件标签审核员。只依据官方来源的标题和摘要判断，"
    "不要采信主模型写的分类（你根本看不到它）。只输出 JSON，不写解释。"
)

REVIEW_PROMPT = """请独立审核下面每条 AI 新闻应该盖哪种事件章。

候选类型（只能选一个英文枚举值；不符合就填 null）：
- new_model：全新命名的模型或模型系列首次发布（如 Gemini Titanium、MiniMax MIM）
- major_version：既有模型系列的新一代 / 带版本号升级（如 Lyria 4、PixVerse V7、Gemini Decision 2），version_label 必填版本号
- minor_update：同一正式版本号内的 checkpoint/构建号或小版本迭代（如 v4.1 1017→v4.1 1214、v4.1→v4.2），不是大版本
- major_capability：重大能力或重要功能上线（不是小优化；标准、合作、客户案例、评测、榜单、研究博客、观点都不算）
- price_change：API 定价、订阅或计费变化
- retirement：官方宣布模型/API 下线、停用或退役
- open_weights：官方开源模型权重、代码或许可
- security：安全漏洞、数据泄露、服务中断或重大安全事故

硬性规则：
1. 只能依据「官方来源」的标题和摘要；主模型写的标题/摘要只用于理解，不能当 evidence。
2. evidence 必须从官方标题或官方摘要里逐字摘一句（不要改写、不要编造、不要用省略号替换）。
3. major_version 必须填 version_label，且该版本号必须出现在官方材料里；其他类型 version_label 留空。
4. 既有系列带版本号的新一代归 major_version，不能归 new_model。
5. 标准、硬件、合作、客户案例、评测、榜单、研究博客、观点、招聘、活动、小修小补：填 null。
6. 不确定、证据不足、只有标题没有升级线索：填 null。宁可不贴，不要猜。

输出严格 JSON（不要 Markdown 代码块）：
{"items":[{"index":1,"product":"","version_text":"","action":"","event_type":"new_model|null","version_label":"","evidence":"...","counterevidence":"","reason":"","confidence":"high|medium|low"}]}
先根据官方原文写出 product / version_text / action / evidence，再给出 event_type；reason 用一句中文说明为什么归这个类别。counterevidence 填最强反证（没有就空）。结构化字段无法从官方原文确认时，不要硬填类别。
每条候选都必须有一条结果，index 用下面的编号。

===== 候选列表 =====
{blocks}
"""


STRUCT_SYSTEM = "你是严谨的 AI 新闻事件信息抽取员。只抽取官方原文里的事实，不做事件分类，只输出 JSON。"

STRUCT_PROMPT = """请只对下面每条候选做结构化事件抽取，先不要判断盖哪种章。

从每条「官方来源」的标题和官方摘要中抽取：
- product：官方材料里的模型/产品名（不能抄主模型的概括）
- version_text：原文出现的版本号 / 构建号 / 代际数字；没有则空
- action：原文的发布动作或变化，如 发布 / 升级 / 上线 / 开源 / 下线 / 定价变化 / 漏洞 等
- evidence：逐字来自官方标题或官方摘要的连续片段，用来证明 product、version_text、action；不要改写、不要编造、不要用省略号
- exclusion_reason：如果是标准、合作、客户案例、评测、榜单、研究博客、观点，简述是哪种；否则空

输出严格 JSON（不要 Markdown 代码块）：
{"items":[{"index":1,"product":"","version_text":"","action":"","evidence":"","exclusion_reason":""}]}
每条候选都必须有一条结果，index 用下面的编号。主模型的文字只能帮助定位，不能当 evidence。

===== 候选列表 =====
{blocks}
"""


_EVENT_TRIGGER_RE = re.compile(
    r"(?i)(?:(?:\b(?:launch(?:es|ed|ing)?|introduc(?:e|es|ed|ing)|releas(?:e|es|ed|ing)|"
    r"unveil(?:s|ed|ing)?|announc(?:e|ed|es|ing)|next[\s-]+generation|new[\s-]+models?|"
    r"new[\s-]+versions?|checkpoint|open[\s-]+(?:sourc|weight)\w*|deprecat\w*|retir\w*|"
    r"sunset|discontinu\w*|pric(?:e|es|ing)|vulnerab\w*|breach|outage|security[\s-]+incident)\b)|"
    r"(?:发布|推出|上线|开源|开放权重|下线|退役|停用|废弃|定价|价格|涨价|降价|漏洞|泄露|安全事故|"
    r"新模型|新一代|下一代|小版本|迭代|版本升级))"
)

_HARD_EXCLUDE_RE = re.compile(
    r"(?i)(?:\bmodel[\s-]+hardware[\s-]+standard\b|\bpolicy[\s-]+principles\b|"
    r"\bcase[\s-]+stud(?:y|ies)\b|\bcustomer[\s-]+stor(?:y|ies)\b|\bleaderboard\b|"
    r"\bbenchmark[\s-]+results?\b|融资|客户案例|榜单|评测|观点|招聘|活动)"
)


def uncovered_event_candidates(
    official: Optional[List[Dict[str, Any]]], items: List[Dict[str, Any]]
) -> List[Dict[str, str]]:
    """Highlight official entries with release/version/event wording that the
    main report did not pick up. This is an audit aid, not an auto-stamp."""
    referenced = set()
    for it in items:
        for s in it.get("official_sources") or []:
            key = store.official_fingerprint(s.get("url"), s.get("title"))
            if key:
                referenced.add(key)
    out: List[Dict[str, str]] = []
    for o in official or []:
        title = str(o.get("title") or "")
        summary = str(o.get("summary") or "")
        if not _EVENT_TRIGGER_RE.search(title + "\n" + summary):
            continue
        key = store.official_fingerprint(o.get("url"), title)
        if key and key not in referenced:
            out.append({
                "ref": str(o.get("ref") or ""),
                "title": title[:220],
                "url": str(o.get("url") or ""),
            })
    return out[:30]


def _clear_types(items: List[Dict[str, Any]]) -> None:
    for it in items:
        it["event_type"] = ""
        it["version_label"] = ""
        it.pop("event_review_evidence", None)


def _evidence_for(item: Dict[str, Any], by_key: Dict[str, Dict[str, Any]], by_url: Dict[str, List[Dict[str, Any]]]) -> Tuple[str, str]:
    lines: List[str] = []
    corpus: List[str] = []
    for s in item.get("official_sources") or []:
        title = str(s.get("title") or "")
        url = str(s.get("url") or "")
        o = by_key.get(store.official_fingerprint(url, title))
        if o is None and url:
            candidates = by_url.get(url) or []
            o = candidates[0] if candidates else None
        summary = str((o or {}).get("summary") or "")
        lines.append(
            f"- 来源：{s.get('source_name') or '官方'} | 标题：{title}"
            + (f"\n  官方摘要：{report_mod._short(summary, 1000)}" if summary else "\n  官方摘要：（材料为空）")
        )
        corpus.extend([title, summary])
    return ("\n".join(lines) or "（没有官方来源文本）"), "\n".join(corpus)


class _MetaDescriptionParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.descriptions: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag.lower() != "meta":
            return
        data = {str(k).lower(): str(v or "") for k, v in attrs}
        key = (data.get("name") or data.get("property") or data.get("itemprop") or "").strip().lower()
        if key in ("description", "og:description", "twitter:description"):
            content = html_lib.unescape(data.get("content") or "").strip()
            if content:
                self.descriptions.append(content)


def _extract_meta_description(page: str) -> str:
    parser = _MetaDescriptionParser()
    try:
        parser.feed(str(page or "")[:300000])
    except Exception:  # noqa: BLE001
        return ""
    # Prefer the explicit meta description, but any description is good evidence.
    for text in parser.descriptions:
        if len(text) >= 30:
            return text[:1200]
    return parser.descriptions[0][:1200] if parser.descriptions else ""


async def _enrich_official_for_review(
    official: Optional[List[Dict[str, Any]]], items: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Fetch official meta descriptions when the feed summary is empty.

    Several official feeds (notably Google DeepMind and OpenAI) only give a
    title in the RSS summary. Titles alone are too weak to support a stamp;
    the article's meta description usually has the missing "we're introducing
    ... new model" wording. Fetch only the URLs referenced by report items.
    """
    enriched = copy.deepcopy(list(official or []))
    by_url: Dict[str, Dict[str, Any]] = {}
    for o in enriched:
        if o.get("url"):
            by_url.setdefault(str(o.get("url")), o)
    to_fetch: Dict[str, str] = {}
    for it in items:
        for s in it.get("official_sources") or []:
            url = str(s.get("url") or "").strip()
            title = str(s.get("title") or "").strip()
            if not url:
                continue
            o = by_url.get(url)
            if o is None:
                o = {
                    "title": title,
                    "url": url,
                    "summary": str(s.get("summary") or ""),
                    "source_name": s.get("source_name") or "官方",
                }
                enriched.append(o)
                by_url[url] = o
            if not str(o.get("summary") or "").strip():
                to_fetch[url] = title
    if not to_fetch:
        return enriched

    async def fetch_one(url: str) -> Tuple[str, str]:
        # deepmind.google can take >10s for its TLS handshake from this VM and
        # occasionally drops the first attempt. Retry once with a longer bound.
        for _ in range(2):
            try:
                page = await asyncio.to_thread(sources._http_get_text, url, 25)
                description = _extract_meta_description(page)
                if description:
                    return url, description
            except Exception:  # noqa: BLE001
                continue
        return url, ""

    results = await asyncio.gather(*(fetch_one(u) for u in to_fetch), return_exceptions=False)
    for url, description in results:
        if description:
            o = by_url.get(url)
            if o is not None and not str(o.get("summary") or "").strip():
                o["summary"] = description
    return enriched


async def _extract_structures(
    items: List[Dict[str, Any]], official: Optional[List[Dict[str, Any]]], cfg: Any
) -> Tuple[Dict[int, Dict[str, str]], str]:
    """Stage 1: extract product/version/action/evidence, without classifying."""
    group = str(getattr(cfg, "REVIEW_MODEL_GROUP", "") or "").strip()
    rcfg = cfg.model_copy(update={
        "MODEL_GROUP": group,
        "LLM_MAX_TOKENS": max(4000, int(getattr(cfg, "LLM_MAX_TOKENS", 3200) or 3200) * 2),
    })
    by_key: Dict[str, Dict[str, Any]] = {}
    by_url: Dict[str, List[Dict[str, Any]]] = {}
    for o in official or []:
        key = store.official_fingerprint(o.get("url"), o.get("title"))
        if key:
            by_key[key] = o
        if o.get("url"):
            by_url.setdefault(str(o.get("url")), []).append(o)

    blocks: List[str] = []
    corpus_by_index: Dict[int, str] = {}
    for i, it in enumerate(items, 1):
        ev_block, corpus = _evidence_for(it, by_key, by_url)
        corpus_by_index[i] = corpus
        blocks.append(
            f"\n### 候选 {i}\n"
            f"主模型标题（仅定位用，不能抄）：{it.get('model_name') or ''}\n"
            f"主模型摘要（仅定位用，不能抄）：{report_mod._short(it.get('what_it_does') or '', 500)}\n"
            f"官方来源与摘要：\n{ev_block}"
        )
    try:
        raw, _ = await asyncio.wait_for(
            report_mod.call_llm(
                STRUCT_PROMPT.replace("{blocks}", "\n".join(blocks)),
                rcfg, system=STRUCT_SYSTEM, temperature=0.0,
            ),
            timeout=240,
        )
        data = report_mod._extract_json(raw)
        rows = data.get("items")
        if not isinstance(rows, list):
            raise ValueError("结构化抽取没有返回 items 数组")
        out: Dict[int, Dict[str, str]] = {}
        for raw_item in rows:
            if not isinstance(raw_item, dict):
                continue
            try:
                idx = int(raw_item.get("index"))
            except Exception:
                continue
            if not (1 <= idx <= len(items)) or idx in out:
                continue
            evidence = str(raw_item.get("evidence") or "").strip()
            valid_evidence = bool(evidence) and report_mod._norm(evidence) in report_mod._norm(corpus_by_index.get(idx) or "")
            out[idx] = {
                "product": report_mod._short(raw_item.get("product") or "", 120),
                "version_text": report_mod._short(raw_item.get("version_text") or "", 80),
                "action": report_mod._short(raw_item.get("action") or "", 120),
                "evidence": evidence[:300] if valid_evidence else "",
                "exclusion_reason": report_mod._short(raw_item.get("exclusion_reason") or "", 140),
                "evidence_valid": "1" if valid_evidence else "",
            }
        return out, ""
    except Exception as exc:  # noqa: BLE001
        return {}, f"{type(exc).__name__}: {exc}"


async def _review_once(
    items: List[Dict[str, Any]], official: Optional[List[Dict[str, Any]]], cfg: Any,
    structures: Optional[Dict[int, Dict[str, str]]] = None,
) -> Tuple[str, str]:
    """Overwrite items' event_type/version_label with an independent review.

    Returns (model_group, error). On a review/parse failure all event types are
    cleared (fail closed: no stamp rather than a wrong stamp). If
    REVIEW_MODEL_GROUP is empty the function is a no-op for backwards compatibility.
    """
    if not items:
        return "", ""
    group = str(getattr(cfg, "REVIEW_MODEL_GROUP", "") or "").strip()
    if not group:
        return "", ""

    by_key: Dict[str, Dict[str, Any]] = {}
    by_url: Dict[str, List[Dict[str, Any]]] = {}
    for o in official or []:
        key = store.official_fingerprint(o.get("url"), o.get("title"))
        if key:
            by_key[key] = o
        if o.get("url"):
            by_url.setdefault(str(o.get("url")), []).append(o)

    blocks: List[str] = []
    evidence_by_index: Dict[int, str] = {}
    for i, it in enumerate(items, 1):
        ev_block, corpus = _evidence_for(it, by_key, by_url)
        evidence_by_index[i] = corpus
        structured = (structures or {}).get(i) or {}
        struct_line = (
            f"结构化抽取：product={structured.get('product', '')}；"
            f"version_text={structured.get('version_text', '')}；"
            f"action={structured.get('action', '')}；"
            f"exclusion_reason={structured.get('exclusion_reason', '')}；"
            f"evidence_valid={bool(structured.get('evidence_valid'))}\n"
            if structured
            else "结构化抽取：缺少结果（关键字段缺失时不要硬分类）\n"
        )
        blocks.append(
            f"\n### 候选 {i}\n"
            f"主模型标题（仅理解用，不能当 evidence）：{it.get('model_name') or ''}\n"
            f"主模型摘要（仅理解用，不能当 evidence）：{report_mod._short(it.get('what_it_does') or '', 500)}\n"
            f"{struct_line}"
            f"官方来源与摘要：\n{ev_block}"
        )

    rcfg = cfg.model_copy(update={
        "MODEL_GROUP": group,
        "LLM_MAX_TOKENS": max(4000, int(getattr(cfg, "LLM_MAX_TOKENS", 3200) or 3200) * 2),
    })
    try:
        raw, used_group = await asyncio.wait_for(
            report_mod.call_llm(
                REVIEW_PROMPT.replace("{blocks}", "\n".join(blocks)),
                rcfg, system=REVIEW_SYSTEM, temperature=0.0,
            ),
            timeout=300,
        )
        data = report_mod._extract_json(raw)
        rows = data.get("items")
        if not isinstance(rows, list):
            raise ValueError("审核模型没有返回 items 数组")
        by_index: Dict[int, Dict[str, Any]] = {}
        for raw_item in rows:
            if not isinstance(raw_item, dict):
                continue
            try:
                idx = int(raw_item.get("index"))
            except Exception:
                continue
            if 1 <= idx <= len(items):
                by_index[idx] = raw_item

        for i, it in enumerate(items, 1):
            raw_item = by_index.get(i)
            corpus = evidence_by_index.get(i) or ""
            it["event_review_model"] = used_group
            it["event_review_candidate"] = bool(_EVENT_TRIGGER_RE.search(corpus))
            it["event_review_rule"] = "excluded" if _HARD_EXCLUDE_RE.search(corpus) else "model"
            if not raw_item:
                it["event_type"] = ""
                it["version_label"] = ""
                it.pop("event_review_evidence", None)
                continue
            it["event_review_reason"] = report_mod._short(raw_item.get("reason") or "", 240)
            it["event_review_counterevidence"] = report_mod._short(raw_item.get("counterevidence") or "", 300)
            it["event_review_struct"] = {
                "product": report_mod._short(raw_item.get("product") or "", 120),
                "version_text": report_mod._short(raw_item.get("version_text") or "", 80),
                "action": report_mod._short(raw_item.get("action") or "", 120),
            }
            etype = report_mod.normalize_event_type(raw_item.get("event_type"))
            evidence = str(raw_item.get("evidence") or "").strip()
            confidence = str(raw_item.get("confidence") or "").strip().lower()
            valid_evidence = bool(evidence) and report_mod._norm(evidence) in report_mod._norm(corpus)
            if not etype or confidence == "low" or "低" in confidence or not valid_evidence:
                it["event_type"] = ""
                it["version_label"] = ""
                it.pop("event_review_evidence", None)
                continue
            version = ""
            if etype == "major_version":
                version = report_mod.normalize_version_label(raw_item.get("version_label"))
                if not version:
                    version = report_mod.extract_version_label(evidence, corpus)
                if not version or report_mod._norm(version) not in report_mod._norm(evidence + "\n" + corpus):
                    it["event_type"] = ""
                    it["version_label"] = ""
                    it.pop("event_review_evidence", None)
                    continue
            it["event_type"] = etype
            it["version_label"] = version
            it["event_review_evidence"] = report_mod._short(evidence, 240)
        return used_group, ""
    except Exception as exc:  # noqa: BLE001
        _clear_types(items)
        plugin.logger.warning(f"[ai_daily] 贴章复核失败，已清空所有章: {type(exc).__name__}: {exc}")
        return group, f"{type(exc).__name__}: {exc}"


async def review_event_types(
    items: List[Dict[str, Any]], official: Optional[List[Dict[str, Any]]], cfg: Any
) -> Tuple[str, str]:
    """Run several independent reviews and combine them by event label.

    The reviewer occasionally omits a valid stamp on one run. We therefore do
    not use simple majority with abstentions counting as "no": valid non-null
    labels from any successful pass are collected. If passes disagree on the
    type/version and neither side wins, the item gets no stamp.
    """
    if not items:
        return "", ""
    group = str(getattr(cfg, "REVIEW_MODEL_GROUP", "") or "").strip()
    if not group:
        return "", ""
    try:
        attempts = max(1, min(5, int(getattr(cfg, "REVIEW_ATTEMPTS", 3) or 3)))
    except Exception:
        attempts = 3

    enriched_official = await _enrich_official_for_review(official, items)
    structures, struct_error = await _extract_structures(items, enriched_official, cfg)
    if struct_error:
        _clear_types(items)
        for it in items:
            it["event_review_status"] = "extract_failed"
        plugin.logger.warning(f"[ai_daily] 结构化事件抽取失败，全部待复核: {struct_error[:300]}")
        return group, f"struct: {struct_error}"

    for i, it in enumerate(items, 1):
        s = structures.get(i) or {}
        it["event_review_struct"] = {
            "product": s.get("product", ""),
            "version_text": s.get("version_text", ""),
            "action": s.get("action", ""),
            "exclusion_reason": s.get("exclusion_reason", ""),
        }
        it["event_review_struct_valid"] = bool(s.get("evidence_valid"))

    successful: List[Any] = []
    errors: List[str] = []
    used_group = group
    for _ in range(attempts):
        trial = copy.deepcopy(items)
        used, error = await _review_once(trial, enriched_official, cfg, structures)
        if error:
            errors.append(error)
            plugin.logger.warning(f"[ai_daily] 贴章复核第 {len(successful) + len(errors)}/{attempts} 次失败: {error[:300]}")
            continue
        used_group = used or used_group
        successful.append(trial)

    if not successful:
        _clear_types(items)
        for it in items:
            it["event_review_status"] = "review_unavailable"
        return used_group, "; ".join(errors)[:600] or "贴章复核失败"

    for i, it in enumerate(items, 1):
        by_label: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        for trial in successful:
            candidate = trial[i - 1]
            et = str(candidate.get("event_type") or "").strip()
            if not et:
                continue
            by_label[(et, str(candidate.get("version_label") or "").strip())].append(candidate)
        it["event_review_model"] = used_group
        representative = successful[0][i - 1]
        candidate_flag = any(bool(t[i - 1].get("event_review_candidate")) for t in successful)
        excluded = any(t[i - 1].get("event_review_rule") == "excluded" for t in successful)
        it["event_review_candidate"] = candidate_flag
        it["event_review_rule"] = "excluded" if excluded else "model"
        it["event_review_reason"] = representative.get("event_review_reason") or ""
        it["event_review_counterevidence"] = representative.get("event_review_counterevidence") or ""

        def clear_stamp(status: str, support: str) -> None:
            it["event_type"] = ""
            it["version_label"] = ""
            it.pop("event_review_evidence", None)
            it.pop("event_review_suggested_type", None)
            it.pop("event_review_suggested_version", None)
            it["event_review_status"] = status
            it["event_review_support"] = support

        if excluded:
            clear_stamp("no_event", "excluded")
            continue
        if not by_label:
            clear_stamp("needs_review" if candidate_flag else "no_event", f"0/{len(successful)}")
            continue
        ranked = sorted(by_label.items(), key=lambda kv: len(kv[1]), reverse=True)
        if len(ranked) > 1 and len(ranked[0][1]) == len(ranked[1][1]):
            # Two different labels received the same number of supporting passes.
            clear_stamp("needs_review", "conflict")
            continue
        (etype, version), votes = ranked[0]
        support = len(votes)
        if support < (1 if len(successful) == 1 else 2):
            clear_stamp("needs_review", f"{support}/{len(successful)}")
            it["event_review_suggested_type"] = etype
            it["event_review_suggested_version"] = version
            continue
        # Missing or invalid structured extraction means the mandatory evidence
        # gate did not pass, even if the classifier offered a label.
        if not it.get("event_review_struct_valid"):
            clear_stamp("needs_review", f"{support}/{len(successful)}")
            it["event_review_suggested_type"] = etype
            it["event_review_suggested_version"] = version
            continue
        chosen = votes[0]
        it["event_type"] = etype
        it["version_label"] = version
        it["event_review_evidence"] = chosen.get("event_review_evidence") or ""
        it["event_review_reason"] = chosen.get("event_review_reason") or ""
        it["event_review_counterevidence"] = chosen.get("event_review_counterevidence") or ""
        it["event_review_status"] = "confirmed"
        it["event_review_support"] = f"{support}/{len(successful)}"
        it.pop("event_review_suggested_type", None)
        it.pop("event_review_suggested_version", None)
    return used_group, ""
