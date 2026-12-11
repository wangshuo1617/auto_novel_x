from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from agents import DraftSmith, PlotEngineer, WorldArchitect
from utils.book_artifacts import (
    chapter_display_name,
    detect_book_title,
    infer_main_story_goal_from_world_setting,
    plan_book_scale,
    list_artifact_paths,
    list_book_dirs,
    list_chapter_files,
    parse_chapter_identity,
    list_lore_files,
    list_plot_files,
    list_volume_plan_files,
    load_json_file,
    parse_lore_identity,
    parse_plot_range_identity,
    parse_volume_plan_number,
    per_volume_targets_from_outline,
    plot_arc_artifact_path,
    resolve_book_genre,
    resolve_relative_path,
    volume_count_from_outline,
    volume_outline_for,
    write_json_file,
    write_text_file,
)
from utils.consistency_checker import check_book_consistency
from utils.database import get_database_for_book
from utils.generation_state import list_generation_states, reconcile_stale_generation_state
from utils.llm_logging import list_llm_run_logs, use_llm_log_context
from utils.prompt_presets import (
    DEFAULT_PROMPT_PRESET_ID,
    create_prompt_preset,
    get_preset_chars_per_chapter,
    get_prompt_preset_view,
    list_prompt_presets,
    save_prompt_preset_meta,
    save_prompt_template,
    use_prompt_preset,
)
from utils.llm_client import gemini_client, gemini_translate, load_prompt_config
from utils.story_context import build_volume_progress, empty_story_memory, merge_lore_into_story_memory, story_context_for_draft, story_context_for_plot
from workflows.phase_initialization import (
    _business_markdown,
    _apply_outline_volume_targets,
    run_world_only,
    run_elements_and_first_volume,
)
from workflows.review_utils import is_review_passed, run_reader_review
from workflows.main_loop import MainLoop


BOOK_META_FILE = "book_meta.json"

DATABASE_TABLES: dict[str, dict[str, Any]] = {
    "characters": {
        "label": "角色",
        "primary_key": ["id"],
        "columns": ["id", "name", "type", "data", "created_at", "updated_at"],
        "json_columns": ["data"],
        "readonly_columns": ["created_at", "updated_at"],
        "required_columns": ["id", "name", "type", "data"],
    },
    "character_status": {
        "label": "角色状态",
        "primary_key": ["character_id"],
        "columns": ["character_id", "location_id", "state", "stats"],
        "json_columns": ["stats"],
        "required_columns": ["character_id"],
    },
    "character_inventory": {
        "label": "角色背包",
        "primary_key": ["character_id", "item_id"],
        "columns": ["character_id", "item_id", "quantity"],
        "integer_columns": ["quantity"],
        "required_columns": ["character_id", "item_id"],
        "defaults": {"quantity": 1},
    },
    "character_relations": {
        "label": "角色关系",
        "primary_key": ["character_id", "target_id"],
        "columns": ["character_id", "target_id", "relation", "trust_level"],
        "integer_columns": ["trust_level"],
        "required_columns": ["character_id", "target_id"],
        "defaults": {"trust_level": 50},
    },
    "locations": {
        "label": "地点",
        "primary_key": ["id"],
        "columns": ["id", "name", "type", "description", "data", "created_at"],
        "json_columns": ["data"],
        "readonly_columns": ["created_at"],
        "required_columns": ["id", "name"],
    },
    "items": {
        "label": "物品",
        "primary_key": ["id"],
        "columns": ["id", "name", "type", "rarity", "effect_description", "data", "created_at"],
        "json_columns": ["data"],
        "readonly_columns": ["created_at"],
        "required_columns": ["id", "name"],
    },
    "item_placement": {
        "label": "物品位置",
        "primary_key": ["item_id"],
        "columns": ["item_id", "placement_type", "location_id", "owner_id"],
        "required_columns": ["item_id"],
    },
}


@dataclass(slots=True)
class BookSummary:
    id: str
    title: str
    path: str
    genre: str
    tagline: str
    logline: str
    label_line: str
    blurb: str
    mini_theater: str
    chapter_count: int
    volume_count: int
    artifact_count: int
    updated_at: str
    main_story_goal: str
    prompt_preset_id: str
    prompt_preset_name: str


@dataclass(slots=True)
class ActionResult:
    success: bool
    message: str
    logs: str
    payload: dict[str, Any] | None = None


def _book_copy_fields(world_setting: Any) -> dict[str, Any]:
    """容错读取书名/文案字段：番茄放在顶层 commercial_packaging，
    default 放在 business_analysis。合并两处（commercial_packaging 优先），供总览/列表统一取值。"""
    if not isinstance(world_setting, dict):
        return {}
    business = world_setting.get("business_analysis", {}) or {}
    cp = world_setting.get("commercial_packaging", {}) or {}
    merged = dict(business)
    merged.update({k: v for k, v in cp.items() if v})
    return merged


def list_books(output_dir: str | Path = "output") -> list[BookSummary]:
    books: list[BookSummary] = []
    prompt_preset_map = {preset["id"]: preset for preset in list_prompt_presets()}
    for book_dir in list_book_dirs(output_dir):
        reconcile_stale_generation_state(book_dir)
        world_setting = load_json_file(book_dir / "world_setting.json", {})
        business = _book_copy_fields(world_setting)
        book_meta = _load_book_meta(book_dir)
        prompt_preset_id = str(book_meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)
        prompt_preset = prompt_preset_map.get(prompt_preset_id) or prompt_preset_map.get(DEFAULT_PROMPT_PRESET_ID, {})
        chapter_count = len(list_chapter_files(book_dir))
        volume_count = _volume_count(book_dir)
        books.append(
            BookSummary(
                id=book_dir.name,
                title=detect_book_title(book_dir),
                path=str(book_dir),
                genre=business.get("selected_genre", ""),
                tagline=business.get("tagline", ""),
                logline=business.get("logline", ""),
                label_line=business.get("label_line", ""),
                blurb=business.get("blurb", ""),
                mini_theater=business.get("mini_theater", ""),
                chapter_count=chapter_count,
                volume_count=volume_count,
                artifact_count=len(list_artifact_paths(book_dir)),
                updated_at=_format_timestamp(book_dir.stat().st_mtime),
                main_story_goal=book_meta.get("main_story_goal", "") or infer_main_story_goal_from_world_setting(world_setting),
                prompt_preset_id=prompt_preset_id,
                prompt_preset_name=str(prompt_preset.get("name", prompt_preset_id)),
            )
        )

    return books


def get_book_view(book_dir: str | Path) -> dict[str, Any]:
    book_path = Path(book_dir)
    reconcile_stale_generation_state(book_path)
    world_setting = load_json_file(book_path / "world_setting.json", {})
    book_meta = _load_book_meta(book_path)
    db = get_database_for_book(book_path)
    db_state = db.get_state()

    chapter_files = list_chapter_files(book_path)
    lore_files = list_lore_files(book_path)
    volume_plan_files = list_volume_plan_files(book_path)
    plot_files = list_plot_files(book_path)
    prompt_preset_id = str(book_meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)
    prompt_presets = list_prompt_presets()
    prompt_preset_map = {preset["id"]: preset for preset in prompt_presets}

    artifact_catalog = {
        "核心设定": [
            name for name in ["world_setting.json", "world_setting.md", BOOK_META_FILE] if (book_path / name).exists()
        ],
        "分卷计划": [path.name for path in volume_plan_files],
        "剧情大纲": [path.name for path in plot_files],
        "章节正文": [path.name for path in chapter_files],
        "历史档案": [path.name for path in lore_files],
        "数据库": ["database.db"] if (book_path / "database.db").exists() else [],
        "弃用产物": ["element_data.json"] if (book_path / "element_data.json").exists() else [],
        "其他产物": _collect_misc_artifacts(book_path),
    }

    return {
        "summary": asdict(_find_book_summary(book_path)),
        "book_meta": book_meta,
        "prompt_preset": prompt_preset_map.get(prompt_preset_id) or prompt_preset_map.get(DEFAULT_PROMPT_PRESET_ID, {}),
        "prompt_presets": prompt_presets,
        "world_setting": world_setting,
        "element_data": db_state,
        "db_state": db_state,
        "artifact_catalog": artifact_catalog,
        "chapter_options": [
            {
                "path": path.name,
                "label": chapter_display_name(path),
            }
            for path in chapter_files
        ],
        "lore_options": [path.name for path in lore_files],
    }


def preview_book_concept(
    human_idea: str,
    main_story_goal: str,
    expected_total_words: int,
    prompt_preset_id: str = DEFAULT_PROMPT_PRESET_ID,
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    """建书第一步（省 token）：只生成 简纲/角色卡/看点/创新点 供作者预览采纳。
    不落盘、不建书；采纳后再调 create_book_with_initialization 生成完整设定。"""
    preset = prompt_preset_id or DEFAULT_PROMPT_PRESET_ID

    def _do():
        with use_prompt_preset(preset):
            architect = WorldArchitect(
                trend_analysis={},
                human_idea=human_idea.strip(),
                main_story_goal=main_story_goal.strip(),
                expected_total_words=int(expected_total_words or 0),
            )
            concept = architect.run_preview()
        if not isinstance(concept, dict):
            raise ValueError("简纲预览必须返回 JSON 对象")
        return concept

    return _capture_action(_do, message="简纲预览已生成。", log_callback=log_callback)


def create_book_with_initialization(
    output_dir: str | Path,
    human_idea: str,
    main_story_goal: str,
    expected_total_words: int,
    chars_per_chapter: int = 0,
    trend_analysis_text: str = "",
    prompt_preset_id: str = DEFAULT_PROMPT_PRESET_ID,
    adopted_concept: dict[str, Any] | None = None,
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    """兼容入口（一步到底）：建世界观 → 直接建元素+第一卷，中间不停顿。
    前端现走两步（create_book_and_world → finalize_book_setup）。"""
    world_result = create_book_and_world(
        output_dir, human_idea, main_story_goal, expected_total_words,
        chars_per_chapter=chars_per_chapter, trend_analysis_text=trend_analysis_text,
        prompt_preset_id=prompt_preset_id, adopted_concept=adopted_concept,
        log_callback=log_callback,
    )
    if not world_result.success or not world_result.payload:
        return world_result
    book_dir = world_result.payload["book_dir"]
    return finalize_book_setup(book_dir, prompt_preset_id=prompt_preset_id, log_callback=log_callback)


def create_book_and_world(
    output_dir: str | Path,
    human_idea: str,
    main_story_goal: str,
    expected_total_words: int,
    chars_per_chapter: int = 0,
    trend_analysis_text: str = "",
    prompt_preset_id: str = DEFAULT_PROMPT_PRESET_ID,
    adopted_concept: dict[str, Any] | None = None,
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    """建书拆步①：建目录、存 meta、只生成世界观（含分卷剧情），停下供审核。不建元素/第一卷。"""
    trend_analysis = {}
    if trend_analysis_text.strip():
        trend_analysis = json.loads(trend_analysis_text)

    effective_cpc = int(chars_per_chapter) if chars_per_chapter and int(chars_per_chapter) > 0 else get_preset_chars_per_chapter(prompt_preset_id)
    scale = plan_book_scale(int(expected_total_words or 0), effective_cpc)

    effective_idea = human_idea.strip()
    if isinstance(adopted_concept, dict) and adopted_concept:
        effective_idea = _merge_concept_into_idea(effective_idea, adopted_concept)

    loop = MainLoop(
        output_dir=str(output_dir),
        trend_analysis=trend_analysis,
        human_idea=effective_idea,
        main_story_goal=main_story_goal.strip(),
        prompt_preset_id=prompt_preset_id,
    )
    _save_book_meta(
        loop.book_dir,
        {
            "human_idea": human_idea.strip(),
            "main_story_goal": main_story_goal.strip(),
            "prompt_preset_id": prompt_preset_id,
            "expected_total_words": scale["expected_total_words"],
            "chars_per_chapter": scale["chars_per_chapter"],
            "total_chapters": scale["total_chapters"],
            "volume_count": scale["volume_count"],
            "chapters_per_volume": scale["chapters_per_volume"],
            "per_volume_targets": scale["per_volume_targets"],
            "created_at": datetime.now().isoformat(),
        },
    )

    def _do():
        # 必须在书籍绑定的 prompt 预设上下文内生成世界观，否则 load_prompt_config 会回退 default 预设，
        # 产出 default 结构（只有 business_analysis+novel_setting，缺 commercial_packaging/outline/character_cards），
        # 导致审核页书名候选、分卷剧情读取不到、per_volume_targets 落空。
        # 同时包 use_llm_log_context，让世界观生成+审核的 LLM 调用落 llm_runs（否则这步不可回看评分）。
        from utils.llm_logging import use_llm_log_context
        with use_prompt_preset(prompt_preset_id or DEFAULT_PROMPT_PRESET_ID), use_llm_log_context(loop.book_dir, "create_world"):
            run_world_only(loop)  # 落盘 world_setting + 按大纲重算 per_volume_targets
        world_setting = load_json_file(loop.book_dir / "world_setting.json", {})
        return {
            "book_dir": str(loop.book_dir),
            "title": detect_book_title(loop.book_dir),
            "prompt_preset_id": prompt_preset_id,
            "world_setting": world_setting,
            "scale": scale,
        }

    return _capture_action(
        _do,
        message=f"世界观与分卷剧情已生成（全书约 {scale['total_chapters']} 章）。请审核/编辑分卷剧情后确认。",
        log_callback=log_callback,
    )


def _recompute_per_volume_targets(book_path: Path) -> list[int]:
    """按当前 world_setting.outline 的分卷 + book_meta.total_chapters 重算每卷章数预算，写回 book_meta。
    供确认建卷、以及产物编辑保存分卷剧情后调用。返回重算后的 per_volume_targets。"""
    world_setting = load_json_file(book_path / "world_setting.json", {})
    meta = _load_book_meta(book_path)
    try:
        total_chapters = int(meta.get("total_chapters") or 0)
    except (TypeError, ValueError):
        total_chapters = 0
    targets = per_volume_targets_from_outline(world_setting, total_chapters)
    vol_count = volume_count_from_outline(world_setting)
    updates: dict[str, Any] = {"per_volume_targets": targets}
    if vol_count > 0:
        updates["volume_count"] = vol_count
    _save_book_meta(book_path, updates)
    return targets


def finalize_book_setup(
    book_dir: str | Path,
    edited_world_setting_json: str | None = None,
    prompt_preset_id: str = "",
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    """建书拆步②：（可选）写回编辑后的 world_setting → 重算 per_volume_targets → 生成元素+第一卷。"""
    book_path = Path(book_dir)
    meta = _load_book_meta(book_path)
    preset = prompt_preset_id or str(meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)
    goal = str(meta.get("main_story_goal", "")).strip()

    if edited_world_setting_json is not None and edited_world_setting_json.strip():
        parsed = json.loads(edited_world_setting_json)
        if not isinstance(parsed, dict):
            raise ValueError("world_setting 必须是 JSON 对象")
        write_json_file(book_path / "world_setting.json", parsed)

    targets = _recompute_per_volume_targets(book_path)

    def _do():
        loop = MainLoop(book_dir_path=str(book_path), main_story_goal=goal, prompt_preset_id=preset)
        # loop 以"已存在书籍"加载，is_existing_book=True；直接调子流程（不走 run_initialization 早退）
        with use_prompt_preset(preset):
            from utils.llm_logging import use_llm_log_context
            with use_llm_log_context(book_path, "finalize_setup"):
                run_elements_and_first_volume(loop)
        return {
            "book_dir": str(book_path),
            "title": detect_book_title(book_path),
            "prompt_preset_id": preset,
            "per_volume_targets": targets,
        }

    msg = f"已生成初始元素与第一卷粗纲。全书 {len(targets)} 卷，各卷章数预算 {targets}。" if targets else "已生成初始元素与第一卷粗纲。"
    return _capture_action(_do, message=msg, log_callback=log_callback)


def save_world_outline_edit(book_dir: str | Path, edited_world_setting_json: str) -> ActionResult:
    """审核页「保存修改」：写回编辑后的 world_setting.json 并重算 per_volume_targets。"""
    book_path = Path(book_dir)

    def _do():
        parsed = json.loads(edited_world_setting_json)
        if not isinstance(parsed, dict):
            raise ValueError("world_setting 必须是 JSON 对象")
        write_json_file(book_path / "world_setting.json", parsed)
        targets = _recompute_per_volume_targets(book_path)
        return {"book_dir": str(book_path), "per_volume_targets": targets, "world_setting": parsed}

    return _capture_action(_do, message="分卷剧情修改已保存，章数预算已重算。")



def _merge_concept_into_idea(human_idea: str, concept: dict[str, Any]) -> str:
    """把作者已采纳的简纲/角色卡/看点/创新点并入 human_idea，作为完整世界观生成的约束。"""
    parts = [human_idea] if human_idea else []
    synopsis = str(concept.get("synopsis", "")).strip()
    if synopsis:
        parts.append(f"【已采纳简纲，请严格沿用其起承转合与主线】\n{synopsis}")
    cards = concept.get("character_cards")
    if isinstance(cards, list) and cards:
        lines = []
        for c in cards:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name", "")).strip()
            if not name:
                continue
            lines.append(
                f"- {name}（{c.get('role','')}）：{c.get('persona_tag','')}"
                f"{'；' + str(c.get('background','')) if c.get('background') else ''}"
            )
        if lines:
            parts.append("【已采纳角色卡，请沿用人设】\n" + "\n".join(lines))
    highlights = str(concept.get("highlights", "")).strip()
    if highlights:
        parts.append(f"【已采纳看点】{highlights}")
    innovation = str(concept.get("innovation_point", "")).strip()
    if innovation:
        parts.append(f"【已采纳创新点】{innovation}")
    return "\n\n".join(parts)



def run_book_action(
    book_dir: str | Path,
    action: str,
    main_story_goal: str = "",
    chapter_count: int = 1,
    prompt_preset_id: str = "",
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    book_path = Path(book_dir)
    reconcile_stale_generation_state(book_path)
    book_meta = _load_book_meta(book_path)
    world_setting = load_json_file(book_path / "world_setting.json", {})
    selected_prompt_preset_id = prompt_preset_id or str(_load_book_meta(book_path).get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)
    effective_main_story_goal = (
        main_story_goal.strip()
        or str(book_meta.get("main_story_goal", "")).strip()
        or infer_main_story_goal_from_world_setting(world_setting)
    )
    _save_book_meta(
        book_path,
        {"main_story_goal": effective_main_story_goal, "prompt_preset_id": selected_prompt_preset_id},
    )
    loop = MainLoop(
        book_dir_path=str(book_path),
        main_story_goal=effective_main_story_goal,
        prompt_preset_id=selected_prompt_preset_id,
    )

    if action == "generate_chapter":
        return _capture_action(
            lambda: _generate_chapter_and_maybe_start_new_volume(loop),
            message="已生成下一章，并检查当前卷 roadmap 完成状态。",
            log_callback=log_callback,
        )
    if action == "generate_chapters":
        validated_count = _validate_batch_chapter_count(chapter_count)
        return _capture_action(
            lambda: _generate_multiple_chapters(
                book_path,
                main_story_goal=effective_main_story_goal,
                prompt_preset_id=selected_prompt_preset_id,
                chapter_count=validated_count,
            ),
            message=f"已连续生成 {validated_count} 章，并逐章检查卷切换状态。",
            log_callback=log_callback,
        )
    if action == "start_new_volume":
        return _capture_action(lambda: _start_new_volume(loop), message="已开始新卷。", log_callback=log_callback)

    raise ValueError(f"未知动作: {action}")


def list_prompt_preset_summaries() -> list[dict[str, Any]]:
    return list_prompt_presets()


def get_prompt_preset_detail(preset_id: str) -> dict[str, Any]:
    return get_prompt_preset_view(preset_id)


def create_prompt_preset_copy(name: str, description: str = "", source_preset_id: str = DEFAULT_PROMPT_PRESET_ID) -> dict[str, Any]:
    return create_prompt_preset(name=name, description=description, source_preset_id=source_preset_id)


def update_prompt_preset_info(preset_id: str, name: str | None = None, description: str | None = None) -> dict[str, Any]:
    return save_prompt_preset_meta(preset_id, name=name, description=description)


def save_prompt_template_config(preset_id: str, template_name: str, config: dict[str, Any]) -> dict[str, Any]:
    return save_prompt_template(preset_id, template_name, config)


def update_book_prompt_preset(book_dir: str | Path, prompt_preset_id: str) -> None:
    _save_book_meta(book_dir, {"prompt_preset_id": prompt_preset_id})


def delete_book(book_dir: str | Path) -> dict[str, Any]:
    book_path = Path(book_dir).resolve()
    if not book_path.exists():
        raise ValueError(f"书籍目录不存在：{book_path}")
    if not book_path.is_dir():
        raise ValueError(f"书籍路径不是目录：{book_path}")
    if not book_path.name.startswith("book_"):
        raise ValueError(f"仅支持删除 book_* 书籍目录：{book_path.name}")
    if not any((book_path / marker).exists() for marker in ("world_setting.json", BOOK_META_FILE, "database.db")):
        raise ValueError(f"目标目录看起来不是有效书籍目录：{book_path}")

    book_title = detect_book_title(book_path)
    shutil.rmtree(book_path)
    return {"book_dir": str(book_path), "title": book_title}


def read_artifact_text(book_dir: str | Path, relative_path: str) -> str:
    artifact_path = resolve_relative_path(book_dir, relative_path)
    with open(artifact_path, "r", encoding="utf-8") as f:
        return f.read()


def save_artifact_text(book_dir: str | Path, relative_path: str, content: str) -> None:
    artifact_path = resolve_relative_path(book_dir, relative_path)
    if artifact_path.suffix == ".json":
        parsed = json.loads(content)
        write_json_file(artifact_path, parsed)
        return
    write_text_file(artifact_path, content)


def regenerate_artifact(
    book_dir: str | Path,
    relative_path: str,
    prompt_preset_id: str = "",
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    book_path = Path(book_dir)
    selected_prompt_preset_id = prompt_preset_id or str(
        _load_book_meta(book_path).get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID
    )
    return _capture_action(
        lambda: _regenerate_artifact(book_path, relative_path, selected_prompt_preset_id),
        message=f"已重生成 {relative_path}。",
        log_callback=log_callback,
    )


def get_book_health_report(book_dir: str | Path) -> dict[str, Any]:
    return check_book_consistency(book_dir)


def get_generation_state_history(book_dir: str | Path, limit: int = 20) -> list[dict[str, Any]]:
    return list_generation_states(book_dir, limit=limit)


def get_llm_run_log_history(book_dir: str | Path, limit: int = 20) -> list[dict[str, Any]]:
    return list_llm_run_logs(book_dir, limit=limit)


def list_database_tables(book_dir: str | Path) -> list[dict[str, Any]]:
    db = get_database_for_book(book_dir)
    rows = []
    for table_name, schema in DATABASE_TABLES.items():
        cursor = db.conn.execute(f"SELECT COUNT(*) AS count FROM {table_name}")
        count = cursor.fetchone()["count"]
        rows.append(
            {
                "name": table_name,
                "label": schema["label"],
                "row_count": count,
                "primary_key": schema["primary_key"],
            }
        )
    return rows


def get_database_table(book_dir: str | Path, table_name: str) -> dict[str, Any]:
    schema = _database_table_schema(table_name)
    db = get_database_for_book(book_dir)
    order_by = ", ".join(schema["primary_key"])
    cursor = db.conn.execute(f"SELECT {', '.join(schema['columns'])} FROM {table_name} ORDER BY {order_by}")
    rows = [dict(row) for row in cursor.fetchall()]
    return {
        "name": table_name,
        "label": schema["label"],
        "columns": schema["columns"],
        "primary_key": schema["primary_key"],
        "json_columns": schema.get("json_columns", []),
        "integer_columns": schema.get("integer_columns", []),
        "readonly_columns": schema.get("readonly_columns", []),
        "required_columns": schema.get("required_columns", []),
        "rows": rows,
    }


def save_database_table(book_dir: str | Path, table_name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    schema = _database_table_schema(table_name)
    db = get_database_for_book(book_dir)
    normalized_rows = [
        _normalize_database_row(schema, row)
        for row in rows
        if _row_has_any_value(row, schema["columns"])
    ]

    pk_columns = schema["primary_key"]
    writable_columns = [column for column in schema["columns"] if column not in schema.get("readonly_columns", [])]
    existing_keys = _database_primary_keys(db, table_name, pk_columns)
    incoming_keys = {_row_key(row, pk_columns) for row in normalized_rows}
    delete_keys = existing_keys - incoming_keys
    _validate_database_deletes(db, table_name, pk_columns, delete_keys)
    _validate_database_rows(table_name, normalized_rows)

    with db.conn:
        if table_name == "character_inventory":
            _replace_character_inventory_rows(db, normalized_rows)
        elif table_name == "item_placement":
            _replace_item_placement_rows(db, normalized_rows)
        else:
            for key in delete_keys:
                _delete_database_row(db, table_name, pk_columns, key)
            for row in normalized_rows:
                _upsert_database_row(db, table_name, pk_columns, writable_columns, row)

    return {
        "saved_rows": len(normalized_rows),
        "deleted_rows": len(delete_keys),
    }


def _database_table_schema(table_name: str) -> dict[str, Any]:
    if table_name not in DATABASE_TABLES:
        raise ValueError(f"不支持编辑数据表: {table_name}")
    schema = dict(DATABASE_TABLES[table_name])
    schema["name"] = table_name
    return schema


def is_regeneratable_artifact(relative_path: str) -> bool:
    """True when _regenerate_artifact supports this path."""
    if relative_path in ("world_setting.json", "world_setting.md"):
        return True
    if parse_chapter_identity(relative_path) is not None:
        return True
    return parse_plot_range_identity(relative_path) is not None


def is_chapter_artifact(relative_path: str) -> bool:
    """True when the artifact is a chapter markdown (可编辑细纲后重生成)。"""
    return parse_chapter_identity(relative_path) is not None


def _regenerate_artifact(book_path: Path, relative_path: str, prompt_preset_id: str) -> dict[str, Any]:
    if relative_path == "world_setting.json":
        return _regenerate_world_setting(book_path, prompt_preset_id)
    if relative_path == "world_setting.md":
        return _rebuild_world_setting_markdown(book_path)
    chapter_identity = parse_chapter_identity(relative_path)
    if chapter_identity:
        return _regenerate_chapter_markdown(book_path, relative_path, prompt_preset_id)
    if parse_plot_range_identity(relative_path):
        return _regenerate_plot_arc(book_path, relative_path, prompt_preset_id)
    raise ValueError(f"暂不支持自动重生成该产物：{relative_path}")


def _regenerate_plot_arc(book_path: Path, relative_path: str, prompt_preset_id: str) -> dict[str, Any]:
    plot_file = resolve_relative_path(book_path, relative_path)
    identity = parse_plot_range_identity(plot_file)
    if identity is None:
        raise ValueError(f"无法识别剧情大纲文件：{relative_path}")
    volume_num, start_chapter, _ = identity

    world_setting = load_json_file(book_path / "world_setting.json", {})
    if not isinstance(world_setting, dict) or not world_setting:
        raise ValueError("缺少 world_setting.json，无法重生成剧情大纲")
    novel_setting = world_setting.get("novel_setting", {})
    db_state = get_database_for_book(book_path).get_state()

    volume_plan: dict = {}
    for vf in list_volume_plan_files(book_path):
        if parse_volume_plan_number(vf) == volume_num:
            volume_plan = load_json_file(vf, {})
            break

    story_memory, lore_records = _rebuild_story_memory_before_chapter(book_path, volume_num, start_chapter)
    story_history = story_context_for_plot(story_memory)
    volume_progress = build_volume_progress(volume_plan, start_chapter, target_chapters=int((volume_plan or {}).get("target_chapters") or 0) or None)

    print(f"正在重生成第 {volume_num} 卷第 {start_chapter} 章起的剧情大纲...")
    from workflows.chapter_pipeline import review_plot_arc
    plot_result: dict = {}
    plot_arc: list = []
    feedback_text = ""
    passed = False
    with use_prompt_preset(prompt_preset_id):
        for attempt in range(3):
            plot_result = PlotEngineer(
                world_setting=novel_setting,
                db_state=db_state,
                story_history=story_history,
                volume_plan=volume_plan,
                volume_progress=volume_progress,
                current_chapter_num=start_chapter,
                review_feedback=feedback_text,
            ).run()
            if not isinstance(plot_result, dict):
                raise ValueError("PlotEngineer 必须返回 JSON 对象")
            plot_arc = plot_result.get("plot_arc") or []
            if not plot_arc:
                feedback_text = "上一版细纲为空，请重新生成完整细纲。"
                print(f"⚠ 细纲为空，重试 {attempt + 1}/3")
                continue
            for i, entry in enumerate(plot_arc):
                if isinstance(entry, dict):
                    entry["chapter_num"] = start_chapter + i
            # 补审核：毒舌书评人 + 连贯性守门员（审整批）
            passed, feedback_text = review_plot_arc(
                plot_result,
                novel_setting=novel_setting,
                db_state=db_state,
                world_setting=world_setting,
                volume_plan=volume_plan,
                volume_progress=volume_progress,
                story_history=story_history,
                genre=resolve_book_genre(world_setting),
            )
            if passed:
                break
            print(f"⚠ 重生成细纲审核未通过，重试 {attempt + 1}/3：{feedback_text[:120]}")

    if not plot_arc:
        raise ValueError("PlotEngineer 返回了空大纲")
    if not passed:
        raise RuntimeError(f"细纲重生成失败：审核 3 次未通过。最后反馈：{feedback_text[:200]}")

    # 覆盖写盘前保留旧文件里作者已审定的细纲（user_override），防止重生成时静默丢失
    old_plot = load_json_file(plot_file, {})
    old_overrides = {
        entry.get("chapter_num"): str(entry.get("user_override", "")).strip()
        for entry in (old_plot.get("plot_arc", []) if isinstance(old_plot, dict) else [])
        if isinstance(entry, dict) and isinstance(entry.get("chapter_num"), int)
        and str(entry.get("user_override", "")).strip()
    }
    from workflows.chapter_pipeline import _reapply_user_overrides
    reapplied = _reapply_user_overrides(plot_arc, old_overrides)
    if reapplied:
        print(f"✓ 已保留 {reapplied} 条作者审定细纲(user_override)")

    plot_result["volume_num"] = volume_num
    plot_result["volume_progress"] = volume_progress
    write_json_file(plot_file, plot_result)
    return {"artifact": relative_path}


def _regenerate_world_setting(book_path: Path, prompt_preset_id: str) -> dict[str, Any]:
    current_world_setting = load_json_file(book_path / "world_setting.json", {})
    if not isinstance(current_world_setting, dict) or not current_world_setting:
        raise ValueError("缺少可用于重生成的 world_setting.json")

    book_meta = _load_book_meta(book_path)
    with use_prompt_preset(prompt_preset_id):
        system_prompt = load_prompt_config("world_architect_prompt", "system")
        response_schema = load_prompt_config("world_architect_prompt", "json_schema")

    current_title = ((current_world_setting.get("business_analysis") or {}).get("book_title") or "").strip()
    user_prompt = f"""
# Context
你正在重生成一本已存在小说的总纲。目标不是推翻它，而是在保留核心 premise、人物关系、世界观底盘和商业方向的前提下，输出符合当前提示词要求的完整新版总纲。

## 已有 book_meta
{json.dumps(book_meta, ensure_ascii=False, indent=2)}

## 当前总纲（必须优先保留）
{json.dumps(current_world_setting, ensure_ascii=False, indent=2)}

# Task
请基于当前总纲做“保守升级”，输出完整 JSON：
1. 尽量保留现有书名、题材、核心关系、世界观逻辑、独特卖点与情绪基调。
2. 如果当前总纲缺少新 schema 要求的字段，必须补齐，尤其是 `ending_blueprint`。
3. 如果当前内容与现行提示词冲突，只做最小必要改写，不要把整本书改成另一套 premise。
4. 如果已有书名质量足够好，默认保留原书名：{current_title or "（如无则自行拟定）"}。
5. 不要把自伤、轻生、跳崖、拿命威胁他人写成核心卖点、关系推进器或终局高光。

# Output
严格按照当前 schema 输出完整 JSON，不要附加解释。
""".strip()

    with use_prompt_preset(prompt_preset_id):
        result = gemini_client(system_prompt, user_prompt, response_schema)
    if not isinstance(result, dict):
        raise ValueError("重生成的 world_setting 必须是 JSON 对象")

    write_json_file(book_path / "world_setting.json", result)
    novel_setting = result.get("novel_setting", {})
    write_text_file(book_path / "world_setting.md", _business_markdown(result.get("business_analysis", {}), novel_setting))
    return {"artifact": "world_setting.json", "book_title": detect_book_title(book_path)}


def _resync_last_chapter_artifacts(
    book_path: Path,
    volume_num: int,
    chapter_num: int,
    chapter_title: str,
    raw_text: str,
    chapter_outline: dict[str, Any],
    novel_setting: dict[str, Any],
    prompt_preset_id: str,
) -> bool:
    """重生成「全书最后一章」后，与完整管线一致地回写 lore / story_memory / 数据库。
    仅用于最后一章：中间章回写会让后续章节的档案/记忆/数据库全部错位（用户已确认）。
    复用主管线 chapter_pipeline._run_writeback（LoreArchivist + lore 文件 + story_memory）
    与 ContinuityKeeper 的 database_updates。返回是否成功回写。"""
    from workflows.chapter_pipeline import _run_writeback
    from agents import ContinuityKeeper
    from utils.llm_logging import use_llm_log_context

    # 构造临时 loop 并对齐到被重生成的这一章（load_existing_book 会把指针停在"下一待写章"，需回退）
    loop = MainLoop(
        book_dir_path=str(book_path),
        prompt_preset_id=prompt_preset_id,
    )
    story_memory, prior_lore_records = _rebuild_story_memory_before_chapter(book_path, volume_num, chapter_num)
    loop.story_memory = story_memory
    loop.lore_records = list(prior_lore_records)
    loop.current_volume_num = volume_num
    loop.current_chapter_num = chapter_num
    loop.current_global_chapter_num = len(prior_lore_records) + 1

    with use_prompt_preset(prompt_preset_id), use_llm_log_context(book_path, f"resync_v{volume_num}_c{chapter_num}"):
        # 1) 数据库：连贯性守门员产出 database_updates 后应用（与主管线 _run_audit_phase 同源）
        world_rules = (loop.world_setting or {}).get("novel_setting", {}).get("world_rules") if loop.world_setting else None
        continuity_result = ContinuityKeeper(
            db_state=loop.db.get_state(),
            chapter_outline=json.dumps(chapter_outline, ensure_ascii=False),
            generated_text=raw_text,
            world_rules=world_rules,
        ).run()
        if isinstance(continuity_result, dict):
            database_updates = continuity_result.get("database_updates") or {}
            if database_updates:
                try:
                    loop.db.update(database_updates)
                    print("✓ 已更新数据库状态")
                except Exception as e:
                    print(f"⚠ 数据库更新失败，跳过（正文与 lore 仍会回写）：{e}")

        # 2) lore 文件 + story_memory + 悬念：复用主管线回写逻辑（会覆盖本章旧 lore）
        _run_writeback(loop, chapter_title, raw_text, chapter_outline)
    print("✓ 已同步 lore / story_memory / 数据库")
    return True


def _rebuild_world_setting_markdown(book_path: Path) -> dict[str, Any]:
    world_setting = load_json_file(book_path / "world_setting.json", {})
    if not isinstance(world_setting, dict) or not world_setting:
        raise ValueError("缺少 world_setting.json，无法重生成 world_setting.md")
    novel_setting = world_setting.get("novel_setting", {})
    write_text_file(book_path / "world_setting.md", _business_markdown(world_setting.get("business_analysis", {}), novel_setting))
    return {"artifact": "world_setting.md"}


def _regenerate_chapter_markdown(book_path: Path, relative_path: str, prompt_preset_id: str) -> dict[str, Any]:
    chapter_path = resolve_relative_path(book_path, relative_path)
    chapter_identity = parse_chapter_identity(chapter_path)
    if chapter_identity is None:
        raise ValueError(f"无法识别章节产物：{relative_path}")
    volume_num, chapter_num = chapter_identity

    world_setting = load_json_file(book_path / "world_setting.json", {})
    if not isinstance(world_setting, dict) or not world_setting:
        raise ValueError("缺少 world_setting.json，无法重生成章节")
    novel_setting = world_setting.get("novel_setting", {})
    if not isinstance(novel_setting, dict) or not novel_setting:
        raise ValueError("world_setting.json 缺少 novel_setting，无法重生成章节")

    chapter_outline, plot_analysis, plot_data = _load_chapter_outline_for_regeneration(book_path, volume_num, chapter_num)
    db_state = get_database_for_book(book_path).get_state()
    story_memory, prior_lore_records = _rebuild_story_memory_before_chapter(book_path, volume_num, chapter_num)
    story_history_for_draft = story_context_for_draft(story_memory, prior_lore_records)
    previous_chapter_ending = _extract_chapter_hook(_load_previous_chapter_ending(book_path, volume_num, chapter_num)) if _load_previous_chapter_ending(book_path, volume_num, chapter_num) else ""
    plot_data_for_draft = _build_plot_data_for_draft_from_outline(db_state, chapter_outline)
    # 作者审定版细纲优先：若该章已保存 user_override，作为最高优先级创作指导注入，
    # 确保重生成的正文严格按修改后的细纲，而非原始 plot_points。
    user_override = str(chapter_outline.get("user_override", "")).strip()
    if user_override:
        plot_data_for_draft["author_approved_outline"] = user_override
        print("✓ 检测到作者审定版细纲，重生成将严格按此细纲创作")
    # 审核视图与生成对象对齐：有 override 时审核也必须看到它，否则拿旧 plot_points 校验新正文（见修复项 C2）。
    review_outline = {**chapter_outline, "author_approved_outline": user_override} if user_override else chapter_outline

    print(f"正在重生成第 {volume_num} 卷第 {chapter_num} 章...")
    later_chapters = [
        path for path in list_chapter_files(book_path)
        if (identity := parse_chapter_identity(path)) and identity > (volume_num, chapter_num)
    ]
    if later_chapters:
        print("⚠ 当前仅重写该章节 Markdown，不会自动重算后续章节、lore 或 story_memory。")

    last_review: dict[str, Any] = {}
    raw_text = ""
    chapter_title = f"第{chapter_num}章"

    _meta = _load_book_meta(book_path)
    book_cpc = 0
    if isinstance(_meta, dict):
        try:
            book_cpc = int(_meta.get("chars_per_chapter") or 0)
        except (TypeError, ValueError):
            book_cpc = 0
    from utils.prompt_presets import get_preset_chars_per_chapter, use_book_chars_per_chapter
    with use_prompt_preset(prompt_preset_id), use_book_chars_per_chapter(book_cpc):
        target_chars = get_preset_chars_per_chapter()
        word_floor = int(target_chars * 0.9)
        for attempt in range(3):
            rewrite_feedback = ""
            if last_review and attempt > 0:
                rewrite_feedback = "\n".join(last_review.get("improvement_suggestions", []))
            raw_text, chapter_title = _draft_chapter_markdown(
                novel_setting=novel_setting,
                db_state=db_state,
                story_history_for_draft=story_history_for_draft,
                previous_chapter_ending=previous_chapter_ending,
                plot_analysis=plot_analysis,
                plot_data_for_draft=plot_data_for_draft,
                chapter_num=chapter_num,
                rewrite_feedback=rewrite_feedback,
            )
            last_review = run_reader_review(
                review_stage="chapter_draft",
                genre=resolve_book_genre(world_setting),
                content_to_review=raw_text,
                context_payload={
                    "chapter_outline": review_outline,
                    "plot_analysis": plot_analysis,
                    "plot_data": plot_data,
                    "story_context": story_history_for_draft,
                    "previous_chapter_ending": previous_chapter_ending,
                    "chapter_cliffhanger": chapter_outline.get("cliffhanger", ""),
                },
                evaluation_focus="检查重生成章节是否兑现当前章大纲、承接前文，并修复当前用户指出的人物与关系问题。",
            ) or {"decision": "PASS", "score": 3}
            score = _coerce_int(last_review.get("score", 3), 3)
            char_count = sum(1 for c in raw_text if not c.isspace())
            if is_review_passed(last_review) and char_count >= word_floor:
                print(f"✓ 章节审核通过 (评分: {score}/5, 字数≈{char_count})")
                break
            if char_count < word_floor and attempt < 2:
                wc_note = f"\n字数不足（当前约{char_count}字），请将正文扩充至{target_chars}字左右。"
                rewrite_feedback = "\n".join(last_review.get("improvement_suggestions", [])) + wc_note
                # skip the outer rewrite_feedback assignment next iteration
                last_review = {}
                raw_text, chapter_title = _draft_chapter_markdown(
                    novel_setting=novel_setting,
                    db_state=db_state,
                    story_history_for_draft=story_history_for_draft,
                    previous_chapter_ending=previous_chapter_ending,
                    plot_analysis=plot_analysis,
                    plot_data_for_draft=plot_data_for_draft,
                    chapter_num=chapter_num,
                    rewrite_feedback=rewrite_feedback,
                )
                char_count = sum(1 for c in raw_text if not c.isspace())
                print(f"  字数扩充后≈{char_count}")
                break
            print(f"⚠ 章节审核未通过（尝试 {attempt + 1}/3）：{last_review.get('review_summary', '无反馈')}")
        else:
            raise RuntimeError(f"章节重生成失败：{last_review.get('review_summary', '审核未通过')}")

    write_text_file(chapter_path, f"# {chapter_title}\n\n{raw_text}")
    print(f"✓ 章节已重生成: {chapter_path.name}")

    # 若重生成的是全书最后一章，则与完整管线一致地回写 lore/story_memory/数据库；
    # 中间章仅改 md（回写会让后续章节全部错位，已确认）。
    resynced = False
    if not later_chapters:
        try:
            resynced = _resync_last_chapter_artifacts(
                book_path, volume_num, chapter_num, chapter_title, raw_text,
                review_outline, novel_setting, prompt_preset_id,
            )
        except Exception as e:
            print(f"⚠ 最后一章回写 lore/记忆/数据库失败，正文已保存但状态未同步：{e}")
            resynced = False

    return {
        "artifact": relative_path,
        "title": chapter_title,
        "volume_num": volume_num,
        "chapter_num": chapter_num,
        "scope": "chapter_full_resync" if resynced else "chapter_markdown_only",
        "resynced": resynced,
    }


def _load_chapter_outline_for_regeneration(book_path: Path, volume_num: int, chapter_num: int) -> tuple[dict[str, Any], str, dict[str, Any]]:
    for plot_file in list_plot_files(book_path):
        identity = parse_plot_range_identity(plot_file)
        if not identity:
            continue
        file_volume, start_chapter, end_chapter = identity
        if file_volume != volume_num or not start_chapter <= chapter_num <= end_chapter:
            continue
        plot_data = load_json_file(plot_file, {})
        if not isinstance(plot_data, dict):
            break
        plot_arc = plot_data.get("plot_arc", []) or []
        for outline in plot_arc:
            if isinstance(outline, dict) and outline.get("chapter_num") == chapter_num:
                return outline, str(plot_data.get("plot_analysis", "")), plot_data
        raise ValueError(f"{plot_file.name} 中缺少第 {chapter_num} 章大纲")
    raise ValueError(f"未找到可用于重生成第 {volume_num} 卷第 {chapter_num} 章的 plot_arc 缓存")


def get_artifact_chapter_outline(book_dir: str | Path, relative_path: str) -> ActionResult:
    """读取某章节产物对应的细化大纲（供产物编辑 tab 在重生成前展示/编辑）。
    优先返回已保存的 user_override，否则返回按 plot_arc 条目格式化的模板文本。"""
    book_path = Path(book_dir)

    def _do():
        chapter_identity = parse_chapter_identity(relative_path)
        if chapter_identity is None:
            raise ValueError(f"该产物不是章节，无法编辑细纲：{relative_path}")
        volume_num, chapter_num = chapter_identity
        chapter_outline, _plot_analysis, _plot_data = _load_chapter_outline_for_regeneration(
            book_path, volume_num, chapter_num
        )
        override = str(chapter_outline.get("user_override", "")).strip()
        if override:
            text = override
            has_override = True
        else:
            db_state = get_database_for_book(book_path).get_state()
            text = _format_outline_as_template(chapter_outline, chapter_num, db_state=db_state)
            has_override = False
        return {
            "outline_text": text,
            "volume_num": volume_num,
            "chapter_num": chapter_num,
            "has_override": has_override,
        }

    return _capture_action(_do, message="章节细纲已加载。")


def save_artifact_chapter_outline(book_dir: str | Path, relative_path: str, override_text: str) -> ActionResult:
    """将编辑后的细纲保存为指定章节产物的 user_override，重生成正文时优先按此细纲创作。"""
    book_path = Path(book_dir)

    def _do():
        chapter_identity = parse_chapter_identity(relative_path)
        if chapter_identity is None:
            raise ValueError(f"该产物不是章节，无法保存细纲：{relative_path}")
        volume_num, chapter_num = chapter_identity
        for plot_file in list_plot_files(book_path):
            identity = parse_plot_range_identity(plot_file)
            if not identity:
                continue
            file_volume, start, end = identity
            if file_volume == volume_num and start <= chapter_num <= end:
                data = load_json_file(plot_file, {})
                for entry in data.get("plot_arc", []):
                    if isinstance(entry, dict) and entry.get("chapter_num") == chapter_num:
                        entry["user_override"] = override_text.strip()
                        write_json_file(plot_file, data)
                        print(f"✓ 第{chapter_num}章细纲修改已保存至 {plot_file.name}")
                        return
                raise ValueError(f"{plot_file.name} 中未找到第{chapter_num}章条目")
        raise ValueError(f"未找到覆盖第 {volume_num} 卷第 {chapter_num} 章的 plot_arc 文件")

    return _capture_action(_do, message="章节细纲修改已保存。")


def _rebuild_story_memory_before_chapter(book_path: Path, volume_num: int, chapter_num: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    story_memory = empty_story_memory()
    lore_records: list[dict[str, Any]] = []
    global_chapter_num = 0

    for lore_file in list_lore_files(book_path):
        identity = parse_lore_identity(lore_file)
        if not identity:
            continue
        lore_volume, lore_chapter = identity
        if (lore_volume, lore_chapter) >= (volume_num, chapter_num):
            break
        lore_data = load_json_file(lore_file, {})
        if not isinstance(lore_data, dict):
            continue
        global_chapter_num += 1
        lore_records.append(lore_data)
        story_memory = merge_lore_into_story_memory(
            story_memory,
            lore_data,
            chapter_num=global_chapter_num,
            chapter_title=f"第{global_chapter_num}章",
            volume_num=lore_volume,
        )

    return story_memory, lore_records


# 前章钩子提取与主管线共用同一实现，保证正常生成与重生成拿到一致的「前章钩子」。
from workflows.chapter_pipeline import _extract_chapter_hook


def _load_previous_chapter_ending(book_path: Path, volume_num: int, chapter_num: int, max_chars: int = 600) -> str:
    chapter_files = list_chapter_files(book_path)
    previous_file: Path | None = None
    for chapter_file in chapter_files:
        identity = parse_chapter_identity(chapter_file)
        if identity and identity < (volume_num, chapter_num):
            previous_file = chapter_file
        elif identity and identity >= (volume_num, chapter_num):
            break
    if previous_file is None:
        return ""
    try:
        content = previous_file.read_text(encoding="utf-8").strip()
    except Exception:
        return ""
    return content[-max_chars:] if content else ""


def _build_plot_data_for_draft_from_outline(db_state: dict[str, Any], chapter_outline: dict[str, Any]) -> dict[str, Any]:
    protagonist = db_state.get("protagonist", {}) or {}
    supporting_characters = db_state.get("supporting_characters", []) or []
    villains = db_state.get("villains", []) or []
    participating_characters = []

    if protagonist:
        participating_characters.append(protagonist)

    for char_id in chapter_outline.get("participating_characters", []) or []:
        for char in [*supporting_characters, *villains]:
            if isinstance(char, dict) and char.get("id") == char_id:
                participating_characters.append(char)
                break

    return {
        "location_id": chapter_outline.get("location_id", ""),
        "plot_points": chapter_outline.get("plot_points", []) or [],
        "participating_characters": participating_characters,
        "key_items_used": chapter_outline.get("key_items_used", []) or [],
        "chapter_num": chapter_outline.get("chapter_num", 0),
        "expected_reader_reaction": chapter_outline.get("expected_reader_reaction", ""),
        "emotional_tone": chapter_outline.get("emotional_tone", ""),
        "chapter_cliffhanger": chapter_outline.get("cliffhanger", ""),
    }


def _draft_chapter_markdown(
    *,
    novel_setting: dict[str, Any],
    db_state: dict[str, Any],
    story_history_for_draft: str,
    previous_chapter_ending: str,
    plot_analysis: str,
    plot_data_for_draft: dict[str, Any],
    chapter_num: int,
    rewrite_feedback: str = "",
) -> tuple[str, str]:
    print("\n[E] 正文塑造者正在重生成正文...")
    draft_context = story_history_for_draft
    if rewrite_feedback.strip():
        draft_context = f"{draft_context}\n\n本章重写要求：\n{rewrite_feedback.strip()}".strip()

    draft_smith = DraftSmith(
        world_setting=novel_setting,
        db_state=db_state,
        story_history=draft_context,
        previous_chapter_ending=previous_chapter_ending,
        plot_analysis=plot_analysis,
        plot_data=plot_data_for_draft,
    )
    draft_result = draft_smith.run()
    if not isinstance(draft_result, dict):
        raise ValueError("DraftSmith 必须返回 JSON 对象")

    raw_text = str(draft_result.get("draft_content", "")).strip()
    chapter_title = str(draft_result.get("title", f"第{chapter_num}章")).strip() or f"第{chapter_num}章"
    if not raw_text:
        raise ValueError("DraftSmith 返回缺少 draft_content")
    return raw_text, chapter_title


def _row_has_any_value(row: dict[str, Any], columns: list[str]) -> bool:
    return any(not _is_blank_cell(row.get(column)) for column in columns)


def _normalize_database_row(schema: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    normalized = {}
    defaults = schema.get("defaults", {})
    json_columns = set(schema.get("json_columns", []))
    integer_columns = set(schema.get("integer_columns", []))
    for column in schema["columns"]:
        if column in schema.get("readonly_columns", []):
            continue
        value = row.get(column)
        if _is_blank_cell(value):
            value = defaults.get(column)
        if isinstance(value, str):
            value = value.strip()
            if not value:
                value = defaults.get(column)
        if column in json_columns:
            value = _normalize_json_cell(column, value)
        elif column in integer_columns:
            value = _normalize_integer_cell(column, value, defaults.get(column))
        normalized[column] = value
    _sync_json_data_fields(schema, normalized)

    for column in schema.get("required_columns", []):
        value = normalized.get(column)
        if value is None or value == "":
            raise ValueError(f"{schema['label']} 缺少必填字段: {column}")
    return normalized


def _sync_json_data_fields(schema: dict[str, Any], row: dict[str, Any]) -> None:
    table_name = schema["name"]
    if "data" not in row:
        return
    data = json.loads(row["data"] or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"{schema['label']} 的 data 必须是 JSON 对象")

    if table_name == "characters":
        for column in ("id", "name"):
            if column in row:
                data[column] = row[column]
    elif table_name == "locations":
        for column in ("id", "name", "type", "description"):
            if column in row:
                data[column] = row[column]
    elif table_name == "items":
        for column in ("id", "name", "type", "rarity", "effect_description"):
            if column in row:
                data[column] = row[column]

    row["data"] = json.dumps(data, ensure_ascii=False)


def _is_blank_cell(value: Any) -> bool:
    if value is None:
        return True
    try:
        if value != value:
            return True
    except Exception:
        pass
    return isinstance(value, str) and not value.strip()


def _normalize_json_cell(column: str, value: Any) -> str:
    if value is None:
        return "{}"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if not isinstance(value, str):
        raise ValueError(f"{column} 必须是 JSON 字符串或对象")
    parsed = json.loads(value)
    return json.dumps(parsed, ensure_ascii=False)


def _normalize_integer_cell(column: str, value: Any, default: int | None) -> int | None:
    if value is None:
        return default
    try:
        return int(value)
    except Exception as exc:
        raise ValueError(f"{column} 必须是整数") from exc


def _coerce_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return default
        try:
            return int(stripped)
        except ValueError:
            return default
    return default


def _database_primary_keys(db, table_name: str, pk_columns: list[str]) -> set[tuple[Any, ...]]:
    cursor = db.conn.execute(f"SELECT {', '.join(pk_columns)} FROM {table_name}")
    return {tuple(row[column] for column in pk_columns) for row in cursor.fetchall()}


def _row_key(row: dict[str, Any], pk_columns: list[str]) -> tuple[Any, ...]:
    return tuple(row[column] for column in pk_columns)


def _delete_database_row(db, table_name: str, pk_columns: list[str], key: tuple[Any, ...]) -> None:
    if table_name == "character_inventory":
        db.conn.execute("DELETE FROM item_placement WHERE item_id = ? AND owner_id = ?", (key[1], key[0]))
    elif table_name == "item_placement":
        db.conn.execute("DELETE FROM character_inventory WHERE item_id = ?", (key[0],))
    where_clause = " AND ".join(f"{column} = ?" for column in pk_columns)
    db.conn.execute(f"DELETE FROM {table_name} WHERE {where_clause}", key)


def _upsert_database_row(
    db,
    table_name: str,
    pk_columns: list[str],
    columns: list[str],
    row: dict[str, Any],
) -> None:
    if table_name == "item_placement":
        db._update_item_placement(
            row["item_id"],
            placement_type=row.get("placement_type"),
            owner_id=row.get("owner_id"),
            location_id=row.get("location_id"),
        )
        return

    placeholders = ", ".join("?" for _ in columns)
    update_columns = [column for column in columns if column not in pk_columns]
    update_clause = ", ".join(f"{column} = excluded.{column}" for column in update_columns)
    sql = f"INSERT INTO {table_name} ({', '.join(columns)}) VALUES ({placeholders})"
    if update_clause:
        sql += f" ON CONFLICT({', '.join(pk_columns)}) DO UPDATE SET {update_clause}"
    else:
        sql += f" ON CONFLICT({', '.join(pk_columns)}) DO NOTHING"
    db.conn.execute(sql, [row.get(column) for column in columns])


def _replace_character_inventory_rows(db, rows: list[dict[str, Any]]) -> None:
    db.conn.execute("DELETE FROM character_inventory")
    db.conn.execute("DELETE FROM item_placement WHERE owner_id IS NOT NULL")
    for row in rows:
        db.conn.execute(
            """
            INSERT INTO character_inventory (character_id, item_id, quantity)
            VALUES (?, ?, ?)
            """,
            (row["character_id"], row["item_id"], row.get("quantity") or 1),
        )
        db.conn.execute(
            """
            INSERT OR REPLACE INTO item_placement (item_id, placement_type, location_id, owner_id)
            VALUES (?, 'inventory_item', NULL, ?)
            """,
            (row["item_id"], row["character_id"]),
        )


def _replace_item_placement_rows(db, rows: list[dict[str, Any]]) -> None:
    db.conn.execute("DELETE FROM item_placement")
    db.conn.execute("DELETE FROM character_inventory")
    for row in rows:
        db._update_item_placement(
            row["item_id"],
            placement_type=row.get("placement_type"),
            owner_id=row.get("owner_id"),
            location_id=row.get("location_id"),
        )


def _validate_database_rows(table_name: str, rows: list[dict[str, Any]]) -> None:
    if table_name == "character_inventory":
        item_owners: dict[str, str] = {}
        for row in rows:
            item_id = row["item_id"]
            owner_id = row["character_id"]
            if item_id in item_owners and item_owners[item_id] != owner_id:
                raise ValueError(f"物品 {item_id} 不能同时属于多个角色")
            item_owners[item_id] = owner_id
    if table_name == "item_placement":
        for row in rows:
            if row.get("placement_type") == "inventory_item" and not row.get("owner_id"):
                raise ValueError(f"物品 {row['item_id']} 标记为 inventory_item 时必须填写 owner_id")


def _validate_database_deletes(
    db,
    table_name: str,
    pk_columns: list[str],
    delete_keys: set[tuple[Any, ...]],
) -> None:
    if not delete_keys:
        return
    if table_name == "characters":
        for (character_id,) in delete_keys:
            references = _count_references(
                db,
                [
                    ("character_status", "character_id"),
                    ("character_inventory", "character_id"),
                    ("character_relations", "character_id"),
                    ("character_relations", "target_id"),
                    ("item_placement", "owner_id"),
                ],
                character_id,
            )
            if references:
                raise ValueError(f"角色 {character_id} 仍被引用，不能直接删除：{references}")
    elif table_name == "locations":
        for (location_id,) in delete_keys:
            references = _count_references(
                db,
                [
                    ("character_status", "location_id"),
                    ("item_placement", "location_id"),
                ],
                location_id,
            )
            if references:
                raise ValueError(f"地点 {location_id} 仍被引用，不能直接删除：{references}")
    elif table_name == "items":
        for (item_id,) in delete_keys:
            references = _count_references(
                db,
                [
                    ("character_inventory", "item_id"),
                    ("item_placement", "item_id"),
                ],
                item_id,
            )
            if references:
                raise ValueError(f"物品 {item_id} 仍被引用，不能直接删除：{references}")


def _count_references(db, targets: list[tuple[str, str]], value: Any) -> dict[str, int]:
    references = {}
    for table_name, column_name in targets:
        cursor = db.conn.execute(f"SELECT COUNT(*) AS count FROM {table_name} WHERE {column_name} = ?", (value,))
        count = cursor.fetchone()["count"]
        if count:
            references[f"{table_name}.{column_name}"] = count
    return references


def matching_lore_for_chapter(book_dir: str | Path, chapter_relative_path: str) -> str | None:
    chapter_identity = None
    for chapter_file in list_chapter_files(book_dir):
        if chapter_file.name == chapter_relative_path:
            chapter_identity = chapter_file
            break

    if chapter_identity is None:
        return None

    chapter_name = Path(chapter_relative_path).name
    if chapter_name.startswith("volume_") and "_chapter_" in chapter_name:
        lore_name = chapter_name.replace("_chapter_", "_lore_record_ch").replace(".md", ".json")
        lore_path = Path(book_dir) / lore_name
        if lore_path.exists():
            return lore_path.name

    return None


class _CallbackStream(io.StringIO):
    def __init__(self, callback: Callable[[str], None] | None = None):
        super().__init__()
        self._callback = callback

    def write(self, s: str) -> int:
        written = super().write(s)
        if self._callback:
            self._callback(self.getvalue())
        return written


def _capture_action(func: Callable[[], Any], message: str, log_callback: Callable[[str], None] | None = None) -> ActionResult:
    stream = _CallbackStream(log_callback)
    try:
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            payload = func()
    except Exception as exc:
        logs = stream.getvalue()
        trace = traceback.format_exc()
        if logs and not logs.endswith("\n"):
            logs += "\n"
        logs += trace
        return ActionResult(
            success=False,
            message=f"{message}失败：{exc}",
            logs=logs,
            payload=None,
        )

    return ActionResult(
        success=True,
        message=message,
        logs=stream.getvalue(),
        payload=payload if isinstance(payload, dict) else None,
    )


def _initialize_loop(loop: MainLoop) -> bool:
    loop.initialize()
    if loop.main_story_goal:
        _save_book_meta(loop.book_dir, {"main_story_goal": loop.main_story_goal})
    return True


def _start_new_volume(loop: MainLoop) -> dict[str, Any]:
    loop.start_new_volume()
    return {"current_volume_num": loop.current_volume_num}


def _validate_batch_chapter_count(chapter_count: Any) -> int:
    normalized = _coerce_int(chapter_count, 0)
    if normalized < 2 or normalized > 5:
        raise ValueError("手动连续生成章节数必须在 2-5 章之间")
    return normalized


def _generate_chapter_and_maybe_start_new_volume(loop: MainLoop) -> dict[str, Any]:
    prestarted_new_volume = False
    precompleted_volume_num = None
    if loop.check_volume_complete():
        precompleted_volume_num = loop.current_volume_num
        loop.start_new_volume()
        prestarted_new_volume = True

    chapter_payload = loop.generate_chapter()
    completed_volume_num = loop.current_volume_num
    volume_complete = loop.check_volume_complete()
    payload = {
        "chapter": chapter_payload,
        "volume_complete": volume_complete,
        "started_new_volume": prestarted_new_volume,
        "current_volume_num": loop.current_volume_num,
    }
    if prestarted_new_volume:
        payload.update(
            {
                "precompleted_volume_num": precompleted_volume_num,
                "prestarted_new_volume": True,
            }
        )
    if volume_complete:
        loop.start_new_volume()
        payload.update(
            {
                "completed_volume_num": completed_volume_num,
                "started_new_volume": True,
                "current_volume_num": loop.current_volume_num,
            }
        )
    return payload


def _generate_multiple_chapters(
    book_path: Path,
    *,
    main_story_goal: str,
    prompt_preset_id: str,
    chapter_count: int,
) -> dict[str, Any]:
    generated_chapters: list[dict[str, Any]] = []
    volume_transitions: list[dict[str, int]] = []

    for index in range(chapter_count):
        print("\n" + "-" * 60)
        print(f"手动连续生成进度 {index + 1}/{chapter_count}")
        print("-" * 60)
        loop = MainLoop(
            book_dir_path=str(book_path),
            main_story_goal=main_story_goal,
            prompt_preset_id=prompt_preset_id,
        )
        payload = _generate_chapter_and_maybe_start_new_volume(loop)
        chapter_payload = payload.get("chapter", {}) if isinstance(payload, dict) else {}
        if isinstance(chapter_payload, dict):
            generated_chapters.append(chapter_payload)

        if payload.get("prestarted_new_volume"):
            volume_transitions.append(
                {
                    "from_volume_num": int(payload.get("precompleted_volume_num", 0)),
                    "to_volume_num": int(payload.get("current_volume_num", 0)),
                }
            )
        elif payload.get("volume_complete"):
            volume_transitions.append(
                {
                    "from_volume_num": int(payload.get("completed_volume_num", 0)),
                    "to_volume_num": int(payload.get("current_volume_num", 0)),
                }
            )

    return {
        "requested_count": chapter_count,
        "generated_count": len(generated_chapters),
        "chapters": generated_chapters,
        "volume_transitions": volume_transitions,
    }


def _find_book_summary(book_dir: Path) -> BookSummary:
    for summary in list_books(book_dir.parent):
        if Path(summary.path) == book_dir:
            return summary
    return BookSummary(
        id=book_dir.name,
        title=detect_book_title(book_dir),
        path=str(book_dir),
        genre="",
        tagline="",
        logline="",
        label_line="",
        blurb="",
        mini_theater="",
        chapter_count=len(list_chapter_files(book_dir)),
        volume_count=_volume_count(book_dir),
        artifact_count=len(list_artifact_paths(book_dir)),
        updated_at=_format_timestamp(book_dir.stat().st_mtime),
        main_story_goal=_load_book_meta(book_dir).get("main_story_goal", "")
        or infer_main_story_goal_from_world_setting(load_json_file(book_dir / "world_setting.json", {})),
        prompt_preset_id=str(_load_book_meta(book_dir).get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID),
        prompt_preset_name=_prompt_preset_name(_load_book_meta(book_dir)),
    )


def _collect_misc_artifacts(book_dir: Path) -> list[str]:
    known = {
        "world_setting.json",
        "world_setting.md",
        "element_data.json",
        "database.db",
        BOOK_META_FILE,
    }
    known.update(path.name for path in list_volume_plan_files(book_dir))
    known.update(path.name for path in list_plot_files(book_dir))
    known.update(path.name for path in list_chapter_files(book_dir))
    known.update(path.name for path in list_lore_files(book_dir))

    return [name for name in list_artifact_paths(book_dir) if name not in known]


def _load_book_meta(book_dir: str | Path) -> dict[str, Any]:
    data = load_json_file(Path(book_dir) / BOOK_META_FILE, {})
    return data if isinstance(data, dict) else {}


def _save_book_meta(book_dir: str | Path, updates: dict[str, Any]) -> None:
    if not updates:
        return
    meta = _load_book_meta(book_dir)
    meta.update({key: value for key, value in updates.items() if value not in (None, "")})
    write_json_file(Path(book_dir) / BOOK_META_FILE, meta)


def _prompt_preset_name(book_meta: dict[str, Any]) -> str:
    prompt_preset_id = str(book_meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)
    prompt_preset_map = {preset["id"]: preset for preset in list_prompt_presets()}
    prompt_preset = prompt_preset_map.get(prompt_preset_id) or prompt_preset_map.get(DEFAULT_PROMPT_PRESET_ID, {})
    return str(prompt_preset.get("name", prompt_preset_id))


def _format_timestamp(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


def _volume_count(book_dir: str | Path) -> int:
    volume_plan_count = len(list_volume_plan_files(book_dir))
    chapter_volumes = {
        identity[0]
        for chapter_file in list_chapter_files(book_dir)
        if (identity := parse_chapter_identity(chapter_file))
    }
    return max(volume_plan_count, len(chapter_volumes))


# ─── 卷粗纲：审核（冲突点密度 vs 章数）与重生成 ──────────────────────────────

def _volume_conflict_stats(volume_plan: dict[str, Any]) -> dict[str, Any]:
    """统计卷粗纲的冲突点密度并判断能否支撑本卷章数。
    判据：冲突点数 × 每点约2.5章 覆盖到目标章数的八成即算够。"""
    roadmap = volume_plan.get("roadmap", []) if isinstance(volume_plan, dict) else []
    conflict_count = 0
    est_total = 0
    for stage in roadmap:
        if not isinstance(stage, dict):
            continue
        for c in stage.get("conflicts", []) or []:
            if isinstance(c, dict):
                conflict_count += 1
                try:
                    est_total += int(c.get("est_chapters") or 0)
                except (TypeError, ValueError):
                    pass
    try:
        target_chapters = int(volume_plan.get("target_chapters") or 0)
    except (TypeError, ValueError):
        target_chapters = 0
    supports = bool(target_chapters) and (conflict_count * 2.5 >= target_chapters * 0.8)
    return {
        "conflict_count": conflict_count,
        "est_chapters_total": est_total,
        "target_chapters": target_chapters,
        "supports": supports,
    }


def _current_volume_plan_file(book_path: Path, volume_num: int | None) -> tuple[int, Path | None]:
    """定位要审核的卷计划文件；volume_num 省略时用 MainLoop 恢复的当前卷。"""
    if volume_num is None:
        loop = MainLoop(book_dir_path=str(book_path))
        volume_num = loop.current_volume_num
    for vf in list_volume_plan_files(book_path):
        if parse_volume_plan_number(vf) == volume_num:
            return volume_num, vf
    return volume_num, None


def _book_total_volumes(book_path: Path) -> int:
    """全书卷数：优先 book_meta.volume_count，回退 outline 卷数，再回退已生成的卷计划文件数。"""
    meta = _load_book_meta(book_path)
    try:
        vc = int(meta.get("volume_count") or 0)
    except (TypeError, ValueError):
        vc = 0
    if vc > 0:
        return vc
    vc = volume_count_from_outline(load_json_file(book_path / "world_setting.json", {}))
    if vc > 0:
        return vc
    return len(list_volume_plan_files(book_path))


def _approved_volumes(book_path: Path) -> list[int]:
    meta = _load_book_meta(book_path)
    raw = meta.get("approved_volumes")
    out: list[int] = []
    for v in raw or []:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return sorted(set(out))


def mark_volume_approved(book_dir: str | Path, volume_num: int, approved: bool = True) -> ActionResult:
    """标记/撤销某卷「粗纲审核通过」，写入 book_meta.approved_volumes。"""
    book_path = Path(book_dir)

    def _do():
        cur = set(_approved_volumes(book_path))
        if approved:
            cur.add(int(volume_num))
        else:
            cur.discard(int(volume_num))
        _save_book_meta(book_path, {"approved_volumes": sorted(cur)})
        return {"volume_num": volume_num, "approved": approved, "approved_volumes": sorted(cur)}

    return _capture_action(_do, message=("已标记本卷审核通过。" if approved else "已撤销本卷审核通过。"))


def all_volumes_approved(book_dir: str | Path) -> bool:
    """全书每一卷都已生成粗纲(volume_N_plan)且都在 approved_volumes 里，
    且【初始元素已建（db 有 protagonist）】，才算可以开始生成章节。

    加"元素已建"前提是为堵死一个顺序 bug：逐卷预审允许先审卷计划、后建元素；
    若此时闸口只看卷计划审核状态就放行章节/细纲生成，PlotEngineer 会在空 db 下
    自造语义 ID（female_lead 等），与后来建的真实 ID（char_mc_01）对不上，触发补元素死循环。"""
    book_path = Path(book_dir)
    total = _book_total_volumes(book_path)
    if total <= 0:
        return False
    approved = set(_approved_volumes(book_path))
    generated = {parse_volume_plan_number(vf) for vf in list_volume_plan_files(book_path)}
    for n in range(1, total + 1):
        if n not in generated or n not in approved:
            return False
    # 元素未建（db 无主角）时不放行：细纲/正文都需要真实角色/地点 ID
    try:
        protagonist = get_database_for_book(book_path).get_state().get("protagonist", {}) or {}
        if not str(protagonist.get("id", "")).strip():
            return False
    except Exception:
        return False
    return True


def list_volume_outlines(book_dir: str | Path) -> dict[str, Any]:
    """全书逐卷粗纲概览：每卷是否已生成、冲突统计、是否已审核通过；及总进度。"""
    book_path = Path(book_dir)
    total = _book_total_volumes(book_path)
    approved = set(_approved_volumes(book_path))
    world_setting = load_json_file(book_path / "world_setting.json", {})
    plan_files = {parse_volume_plan_number(vf): vf for vf in list_volume_plan_files(book_path)}

    volumes: list[dict[str, Any]] = []
    for n in range(1, max(total, 1) + 1):
        vf = plan_files.get(n)
        plan = load_json_file(vf, {}) if vf else {}
        generated = bool(vf and isinstance(plan, dict) and plan)
        stats = _volume_conflict_stats(plan) if generated else {"conflict_count": 0, "target_chapters": 0, "supports": False, "est_chapters_total": 0}
        vo = volume_outline_for(world_setting, n)
        volumes.append({
            "volume_num": n,
            "title": (plan.get("volume_title") if generated else "") or vo.get("title", ""),
            "generated": generated,
            "approved": n in approved,
            "stats": stats,
            "plan": plan if generated else {},
            "plan_json": json.dumps(plan, ensure_ascii=False, indent=2) if generated else "",
        })
    approved_count = sum(1 for v in volumes if v["approved"] and v["generated"])
    return {
        "total_volumes": total,
        "approved_count": approved_count,
        "all_approved": all_volumes_approved(book_path),
        "volumes": volumes,
    }


def get_volume_outline_preview(book_dir: str | Path, volume_num: int | None = None) -> ActionResult:
    """读取某卷粗纲，返回格式化文本 + 冲突点密度统计（供审核页判断能否支撑篇幅）。"""
    book_path = Path(book_dir)

    def _do():
        vnum, vf = _current_volume_plan_file(book_path, volume_num)
        if vf is None or not vf.exists():
            raise ValueError(f"未找到第 {vnum} 卷的粗纲文件，请先「重新生成粗纲」。")
        plan = load_json_file(vf, {})
        if not isinstance(plan, dict):
            raise ValueError(f"{vf.name} 内容不是有效 JSON 对象")
        stats = _volume_conflict_stats(plan)
        return {
            "volume_num": vnum,
            "file": vf.name,
            "plan": plan,
            "plan_json": json.dumps(plan, ensure_ascii=False, indent=2),
            "stats": stats,
        }

    return _capture_action(_do, message="卷粗纲已加载。")


def save_volume_outline(book_dir: str | Path, volume_num: int, edited_json: str) -> ActionResult:
    """把编辑后的卷粗纲写回 volume_N_plan.json（JSON 校验）。"""
    book_path = Path(book_dir)

    def _do():
        _vnum, vf = _current_volume_plan_file(book_path, volume_num)
        if vf is None:
            raise ValueError(f"未找到第 {volume_num} 卷的粗纲文件")
        parsed = json.loads(edited_json)
        if not isinstance(parsed, dict):
            raise ValueError("卷粗纲必须是 JSON 对象")
        write_json_file(vf, parsed)
        # 改了粗纲必须重审：撤销该卷的审核通过标记
        cur = set(_approved_volumes(book_path))
        if volume_num in cur:
            cur.discard(int(volume_num))
            _save_book_meta(book_path, {"approved_volumes": sorted(cur)})
        print(f"✓ 第{volume_num}卷粗纲修改已保存: {vf.name}（已撤销审核通过，需重新审核）")
        return {"volume_num": volume_num, "file": vf.name, "stats": _volume_conflict_stats(parsed)}

    return _capture_action(_do, message="卷粗纲修改已保存。")


def regenerate_volume_outline(
    book_dir: str | Path,
    volume_num: int | None = None,
    prompt_preset_id: str = "",
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    """重跑 arc_director 生成当前卷粗纲并覆盖落盘（复用 ArcDirector + 本卷目标章数）。"""
    from agents import ArcDirector

    book_path = Path(book_dir)
    meta = _load_book_meta(book_path)
    preset = prompt_preset_id or str(meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)
    goal = str(meta.get("main_story_goal", "")).strip()

    def _do():
        loop = MainLoop(book_dir_path=str(book_path), main_story_goal=goal, prompt_preset_id=preset)
        vnum = volume_num if volume_num is not None else loop.current_volume_num
        world_setting = load_json_file(book_path / "world_setting.json", {})
        if not isinstance(world_setting, dict) or not world_setting:
            raise ValueError("缺少 world_setting.json，无法重生成卷粗纲")
        novel_setting = world_setting.get("novel_setting", {})
        prev_summary = str(loop.story_memory.get("running_summary", "")) if isinstance(loop.story_memory, dict) else ""
        print(f"正在重生成第 {vnum} 卷粗纲...")
        with use_prompt_preset(preset):
            result = ArcDirector(
                world_setting=novel_setting,
                db_state=loop.db.get_state(),
                main_story_goal=goal or loop.main_story_goal,
                previous_volume_summary=prev_summary,
                volume_num=vnum,
                target_chapters=loop._target_chapters_for_volume(vnum),
                volume_outline=volume_outline_for(world_setting, vnum),
            ).run()
        if not isinstance(result, dict):
            raise ValueError("ArcDirector 必须返回 JSON 对象")
        vf = book_path / f"volume_{vnum}_plan.json"
        write_json_file(vf, result)
        # 重生成的粗纲需重新审核：撤销该卷审核通过标记
        cur = set(_approved_volumes(book_path))
        if vnum in cur:
            cur.discard(int(vnum))
            _save_book_meta(book_path, {"approved_volumes": sorted(cur)})
        print(f"✓ 第{vnum}卷粗纲已重生成: {vf.name}")
        return {
            "volume_num": vnum,
            "file": vf.name,
            "plan": result,
            "plan_json": json.dumps(result, ensure_ascii=False, indent=2),
            "stats": _volume_conflict_stats(result),
        }

    return _capture_action(_do, message="卷粗纲已重生成。", log_callback=log_callback)


# ─── 细化大纲：预览与带细纲生成 ────────────────────────────────────────────────

def _format_outline_as_template(outline: dict, chapter_num: int, db_state: dict | None = None) -> str:
    """将 plot_arc 条目格式化为可编辑细纲，自然展开 plot_points，不强制固定段落结构。"""
    db_state = db_state or {}

    def resolve_chars(ids):
        names = []
        for cid in ids:
            found = next(
                (c.get("name", cid) for lst in [
                    [db_state.get("protagonist")] if db_state.get("protagonist") else [],
                    db_state.get("supporting_characters", []),
                    db_state.get("villains", []),
                ] for c in lst if c and c.get("id") == cid), cid)
            names.append(found)
        return "、".join(names) if names else "（见大纲）"

    def resolve_loc(lid):
        for loc in db_state.get("locations", []):
            if loc.get("id") == lid:
                return loc.get("name", lid)
        return lid or "（见大纲）"

    def resolve_items(ids):
        names = [next((i.get("name", iid) for i in db_state.get("items", []) if i.get("id") == iid), iid) for iid in ids]
        return "、".join(names) if names else "无"

    title = outline.get("title", f"第{chapter_num}章")
    points = outline.get("plot_points", []) or []
    emotional_tone = outline.get("emotional_tone", "")
    relationship_beat = outline.get("relationship_beat", "")
    cliffhanger = outline.get("cliffhanger", "")
    expected_reaction = outline.get("expected_reader_reaction", "")
    char_names = resolve_chars(outline.get("participating_characters", []))
    loc_name = resolve_loc(outline.get("location_id", ""))
    item_names = resolve_items(outline.get("key_items_used", []))

    lines = [f"第 {chapter_num} 章：{title}"]
    lines.append(f"出场人物：{char_names}  |  场景：{loc_name}  |  道具：{item_names}")
    if emotional_tone:
        lines.append(f"情绪基调：{emotional_tone}")
    if relationship_beat:
        lines.append(f"感情线：{relationship_beat}")
    lines += ["", "── 剧情流程 ──", ""]

    for i, p in enumerate(points, 1):
        beat = p.get("beat", "") if isinstance(p, dict) else str(p)
        subs = p.get("sub_beats", []) if isinstance(p, dict) else []
        wc = p.get("suggested_expansion") if isinstance(p, dict) else None
        wc_hint = f"（约 {wc} 字）" if wc else ""
        lines.append(f"【{i}】{beat} {wc_hint}")
        for s in subs:
            lines.append(f"   · {s}")
        lines.append("")

    if cliffhanger:
        lines += ["── 结尾钩子 ──", cliffhanger, ""]
    if expected_reaction:
        lines.append(f"预期读者反应：{expected_reaction}")
        lines.append("")

    lines += [
        "情绪嗅觉描写（可选）：人名（情绪）：气味",
        "微表情描写（可选）：人名：细节",
        "伏笔埋设（可选）：道具/行为 → 后续呼应",
    ]
    return "\n".join(lines)


def get_chapter_outline_preview(
    book_dir: str | Path,
    prompt_preset_id: str = "",
) -> ActionResult:
    """获取当前待写章节的细化大纲（格式化为可编辑模板文本）。"""
    book_path = Path(book_dir)
    meta = _load_book_meta(book_path)
    goal = str(meta.get("main_story_goal", "")).strip()
    preset = prompt_preset_id or str(meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)

    def _do():
        loop = MainLoop(book_dir_path=str(book_path), main_story_goal=goal, prompt_preset_id=preset)
        from workflows.chapter_pipeline import _ensure_plot_arc
        from utils.story_context import story_context_for_plot
        if not loop.plot_arc or loop.plot_arc_index >= len(loop.plot_arc):
            with use_prompt_preset(preset):
                from utils.llm_logging import use_llm_log_context
                with use_llm_log_context(loop.book_dir, "outline_preview"):
                    _ensure_plot_arc(loop, story_context_for_plot(loop.story_memory))
        if loop.plot_arc and loop.plot_arc_index < len(loop.plot_arc):
            text = _format_outline_as_template(loop.plot_arc[loop.plot_arc_index], loop.current_chapter_num, db_state=loop.db.get_state())
        else:
            text = f"【第{loop.current_chapter_num}章：待填写】\n\n核心事件：\n\n情绪落点与钩子：\n  结尾悬念："
        # 同时检查是否已有保存的 user_override，优先展示
        for plot_file in list_plot_files(book_path):
            identity = parse_plot_range_identity(plot_file)
            if identity and identity[0] == loop.current_volume_num:
                fv, start, end = identity
                if start <= loop.current_chapter_num <= end:
                    data = load_json_file(plot_file, {})
                    for entry in data.get("plot_arc", []):
                        if entry.get("chapter_num") == loop.current_chapter_num and entry.get("user_override"):
                            text = entry["user_override"]
                    break
        return {"outline_text": text, "chapter_num": loop.current_chapter_num}

    return _capture_action(_do, message="细化大纲已生成。")


def generate_chapter_with_outline(
    book_dir: str | Path,
    outline_text: str,
    main_story_goal: str = "",
    prompt_preset_id: str = "",
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    """用用户审定的细化大纲生成下一章正文。"""
    book_path = Path(book_dir)
    meta = _load_book_meta(book_path)
    goal = main_story_goal.strip() or str(meta.get("main_story_goal", "")).strip()
    preset = prompt_preset_id or str(meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)

    def _do():
        loop = MainLoop(book_dir_path=str(book_path), main_story_goal=goal, prompt_preset_id=preset)
        if loop.check_volume_complete():
            loop.start_new_volume()
        chapter_payload = loop.generate_chapter(outline_override=outline_text)
        loop.check_volume_complete()
        return chapter_payload

    return _capture_action(_do, message="已按细化大纲生成下一章。", log_callback=log_callback)


def save_chapter_outline_override(book_dir: str | Path, override_text: str) -> ActionResult:
    """将用户编辑后的细化大纲保存到 plot_arc 文件的对应章节条目中，生成时自动读取。"""
    book_path = Path(book_dir)
    meta = _load_book_meta(book_path)
    goal = str(meta.get("main_story_goal", "")).strip()
    preset = str(meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)

    def _do():
        loop = MainLoop(book_dir_path=str(book_path), main_story_goal=goal, prompt_preset_id=preset)
        ch_num = loop.current_chapter_num
        vol_num = loop.current_volume_num
        for plot_file in list_plot_files(book_path):
            identity = parse_plot_range_identity(plot_file)
            if not identity:
                continue
            fv, start, end = identity
            if fv == vol_num and start <= ch_num <= end:
                data = load_json_file(plot_file, {})
                for entry in data.get("plot_arc", []):
                    if entry.get("chapter_num") == ch_num:
                        entry["user_override"] = override_text.strip()
                        write_json_file(plot_file, data)
                        print(f"✓ 第{ch_num}章细纲修改已保存至 {plot_file.name}")
                        return
                raise ValueError(f"{plot_file.name} 中未找到第{ch_num}章条目")
        raise ValueError(f"未找到覆盖第{ch_num}章的 plot_arc 文件")

    return _capture_action(_do, message="细纲修改已保存。")


WRITING_GUIDELINES_FILE = "writing_guidelines.json"


def _append_writing_guideline(book_path: Path, instruction: str, source_chapter: str = "") -> None:
    """把一条人工修改意见沉淀到书目录，供后续全文写作参考。去重、限量。"""
    instruction = (instruction or "").strip()
    if not instruction:
        return
    path = book_path / WRITING_GUIDELINES_FILE
    data = load_json_file(path, {}) if path.exists() else {}
    if not isinstance(data, dict):
        data = {}
    items = data.get("guidelines") or []
    # 去重：正文相同的意见不重复记录
    if any(isinstance(g, dict) and g.get("instruction") == instruction for g in items):
        return
    items.append({"instruction": instruction, "source_chapter": source_chapter})
    # 只保留最近 30 条，避免无限膨胀
    data["guidelines"] = items[-30:]
    write_json_file(path, data)
    print(f"✓ 已记录人工写作意见到 {WRITING_GUIDELINES_FILE}（当前 {len(data['guidelines'])} 条）")


def load_writing_guidelines_text(book_dir: str | Path) -> str:
    """读取沉淀的人工写作意见，格式化为可注入 DraftSmith 的文本；无则返回空串。"""
    path = Path(book_dir) / WRITING_GUIDELINES_FILE
    if not path.exists():
        return ""
    data = load_json_file(path, {})
    items = data.get("guidelines") if isinstance(data, dict) else None
    if not items:
        return ""
    lines = []
    for g in items:
        if isinstance(g, dict) and g.get("instruction"):
            lines.append(f"- {g['instruction'].strip()}")
    return "\n".join(lines)


def rewrite_chapter_fragment(
    book_dir: str | Path,
    relative_path: str,
    original_fragment: str,
    instruction: str,
    prompt_preset_id: str = "",
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    """局部重写章节中的指定片段，经书评审核后替换回原文。"""
    book_path = Path(book_dir)
    meta = _load_book_meta(book_path)
    preset = prompt_preset_id or str(meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)

    def _do():
        chapter_path = resolve_relative_path(book_path, relative_path)
        full_text = chapter_path.read_text(encoding="utf-8")
        if original_fragment not in full_text:
            raise ValueError("在章节中找不到该片段，请确认粘贴内容与正文完全一致（包含标点和空格）。")

        world_setting = load_json_file(book_path / "world_setting.json", {})
        novel_setting = (world_setting.get("novel_setting") or {})
        db_state = get_database_for_book(book_path).get_state()
        protagonist_name = (db_state.get("protagonist") or {}).get("name", "")

        with use_prompt_preset(preset):
            system_p = load_prompt_config("draft_smith_prompt", "system")
            user_p = (
                f"以下是当前章节的完整正文（供参考文风和前后文）：\n\n{full_text}\n\n"
                f"---\n"
                f"需要重写的片段：\n\n{original_fragment}\n\n"
                f"---\n"
                f"修改意见：{instruction}\n\n"
                f"请仅输出重写后的片段文字，不要包含任何说明或章节标题。"
                f"重写内容必须能无缝替换回原文对应位置，前后衔接自然。"
            )
            schema = {"type": "object", "properties": {"rewritten": {"type": "string"}}, "required": ["rewritten"]}

            max_attempts = 3
            replacement = ""
            for attempt in range(max_attempts):
                print(f"\n[E] 局部重写中...（尝试 {attempt+1}/{max_attempts}）")
                result = gemini_client(system_p, user_p, schema)
                replacement = result.get("rewritten", "").strip()
                if not replacement:
                    continue

                print("\n[I] 毒舌书评人正在审核局部重写...")
                review = run_reader_review(
                    review_stage="chapter_draft",
                    genre=resolve_book_genre(world_setting),
                    content_to_review=replacement,
                    context_payload={"story_context": full_text, "instruction": instruction},
                    evaluation_focus="检查局部重写片段是否解决了修改意见，且与上下文衔接自然、风格一致。",
                ) or {"decision": "PASS", "score": 3}
                if is_review_passed(review):
                    print(f"✓ 审核通过 (评分: {review.get('score')}/5)")
                    break
                print(f"⚠ 审核未通过：{review.get('review_summary','')[:80]}")
                feedback = "\n".join(review.get("improvement_suggestions", []))
                user_p = user_p + f"\n\n上次生成未通过审核，反馈：{feedback}\n请根据反馈重新生成。"
            else:
                print("⚠ 已达最大重试次数，使用最后一次结果")

        if not replacement:
            raise ValueError("重写片段为空，请检查输入。")

        new_text = full_text.replace(original_fragment, replacement, 1)
        write_text_file(chapter_path, new_text)
        print(f"✓ 已替换片段并保存: {chapter_path.name}")

        # 沉淀人工意见：追加到 writing_guidelines.json，供后续全文写作参考，
        # 避免同类问题（如人设台词不符）在新章节反复出现。
        _append_writing_guideline(book_path, instruction, source_chapter=relative_path)
        return {"replaced": True, "chapter": relative_path}

    return _capture_action(_do, message="局部重写完成。", log_callback=log_callback)


# ─── 章节翻译服务 ───────────────────────────────────────────────────────────
# 译文以旁挂文件形式存于 <book>/translations/ 子目录，文件名沿用原章节名。
# 原文文件永不被翻译逻辑改动。译文头部内嵌元数据（原文指纹 + 方向），
# 切到译文时比对当前原文指纹判断是否过时。详见 docs/adr/0001-translation-sidecar.md。

_TRANSLATION_DIR = "translations"
_TRANSLATION_MODEL = "gemini-3.1-flash-lite"
_TRANSLATION_META_START = "<!--translation"
_TRANSLATION_META_END = "-->"


def _translation_sidecar_path(book_dir: str | Path, relative_path: str) -> Path:
    """把章节相对路径映射到 translations/ 子目录下的同名译文文件。"""
    book_path = Path(book_dir)
    chapter_path = resolve_relative_path(book_path, relative_path)
    return book_path / _TRANSLATION_DIR / chapter_path.name


def _source_fingerprint(source_text: str) -> str:
    """对原文正文取 sha256 指纹，用于译文过时检测。只对正文内容取值。"""
    return hashlib.sha256(source_text.encode("utf-8")).hexdigest()


def _detect_translation_direction(source_text: str) -> tuple[str, str]:
    """按 CJK / 拉丁字母占比自动检测源语言，返回 (源语言, 目标语言)。"""
    cjk = sum(1 for ch in source_text if "一" <= ch <= "鿿")
    latin = sum(1 for ch in source_text if ("a" <= ch.lower() <= "z"))
    if cjk >= latin:
        return ("zh", "en")
    return ("en", "zh")


_LANG_LABELS = {"zh": "中文", "en": "英文"}


def _serialize_sidecar(meta: dict[str, str], body: str) -> str:
    lines = [_TRANSLATION_META_START]
    for key, value in meta.items():
        lines.append(f"{key}: {value}")
    lines.append(_TRANSLATION_META_END)
    return "\n".join(lines) + "\n\n" + body.strip() + "\n"


def _parse_sidecar(text: str) -> tuple[dict[str, str], str]:
    """解析译文文件，返回 (元数据, 译文正文)。无头部时元数据为空。"""
    if not text.startswith(_TRANSLATION_META_START):
        return {}, text.strip()
    end_idx = text.find(_TRANSLATION_META_END)
    if end_idx == -1:
        return {}, text.strip()
    header = text[len(_TRANSLATION_META_START):end_idx]
    body = text[end_idx + len(_TRANSLATION_META_END):]
    meta: dict[str, str] = {}
    for line in header.splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
    return meta, body.strip()


def get_chapter_translation(book_dir: str | Path, relative_path: str) -> dict[str, Any]:
    """读取某章节的已存译文及其状态，供阅读页切换时判断显示/过时/需生成。

    返回: {exists, body, stale, source_lang, target_lang, translated_at}
    """
    sidecar = _translation_sidecar_path(book_dir, relative_path)
    if not sidecar.exists():
        return {"exists": False, "body": "", "stale": False}

    meta, body = _parse_sidecar(sidecar.read_text(encoding="utf-8"))
    source_text = read_artifact_text(book_dir, relative_path)
    current_fingerprint = _source_fingerprint(source_text)
    stale = meta.get("source_hash", "") != current_fingerprint
    return {
        "exists": True,
        "body": body,
        "stale": stale,
        "source_lang": meta.get("source_lang", ""),
        "target_lang": meta.get("target_lang", ""),
        "translated_at": meta.get("translated_at", ""),
    }


def translate_chapter(
    book_dir: str | Path,
    relative_path: str,
    force: bool = False,
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    """翻译章节正文并持久化为旁挂文件。已有且未过时时直接复用，force=True 强制重译。"""
    book_path = Path(book_dir)

    def _do():
        sidecar = _translation_sidecar_path(book_path, relative_path)
        source_text = read_artifact_text(book_path, relative_path)
        current_fingerprint = _source_fingerprint(source_text)

        if not force and sidecar.exists():
            meta, body = _parse_sidecar(sidecar.read_text(encoding="utf-8"))
            if meta.get("source_hash", "") == current_fingerprint and body:
                print("✓ 译文已是最新，直接复用。")
                return {"relative_path": relative_path, "reused": True}

        source_lang, target_lang = _detect_translation_direction(source_text)
        source_label = _LANG_LABELS[source_lang]
        target_label = _LANG_LABELS[target_lang]
        print(f"[翻译] {source_label} → {target_label}，模型 {_TRANSLATION_MODEL}")

        system_prompt = (
            f"你是一名专业的小说翻译。请把用户提供的{source_label}小说章节忠实翻译为{target_label}。"
            "要求：\n"
            "1. 完整翻译全部内容，不得省略、概括或添加。\n"
            "2. 保留原有的 Markdown 结构（章节标题的 # 号、分段、空行）。\n"
            "3. 保持原文的叙事语气与文学性，人名、地名等专有名词翻译后保持全篇一致。\n"
            "4. 只输出译文本身，不要加任何说明、注释或前后缀。"
        )
        user_prompt = source_text

        from utils.llm_logging import use_llm_log_context
        with use_llm_log_context(book_path, "chapter_translation"):
            translated = gemini_translate(system_prompt, user_prompt, model=_TRANSLATION_MODEL)

        translated = translated.strip()
        if not translated:
            raise ValueError("翻译结果为空。")

        meta = {
            "source_hash": current_fingerprint,
            "source_lang": source_lang,
            "target_lang": target_lang,
            "model": _TRANSLATION_MODEL,
            "translated_at": datetime.now().isoformat(timespec="seconds"),
        }
        write_text_file(sidecar, _serialize_sidecar(meta, translated))
        print(f"✓ 译文已保存: {_TRANSLATION_DIR}/{sidecar.name}")
        return {"relative_path": relative_path, "reused": False}

    return _capture_action(_do, message="章节翻译完成。", log_callback=log_callback)


# ─── 短故事服务 ─────────────────────────────────────────────────────────────
from workflows.short_story.pipeline import (
    generate_outline as _ss_generate_outline,
    generate_chapter as _ss_generate_chapter,
    list_short_stories as _ss_list,
    get_short_story_view as _ss_view,
)


def list_short_stories_service(output_dir: str | Path = "output") -> list[dict]:
    return _ss_list(output_dir)


def get_short_story_view_service(story_dir: str | Path) -> dict:
    return _ss_view(story_dir)


def create_short_story_outline(
    output_dir: str | Path,
    track: str,
    target_words: int,
    inspiration: str,
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    def _do():
        return _ss_generate_outline(str(output_dir), track, target_words, inspiration)
    return _capture_action(_do, message="大纲已生成。", log_callback=log_callback)


def generate_short_story_chapter(
    story_dir: str | Path,
    chapter_num: int,
    log_callback: Callable[[str], None] | None = None,
) -> ActionResult:
    def _do():
        return _ss_generate_chapter(str(story_dir), chapter_num)
    return _capture_action(_do, message=f"第{chapter_num}章已生成。", log_callback=log_callback)
