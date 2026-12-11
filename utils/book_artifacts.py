from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


CHAPTER_FILE_RE = re.compile(r"^volume_(?P<volume>\d{3})_chapter_(?P<chapter>\d{3})\.md$")
LORE_FILE_RE = re.compile(r"^volume_(?P<volume>\d{3})_lore_record_ch(?P<chapter>\d{3})\.json$")
VOLUME_PLAN_FILE_RE = re.compile(r"^volume_(?P<volume>\d+)_plan\.json$")
PLOT_RANGE_FILE_RE = re.compile(r"^volume_(?P<volume>\d{3})_plot_arc_ch(?P<start>\d{3})_ch(?P<end>\d{3})\.json$")


def ensure_directory(path: str | Path) -> Path:
    directory = Path(path)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def load_json_file(path: str | Path, default: Any = None) -> Any:
    file_path = Path(path)
    if not file_path.exists():
        return {} if default is None else default
    with open(file_path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json_file(path: str | Path, data: Any) -> Path:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return file_path


def write_text_file(path: str | Path, content: str) -> Path:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(content)
    return file_path


def resolve_relative_path(root_dir: str | Path, relative_path: str) -> Path:
    root = Path(root_dir).resolve()
    candidate = (root / relative_path).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError(f"非法路径: {relative_path}")
    return candidate


def chapter_artifact_path(book_dir: str | Path, volume_num: int, chapter_num: int) -> Path:
    return Path(book_dir) / f"volume_{volume_num:03d}_chapter_{chapter_num:03d}.md"


def lore_artifact_path(book_dir: str | Path, volume_num: int, chapter_num: int) -> Path:
    return Path(book_dir) / f"volume_{volume_num:03d}_lore_record_ch{chapter_num:03d}.json"


def plot_arc_artifact_path(book_dir: str | Path, volume_num: int, start_chapter_num: int, end_chapter_num: int) -> Path:
    return Path(book_dir) / f"volume_{volume_num:03d}_plot_arc_ch{start_chapter_num:03d}_ch{end_chapter_num:03d}.json"


def parse_chapter_identity(path: str | Path) -> tuple[int, int] | None:
    name = Path(path).name
    match = CHAPTER_FILE_RE.match(name)
    if match:
        return int(match.group("volume")), int(match.group("chapter"))

    return None


def parse_lore_identity(path: str | Path) -> tuple[int, int] | None:
    name = Path(path).name
    match = LORE_FILE_RE.match(name)
    if match:
        return int(match.group("volume")), int(match.group("chapter"))

    return None


def parse_volume_plan_number(path: str | Path) -> int | None:
    match = VOLUME_PLAN_FILE_RE.match(Path(path).name)
    if not match:
        return None
    return int(match.group("volume"))


def parse_plot_range_identity(path: str | Path) -> tuple[int, int, int] | None:
    match = PLOT_RANGE_FILE_RE.match(Path(path).name)
    if not match:
        return None
    return int(match.group("volume")), int(match.group("start")), int(match.group("end"))


def list_book_dirs(output_dir: str | Path) -> list[Path]:
    directory = ensure_directory(output_dir)
    return sorted(
        [path for path in directory.iterdir() if path.is_dir() and path.name.startswith("book_")],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )


def list_chapter_files(book_dir: str | Path) -> list[Path]:
    directory = Path(book_dir)
    chapter_files = [path for path in directory.glob("*.md") if parse_chapter_identity(path)]
    return sorted(chapter_files, key=lambda path: parse_chapter_identity(path) or (0, 0))


def list_lore_files(book_dir: str | Path) -> list[Path]:
    directory = Path(book_dir)
    lore_files = [path for path in directory.glob("*.json") if parse_lore_identity(path)]
    return sorted(lore_files, key=lambda path: parse_lore_identity(path) or (0, 0))


def list_volume_plan_files(book_dir: str | Path) -> list[Path]:
    directory = Path(book_dir)
    volume_files = [path for path in directory.glob("volume_*_plan.json") if parse_volume_plan_number(path) is not None]
    return sorted(volume_files, key=lambda path: parse_volume_plan_number(path) or 0)


def list_plot_files(book_dir: str | Path) -> list[Path]:
    directory = Path(book_dir)
    range_files = [path for path in directory.glob("volume_*_plot_arc_ch*_ch*.json") if parse_plot_range_identity(path)]
    return sorted(range_files, key=lambda path: parse_plot_range_identity(path) or (0, 0, 0))


def list_artifact_paths(book_dir: str | Path) -> list[str]:
    directory = Path(book_dir)
    files = [path for path in directory.iterdir() if path.is_file() and not path.name.startswith(".")]
    return sorted(path.name for path in files)


def detect_book_title(book_dir: str | Path) -> str:
    world_setting = load_json_file(Path(book_dir) / "world_setting.json", {})
    if not isinstance(world_setting, dict):
        return Path(book_dir).name
    # 容错：番茄把书名放在顶层 commercial_packaging，default 放在 business_analysis
    cp = world_setting.get("commercial_packaging", {}) or {}
    business = world_setting.get("business_analysis", {}) or {}
    title = (cp.get("book_title") or business.get("book_title") or "").strip()
    return title or Path(book_dir).name


def infer_main_story_goal_from_world_setting(world_setting: dict[str, Any] | None) -> str:
    if not isinstance(world_setting, dict):
        return ""

    business = world_setting.get("business_analysis", {}) or {}
    explicit_goal = str(business.get("main_story_goal", "")).strip()
    if explicit_goal:
        return explicit_goal

    novel_setting = world_setting.get("novel_setting", {}) or {}
    ending = novel_setting.get("ending_blueprint", {}) or {}
    parts = [
        str(ending.get("protagonist_final_state", "")).strip().rstrip("。"),
        str(ending.get("relationship_final_state", "")).strip().rstrip("。"),
        str(ending.get("world_order_final_state", "")).strip().rstrip("。"),
    ]
    parts = [part for part in parts if part]
    if parts:
        return "；".join(parts)

    protagonist_role = str((novel_setting.get("factions_and_conflicts", {}) or {}).get("protagonist_role", "")).strip()
    return protagonist_role.rstrip("。")


def resolve_book_genre(world_setting: dict[str, Any] | None) -> str:
    """从 world_setting 读取书籍题材（供审稿人评估口味），缺失时中性兜底为「网文」。
    避免把所有书按写死的「玄幻/系统流」审稿，尤其是女频等其它赛道。"""
    if isinstance(world_setting, dict):
        business = world_setting.get("business_analysis", {}) or {}
        genre = str(business.get("selected_genre", "")).strip()
        if genre:
            return genre
    return "网文"


DEFAULT_CHAPTERS_PER_VOLUME = 20


def plan_book_scale(
    expected_total_words: int,
    chars_per_chapter: int,
    chapters_per_volume: int = DEFAULT_CHAPTERS_PER_VOLUME,
) -> dict[str, Any]:
    """按【预期总字数 / 每章字数 / 每卷章数】推算全书规模（纯代码，零 token）。

    返回 {total_chapters, volume_count, chapters_per_volume, per_volume_targets}，
    其中 per_volume_targets 是每卷目标章数列表（末卷取余数，至少 1 章）。
    供 arc_director 规划每卷时读取本卷 target_chapters，并写进 volume_plan，
    使 check_volume_complete 直接读结构化字段、不再靠正则猜。
    """
    import math

    cpc = int(chars_per_chapter) if chars_per_chapter else 3000
    if cpc <= 0:
        cpc = 3000
    cpv = int(chapters_per_volume) if chapters_per_volume else DEFAULT_CHAPTERS_PER_VOLUME
    if cpv <= 0:
        cpv = DEFAULT_CHAPTERS_PER_VOLUME
    words = max(int(expected_total_words or 0), 0)

    total_chapters = max(math.ceil(words / cpc), 1) if words else cpv
    volume_count = max(math.ceil(total_chapters / cpv), 1)

    per_volume_targets: list[int] = []
    remaining = total_chapters
    for _ in range(volume_count):
        take = min(cpv, remaining)
        per_volume_targets.append(max(take, 1))
        remaining -= take
    # 兜底：若因取整有零头未分配（一般不会），补到末卷
    if remaining > 0 and per_volume_targets:
        per_volume_targets[-1] += remaining

    return {
        "total_chapters": total_chapters,
        "volume_count": volume_count,
        "chapters_per_volume": cpv,
        "chars_per_chapter": cpc,
        "expected_total_words": words,
        "per_volume_targets": per_volume_targets,
    }


def volume_count_from_outline(world_setting: dict[str, Any] | None) -> int:
    """从 world_architect 产出的 outline.volumes 数量提取全书卷数。

    卷数由 world_architect 依据剧情/感情线自然大段落决定（1-6 卷）；每卷具体章数
    不在此步定死，而由 arc_director 规划该卷时按 roadmap 阶段自然算出。
    找不到有效卷列表时返回 0（调用方回退默认逻辑）。
    """
    if not isinstance(world_setting, dict):
        return 0
    ns = world_setting.get("novel_setting")
    outline = (ns or {}).get("outline") if isinstance(ns, dict) else None
    if not isinstance(outline, dict):
        outline = world_setting.get("outline") if isinstance(world_setting.get("outline"), dict) else {}
    volumes = outline.get("volumes") if isinstance(outline, dict) else None
    if not isinstance(volumes, list) or not volumes:
        return 0
    return len([v for v in volumes if isinstance(v, dict)])


def _outline_volumes(world_setting: dict[str, Any] | None) -> list[dict[str, Any]]:
    """定位 world_architect 输出里的 outline.volumes（番茄放顶层，default 在 novel_setting 下）。"""
    if not isinstance(world_setting, dict):
        return []
    ns = world_setting.get("novel_setting")
    outline = (ns or {}).get("outline") if isinstance(ns, dict) else None
    if not isinstance(outline, dict):
        outline = world_setting.get("outline") if isinstance(world_setting.get("outline"), dict) else {}
    volumes = outline.get("volumes") if isinstance(outline, dict) else None
    return [v for v in volumes if isinstance(v, dict)] if isinstance(volumes, list) else []


def volume_outline_for(world_setting: dict[str, Any] | None, volume_num: int) -> dict[str, Any]:
    """取第 volume_num 卷在总纲里已定的剧情条目（主线/小故事/感情线），供 arc_director 忠实展开。
    优先按 volume_no 匹配，回退按顺序取第 volume_num 个。找不到返回 {}。"""
    volumes = _outline_volumes(world_setting)
    if not volumes:
        return {}
    for v in volumes:
        try:
            if int(v.get("volume_no")) == int(volume_num):
                return v
        except (TypeError, ValueError):
            continue
    if 1 <= volume_num <= len(volumes):
        return volumes[volume_num - 1]
    return {}


def per_volume_targets_from_outline(
    world_setting: dict[str, Any] | None,
    total_chapters: int = 0,
) -> list[int]:
    """从 outline.volumes[].chapter_count 读各卷章数预算，并按比例归一化到 sum≈total_chapters。

    world_architect 按各卷剧情体量分配 chapter_count；这里做代码归一化确保各卷之和正好等于
    全书总章数（保证篇幅），并防止某卷畸多畸少的偏差被放大。total_chapters<=0 时不归一化、
    原样返回。任一卷缺 chapter_count 时返回 []（调用方回退）。"""
    volumes = _outline_volumes(world_setting)
    if not volumes:
        return []
    raw: list[int] = []
    for v in volumes:
        try:
            n = int(v.get("chapter_count"))
        except (TypeError, ValueError):
            return []
        if n <= 0:
            return []
        raw.append(n)

    total = int(total_chapters or 0)
    if total <= 0:
        return raw

    raw_sum = sum(raw)
    if raw_sum == total:
        return raw
    # 按比例缩放到 total，末卷吸收取整余数，保证 sum 精确等于 total
    scaled = [max(1, round(n * total / raw_sum)) for n in raw]
    diff = total - sum(scaled)
    if scaled:
        scaled[-1] = max(1, scaled[-1] + diff)
    return scaled


def chapter_display_name(path: str | Path) -> str:
    identity = parse_chapter_identity(path)
    if not identity:
        return Path(path).name
    volume_num, chapter_num = identity
    return f"第{volume_num}卷 · 第{chapter_num}章"
