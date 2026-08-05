"""
自动化小说生成的主循环流程

实现完整的创作流程，包括：
1. 创世与战略（初始化）
2. 策划与编剧（核心循环）
3. 质检与风控（质量检查）
4. 包装与输出（精修）
5. 数据回写与循环（持久化）
"""

import sys
from pathlib import Path
from datetime import datetime
from typing import Dict, Optional, Any

# 添加项目根目录到路径
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from utils.database import get_database_for_book
from workflows.book_loader import load_existing_book
from workflows.phase_initialization import run_initialization
from workflows.chapter_pipeline import run_chapter_generation
from workflows.phase_new_volume import run_new_volume
from agents.trend_scout import TrendScout
from utils.book_artifacts import load_json_file
from utils.llm_logging import use_llm_log_context
from utils.prompt_presets import DEFAULT_PROMPT_PRESET_ID, use_prompt_preset, use_book_chars_per_chapter
from utils.story_context import completed_roadmap_stage_indexes, empty_story_memory

class MainLoop:
    """
    主循环类
    实现完整的自动化小说生成流程，编排各阶段并委托给子模块执行。
    """

    def __init__(
        self,
        output_dir: str = "output",
        book_dir_path: Optional[str] = None,
        trend_analysis: Optional[Dict] = None,
        human_idea: str = "",
        main_story_goal: str = "",
        prompt_preset_id: str = "",
    ):
        """
        初始化主循环

        Args:
            output_dir: 输出目录（新建书籍时使用）
            book_dir_path: 已存在的书籍文件夹路径（若提供则从该文件夹继续编写）
            trend_analysis: 市场趋势分析数据（新建书籍时使用）
            human_idea: 用户创意（新建书籍时使用）
            main_story_goal: 全书目标
        """
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        if book_dir_path:
            self.book_dir = Path(book_dir_path)
            if not self.book_dir.exists():
                raise ValueError(f"指定的书籍文件夹不存在: {book_dir_path}")
            if not self.book_dir.is_dir():
                raise ValueError(f"指定的路径不是文件夹: {book_dir_path}")
            self.is_existing_book = True
            print(f"检测到已存在的书籍文件夹: {self.book_dir}")
        else:
            book_id = f"book_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            self.book_dir = self.output_dir / book_id
            self.book_dir.mkdir(parents=True, exist_ok=True)
            self.is_existing_book = False

        self.trend_analysis = trend_analysis or {}
        self.human_idea = human_idea
        self.main_story_goal = main_story_goal
        self.db = get_database_for_book(self.book_dir)
        self.prompt_preset_id = prompt_preset_id or self._load_prompt_preset_id()

        self.world_setting: Optional[Dict] = None
        self.volume_plan: Optional[Dict] = None
        self.current_volume_num = 1
        self.current_chapter_num = 1
        self.current_global_chapter_num = 1
        self.previous_volume_summary = ""
        self.cliffhanger = ""
        self.plot_arc: List[Dict] = []
        self.plot_arc_index: int = 0
        self.lore_records: List[Dict] = []
        self.story_memory: Dict[str, Any] = empty_story_memory()

        if self.is_existing_book:
            load_existing_book(self)

    def get_novel_setting(self) -> Dict:
        """获取小说设定部分（novel_setting），供后续创作流程使用。"""
        try:
            return self.world_setting["novel_setting"]
        except Exception as e:
            raise ValueError("world_setting 缺少 novel_setting（仅支持新JSON世界观格式）") from e

    def initialize(self) -> None:
        """阶段1: 创世与战略。若为已有书籍则跳过。"""
        with use_prompt_preset(self.prompt_preset_id), use_llm_log_context(self.book_dir, "initialize"):
            run_initialization(self)

    def generate_chapter(self, outline_override: str = "") -> Dict[str, Any]:
        """阶段2–4: 生成单章内容。outline_override 为用户审定的细化大纲，非空时作为首要创作指导。"""
        with use_prompt_preset(self.prompt_preset_id), use_book_chars_per_chapter(
            self._book_chars_per_chapter()
        ), use_llm_log_context(
            self.book_dir,
            f"generate_chapter_v{self.current_volume_num}_c{self.current_chapter_num}_g{self.current_global_chapter_num}",
        ):
            return run_chapter_generation(self, outline_override=outline_override)

    def _book_chars_per_chapter(self) -> int:
        """读取本书 book_meta 里手填的每章字数（建书时用户填写）；缺失返回 0（回退预设）。"""
        meta = load_json_file(self.book_dir / "book_meta.json", {})
        if not isinstance(meta, dict):
            return 0
        try:
            return int(meta.get("chars_per_chapter") or 0)
        except (TypeError, ValueError):
            return 0

    def _book_total_chapters(self) -> int:
        """读取本书 book_meta 里的全书总章数（由 plan_book_scale 按篇幅推算）；缺失返回 0。
        供 world_architect 作为分卷的章数预算。"""
        meta = load_json_file(self.book_dir / "book_meta.json", {})
        if not isinstance(meta, dict):
            return 0
        try:
            return int(meta.get("total_chapters") or 0)
        except (TypeError, ValueError):
            return 0

    def check_volume_complete(self) -> bool:
        """检查当前卷是否完成（基于章数硬边界，避免与 plot_arc 批次错位）。"""
        target_chapters = self._resolve_volume_target_chapters()
        complete = self.current_chapter_num >= target_chapters

        if complete:
            print(f"当前卷已达到目标章数：{self.current_chapter_num}/{target_chapters}")
        else:
            print(f"当前卷进度：{self.current_chapter_num}/{target_chapters} 章")

        return complete

    def _resolve_volume_target_chapters(self, default_target: int = 20) -> int:
        """推算当前卷的目标章数。

        优先级：
        1. volume_plan 显式的结构化 target_chapters 字段；
        2. roadmap 各阶段的「约N-M章」区间，自动识别两种历史写法：
             - 累计章号，如 "Setup(约1-5章)…Climax(约16-20章)"：区间从 1 起、
               依次衔接（首尾相接、单调递增）→ 卷末 = 最后一段的上限（20）；
             - 阶段长度，如 "阶段一…(约5-6章)…阶段四…(约3-5章)"：区间不衔接/重叠
               → 卷末 = 各阶段长度（取每段上限）之和。
           旧逻辑「只取最后一段数字」对阶段长度写法会把 3-5 误判成卷末第5章，
           导致提前翻卷；这里按写法分别处理，避免该错位。
        3. 都拿不到时回退 default_target（20 章）。
        """
        if not self.volume_plan:
            return default_target

        explicit = self.volume_plan.get("target_chapters")
        if isinstance(explicit, int) and explicit > 0:
            return explicit

        roadmap = self.volume_plan.get("roadmap", []) or []
        if not roadmap:
            return default_target

        import re
        ranges: list[tuple[int, int]] = []
        for stage in roadmap:
            stage_text = stage.get("stage", "") if isinstance(stage, dict) else str(stage)
            m = re.search(r"约?\s*(\d+)\s*[-~至到]\s*(\d+)\s*章", stage_text)
            if m:
                lo, hi = int(m.group(1)), int(m.group(2))
                ranges.append((lo, hi) if hi >= lo else (hi, lo))
                continue
            m2 = re.search(r"约?\s*(\d+)\s*章", stage_text)
            if m2:
                n = int(m2.group(1))
                ranges.append((n, n))

        if not ranges:
            return default_target

        # 判断是否为「累计章号」写法：从 1 起、各段首尾相接（允许±1 容差）、单调递增
        is_cumulative = ranges[0][0] <= 2
        if is_cumulative:
            for prev, cur in zip(ranges, ranges[1:]):
                if cur[0] < prev[1] or cur[0] - prev[1] > 2:
                    is_cumulative = False
                    break

        if is_cumulative:
            return max(hi for _, hi in ranges)
        # 阶段长度写法：累加每段上限
        return sum(hi for _, hi in ranges)

    def start_new_volume(self) -> None:
        """开始新的一卷：委托给 phase_new_volume 执行。"""
        with use_prompt_preset(self.prompt_preset_id), use_llm_log_context(
            self.book_dir,
            f"start_new_volume_{self.current_volume_num + 1}",
        ):
            run_new_volume(self)

    def run(self, max_chapters: int = 100, max_volumes: int = 10) -> None:
        """运行主循环。"""
        print("=" * 60)
        print("自动化小说生成系统启动")
        print("=" * 60)

        with use_prompt_preset(self.prompt_preset_id):
            self.initialize()

            while self.current_global_chapter_num <= max_chapters and self.current_volume_num <= max_volumes:
                try:
                    if self.check_volume_complete():
                        print(f"\n✓ 第 {self.current_volume_num} 卷已完成")
                        if self.current_volume_num < max_volumes:
                            self.start_new_volume()
                        else:
                            print("\n已达到最大卷数，生成结束")
                            break

                    self.generate_chapter()

                    volume_complete = self.check_volume_complete()
                    self.current_global_chapter_num += 1

                    if volume_complete:
                        print(f"\n✓ 第 {self.current_volume_num} 卷已完成")
                        if self.current_volume_num < max_volumes:
                            self.start_new_volume()
                        else:
                            print("\n已达到最大卷数，生成结束")
                            break
                    else:
                        self.current_chapter_num += 1
                except Exception as e:
                    print(f"\n✗ 生成章节时出错: {e}")
                    import traceback
                    traceback.print_exc()
                    break

        print("\n" + "=" * 60)
        print("小说生成完成！")
        print(f"输出目录: {self.book_dir}")
        print("=" * 60)

    def _load_prompt_preset_id(self) -> str:
        if not self.book_dir.exists():
            return DEFAULT_PROMPT_PRESET_ID
        meta = load_json_file(self.book_dir / "book_meta.json", {})
        if isinstance(meta, dict):
            return str(meta.get("prompt_preset_id") or DEFAULT_PROMPT_PRESET_ID)
        return DEFAULT_PROMPT_PRESET_ID

    def _target_chapters_for_volume(self, volume_num: int) -> int:
        """读取某一卷的目标章数（来自建书时 plan_book_scale 写入 book_meta 的 per_volume_targets）。
        缺失时回退 chapters_per_volume；再缺则 0（表示未指定，由 ArcDirector 按平台惯例决定）。"""
        meta = load_json_file(self.book_dir / "book_meta.json", {})
        if not isinstance(meta, dict):
            return 0
        targets = meta.get("per_volume_targets")
        if isinstance(targets, list) and 1 <= volume_num <= len(targets):
            try:
                return int(targets[volume_num - 1])
            except (TypeError, ValueError):
                pass
        cpv = meta.get("chapters_per_volume")
        try:
            return int(cpv) if cpv else 0
        except (TypeError, ValueError):
            return 0


if __name__ == "__main__":
    # 示例用法1: 新建书籍
    # main_loop = MainLoop(
    #     output_dir="output",
    #     trend_analysis={},
    #     human_idea="主角是一座庙，通过吸收香火来获得力量，苟道+非人器物视角+玄幻。",
    #     main_story_goal="成仙",
    # )
    # main_loop.run(max_chapters=10, max_volumes=1)

    # 示例用法2: 从已有书籍继续编写
    # main_loop = MainLoop(
    #     book_dir_path="output/book_20260127",
    #     main_story_goal="成仙",
    # )
    # main_loop.run(max_chapters=20, max_volumes=2)
    """ scout = TrendScout()
    report = scout.run(
        platforms=["qidian"],
        rank_types=["monthly","recommend","new"],
        max_books=20,
        analysis_only=True
    )

    main_loop = MainLoop(
        output_dir="output",
        trend_analysis=report,
        human_idea="主角是一座庙，通过吸收香火来获得力量，苟道+非人器物视角+玄幻。"
    )
    main_loop.run(max_chapters=10, max_volumes=1) """

    main_loop = MainLoop(
        book_dir_path="output/book_20260130_215334",
    )
    main_loop.run(max_chapters=20, max_volumes=2)