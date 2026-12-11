"""补充资产（ElementDesigner addon 产物）归一化 —— 单一实现。

历史上 chapter_pipeline 与 phase_new_volume 各有一份近乎重复的归一化逻辑，且落位规则相反
（当前章把物品塞进主角背包，新卷把物品当世界物），幽灵地点处理也不一致（一个写回不存在的 ID、
一个落空）。这里统一为一个函数，用 placement_policy 区分两种落位语义，幽灵地点一律落空（None），
杜绝写库时外键失败导致整批资产回滚（见修复项 C4 / R3）。
"""

from __future__ import annotations

from typing import Any


def resolve_location_id(raw_value: Any, valid_location_ids: list[str]) -> str | None:
    """把引用解析为真实地点 ID。引用既不在有效地点集合、也无法子串命中时，
    视为幽灵地点，返回 None（落位置空），不返回不存在的 ID。"""
    if raw_value is None:
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    if text in valid_location_ids:
        return text
    for loc_id in valid_location_ids:
        if loc_id and loc_id in text:
            return loc_id
    return None


def is_villain_character(char: dict[str, Any], main_villain_id: str) -> bool:
    char_id = str(char.get("id", "")).strip()
    if main_villain_id and char_id == main_villain_id:
        return True
    role_text = " ".join(str(char.get(key, "")) for key in ("role", "identity", "name")).lower()
    return any(token in role_text for token in ("villain", "boss", "反派", "敌", "仇"))


def normalize_addon_assets(
    addon_raw: dict[str, Any],
    *,
    main_villain_id: str = "",
    protagonist_id: str | None = None,
    existing_location_ids: list[str] | None = None,
    placement_policy: str = "volume_reserve",
    char_location_fallback: str | None = None,
) -> dict[str, Any]:
    """归一化 ElementDesigner addon 产物为可入库结构。

    参数：
      main_villain_id: 用于判定新角色是否本卷主反派。
      protagonist_id: current_chapter 策略下新物品归主角持有时使用。
      existing_location_ids: 数据库已有地点 ID（与本次 new_locations 共同构成"有效地点"）。
      placement_policy:
        - "current_chapter"：新物品若有主角则落 inventory_item/owner=主角；否则 world_object。
        - "volume_reserve"：新物品一律 world_object/owner=None（新卷储备）。
      char_location_fallback: 新角色地点解析失败时的兜底地点（当前章传本章地点；新卷传 None）。
    """
    normalized: dict[str, Any] = {
        "supporting_characters": [],
        "villains": [],
        "locations": [],
        "items": [],
    }
    if not isinstance(addon_raw, dict):
        return normalized

    main_villain_id = str(main_villain_id or "").strip()
    protagonist_id = str(protagonist_id).strip() if protagonist_id else None
    existing_ids = [lid for lid in (existing_location_ids or []) if lid]

    # 1. 新地点
    new_location_ids: list[str] = []
    for loc in addon_raw.get("new_locations", []) or []:
        loc_id = str(loc.get("id", "")).strip()
        if not loc_id:
            continue
        new_location_ids.append(loc_id)
        normalized["locations"].append(
            {
                "id": loc_id,
                "name": loc.get("name", ""),
                "type": loc.get("type", ""),
                "description": loc.get("description", ""),
                "key_features": [value for value in [loc.get("danger_level", "")] if value],
            }
        )

    # 有效地点 = 本次新建 + 数据库已有（去重）
    valid_location_ids = new_location_ids + [lid for lid in existing_ids if lid not in new_location_ids]

    # 2. 新角色（判定 villain / supporting）
    for char in addon_raw.get("new_characters", []) or []:
        char_id = str(char.get("id", "")).strip()
        if not char_id:
            continue
        current_status = {
            "stats": char.get("stats", {}) or {},
            "state": "active",
            "location_id": resolve_location_id(char.get("initial_location_id"), valid_location_ids) or char_location_fallback,
            "inventory_ids": [],
        }
        base = {
            "id": char_id,
            "name": char.get("name", ""),
            "role": char.get("role", ""),
            "gender": char.get("gender", ""),
            "age": char.get("age", 0),
            "core_archetype": char.get("identity", "") or char.get("role", ""),
            "personality_tags": char.get("personality_tags", []) or [],
            "appearance": char.get("appearance", ""),
            "current_status": current_status,
        }
        if is_villain_character(char, main_villain_id):
            normalized["villains"].append(
                {
                    **base,
                    "catchphrase": char.get("catchphrase", ""),
                    "type": "MiniBoss" if char_id == main_villain_id else "Fodder",
                    "hatred_source": char.get("identity", "") or char.get("role", ""),
                    "fate_prediction": char.get("fate_prediction", "待定"),
                }
            )
        else:
            normalized["supporting_characters"].append(
                {
                    **base,
                    "catchphrase": char.get("catchphrase", ""),
                    "function_in_plot": char.get("role", ""),
                    "relationship_to_protagonist": char.get("relationship_to_protagonist", "待定"),
                }
            )

    # 3. 新物品（按 placement_policy 落位）
    for item in addon_raw.get("new_items", []) or []:
        item_id = str(item.get("id", "")).strip()
        if not item_id:
            continue
        if placement_policy == "current_chapter" and protagonist_id:
            placement = {"type": "inventory_item", "location_id": None, "owner_id": protagonist_id}
        else:
            placement = {
                "type": "world_object",
                "location_id": resolve_location_id(item.get("location_id"), valid_location_ids),
                "owner_id": None,
            }
        normalized["items"].append(
            {
                "id": item_id,
                "name": item.get("name", ""),
                "type": item.get("type", ""),
                "rarity": item.get("rarity", ""),
                "effect_description": item.get("effect", ""),
                "placement": placement,
            }
        )

    return normalized
