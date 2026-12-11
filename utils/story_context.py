from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any


_RANGE_PATTERNS = (
    re.compile(r"(?P<start>\d+)\s*[-~至到]\s*(?P<end>\d+)\s*章"),
    re.compile(r"第\s*(?P<start>\d+)\s*章\s*[-~至到]\s*第?\s*(?P<end>\d+)\s*章"),
)
_NUMBER_PATTERN = re.compile(r"(?P<value>\d+)\s*章")

RECENT_SUMMARY_LIMIT = 6
KNOWLEDGE_LIMIT = 30
RESOLVED_THREAD_LIMIT = 20
PAYOFF_BEAT_LIMIT = 15


def story_memory_path(book_dir: str | Path) -> Path:
    return Path(book_dir) / "story_memory.json"


def empty_story_memory() -> dict[str, Any]:
    return {
        "running_summary": "",
        "recent_chapter_summaries": [],
        "active_threads": [],
        "resolved_threads": [],
        "knowledge_fragments": [],
        "roadmap_completion": {},
        "recent_payoff_beats": [],
        "last_cliffhanger": "",
        "updated_at": "",
    }


def normalize_story_memory(value: Any) -> dict[str, Any]:
    memory = empty_story_memory()
    if isinstance(value, dict):
        memory.update(value)

    for key in ("recent_chapter_summaries", "active_threads", "resolved_threads", "knowledge_fragments"):
        if not isinstance(memory.get(key), list):
            memory[key] = []
    if not isinstance(memory.get("roadmap_completion"), dict):
        memory["roadmap_completion"] = {}
    if not isinstance(memory.get("recent_payoff_beats"), list):
        memory["recent_payoff_beats"] = []

    if not isinstance(memory.get("running_summary"), str):
        memory["running_summary"] = ""
    if not isinstance(memory.get("last_cliffhanger"), str):
        memory["last_cliffhanger"] = ""
    if not isinstance(memory.get("updated_at"), str):
        memory["updated_at"] = ""

    return memory


def parse_stage_chapter_range(stage_data: dict[str, Any], fallback_start: int | None = None) -> tuple[int | None, int | None]:
    explicit = stage_data.get("chapter_range")
    if isinstance(explicit, dict):
        start = _coerce_int(explicit.get("start"))
        end = _coerce_int(explicit.get("end"))
        if start is not None and end is not None and end >= start:
            return start, end

    text_candidates = [
        str(stage_data.get("stage") or ""),
        str(stage_data.get("goal") or ""),
    ]
    for text in text_candidates:
        for pattern in _RANGE_PATTERNS:
            match = pattern.search(text)
            if match:
                start = _coerce_int(match.group("start"))
                end = _coerce_int(match.group("end"))
                if start is not None and end is not None and end >= start:
                    return start, end

    values: list[int] = []
    for text in text_candidates:
        values.extend(int(match.group("value")) for match in _NUMBER_PATTERN.finditer(text))
    if len(values) >= 2:
        start, end = values[0], values[1]
        if end >= start:
            return start, end
    if len(values) == 1 and fallback_start is not None:
        end = values[0]
        if end >= fallback_start:
            return fallback_start, end
    return None, None


def _stage_weight(stage: dict[str, Any]) -> int:
    """一个 roadmap 阶段的章数权重 = 其 conflicts[].est_chapters 之和；缺失时记 0（调用方按等分兜底）。"""
    total = 0
    for conflict in stage.get("conflicts", []) or []:
        if isinstance(conflict, dict):
            value = _coerce_int(conflict.get("est_chapters"))
            if value and value > 0:
                total += value
    return total


def _derive_stage_ranges_from_target(roadmap: list, target_chapters: int) -> list[tuple[int, int]]:
    """按 target_chapters 把连续章号分配给各阶段（首尾相接、从第1章起），
    权重取每阶段 conflicts 的 est_chapters 之和；任一阶段缺权重则整体退化为等分。
    这是 C1 的单一权威源：区间由 target_chapters 派生，不再正则解析 stage 文本。"""
    n = len(roadmap)
    if n == 0 or target_chapters <= 0:
        return []
    weights = [_stage_weight(s if isinstance(s, dict) else {}) for s in roadmap]
    if any(w <= 0 for w in weights):
        weights = [1] * n  # 有阶段缺 est_chapters → 等分
    weight_sum = sum(weights)
    # 按权重比例分配，至少 1 章；末阶段吸收取整余数，保证各段之和==target_chapters
    lengths = [max(1, round(w * target_chapters / weight_sum)) for w in weights]
    diff = target_chapters - sum(lengths)
    lengths[-1] = max(1, lengths[-1] + diff)
    ranges: list[tuple[int, int]] = []
    cursor = 1
    for length in lengths:
        ranges.append((cursor, cursor + length - 1))
        cursor += length
    return ranges


def build_volume_progress(
    volume_plan: dict[str, Any] | None,
    current_chapter_num: int,
    target_chapters: int | None = None,
) -> dict[str, Any]:
    roadmap = volume_plan.get("roadmap", []) if isinstance(volume_plan, dict) else []
    # C1：优先用 target_chapters 派生阶段区间（单一权威源）；未提供时回退旧的 stage 文本正则解析。
    derived_ranges = _derive_stage_ranges_from_target(roadmap, int(target_chapters or 0)) if target_chapters else []
    normalized_stages: list[dict[str, Any]] = []
    cursor = 1
    for index, raw_stage in enumerate(roadmap, start=1):
        stage = dict(raw_stage) if isinstance(raw_stage, dict) else {"stage": str(raw_stage), "goal": ""}
        if derived_ranges:
            start, end = derived_ranges[index - 1]
        else:
            start, end = parse_stage_chapter_range(stage, fallback_start=cursor)
            if start is None:
                start = cursor
            if end is None or end < start:
                end = start + 9
        cursor = end + 1

        normalized_stages.append(
            {
                "stage_index": index,
                "stage": stage.get("stage", f"Stage {index}"),
                "goal": stage.get("goal", ""),
                "chapter_range": {"start": start, "end": end},
            }
        )

    total_planned_chapters = normalized_stages[-1]["chapter_range"]["end"] if normalized_stages else 0
    current_stage = None
    for stage in normalized_stages:
        start = stage["chapter_range"]["start"]
        end = stage["chapter_range"]["end"]
        if start <= current_chapter_num <= end:
            current_stage = stage
            break

    if current_stage is None and normalized_stages:
        current_stage = normalized_stages[-1] if current_chapter_num > total_planned_chapters else normalized_stages[0]

    completed_stages = []
    upcoming_stages = []
    if current_stage is not None:
        current_index = current_stage["stage_index"]
        completed_stages = [stage for stage in normalized_stages if stage["stage_index"] < current_index]
        upcoming_stages = [stage for stage in normalized_stages if stage["stage_index"] > current_index]

    chapters_until_stage_end = None
    stage_progress_ratio = None
    if current_stage is not None:
        start = current_stage["chapter_range"]["start"]
        end = current_stage["chapter_range"]["end"]
        chapters_until_stage_end = max(end - current_chapter_num, 0)
        stage_length = max(end - start + 1, 1)
        stage_progress_ratio = round((current_chapter_num - start + 1) / stage_length, 3)

    return {
        "current_chapter_num": current_chapter_num,
        "total_planned_chapters": total_planned_chapters,
        "current_stage": current_stage,
        "completed_stages": completed_stages,
        "upcoming_stages": upcoming_stages,
        "all_stages": normalized_stages,
        "chapters_until_stage_end": chapters_until_stage_end,
        "stage_progress_ratio": stage_progress_ratio,
    }


def merge_lore_into_story_memory(
    story_memory: dict[str, Any] | None,
    lore_data: dict[str, Any] | None,
    *,
    chapter_num: int,
    chapter_title: str,
    volume_num: int | None = None,
    cliffhanger: str = "",
) -> dict[str, Any]:
    memory = normalize_story_memory(story_memory)
    lore = lore_data if isinstance(lore_data, dict) else {}

    summary_text = _clean_text(lore.get("summary_text", ""))
    running_summary = _clean_text(lore.get("rolling_story_summary", ""))
    if running_summary:
        memory["running_summary"] = running_summary
    elif summary_text:
        memory["running_summary"] = _fallback_running_summary(memory.get("running_summary", ""), summary_text)

    if summary_text:
        memory["recent_chapter_summaries"].append(
            {
                "chapter_num": chapter_num,
                "chapter_title": chapter_title,
                "summary_text": summary_text,
            }
        )
        memory["recent_chapter_summaries"] = memory["recent_chapter_summaries"][-RECENT_SUMMARY_LIMIT:]

    _merge_active_threads(memory, lore.get("plot_threads", {}))
    _merge_knowledge(memory, lore.get("knowledge_fragments", []))
    _merge_roadmap_completion(memory, lore.get("roadmap_updates", {}), volume_num=volume_num)
    _merge_payoff_beats(memory, lore.get("payoff_beats", []), chapter_num=chapter_num)

    if cliffhanger:
        memory["last_cliffhanger"] = cliffhanger
    memory["updated_at"] = datetime.now().isoformat()
    return memory


def story_context_for_plot(story_memory: dict[str, Any] | None) -> str:
    memory = normalize_story_memory(story_memory)
    parts: list[str] = []
    running_summary = _clean_text(memory.get("running_summary", ""))
    if running_summary:
        parts.append(f"阶段累计摘要：{running_summary}")

    recent = memory.get("recent_chapter_summaries", [])[-RECENT_SUMMARY_LIMIT:]
    if recent:
        lines = [
            f"第{item.get('chapter_num', '?')}章《{item.get('chapter_title', '')}》：{item.get('summary_text', '')}"
            for item in recent
            if isinstance(item, dict) and item.get("summary_text")
        ]
        if lines:
            parts.append("最近章节摘要：\n" + "\n".join(f"- {line}" for line in lines))
    active_threads = memory.get("active_threads", [])[:8]
    if active_threads:
        lines = [
            thread.get("description", "")
            for thread in active_threads
            if isinstance(thread, dict) and thread.get("description")
        ]
        if lines:
            parts.append("当前未完结线索：\n" + "\n".join(f"- {line}" for line in lines))

    # 近期已用爽点手段：供 plot_arc 规划时避免连续多章重复同一种破局套路（爽点去重）
    payoff = memory.get("recent_payoff_beats", [])[-PAYOFF_BEAT_LIMIT:]
    if isinstance(payoff, list) and payoff:
        lines = [
            f"第{b.get('chapter_num', '?')}章 [{b.get('type', '')}] {b.get('means', '')}".strip()
            for b in payoff
            if isinstance(b, dict) and (b.get("type") or b.get("means"))
        ]
        if lines:
            parts.append("近期已用爽点手段（本批须换用不同类型、避免雷同）：\n" + "\n".join(f"- {line}" for line in lines))

    return "\n\n".join(part for part in parts if part).strip()


def story_context_for_draft(story_memory: dict[str, Any] | None, lore_records: list[dict[str, Any]] | None = None) -> str:
    # lore_records 参数保留仅为向后兼容：最近两章的原始 lore 已被 recent_chapter_summaries 覆盖，
    # 不再重复拼接，避免 draft 上下文里同一批事实出现两遍（见修复项 R1）。
    memory = normalize_story_memory(story_memory)
    parts: list[str] = []
    running_summary = _clean_text(memory.get("running_summary", ""))
    if running_summary:
        parts.append(f"累计剧情摘要：{running_summary}")

    recent = memory.get("recent_chapter_summaries", [])[-5:]
    if recent:
        summaries = [
            str(item.get("summary_text", "")).strip()
            for item in recent
            if isinstance(item, dict) and item.get("summary_text")
        ]
        if summaries:
            parts.append("最近五章事实摘要：\n" + "；".join(summaries))

    return "\n\n".join(part for part in parts if part).strip()


def completed_roadmap_stage_indexes(story_memory: dict[str, Any] | None, volume_num: int) -> set[int]:
    memory = normalize_story_memory(story_memory)
    raw_values = memory.get("roadmap_completion", {}).get(str(volume_num), [])
    completed = set()
    if isinstance(raw_values, list):
        for value in raw_values:
            coerced = _coerce_int(value)
            if coerced is not None:
                completed.add(coerced)
    return completed


def _merge_active_threads(memory: dict[str, Any], plot_threads: Any) -> None:
    if not isinstance(plot_threads, dict):
        return

    active_by_id: dict[str, dict[str, Any]] = {}
    for thread in memory.get("active_threads", []):
        if isinstance(thread, dict):
            thread_id = str(thread.get("thread_id") or thread.get("description") or "").strip()
            if thread_id:
                active_by_id[thread_id] = thread

    for thread in plot_threads.get("opened", []):
        if not isinstance(thread, dict):
            continue
        thread_id = str(thread.get("thread_id") or thread.get("description") or "").strip()
        if not thread_id:
            continue
        active_by_id[thread_id] = {
            "thread_id": thread_id,
            "description": thread.get("description", ""),
            "involved_characters": thread.get("involved_characters", []),
        }

    closed_items = plot_threads.get("closed", [])
    resolved_threads = memory.get("resolved_threads", [])
    closed_ids = {str(item).strip() for item in closed_items if str(item).strip()}
    if closed_ids:
        next_active = []
        for thread_id, thread in active_by_id.items():
            if thread_id in closed_ids or str(thread.get("description", "")).strip() in closed_ids:
                resolved_threads.append({"thread_id": thread_id, "description": thread.get("description", "")})
                continue
            next_active.append(thread)
        memory["active_threads"] = next_active
    else:
        memory["active_threads"] = list(active_by_id.values())

    if closed_ids:
        for item in closed_ids:
            resolved_threads.append({"thread_id": item, "description": item})

    deduped_resolved: list[dict[str, Any]] = []
    seen = set()
    for item in resolved_threads:
        if not isinstance(item, dict):
            continue
        key = str(item.get("thread_id") or item.get("description") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped_resolved.append(item)
    memory["resolved_threads"] = deduped_resolved[-RESOLVED_THREAD_LIMIT:]


def _merge_knowledge(memory: dict[str, Any], knowledge_fragments: Any) -> None:
    existing = memory.get("knowledge_fragments", [])
    merged: list[dict[str, Any]] = []
    seen = set()
    for item in list(existing) + list(knowledge_fragments or []):
        if not isinstance(item, dict):
            continue
        topic = _clean_text(item.get("topic", ""))
        fact = _clean_text(item.get("fact", ""))
        if not topic and not fact:
            continue
        key = (topic, fact)
        if key in seen:
            continue
        seen.add(key)
        merged.append({"topic": topic, "fact": fact})
    memory["knowledge_fragments"] = merged[-KNOWLEDGE_LIMIT:]


def _merge_payoff_beats(memory: dict[str, Any], payoff_beats: Any, *, chapter_num: int) -> None:
    """累积各章的爽点手段（type+means）到 recent_payoff_beats，滚动保留最近 PAYOFF_BEAT_LIMIT 条，
    带 chapter_num 便于下游按'近 N 章用过哪些手段'做去重。"""
    existing = memory.get("recent_payoff_beats", [])
    if not isinstance(existing, list):
        existing = []
    for item in payoff_beats or []:
        if not isinstance(item, dict):
            continue
        beat_type = _clean_text(item.get("type", ""))
        means = _clean_text(item.get("means", ""))
        if not beat_type and not means:
            continue
        existing.append({"chapter_num": chapter_num, "type": beat_type, "means": means})
    memory["recent_payoff_beats"] = existing[-PAYOFF_BEAT_LIMIT:]


def _merge_roadmap_completion(memory: dict[str, Any], roadmap_updates: Any, *, volume_num: int | None) -> None:
    if volume_num is None or not isinstance(roadmap_updates, dict):
        return
    raw_indexes = roadmap_updates.get("completed_stage_indexes", [])
    if not isinstance(raw_indexes, list):
        return

    key = str(volume_num)
    completion = memory.get("roadmap_completion", {})
    existing = completion.get(key, [])
    completed = {
        value
        for value in (_coerce_int(item) for item in existing)
        if value is not None and value > 0
    }
    for item in raw_indexes:
        value = _coerce_int(item)
        if value is not None and value > 0:
            completed.add(value)
    completion[key] = sorted(completed)
    memory["roadmap_completion"] = completion


def _fallback_running_summary(existing: str, latest: str) -> str:
    existing = _clean_text(existing)
    latest = _clean_text(latest)
    if not existing:
        return latest
    combined = f"{existing} {latest}".strip()
    if len(combined) <= 500:
        return combined
    return combined[-500:]


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return int(stripped)
        except ValueError:
            return None
    return None