from utils.llm_client import gemini_client, load_prompt_config
import json


# 精简"简纲预览"模式的小 schema：仅四块，输出小、省 token。
_PREVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "synopsis": {
            "type": "string",
            "description": "全篇简纲，260-290字，必须包含完整起承转合",
        },
        "character_cards": {
            "type": "array",
            "description": "主要角色的人设卡（至少男女主）",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "role": {"type": "string", "description": "角色定位，如女主/男主/主反派"},
                    "persona_tag": {"type": "string", "description": "一句话人设锚"},
                    "background": {"type": "string", "description": "身份背景与核心诉求"},
                },
                "required": ["name", "role", "persona_tag"],
            },
        },
        "highlights": {"type": "string", "description": "文章看点，约50字，提炼最强爽点"},
        "innovation_point": {"type": "string", "description": "创新点/独特性说明，含正能量立意，≤100字"},
    },
    "required": ["synopsis", "character_cards", "highlights", "innovation_point"],
}


class WorldArchitect:
    def __init__(
        self,
        trend_analysis: dict,
        human_idea: str,
        review_feedback: str = "",
        main_story_goal: str = "",
        expected_total_words: int = 0,
    ):
        self.trend_analysis = trend_analysis
        self.human_idea = human_idea
        self.review_feedback = review_feedback
        self.main_story_goal = main_story_goal
        self.expected_total_words = int(expected_total_words or 0)

    def run(self) -> dict:
        """完整模式：生成整套世界观设定（原有行为）。"""
        system_prompt = load_prompt_config("world_architect_prompt", "system")
        world_json = {
            "trend_analysis": self.trend_analysis,
            "human_idea": self.human_idea,
            "review_feedback": self.review_feedback,
        }
        user_prompt = load_prompt_config("world_architect_prompt", "user", **world_json)
        schema = load_prompt_config("world_architect_prompt", "json_schema")
        response = gemini_client(system_prompt, user_prompt, schema)
        return response

    def run_preview(self) -> dict:
        """精简"简纲预览"模式：只产出 简纲/角色卡/看点/创新点 四块，供用户采纳前预览。

        复用当前预设的 world_architect system_prompt（保留平台调性/DNA），但用聚焦的
        user_prompt + 小 schema，输出小、省 token；不生成世界规则/势力/金手指/终局/文案等重内容。
        """
        system_prompt = load_prompt_config("world_architect_prompt", "system")
        words_hint = f"{self.expected_total_words}字" if self.expected_total_words else "（未指定）"
        user_prompt = (
            "# 任务：先出「简纲预览」供作者采纳\n"
            "只需产出下面四块内容，不要生成世界规则、势力、金手指、终局、封面文案等其它设定"
            "（这些留到作者采纳后再生成）。请严格贴合本预设的题材调性与平台规则。\n\n"
            "# 输入\n"
            f"* 核心创意：{self.human_idea}\n"
            f"* 全书目标：{self.main_story_goal or '（未指定）'}\n"
            f"* 预期总字数：{words_hint}\n"
            f"* 上一轮修改反馈：{self.review_feedback or '（无）'}\n\n"
            "# 输出四块\n"
            "1. synopsis（简纲）：260-290字，必须包含完整起承转合。\n"
            "2. character_cards（角色卡）：至少男女主，各含 name/role/persona_tag/background。\n"
            "3. highlights（看点）：约50字，提炼最强爽点。\n"
            "4. innovation_point（创新点）：≤100字，说明独特性与正能量立意。\n"
            "如给出了修改反馈，必须优先采纳，不要只换措辞。"
        )
        response = gemini_client(system_prompt, user_prompt, _PREVIEW_SCHEMA)
        return response
