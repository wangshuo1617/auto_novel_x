import json
from utils.llm_client import gemini_client, load_prompt_config


def _to_pretty_json(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except Exception:
        return str(value)


class ArcDirector:
    """
    ArcDirector（分卷导演）
    根据世界观、主角当前状态、全书目标与上一卷摘要，规划下一卷（Volume/Arc）的宏观蓝图。
    """

    def __init__(
        self,
        world_setting,
        db_state: dict,
        main_story_goal: str,
        previous_volume_summary: str,
        volume_num: int,
        review_feedback: str = "",
        target_chapters: int = 0,
        volume_outline: dict | None = None,
    ):
        self.world_setting = world_setting
        self.db_state = db_state
        self.main_story_goal = main_story_goal
        self.previous_volume_summary = previous_volume_summary
        self.volume_num = volume_num
        self.review_feedback = review_feedback
        self.target_chapters = int(target_chapters or 0)
        self.volume_outline = volume_outline or {}

        self.system_prompt = load_prompt_config("arc_director_prompt", "system")
        prepare_data = {
            "world_setting": _to_pretty_json(self.world_setting),
            "db_state": _to_pretty_json(self.db_state),
            "main_story_goal": self.main_story_goal,
            "previous_volume_summary": self.previous_volume_summary,
            "volume_num": self.volume_num,
            "target_chapters": self.target_chapters or "（未指定：请你按本卷 roadmap 阶段数与剧情量自行决定本卷章数，写进 target_chapters）",
            "volume_outline": _to_pretty_json(self.volume_outline) if self.volume_outline else "（总纲未提供本卷已定剧情，请依据 world_setting 与主线目标规划本卷）",
            "review_feedback": self.review_feedback,
        }
        self.user_prompt = load_prompt_config("arc_director_prompt", "user", **prepare_data)
        self.schema = load_prompt_config("arc_director_prompt", "json_schema")

    def run(self) -> dict:
        response = gemini_client(self.system_prompt, self.user_prompt, self.schema)
        # 目标章数以代码推算为准，强制回填，避免依赖模型是否照抄
        if isinstance(response, dict) and self.target_chapters > 0:
            response["target_chapters"] = self.target_chapters
        return response
