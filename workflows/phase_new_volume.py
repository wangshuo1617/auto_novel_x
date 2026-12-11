"""
开始新卷：更新卷号、上一卷摘要、分卷导演规划并落盘。
"""

import json
from typing import Any
from agents import ArcDirector, ElementDesigner
from utils.book_artifacts import (
    list_plot_files,
    load_json_file,
    parse_plot_range_identity,
    plot_arc_artifact_path,
    resolve_book_genre,
    volume_outline_for,
    write_json_file,
)
from workflows.review_utils import is_review_passed, run_reader_review
from utils.asset_normalize import normalize_addon_assets
from utils.asset_summaries import build_world_setting_summary, build_existing_assets_summary


def _trim_orphan_plot_arc(loop) -> None:
    """卷roadmap提前完成（未写满10章批次）时，裁掉本卷 plot_arc 里未写章节的孤儿条目，
    并按实际章号重命名文件，避免与下一卷全局章号冲突（如旧卷 ch11-20 只写到18，
    孤儿 ch19-20 会与新卷第1章的全局第19章错位）。"""
    last_written = loop.current_chapter_num  # 此时是本卷最后写完的章号
    for plot_file in list_plot_files(loop.book_dir):
        identity = parse_plot_range_identity(plot_file)
        if not identity:
            continue
        vol, start, end = identity
        if vol != loop.current_volume_num or end <= last_written:
            continue
        data = load_json_file(plot_file, {})
        if not isinstance(data, dict):
            continue
        arc = [c for c in data.get("plot_arc", []) if c.get("chapter_num", 0) <= last_written]
        if not arc:
            # 整个批次都没写 → 删除空孤儿文件
            plot_file.unlink(missing_ok=True)
            print(f"✓ 删除未使用的孤儿 plot_arc: {plot_file.name}")
            continue
        data["plot_arc"] = arc
        new_start = arc[0].get("chapter_num", start)
        new_end = arc[-1].get("chapter_num", last_written)
        new_file = plot_arc_artifact_path(loop.book_dir, vol, new_start, new_end)
        write_json_file(new_file, data)
        if new_file.name != plot_file.name:
            plot_file.unlink(missing_ok=True)
            print(f"✓ 裁剪孤儿章：{plot_file.name} → {new_file.name}")


def run_new_volume(loop) -> None:
    """开始新的一卷：更新卷号与摘要，调用分卷导演规划新卷并保存。"""
    print("\n" + "=" * 60)
    print(f"开始第 {loop.current_volume_num + 1} 卷")
    print("=" * 60)

    # 卷提前收尾时，先裁掉本卷 plot_arc 里未写的孤儿章，防止与新卷全局章号错位
    _trim_orphan_plot_arc(loop)

    if loop.story_memory.get("running_summary"):
        loop.previous_volume_summary = loop.story_memory["running_summary"]

    loop.current_volume_num += 1
    loop.current_chapter_num = 1
    loop.plot_arc = []
    loop.plot_arc_index = 0

    print("\n[F] 分卷导演正在规划新卷...")
    review_data = {}
    feedback_text = ""
    for attempt in range(3):
        arc_director = ArcDirector(
            world_setting=loop.get_novel_setting(),
            db_state=loop.db.get_state(),
            main_story_goal=loop.main_story_goal,
            previous_volume_summary=loop.previous_volume_summary,
            volume_num=loop.current_volume_num,
            review_feedback=feedback_text,
            target_chapters=loop._target_chapters_for_volume(loop.current_volume_num),
            volume_outline=volume_outline_for(loop.world_setting, loop.current_volume_num),
        )
        volume_result = arc_director.run()
        if not isinstance(volume_result, dict):
            raise ValueError("ArcDirector 必须返回 JSON 对象")
        loop.volume_plan = volume_result
        review_data = run_reader_review(
            review_stage="volume_plan",
            genre=resolve_book_genre(loop.world_setting),
            content_to_review=loop.volume_plan,
            context_payload={
                "world_setting": loop.get_novel_setting(),
                "db_state": loop.db.get_state(),
                "main_story_goal": loop.main_story_goal,
                "previous_volume_summary": loop.previous_volume_summary,
                "volume_num": loop.current_volume_num,
            },
            evaluation_focus="检查新卷规划是否承接上一卷结果，并为下一卷提供足够清晰的路线图。",
        )
        if is_review_passed(review_data):
            break
        feedback_text = "\n".join(review_data.get("improvement_suggestions", []))
        print(f"⚠ 新卷规划审核未通过（尝试 {attempt + 1}/3）：{review_data.get('review_summary', '无反馈')}")
    else:
        raise RuntimeError(f"新卷规划审核未通过：{review_data.get('review_summary', '无反馈')}")

    volume_file = loop.book_dir / f"volume_{loop.current_volume_num}_plan.json"
    with open(volume_file, "w", encoding="utf-8") as f:
        json.dump(loop.volume_plan, f, ensure_ascii=False, indent=2)
    print(f"✓ 新卷计划已保存: {volume_file}")

    _run_volume_asset_addon(loop)


def _run_volume_asset_addon(loop) -> None:
    print("\n[B+] 元素设计师正在扩展新卷资产...")
    review_data = {}
    feedback_text = ""
    addon_raw: dict[str, Any] = {}
    normalized_assets: dict[str, Any] = {}
    db_state = loop.db.get_state()

    for attempt in range(3):
        element_designer = ElementDesigner(loop.get_novel_setting())
        addon_result = element_designer.run(
            mode="addon",
            request_payload=_build_volume_addon_prompt_payload(loop, db_state),
            review_feedback=feedback_text,
        )
        if not isinstance(addon_result, dict):
            raise ValueError("ElementDesigner addon 必须返回 JSON 对象")
        addon_raw = addon_result
        existing_location_ids = [
            str(loc.get("id", "")).strip()
            for loc in db_state.get("locations", []) or []
            if str(loc.get("id", "")).strip()
        ]
        normalized_assets = normalize_addon_assets(
            addon_raw,
            main_villain_id=str((loop.volume_plan or {}).get("main_villain_id", "")).strip(),
            existing_location_ids=existing_location_ids,
            placement_policy="volume_reserve",
        )
        review_data = run_reader_review(
            review_stage="element_design",
            genre=resolve_book_genre(loop.world_setting),
            content_to_review=addon_raw,
            context_payload={
                "world_setting": loop.get_novel_setting(),
                "db_state": db_state,
                "volume_plan": loop.volume_plan or {},
                "volume_num": loop.current_volume_num,
            },
            evaluation_focus="检查新卷新增地点、角色和资源是否与卷计划、当前战力和既有资产匹配，并能支撑后续剧情展开。",
        )
        if is_review_passed(review_data):
            break
        feedback_text = "\n".join(review_data.get("improvement_suggestions", []))
        print(f"⚠ 新卷资产审核未通过（尝试 {attempt + 1}/3）：{review_data.get('review_summary', '无反馈')}")
    else:
        raise RuntimeError(f"新卷资产审核未通过：{review_data.get('review_summary', '无反馈')}")

    addon_file = loop.book_dir / f"volume_{loop.current_volume_num}_element_addon.json"
    write_json_file(addon_file, addon_raw)
    print(f"✓ 新卷新增资产已保存: {addon_file}")

    if any(normalized_assets.get(key) for key in ("supporting_characters", "villains", "locations", "items")):
        loop.db.merge_element_data(normalized_assets)
        print("✓ 新卷资产已写入数据库")
    else:
        print("⚠ 新卷资产扩展未产出可入库的角色/地点/物品，已仅保留原始产物")


def _build_volume_addon_prompt_payload(loop, db_state: dict[str, Any]) -> dict[str, Any]:
    protagonist = db_state.get("protagonist", {}) or {}
    protagonist_status = protagonist.get("current_status", {}) or {}
    protagonist_stats = protagonist_status.get("stats", {}) or {}
    current_power_level = (
        protagonist_stats.get("cultivation_stage")
        or protagonist_stats.get("level")
        or protagonist.get("core_archetype")
        or "未知阶段"
    )
    request_payload = {
        "goal": "为新卷批量生成能直接支撑接下来 10-30 章剧情的新地点、关键角色和资源。",
        "volume_title": loop.volume_plan.get("volume_title", ""),
        "theme_keywords": loop.volume_plan.get("theme_keywords", []),
        "main_villain_id": loop.volume_plan.get("main_villain_id", ""),
        "roadmap": loop.volume_plan.get("roadmap", []),
        "forbidden_plots": loop.volume_plan.get("forbidden_plots", []),
        "protagonist_status": protagonist_status,
        "known_locations": [loc.get("name", "") for loc in db_state.get("locations", [])[:12]],
        "known_supporting_characters": [char.get("name", "") for char in db_state.get("supporting_characters", [])[:12]],
        "known_villains": [char.get("name", "") for char in db_state.get("villains", [])[:12]],
        "known_items": [item.get("name", "") for item in db_state.get("items", [])[:12]],
        "requirements": [
            "优先生成与本卷 roadmap 中新地图、新冲突、新资源直接相关的资产。",
            "至少生成 1 个可承载本卷主冲突的对立角色，必要时补 1-2 个功能型配角。",
            "避免与已有角色、地点、物品重名或 ID 冲突。",
        ],
    }
    return {
        "world_setting_summary": build_world_setting_summary(loop.get_novel_setting()),
        "current_power_level": current_power_level,
        "existing_assets_summary": build_existing_assets_summary(db_state),
        # known_locations：番茄/女频 preset 的 addon_prompt 有 {known_locations} 顶层占位符
        # （供"地点引用规则"告知已建地点ID可复用、避免幽灵地点）。缺它 str.format 会抛 KeyError。
        # 与当前章补元素路径一致，用 id（名） 形式，便于模型引用真实地点 ID。
        "known_locations": [
            f"{loc.get('id','')}（{loc.get('name','')}）"
            for loc in db_state.get("locations", []) or []
            if loc.get("id")
        ],
        "task_mode": "NEW_VOLUME_BATCH",
        "request_payload": json.dumps(request_payload, ensure_ascii=False, indent=2),
    }
