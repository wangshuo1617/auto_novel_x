"""
阶段1：创世与战略（Initialization & Strategy）
世界观构建、元素设计、第一卷规划。
"""

import json

from agents import ArcDirector, ElementDesigner, WorldArchitect
from utils.book_artifacts import (
    infer_main_story_goal_from_world_setting,
    load_json_file,
    per_volume_targets_from_outline,
    volume_count_from_outline,
    volume_outline_for,
    resolve_book_genre,
    write_json_file,
)
from workflows.review_utils import is_review_passed, run_reader_review


def _apply_outline_volume_targets(loop) -> None:
    """把 world_architect 按各卷剧情体量分配的每卷章数(chapter_count)归一化后写入 book_meta 的
    per_volume_targets（各卷之和=全书总章数，保证篇幅）；同时校正 volume_count。
    缺 chapter_count 时清空 per_volume_targets，回退由 arc_director 逐卷决定。"""
    meta_path = loop.book_dir / "book_meta.json"
    meta = load_json_file(meta_path, {})
    if not isinstance(meta, dict):
        meta = {}
    try:
        total_chapters = int(meta.get("total_chapters") or 0)
    except (TypeError, ValueError):
        total_chapters = 0

    vol_count = volume_count_from_outline(loop.world_setting)
    targets = per_volume_targets_from_outline(loop.world_setting, total_chapters)

    if vol_count > 0:
        meta["volume_count"] = vol_count
    meta["per_volume_targets"] = targets
    write_json_file(meta_path, meta)

    if targets:
        print(f"✓ 已按剧情大纲划分为 {len(targets)} 卷，各卷章数预算 {targets}（共{sum(targets)}章）")
    elif vol_count > 0:
        print(f"✓ 已按剧情大纲划分为 {vol_count} 卷；大纲未给每卷章数，改由分卷导演逐卷决定")
    else:
        print("⚠ 大纲未提供分卷，卷数由生成过程按剧情推进决定")




def run_initialization(loop) -> None:
    """
    阶段1: 创世与战略。
    若 loop 是从已有书籍继续，则跳过；否则执行世界架构师、元素设计师、分卷导演。
    """
    if loop.is_existing_book:
        print("\n从已有书籍继续编写，跳过初始化阶段")
        return

    print("=" * 60)
    print("阶段1: 创世与战略")
    print("=" * 60)

    _run_world_architect(loop)
    _run_element_designer(loop)
    _run_arc_director_first_volume(loop)

    print("\n✓ 阶段1完成！")


def run_world_only(loop) -> None:
    """建书拆步①：只生成世界观（含分卷剧情），落盘 world_setting + 重算 per_volume_targets。
    不建元素、不建第一卷——留给用户审核/编辑分卷剧情后再继续。"""
    print("=" * 60)
    print("阶段1a: 创世（世界观 + 分卷剧情，待审核）")
    print("=" * 60)
    _run_world_architect(loop)
    print("\n✓ 世界观与分卷剧情已生成，等待作者审核确认。")


def run_elements_and_first_volume(loop) -> None:
    """建书拆步②：作者确认分卷剧情后，生成初始元素 + 第一卷粗纲。
    要求 world_setting 已存在并已加载到 loop.world_setting。"""
    print("=" * 60)
    print("阶段1b: 元素设计 + 第一卷规划")
    print("=" * 60)
    _run_element_designer(loop)
    _run_arc_director_first_volume(loop)
    print("\n✓ 元素与第一卷已生成！")


def _run_world_architect(loop) -> None:
    print("\n[A] 世界架构师正在构建世界观...")
    review_data = {}
    feedback_text = ""
    for attempt in range(3):
        world_architect = WorldArchitect(
            loop.trend_analysis, loop.human_idea, review_feedback=feedback_text,
            main_story_goal=loop.main_story_goal,
            expected_total_chapters=loop._book_total_chapters(),
        )
        world_result = world_architect.run()
        review_data = run_reader_review(
            review_stage="world_setting",
            genre=resolve_book_genre(world_result),
            content_to_review=world_result,
            context_payload={
                "trend_analysis": loop.trend_analysis,
                "human_idea": loop.human_idea,
                "main_story_goal": loop.main_story_goal,
            },
            evaluation_focus="检查世界观是否有商业吸引力、核心爽点和后续长线展开空间。",
        )
        if is_review_passed(review_data):
            loop.world_setting = world_result
            break
        feedback_text = "\n".join(review_data.get("improvement_suggestions", []))
        print(f"⚠ 世界观审核未通过（尝试 {attempt + 1}/3）：{review_data.get('review_summary', '无反馈')}")
    else:
        raise RuntimeError(f"世界观审核未通过：{review_data.get('review_summary', '无反馈')}")

    world_json_file = loop.book_dir / "world_setting.json"
    with open(world_json_file, "w", encoding="utf-8") as f:
        json.dump(loop.world_setting, f, ensure_ascii=False, indent=2)
    print(f"✓ 世界观已保存（JSON格式）: {world_json_file}")

    # 用 world_architect 按剧情/感情线划分的卷章数覆盖机械等分的 per_volume_targets，
    # 使卷边界由剧情自然节点决定，而非每20章硬切。
    _apply_outline_volume_targets(loop)

    if not str(loop.main_story_goal).strip():
        loop.main_story_goal = infer_main_story_goal_from_world_setting(loop.world_setting)
        if loop.main_story_goal:
            print(f"✓ 已自动生成全书目标：{loop.main_story_goal}")

    business = loop.world_setting.get("business_analysis", {})
    novel_setting = loop.world_setting.get("novel_setting", {})
    md_content = _business_markdown(business, novel_setting)
    world_md_file = loop.book_dir / "world_setting.md"
    with open(world_md_file, "w", encoding="utf-8") as f:
        f.write(md_content)
    print(f"✓ 商业分析已保存（Markdown格式）: {world_md_file}")


def _business_markdown(business: dict, novel_setting: dict) -> str:
    ending = novel_setting.get("ending_blueprint", {}) if isinstance(novel_setting, dict) else {}
    return f"""# 世界观设定白皮书

## 1. 商业定位分析

* **选定赛道**：{business.get('selected_genre', '')}
* **决策理由**：{business.get('decision_reasoning', '')}
* **拟定书名**：《{business.get('book_title', '')}》
* **全书目标**：{business.get('main_story_goal', '')}
* **短钩子文案**：{business.get('tagline', '')}
* **一句话简介**：{business.get('logline', '')}
* **榜单简介文案**：{business.get('blurb', '')}
* **独特卖点**：{business.get('unique_selling_point', '')}
* **刷榜点击点**：{business.get('click_moment', '')}

## 2. 结构化终局设计

* **女主最终状态**：{ending.get('protagonist_final_state', '')}
* **核心关系结局**：{ending.get('relationship_final_state', '')}
* **世界秩序结局**：{ending.get('world_order_final_state', '')}
* **终极冲突收束**：{ending.get('final_conflict_resolution', '')}
* **终局情绪回报**：{ending.get('emotional_payoff', '')}
* **终章画面钩子**：{ending.get('final_scene_hook', '')}
* **必须回收的伏笔/线索**：{", ".join(ending.get('must_payoff_threads', [])) if isinstance(ending.get('must_payoff_threads', []), list) else ending.get('must_payoff_threads', '')}

---
*注：完整的小说设定部分请查看 world_setting.json 文件*
"""


def _run_element_designer(loop) -> None:
    print("\n[B] 元素设计师正在创建初始角色和物品...")
    review_data = {}
    feedback_text = ""
    element_data = {}
    for attempt in range(3):
        element_designer = ElementDesigner(loop.get_novel_setting())
        element_result = element_designer.run(mode="initial", review_feedback=feedback_text)
        if not isinstance(element_result, dict):
            raise ValueError("ElementDesigner 必须返回 JSON 对象")
        element_data = element_result
        review_data = run_reader_review(
            review_stage="element_design",
            genre=resolve_book_genre(loop.world_setting),
            content_to_review=element_data,
            context_payload={
                "world_setting": loop.get_novel_setting(),
                "human_idea": loop.human_idea,
                "main_story_goal": loop.main_story_goal,
            },
            evaluation_focus="检查主角、配角、反派、初始地点和道具是否能支撑开局冲突、爽点兑现和后续剧情扩展。",
        )
        if is_review_passed(review_data):
            break
        feedback_text = "\n".join(review_data.get("improvement_suggestions", []))
        print(f"⚠ 元素设计审核未通过（尝试 {attempt + 1}/3）：{review_data.get('review_summary', '无反馈')}")
    else:
        raise RuntimeError(f"元素设计审核未通过：{review_data.get('review_summary', '无反馈')}")

    loop.db.merge_element_data(element_data)
    print("✓ 初始元素数据已写入数据库")


def _run_arc_director_first_volume(loop) -> None:
    print("\n[F] 分卷导演正在规划第一卷...")
    review_data = {}
    feedback_text = ""
    for attempt in range(3):
        arc_director = ArcDirector(
            world_setting=loop.get_novel_setting(),
            db_state=loop.db.get_state(),
            main_story_goal=loop.main_story_goal,
            previous_volume_summary="",
            volume_num=1,
            review_feedback=feedback_text,
            target_chapters=loop._target_chapters_for_volume(1),
            volume_outline=volume_outline_for(loop.world_setting, 1),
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
                "previous_volume_summary": "",
                "volume_num": 1,
            },
            evaluation_focus="检查卷规划是否有明确阶段职责、持续爽点和足够长线推进空间。",
        )
        if is_review_passed(review_data):
            break
        feedback_text = "\n".join(review_data.get("improvement_suggestions", []))
        print(f"⚠ 第一卷规划审核未通过（尝试 {attempt + 1}/3）：{review_data.get('review_summary', '无反馈')}")
    else:
        raise RuntimeError(f"第一卷规划审核未通过：{review_data.get('review_summary', '无反馈')}")

    volume_file = loop.book_dir / f"volume_{loop.current_volume_num}_plan.json"
    with open(volume_file, "w", encoding="utf-8") as f:
        json.dump(loop.volume_plan, f, ensure_ascii=False, indent=2)
    print(f"✓ 第{loop.current_volume_num}卷计划已保存: {volume_file}")
