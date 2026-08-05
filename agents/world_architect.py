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
        "optimization_note": {"type": "string", "description": "结合平台风向对作者原始创意做了哪些优化及理由；若几乎未改也说明为何原创意已足够好"},
    },
    "required": ["synopsis", "character_cards", "highlights", "innovation_point", "optimization_note"],
}


class WorldArchitect:
    def __init__(
        self,
        trend_analysis: dict,
        human_idea: str,
        review_feedback: str = "",
        main_story_goal: str = "",
        expected_total_words: int = 0,
        expected_total_chapters: int = 0,
    ):
        self.trend_analysis = trend_analysis
        self.human_idea = human_idea
        self.review_feedback = review_feedback
        self.main_story_goal = main_story_goal
        self.expected_total_words = int(expected_total_words or 0)
        self.expected_total_chapters = int(expected_total_chapters or 0)

    def run(self) -> dict:
        """完整模式：生成整套世界观设定（原有行为）。
        若 human_idea 里含已采纳简纲（两步建书采纳后注入），则前置强约束：
        本次是"按已定简纲扩写设定"，禁止另起炉灶换题材/换人设。"""
        system_prompt = load_prompt_config("world_architect_prompt", "system")
        world_json = {
            "trend_analysis": self.trend_analysis,
            "human_idea": self.human_idea,
            "main_story_goal": self.main_story_goal or "（未指定）",
            "review_feedback": self.review_feedback,
            "expected_total_chapters": self.expected_total_chapters or "（未指定，按剧情自然长度）",
        }
        user_prompt = load_prompt_config("world_architect_prompt", "user", **world_json)
        if "已采纳简纲" in (self.human_idea or ""):
            lock = (
                "# ⚠ 最高优先级约束（本次为「按已定简纲扩写」，非从零创作）\n"
                "已知上下文的 human_idea 中包含作者已采纳的【简纲/角色卡/看点/创新点】。"
                "本次任务不是重新构思一个新脑洞，而是**严格沿用这份已定简纲的题材、时代背景、"
                "主线剧情、男女主人设与核心卖点**，把它扩写成完整世界观设定与大纲。\n"
                "- 禁止更换题材/时代/人设，禁止发明与简纲无关的新高概念。\n"
                "- 下方 Step 1-9 只是「如何把这份简纲扩写成结构化设定」的方法，不是「另想一个新故事」。\n"
                "- 若产出与已采纳简纲的题材或主角不一致，视为严重跑题、必被打回。\n\n"
                "————（以下为原始生成步骤，请在遵守上述约束的前提下执行）————\n\n"
            )
            user_prompt = lock + user_prompt
        schema = load_prompt_config("world_architect_prompt", "json_schema")
        response = gemini_client(system_prompt, user_prompt, schema)
        return response

    def run_preview(self) -> dict:
        """精简『简纲预览』模式：结合平台风向对作者创意做市场化优化，产出
        简纲/角色卡/看点/创新点 + 优化说明五块，供作者采纳前预览。

        复用当前预设的 world_architect system_prompt（内含平台调性/风向 DNA），
        输出小、省 token；不生成世界规则/势力/金手指/终局/文案等重内容。
        """
        system_prompt = load_prompt_config("world_architect_prompt", "system")
        words_hint = f"{self.expected_total_words}字" if self.expected_total_words else "（未指定）"
        user_prompt = (
            "# 任务：结合平台风向优化创意，出『简纲预览』供作者采纳\n"
            "作者给的核心创意是【原始方向/素材】，不一定最贴合当前市场。请你以本预设内置的"
            "平台风向与爆款逻辑为参照，对它做**市场化优化**后再展开简纲：\n"
            "- 【保留核心，只做优化】：核心题材、时代背景、男女主人物一律保留，不得替换成另一个故事；"
            "只优化切入角度、开局钩子、爽点密度、卖点包装、人设反差等，让它更抓人、更符合平台偏好。\n"
            "- 在 optimization_note 里**如实说明你对原始创意做了哪些优化、为什么**（若几乎没改也要说明为何原创意已足够好）。\n"
            "- 只产出下面五块，不要生成世界规则、势力、金手指、终局、封面文案等其它设定。\n\n"
            "# 作者输入\n"
            f"* 核心创意（原始方向，可优化不可替换核心）：{self.human_idea}\n"
            f"* 全书目标：{self.main_story_goal or '（未指定）'}\n"
            f"* 预期总字数：{words_hint}\n"
            f"* 上一轮修改反馈：{self.review_feedback or '（无）'}\n\n"
            "# 输出五块\n"
            "1. synopsis（简纲）：260-290字，基于优化后的创意，含完整起承转合。\n"
            "2. character_cards（角色卡）：至少男女主，各含 name/role/persona_tag/background。\n"
            "3. highlights（看点）：约50字，提炼最强爽点。\n"
            "4. innovation_point（创新点）：≤100字，说明独特性与正能量立意。\n"
            "5. optimization_note（优化说明）：说明结合风向对原始创意做了哪些微调及理由。\n"
            "如给出了修改反馈，必须优先采纳，不要只换措辞。"
        )
        response = gemini_client(system_prompt, user_prompt, _PREVIEW_SCHEMA)
        return response
