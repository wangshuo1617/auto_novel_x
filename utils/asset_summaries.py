"""世界观 / 已有资产摘要 —— 单一实现。

原先 chapter_pipeline 与 phase_new_volume 各有一份完全相同的
_build_world_setting_summary / _build_existing_assets_summary，这里上移复用（见修复项 R3）。
"""

from __future__ import annotations

from typing import Any


def build_world_setting_summary(world_setting: dict[str, Any]) -> str:
    background = (world_setting or {}).get("world_background", {}) or {}
    expectation = (world_setting or {}).get("reader_expectation", {}) or {}
    golden_finger = (world_setting or {}).get("golden_finger", {}) or {}
    parts = [
        f"世界背景：{background.get('description', '')}",
        f"核心资源：{background.get('core_resource', '')}",
        f"金手指：{golden_finger.get('name', '')} - {golden_finger.get('mechanism', '')}",
        f"前期看点：{expectation.get('early_stage_highlights', '')}",
    ]
    return "\n".join(part for part in parts if part.strip())


def build_existing_assets_summary(db_state: dict[str, Any]) -> str:
    db_state = db_state or {}
    protagonist = db_state.get("protagonist", {}) or {}
    lines = []
    if protagonist:
        lines.append(f"主角：{protagonist.get('name', '')} @ {protagonist.get('current_status', {}).get('location_id', '')}")
    if db_state.get("supporting_characters"):
        names = ", ".join(char.get("name", "") for char in db_state["supporting_characters"][:8] if char.get("name"))
        if names:
            lines.append(f"已有配角：{names}")
    if db_state.get("villains"):
        names = ", ".join(char.get("name", "") for char in db_state["villains"][:8] if char.get("name"))
        if names:
            lines.append(f"已有反派：{names}")
    if db_state.get("locations"):
        names = ", ".join(loc.get("name", "") for loc in db_state["locations"][:8] if loc.get("name"))
        if names:
            lines.append(f"已有地点：{names}")
    if db_state.get("items"):
        names = ", ".join(item.get("name", "") for item in db_state["items"][:8] if item.get("name"))
        if names:
            lines.append(f"已有物品：{names}")
    return "\n".join(lines)
