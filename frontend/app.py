from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

project_root = Path(__file__).parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from config import GEMINI_API_KEY
from frontend.services import (
    create_book_with_initialization,
    create_book_and_world,
    finalize_book_setup,
    save_world_outline_edit,
    preview_book_concept,
    create_prompt_preset_copy,
    create_short_story_outline,
    delete_book,
    generate_chapter_with_outline,
    generate_short_story_chapter,
    get_book_health_report,
    get_chapter_outline_preview,
    get_volume_outline_preview,
    save_volume_outline,
    regenerate_volume_outline,
    list_volume_outlines,
    mark_volume_approved,
    all_volumes_approved,
    get_artifact_chapter_outline,
    save_artifact_chapter_outline,
    get_database_table,
    get_book_view,
    get_chapter_translation,
    translate_chapter,
    get_generation_state_history,
    get_llm_run_log_history,
    get_prompt_preset_detail,
    get_short_story_view_service,
    list_books,
    list_database_tables,
    list_prompt_preset_summaries,
    list_short_stories_service,
    matching_lore_for_chapter,
    read_artifact_text,
    regenerate_artifact,
    is_regeneratable_artifact,
    is_chapter_artifact,
    rewrite_chapter_fragment,
    run_book_action,
    save_artifact_text,
    save_chapter_outline_override,
    save_database_table,
    save_prompt_template_config,
    update_book_prompt_preset,
    update_prompt_preset_info,
)


st.set_page_config(page_title="Auto Novel X 控制台", layout="wide")
PROMPT_EDITOR_OPEN_KEY = "prompt-editor-open"


def main() -> None:
    st.title("Auto Novel X 创作控制台")
    if not GEMINI_API_KEY:
        st.warning("未检测到 GEMINI_API_KEY。当前可以浏览和编辑产物，但生成相关按钮会被禁用。")

    live_log_placeholder = st.empty()
    _render_prompt_editor_button()
    output_dir = st.sidebar.text_input("输出目录", value="output")

    # ── 顶层模式切换 ──────────────────────────────────────────────────────────
    mode_tabs = st.tabs(["📖 小说", "📝 短故事"])

    with mode_tabs[0]:
        _render_novel_mode(output_dir, live_log_placeholder)

    with mode_tabs[1]:
        _render_short_story_tab(output_dir, live_log_placeholder)


def _render_novel_mode(output_dir: str, live_log_placeholder) -> None:
    """原有小说模式——原样保留。"""
    prompt_presets = list_prompt_preset_summaries()
    books = list_books(output_dir)

    _render_create_book_form(output_dir, live_log_placeholder, prompt_presets)

    if not books:
        st.info("还没有检测到书籍目录。展开上方「➕ 新建书籍」创建一本新书。")
        _render_last_action()
        _maybe_render_prompt_editor_dialog(None, None, prompt_presets)
        return

    selected_book_path = _render_book_selector(books)
    if not selected_book_path:
        st.info("请选择一本书。")
        _render_last_action()
        _maybe_render_prompt_editor_dialog(None, None, prompt_presets)
        return

    book_view = get_book_view(selected_book_path)
    summary = book_view["summary"]

    _maybe_render_prompt_editor_dialog(selected_book_path, book_view, prompt_presets)

    st.subheader(summary["title"])
    if summary.get("tagline"):
        st.caption(summary["tagline"])
    if summary.get("label_line"):
        st.markdown(f"**{summary['label_line']}**")
    st.write(summary["logline"] or "暂无一句话简介。")
    if summary.get("blurb"):
        st.markdown(summary["blurb"])
    if summary.get("mini_theater"):
        with st.expander("小剧场"):
            st.markdown(summary["mini_theater"])

    _render_metrics(summary)
    _render_action_bar(
        selected_book_path,
        summary.get("main_story_goal", ""),
        summary.get("prompt_preset_id", "default"),
        live_log_placeholder,
    )
    _render_last_action()

    tabs = st.tabs(["总览", "生成控制", "章节阅读", "产物编辑", "数据库", "健康检查/日志", "Prompt 配置", "书籍操作"])
    with tabs[0]:
        _render_overview(book_view)
    with tabs[1]:
        _render_generation_tab(
            selected_book_path,
            summary.get("main_story_goal", ""),
            summary.get("prompt_preset_id", "default"),
            live_log_placeholder,
        )
    with tabs[2]:
        _render_chapter_reader(selected_book_path, book_view, live_log_placeholder)
    with tabs[3]:
        _render_artifact_editor(selected_book_path, book_view, live_log_placeholder)
    with tabs[4]:
        _render_database_tab(selected_book_path, book_view)
    with tabs[5]:
        _render_health_and_logs_tab(selected_book_path)
    with tabs[6]:
        _render_prompt_binding_tab(selected_book_path, book_view, prompt_presets)
    with tabs[7]:
        _render_book_operations_tab(selected_book_path, book_view)


def _render_create_book_form(output_dir: str, live_log_placeholder, prompt_presets: list[dict[str, Any]]) -> None:
    concept_key = "pending_book_concept"
    inputs_key = "pending_book_inputs"
    # 有待采纳的简纲/待审核的分卷时强制展开，否则审核区会藏在折叠的 expander 里
    expand_form = concept_key in st.session_state or "pending_world_review" in st.session_state
    with st.expander("➕ 新建书籍", expanded=expand_form):
        prompt_options = [preset["id"] for preset in prompt_presets]
        with st.form("create-book-form", clear_on_submit=False):
            human_idea = st.text_area("核心创意", height=140, placeholder="主角设定、题材组合、卖点……")
            main_story_goal = st.text_input("全书目标", placeholder="例如：成仙、复仇、建立宗门")
            expected_total_words = st.number_input(
                "预期总字数（必填）", min_value=30000, max_value=3000000, value=500000, step=10000,
                help="用于推算全书章数/卷数：章数 = 总字数 ÷ 每章最低字数",
            )
            chars_per_chapter = st.number_input(
                "每章最低字数（必填）", min_value=1000, max_value=10000,
                value=_default_chars_per_chapter(prompt_presets), step=100,
                help="每章目标/下限字数。番茄建议2800、晋江建议3300。系统据此算章数（总字数÷本值）并作为正文字数下限。",
            )
            trend_analysis = st.text_area("趋势分析 JSON（可选）", height=100)
            prompt_preset_id = st.selectbox(
                "Prompt 预设",
                options=prompt_options,
                index=_default_prompt_preset_index(prompt_options),
                format_func=lambda value: _prompt_preset_label(value, prompt_presets),
            )
            preview_submitted = st.form_submit_button("① 预览简纲", disabled=not GEMINI_API_KEY)

        if preview_submitted:
            if not human_idea.strip():
                st.warning("请填写核心创意。")
            elif not expected_total_words or int(expected_total_words) <= 0:
                st.warning("请填写预期总字数。")
            elif not chars_per_chapter or int(chars_per_chapter) <= 0:
                st.warning("请填写每章最低字数。")
            else:
                try:
                    result = _run_live_action(
                        live_log_placeholder,
                        heading="正在生成简纲预览...",
                        runner=lambda log_callback: preview_book_concept(
                            human_idea=human_idea,
                            main_story_goal=main_story_goal,
                            expected_total_words=int(expected_total_words),
                            prompt_preset_id=prompt_preset_id,
                            log_callback=log_callback,
                        ),
                    )
                except Exception as exc:
                    _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
                else:
                    if result.success and isinstance(result.payload, dict):
                        st.session_state[concept_key] = result.payload
                        st.session_state[inputs_key] = {
                            "human_idea": human_idea,
                            "main_story_goal": main_story_goal,
                            "expected_total_words": int(expected_total_words),
                            "chars_per_chapter": int(chars_per_chapter),
                            "trend_analysis": trend_analysis,
                            "prompt_preset_id": prompt_preset_id,
                        }
                    else:
                        _set_last_action_result(result)
                st.rerun()

        # ── 简纲预览 + 采纳/重来/放弃 ──────────────────────────────
        if concept_key in st.session_state:
            _render_book_concept_preview(output_dir, live_log_placeholder, concept_key, inputs_key)

        # ── 世界观+分卷剧情审核（采纳简纲后）：可编辑，确认后再建元素/第一卷 ──
        if "pending_world_review" in st.session_state:
            _render_world_review(live_log_placeholder)


def _render_book_concept_preview(output_dir: str, live_log_placeholder, concept_key: str, inputs_key: str) -> None:
    concept = st.session_state.get(concept_key) or {}
    inputs = st.session_state.get(inputs_key) or {}
    st.markdown("##### 简纲预览（采纳后再生成完整设定）")
    if concept.get("synopsis"):
        st.caption("**简纲**")
        st.write(concept["synopsis"])
    cards = concept.get("character_cards")
    if isinstance(cards, list) and cards:
        st.caption("**角色卡**")
        for c in cards:
            if isinstance(c, dict) and c.get("name"):
                st.markdown(f"- **{c.get('name')}**（{c.get('role','')}）：{c.get('persona_tag','')}"
                            + (f" — {c.get('background','')}" if c.get("background") else ""))
    if concept.get("highlights"):
        st.caption("**看点**")
        st.write(concept["highlights"])
    if concept.get("innovation_point"):
        st.caption("**创新点**")
        st.write(concept["innovation_point"])
    if concept.get("optimization_note"):
        st.info(f"**结合风向的优化说明**：{concept['optimization_note']}")

    st.markdown("—")
    if st.button("② 采纳并生成世界观+分卷", key="btn-adopt-concept", type="primary",
                 use_container_width=True, disabled=not GEMINI_API_KEY):
        try:
            result = _run_live_action(
                live_log_placeholder,
                heading="正在按简纲生成世界观与分卷剧情...",
                runner=lambda log_callback: create_book_and_world(
                    output_dir=output_dir,
                    human_idea=inputs.get("human_idea", ""),
                    main_story_goal=inputs.get("main_story_goal", ""),
                    expected_total_words=int(inputs.get("expected_total_words", 0)),
                    chars_per_chapter=int(inputs.get("chars_per_chapter", 0)),
                    trend_analysis_text=inputs.get("trend_analysis", ""),
                    prompt_preset_id=inputs.get("prompt_preset_id", ""),
                    adopted_concept=concept,
                    log_callback=log_callback,
                ),
            )
        except Exception as exc:
            _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
        else:
            if result.success and result.payload:
                st.session_state["pending_world_review"] = {
                    "book_dir": result.payload.get("book_dir"),
                    "prompt_preset_id": result.payload.get("prompt_preset_id", ""),
                    "world_setting": result.payload.get("world_setting", {}),
                }
                st.session_state.pop(concept_key, None)
                st.session_state.pop(inputs_key, None)
            else:
                _set_last_action_result(result)
        st.rerun()
    if st.button("重新预览简纲", key="btn-repreview-concept",
                 use_container_width=True, disabled=not GEMINI_API_KEY):
        _rerun_book_concept_preview(live_log_placeholder, concept_key, inputs_key)
    if st.button("放弃", key="btn-discard-concept", use_container_width=True):
        st.session_state.pop(concept_key, None)
        st.session_state.pop(inputs_key, None)
        st.rerun()


def _rerun_book_concept_preview(live_log_placeholder, concept_key: str, inputs_key: str) -> None:
    inputs = st.session_state.get(inputs_key) or {}
    try:
        result = _run_live_action(
            live_log_placeholder,
            heading="正在重新生成简纲预览...",
            runner=lambda log_callback: preview_book_concept(
                human_idea=inputs.get("human_idea", ""),
                main_story_goal=inputs.get("main_story_goal", ""),
                expected_total_words=int(inputs.get("expected_total_words", 0)),
                prompt_preset_id=inputs.get("prompt_preset_id", ""),
                log_callback=log_callback,
            ),
        )
    except Exception as exc:
        _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
    else:
        if result.success and isinstance(result.payload, dict):
            st.session_state[concept_key] = result.payload
        else:
            _set_last_action_result(result)
    st.rerun()


def _render_world_review(live_log_placeholder) -> None:
    """世界观+分卷剧情审核：展示书名/简介 + 逐卷剧情，可编辑整份 world_setting，
    保存即重算章数预算；确认后才生成元素+第一卷。"""
    review = st.session_state.get("pending_world_review") or {}
    book_dir = review.get("book_dir")
    preset = review.get("prompt_preset_id", "")
    ws = review.get("world_setting") or {}
    if not book_dir:
        return

    st.markdown("##### 世界观 + 分卷剧情审核（确认后再生成元素与第一卷）")
    cp = ws.get("commercial_packaging", {}) or {}
    ba = ws.get("business_analysis", {}) or {}
    title = cp.get("book_title") or ba.get("book_title") or ""
    alt_titles = cp.get("alt_titles") if isinstance(cp.get("alt_titles"), list) else []
    logline = cp.get("logline") or ba.get("logline") or ""
    synopsis = cp.get("synopsis") or ""
    if title:
        st.markdown(f"**书名（主）**：{title}")
    if alt_titles:
        alts = "　".join(f"{i+1}. {str(t)}" for i, t in enumerate(alt_titles) if str(t).strip())
        if alts:
            st.caption(f"备选书名：{alts}")
    if logline:
        st.caption(f"一句话简介：{logline}")
    if synopsis:
        st.caption(f"简纲：{synopsis}")

    outline = ws.get("outline") or (ws.get("novel_setting", {}) or {}).get("outline") or {}
    volumes = outline.get("volumes") if isinstance(outline, dict) else None
    if isinstance(volumes, list) and volumes:
        st.markdown(f"**分卷剧情（共 {len(volumes)} 卷）** — 可在下方 JSON 编辑后保存")
        for v in volumes:
            if not isinstance(v, dict):
                continue
            cc = v.get("chapter_count")
            with st.expander(f"第{v.get('volume_no','?')}卷 · {v.get('title','')}"
                             + (f"（约{cc}章）" if cc else ""), expanded=False):
                if v.get("summary"):
                    st.markdown(f"**主线**：{v['summary']}")
                if v.get("relationship_beat"):
                    st.markdown(f"**感情线**：{v['relationship_beat']}")
                for s in v.get("sub_stories", []) or []:
                    if isinstance(s, dict):
                        st.markdown(f"- {s.get('name','')}：{s.get('content','')}")

    edited = st.text_area(
        "编辑 world_setting（改分卷剧情/书名/简介，保存后重算章数预算）",
        value=json.dumps(ws, ensure_ascii=False, indent=2),
        height=420, key="world-review-edit",
    )

    if st.button("保存修改（写回并重算章数预算）", key="btn-save-world-review", use_container_width=True):
        try:
            result = save_world_outline_edit(book_dir, edited)
            if result.success and result.payload:
                st.session_state["pending_world_review"]["world_setting"] = result.payload.get("world_setting", ws)
                tgt = result.payload.get("per_volume_targets", [])
                _set_last_action(kind="success", message=f"已保存，章数预算重算为 {tgt}（共{sum(tgt) if tgt else 0}章）", logs="")
            else:
                _set_last_action_result(result)
        except Exception as exc:
            _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
        st.rerun()

    if st.button("③ 确认并生成元素+第一卷", key="btn-finalize-book", type="primary",
                 use_container_width=True, disabled=not GEMINI_API_KEY):
        try:
            result = _run_live_action(
                live_log_placeholder,
                heading="正在生成初始元素与第一卷粗纲...",
                runner=lambda log_callback: finalize_book_setup(
                    book_dir, edited_world_setting_json=edited,
                    prompt_preset_id=preset, log_callback=log_callback),
            )
        except Exception as exc:
            _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
        else:
            _set_last_action_result(result)
            if result.success:
                st.session_state["selected_book_path"] = book_dir
                st.session_state.pop("pending_world_review", None)
        st.rerun()

    if st.button("放弃这本书", key="btn-discard-world-review", use_container_width=True):
        st.session_state.pop("pending_world_review", None)
        st.rerun()


def _render_prompt_editor_button() -> None:
    if st.sidebar.button("Prompt 编辑", use_container_width=True, type="secondary"):
        st.session_state[PROMPT_EDITOR_OPEN_KEY] = True
    st.sidebar.markdown("---")


def _maybe_render_prompt_editor_dialog(book_path: str | None, book_view: dict | None, prompt_presets: list[dict[str, Any]]) -> None:
    if not st.session_state.get(PROMPT_EDITOR_OPEN_KEY):
        return
    st.session_state[PROMPT_EDITOR_OPEN_KEY] = False
    _render_prompt_editor_dialog(book_path, book_view, prompt_presets)


@st.dialog("Prompt 编辑", width="large")
def _render_prompt_editor_dialog(book_path: str | None, book_view: dict | None, prompt_presets: list[dict[str, Any]]) -> None:
    _render_prompt_editor(book_path, book_view, prompt_presets)
    if st.button("关闭", key="prompt-editor-close", use_container_width=True):
        st.rerun()


def _render_copy_all_widget(full_text: str) -> None:
    """用 HTML+JS 渲染一键复制组件，navigator.clipboard 无长度限制，可完整复制长文。"""
    import json as _json
    encoded = _json.dumps(full_text).replace("</", "<\\/")  # 安全嵌入 JS 字符串，防 </script> 截断
    n = len(full_text)
    html = (
        '<div style="font-family:-apple-system,sans-serif;">'
        '<button id="copyBtn" style="background:#ff4b4b;color:#fff;border:none;'
        'border-radius:6px;padding:8px 20px;font-size:14px;cursor:pointer;font-weight:600;">'
        f'📋 复制全文（{n} 字）</button>'
        '<span id="copyStatus" style="margin-left:12px;color:#09ab3b;font-size:13px;"></span>'
        '<script>'
        f'const fullText = {encoded};'
        'document.getElementById("copyBtn").addEventListener("click", async () => {'
        'const s = document.getElementById("copyStatus");'
        'try { await navigator.clipboard.writeText(fullText); s.textContent = "✅ 已复制到剪贴板"; }'
        'catch (e) {'
        'const ta = document.createElement("textarea"); ta.value = fullText;'
        'document.body.appendChild(ta); ta.select(); document.execCommand("copy");'
        'document.body.removeChild(ta); s.textContent = "✅ 已复制（兼容模式）"; }'
        '});'
        '</script>'
        '</div>'
    )
    components.html(html, height=50)


def _render_short_story_tab(output_dir: str, live_log_placeholder) -> None:
    """短故事模式：新建大纲 → 分步确认 → 逐章生成。"""
    st.markdown("### 📝 短故事")
    stories = list_short_stories_service(output_dir)

    # ── 新建短故事 ────────────────────────────────────────────────────────────
    with st.expander("🆕 新建短故事", expanded=not stories):
        track_options = {
            "国内-文艺": "国内-文艺 — IP回响/深度共鸣（30k-50k字）",
            "国内-爆款": "国内-爆款 — 高流量/千字万金（6k-80k字）",
            "海外": "海外 — 出海短故事/西方设定（约50k字，第一人称）",
        }
        track = st.radio("创作轨道", list(track_options.keys()),
                         format_func=lambda k: track_options[k],
                         key="ss-track", horizontal=True)
        track_char = track
        _ph = {
            "国内-文艺": "例如：小城殡仪馆化妆师，为每位逝者还原生前最想被记住的模样",
            "国内-爆款": "例如：现代女企业家穿越明朝，用商业思维降维打击权贵",
            "海外": "例如：狼人女主发现五年伴侣纽带是骗局，月神仪式纪念日撞破背叛",
        }
        target_words = st.number_input("预期总字数", min_value=6000, max_value=80000, value=20000, step=1000, key="ss-words")
        inspiration = st.text_area("初始灵感/关键词", height=100, key="ss-inspiration",
                                   placeholder=_ph.get(track, ""))
        outline_log = st.empty()
        if st.button("生成大纲", key="ss-gen-outline", disabled=not GEMINI_API_KEY or not inspiration.strip()):
            try:
                result = _run_live_action(
                    outline_log, heading="正在生成大纲...",
                    runner=lambda lc: create_short_story_outline(
                        output_dir, track_char, int(target_words), inspiration, log_callback=lc))
            except Exception as exc:
                _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
            else:
                _set_last_action_result(result)
            st.rerun()

    _render_last_action()

    if not stories:
        return

    # ── 选择已有短故事 ─────────────────────────────────────────────────────────
    st.markdown("---")
    story_opts = {s["path"]: f"《{s['title']}》 轨道{s['track']} {s['completed_chapters']}/{s['total_chapters']}章" for s in stories}
    selected_path = st.selectbox("选择短故事", options=list(story_opts.keys()),
                                 format_func=lambda p: story_opts[p], key="ss-selector")
    if not selected_path:
        return

    view = get_short_story_view_service(selected_path)
    meta = view["meta"]
    outline = view["outline"]

    col1, col2, col3 = st.columns(3)
    col1.metric("轨道", meta.get("track", "未知"))
    col2.metric("进度", f"{meta.get('completed_chapters',0)} / {meta.get('total_chapters',0)} 章")
    col3.metric("目标字数", f"{meta.get('target_words',0):,}")

    if outline.get("logline"):
        st.caption(f"**一句话简介**：{outline['logline']}")
    if outline.get("market_validation"):
        st.caption(f"**市场校验**：{outline['market_validation']}")

    # ── 大纲预览 + 生成下一章 ──────────────────────────────────────────────────
    tabs = st.tabs(["📋 大纲", "📖 阅读", "⭐ 质检报告"])

    with tabs[0]:
        chapters_data = outline.get("chapters", [])
        for ch in chapters_data:
            n = ch.get("chapter_num", "?")
            done = n <= meta.get("completed_chapters", 0)
            icon = "✅" if done else "⬜"
            with st.expander(f"{icon} 第{n}章《{ch.get('title', '')}》 ~{ch.get('estimated_words',0)}字", expanded=False):
                st.write(ch.get("outline", ""))
                st.caption(f"🎯 {ch.get('hook', '')}")

        next_ch = meta.get("completed_chapters", 0) + 1
        if next_ch <= meta.get("total_chapters", 0):
            ch_log = st.empty()
            if st.button(f"▶ 生成第{next_ch}章", key=f"ss-gen-ch-{selected_path}",
                         disabled=not GEMINI_API_KEY, type="primary"):
                try:
                    result = _run_live_action(
                        ch_log, heading=f"正在生成第{next_ch}章...",
                        runner=lambda lc: generate_short_story_chapter(selected_path, next_ch, log_callback=lc))
                except Exception as exc:
                    _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
                else:
                    _set_last_action_result(result)
                st.rerun()
        else:
            st.success("🎉 全部章节已生成完毕！")

    with tabs[1]:
        chapter_files = view.get("chapters", [])
        if not chapter_files:
            st.info("还没有生成任何章节。")
        else:
            # 一键复制所有章节：用 HTML+JS 组件，navigator.clipboard 无长度限制
            if st.button("📋 一键复制所有章节", key=f"ss-copy-all-{selected_path}"):
                st.session_state[f"ss-show-all-{selected_path}"] = not st.session_state.get(f"ss-show-all-{selected_path}", False)
            if st.session_state.get(f"ss-show-all-{selected_path}", False):
                parts = []
                for c in chapter_files:
                    text = Path(c["path"]).read_text(encoding="utf-8").strip()
                    parts.append(text)
                full_text = "\n\n".join(parts)
                total_words = sum(1 for ch in full_text if ch.strip())
                st.caption(f"共 {len(chapter_files)} 章，约 {total_words:,} 字。")
                _render_copy_all_widget(full_text)
                st.divider()

            sel_ch = st.selectbox("选择章节", [c["name"] for c in chapter_files], key=f"ss-read-{selected_path}")
            if sel_ch:
                ch_path = next(c["path"] for c in chapter_files if c["name"] == sel_ch)
                st.markdown(Path(ch_path).read_text(encoding="utf-8"))

    with tabs[2]:
        review_files = view.get("reviews", [])
        if not review_files:
            st.info("还没有质检报告。")
        else:
            sel_rv = st.selectbox("选择质检报告", [r["name"] for r in review_files], key=f"ss-review-{selected_path}")
            if sel_rv:
                rv_path = next(r["path"] for r in review_files if r["name"] == sel_rv)
                import json as _json
                rv = _json.loads(Path(rv_path).read_text(encoding="utf-8"))
                passed = rv.get("pass_gate", False)
                st.markdown(f"**质检结果**：{'✅ 通过' if passed else '❌ 未通过'}")
                scores = rv.get("metrics_scores", {})
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("节奏紧凑", scores.get("pacing", "-"))
                c2.metric("剧情跌宕", scores.get("plot_twists", "-"))
                c3.metric("情感张力", scores.get("emotional_tension", "-"))
                c4.metric("沉浸感", scores.get("immersion", "-"))
                cp = rv.get("commercial_potential", {})
                st.caption(f"改编方向：{cp.get('best_adaptation_format','-')} | 激励活动：{cp.get('target_incentive_plan','-')}")
                if not passed and rv.get("feedback_for_rewrite"):
                    st.warning(rv["feedback_for_rewrite"])

    # ── Prompt 配置 ────────────────────────────────────────────────────────────
    _render_short_story_prompt_editor()


def _render_short_story_prompt_editor() -> None:
    PROMPT_DIR = Path(__file__).parent.parent / "prompt_presets" / "short_story"
    AGENTS = [
        ("outline_concept_prompt", "📋 选题大纲策划"),
        ("content_generation_prompt", "✍️ 正文创作"),
        ("review_alignment_prompt", "⭐ 合规评估"),
    ]
    with st.expander("⚙️ 短故事 Prompt 配置", expanded=False):
        for fname, label in AGENTS:
            fpath = PROMPT_DIR / f"{fname}.json"
            data = json.loads(fpath.read_text(encoding="utf-8"))
            st.markdown(f"**{label}**")
            with st.form(key=f"ss-prompt-{fname}"):
                new_sys = st.text_area("system_prompt", value=data.get("system_prompt", ""), height=200, key=f"{fname}-sys")
                new_usr = st.text_area("user_prompt", value=data.get("user_prompt", ""), height=150, key=f"{fname}-usr")
                if st.form_submit_button("保存"):
                    data["system_prompt"] = new_sys
                    data["user_prompt"] = new_usr
                    fpath.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    st.success(f"{label} 已保存")
            st.divider()


def _render_book_selector(books) -> str | None:
    book_map = {summary.path: summary for summary in books}
    selected = st.sidebar.selectbox(
        "选择书籍",
        options=list(book_map.keys()),
        index=_default_book_index(list(book_map.keys())),
        format_func=lambda path: f"{book_map[path].title} ({book_map[path].chapter_count} 章)",
    )
    # 切换书籍时清空目标输入的 session_state，避免复用上一本的全书目标
    prev = st.session_state.get("selected_book_path")
    if prev != selected:
        for key in ("tab-main-story-goal", "sidebar-main-story-goal"):
            st.session_state.pop(key, None)
    st.session_state["selected_book_path"] = selected
    return selected


def _render_metrics(summary: dict) -> None:
    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("章节数", summary["chapter_count"])
    col2.metric("卷数", summary["volume_count"])
    col3.metric("产物数", summary["artifact_count"])
    col4.metric("最近更新", summary["updated_at"])
    col5.metric("Prompt 预设", summary.get("prompt_preset_name", "默认"))


def _render_action_bar(book_path: str, default_goal: str, prompt_preset_id: str, live_log_placeholder) -> None:
    st.sidebar.markdown("---")
    st.sidebar.markdown("### 快速控制")
    goal = st.sidebar.text_input("生成时使用的全书目标", value=default_goal, key=f"sidebar-main-story-goal-{hash(book_path)}")
    st.sidebar.caption(f"当前 Prompt 预设：{prompt_preset_id}")

    col1, col2 = st.sidebar.columns(2)
    _gate_ok = all_volumes_approved(book_path)
    if col1.button("生成下一章", use_container_width=True, disabled=not GEMINI_API_KEY or not _gate_ok):
        _run_action(book_path, "generate_chapter", goal, prompt_preset_id, live_log_placeholder)
    if col2.button("开始新卷", use_container_width=True, disabled=not GEMINI_API_KEY):
        _run_action(book_path, "start_new_volume", goal, prompt_preset_id, live_log_placeholder)


def _render_volume_outline_review(book_path: str, prompt_preset_id: str, live_log_placeholder) -> None:
    """全书逐卷粗纲审核：每卷可生成/编辑/重生成/标记通过；全书通过后才解锁细纲。"""
    edit_key = f"vol_outline_edit::{hash(book_path)}"  # 记录哪一卷正在编辑
    overview = list_volume_outlines(book_path)
    total = overview["total_volumes"]
    approved_n = overview["approved_count"]
    all_ok = overview["all_approved"]

    header = f"📋 全书粗纲审核（{approved_n}/{total} 卷已通过）"
    with st.expander(header, expanded=not all_ok):
        if all_ok:
            st.success(f"✅ 全书 {total} 卷粗纲已全部审核通过，可以开始生成章节细纲。")
        else:
            st.warning(f"⚠️ 全书 {total} 卷粗纲需逐卷生成并审核通过；当前 {approved_n}/{total}。全部通过后才能生成章节。")

        for v in overview["volumes"]:
            vnum = v["volume_num"]
            gen = v["generated"]
            appr = v["approved"]
            stats = v["stats"]
            badge = "✅已通过" if (appr and gen) else ("🟡待审核" if gen else "⚪未生成")
            title = v.get("title") or ""
            with st.expander(f"第{vnum}卷 · {title}  —  {badge}", expanded=False):
                if gen:
                    cc, tc, est = stats.get("conflict_count", 0), stats.get("target_chapters", 0), stats.get("est_chapters_total", 0)
                    line = f"{cc} 个冲突点（预计承载 {est} 章）／ 目标 {tc} 章"
                    (st.success if stats.get("supports") else st.warning)(
                        (f"✅ {line} — 支撑得起" if stats.get("supports") else f"⚠️ {line} — 冲突偏稀，建议多拆冲突或降低目标章数"))
                    # 冲突骨架速览
                    for si, stage in enumerate(v["plan"].get("roadmap", []) or [], 1):
                        if not isinstance(stage, dict):
                            continue
                        confs = stage.get("conflicts", []) or []
                        st.markdown(f"**阶段{si}：{stage.get('stage','')}**（{len(confs)} 冲突）")
                        for c in confs:
                            if isinstance(c, dict):
                                st.markdown(f"- [{c.get('type','')}·{c.get('est_chapters','?')}章] {c.get('event','')}")

                # 操作按钮
                b1, b2 = st.columns(2)
                gen_label = "重新生成本卷粗纲" if gen else "生成本卷粗纲"
                if b1.button(gen_label, key=f"gen-vol-{vnum}", use_container_width=True, disabled=not GEMINI_API_KEY):
                    try:
                        _run_live_action(
                            live_log_placeholder, heading=f"正在生成第{vnum}卷粗纲...",
                            runner=lambda lc, _v=vnum: regenerate_volume_outline(book_path, volume_num=_v, prompt_preset_id=prompt_preset_id, log_callback=lc),
                        )
                    except Exception as exc:
                        _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
                    st.rerun()
                if gen:
                    if appr:
                        if b2.button("撤销审核通过", key=f"unappr-vol-{vnum}", use_container_width=True):
                            mark_volume_approved(book_path, vnum, approved=False)
                            st.rerun()
                    else:
                        if b2.button("✅ 标记本卷审核通过", key=f"appr-vol-{vnum}", type="primary", use_container_width=True):
                            mark_volume_approved(book_path, vnum, approved=True)
                            st.rerun()

                    # 编辑（展开/收起）
                    if st.button("编辑本卷粗纲", key=f"edit-vol-{vnum}", use_container_width=True):
                        st.session_state[edit_key] = vnum
                        st.rerun()
                    if st.session_state.get(edit_key) == vnum:
                        edited = st.text_area("编辑本卷粗纲（JSON，保存后需重新审核）",
                                              value=v.get("plan_json", ""), height=340, key=f"vol-edit-area-{vnum}")
                        if st.button("保存粗纲修改", key=f"save-vol-{vnum}", type="primary", use_container_width=True):
                            try:
                                result = save_volume_outline(book_path, vnum, edited)
                                _set_last_action(kind="success" if result.success else "error",
                                                 message=result.message, logs=result.logs)
                                if result.success:
                                    st.session_state.pop(edit_key, None)
                            except Exception as exc:
                                _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
                            st.rerun()


def _render_generation_tab(book_path: str, default_goal: str, prompt_preset_id: str, live_log_placeholder) -> None:
    st.markdown("### 生成控制")
    st.caption(f"当前书籍将使用 Prompt 预设：{prompt_preset_id}")

    goal = st.text_input("全书目标", value=default_goal, key=f"tab-main-story-goal-{hash(book_path)}")

    # ── 本卷粗纲审核（判断粗纲能否支撑本卷章数，可改/重出后再生成章节）──────────
    _render_volume_outline_review(book_path, prompt_preset_id, live_log_placeholder)

    # 硬闸口：全书粗纲未全部审核通过前，禁用一切章节生成
    gate_ok = all_volumes_approved(book_path)
    gen_disabled = not GEMINI_API_KEY or not gate_ok
    if not gate_ok:
        st.warning("🔒 章节生成已锁定。需满足两个前提：①全书粗纲逐卷生成并标记通过；②已点「③ 确认并生成元素+第一卷」建好初始角色/地点（否则细纲会用错误的占位ID）。")

    # ── 两步生成：先预览细纲，确认后再生成正文 ──────────────────────────────
    st.markdown("#### 生成下一章（推荐：先预览细纲）")
    pending_key = "pending_chapter_outline"

    col_preview, col_confirm, col_skip = st.columns(3)
    if col_preview.button("① 预览细纲", key="btn-preview-outline",
                          use_container_width=True, disabled=gen_disabled):
        try:
            result = _run_live_action(
                live_log_placeholder,
                heading="正在生成细化大纲...",
                runner=lambda log_callback: get_chapter_outline_preview(
                    book_path, prompt_preset_id=prompt_preset_id
                ),
            )
            if result.success and result.payload and result.payload.get("outline_text"):
                outline = str(result.payload["outline_text"]).strip()
                if len(outline) > 0 and len(outline) < 50000:  # 防止超大文本卡死前端
                    st.session_state[pending_key] = outline
                else:
                    _set_last_action(kind="error", message=f"细纲异常：长度 {len(outline)}，超出合理范围", logs=result.logs)
            else:
                _set_last_action(kind="error", message=result.message, logs=result.logs)
        except Exception as e:
            _set_last_action(kind="error", message=f"预览细纲时发生错误：{type(e).__name__}: {str(e)[:200]}", logs=[])
            import traceback
            traceback.print_exc()
        st.rerun()

    if col_skip.button("直接生成（不预览细纲）", key="tab-generate-chapter",
                       use_container_width=True, disabled=gen_disabled):
        st.session_state.pop(pending_key, None)
        _run_action(book_path, "generate_chapter", goal, prompt_preset_id, live_log_placeholder)

    # 细纲预览 / 编辑区
    if pending_key in st.session_state:
        st.markdown("##### 细化大纲（可直接编辑后确认）")
        try:
            outline_value = str(st.session_state.get(pending_key, ""))
            if not outline_value or len(outline_value) > 100000:
                st.error(f"细纲数据异常（长度 {len(outline_value)}），已清空")
                st.session_state.pop(pending_key, None)
                st.rerun()
        except Exception as e:
            st.error(f"加载细纲失败：{e}")
            st.session_state.pop(pending_key, None)
            st.rerun()

        edited = st.text_area(
            "编辑细化大纲",
            value=outline_value,
            height=420,
            key="outline-edit-area",
            label_visibility="collapsed",
        )
        c1, c2 = st.columns(2)
        if c1.button("② 确认，按此大纲生成正文", key="btn-confirm-outline",
                     use_container_width=True, disabled=gen_disabled, type="primary"):
            try:
                result = _run_live_action(
                    live_log_placeholder,
                    heading="正在按细化大纲生成正文...",
                    runner=lambda log_callback: generate_chapter_with_outline(
                        book_path,
                        outline_text=edited,
                        main_story_goal=goal,
                        prompt_preset_id=prompt_preset_id,
                        log_callback=log_callback,
                    ),
                )
            except Exception as exc:
                _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
            else:
                _set_last_action_result(result)
            st.session_state.pop(pending_key, None)
            st.rerun()
        if c2.button("保存细纲修改", key="btn-save-outline", use_container_width=True):
            try:
                save_result = save_chapter_outline_override(book_path, edited)
                _set_last_action(kind="success" if save_result.success else "error",
                                 message=save_result.message, logs=save_result.logs)
            except Exception as exc:
                _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
            st.rerun()
        if st.button("放弃细纲", key="btn-discard-outline"):
            st.session_state.pop(pending_key, None)
            st.rerun()

    # ── 开始新卷 / 手动连续生成（保留原有功能）──────────────────────────────
    st.markdown("---")
    col_newvol, _ = st.columns(2)
    if col_newvol.button("开始新卷", key="tab-start-new-volume",
                         use_container_width=True, disabled=not GEMINI_API_KEY):
        _run_action(book_path, "start_new_volume", goal, prompt_preset_id, live_log_placeholder)

    st.markdown("#### 手动连续生成")
    st.caption("适合想一次推进少量章节时使用。数量限制为 2-5 章，系统会逐章沿用现有工作流。")
    batch_col1, batch_col2 = st.columns([1, 2])
    chapter_count = batch_col1.number_input(
        "连续生成章数", min_value=2, max_value=5, value=2, step=1, key="tab-generate-chapter-count",
    )
    if batch_col2.button("按数量连续生成", key="tab-generate-chapters",
                         use_container_width=True, disabled=gen_disabled):
        _run_action(
            book_path, "generate_chapters", goal, prompt_preset_id, live_log_placeholder,
            chapter_count=int(chapter_count),
        )


def _render_overview(book_view: dict) -> None:
    world_setting = book_view["world_setting"]
    novel_setting = world_setting.get("novel_setting", {}) if isinstance(world_setting, dict) else {}
    # 容错：书名/文案在番茄放顶层 commercial_packaging，default 放 business_analysis
    business = world_setting.get("business_analysis", {}) if isinstance(world_setting, dict) else {}
    cp = world_setting.get("commercial_packaging", {}) if isinstance(world_setting, dict) else {}
    copy = {**business, **{k: v for k, v in cp.items() if v}}
    # outline 在番茄是顶层，default 在 novel_setting 下
    outline = (world_setting.get("outline") or novel_setting.get("outline") or {}) if isinstance(world_setting, dict) else {}
    romance = novel_setting.get("romance_blueprint", {}) or {}
    db_state = book_view["db_state"]

    left, right = st.columns([1.2, 1])
    with left:
        st.markdown("#### 世界观与商业定位")
        st.json(
            {
                "book_title": copy.get("book_title", ""),
                "selected_genre": copy.get("selected_genre", "") or copy.get("target_shell", ""),
                "tagline": copy.get("tagline", ""),
                "logline": copy.get("logline", ""),
                "synopsis": copy.get("synopsis", ""),
                "blurb": copy.get("blurb", ""),
                "unique_selling_point": copy.get("unique_selling_point", ""),
                "prompt_preset": book_view.get("prompt_preset", {}),
                "golden_finger": novel_setting.get("golden_finger", {}),
                "ending_blueprint": novel_setting.get("ending_blueprint", {}),
            }
        )
    with right:
        protagonist = db_state.get("protagonist", {})
        st.markdown("#### 当前主角状态")
        st.json(protagonist or {"message": "数据库中暂无主角数据"})

    # ── 分卷剧情与感情线 ──────────────────────────────────────────────
    volumes = outline.get("volumes") if isinstance(outline, dict) else None
    if isinstance(volumes, list) and volumes:
        st.markdown(f"#### 分卷剧情（共 {len(volumes)} 卷）")
        for v in volumes:
            if not isinstance(v, dict):
                continue
            with st.expander(f"第{v.get('volume_no','?')}卷 · {v.get('title','')}", expanded=False):
                if v.get("summary"):
                    st.markdown(f"**主线**：{v['summary']}")
                if v.get("relationship_beat") or v.get("relationship"):
                    st.markdown(f"**感情线**：{v.get('relationship_beat') or v.get('relationship')}")
                if v.get("escalation"):
                    st.caption(f"升级感：{v['escalation']}")
                for s in v.get("sub_stories", []) or []:
                    if isinstance(s, dict):
                        st.markdown(f"- **{s.get('name','')}**：{s.get('content','')}")

    if romance:
        with st.expander("全书感情线蓝图（romance_blueprint）", expanded=False):
            st.json(romance)

    st.markdown("#### 产物目录")
    for category, items in book_view["artifact_catalog"].items():
        if not items:
            continue
        with st.expander(f"{category} ({len(items)})", expanded=category in {"核心设定", "章节正文"}):
            for item in items:
                st.code(item, language="text")


def _render_chapter_reader(book_path: str, book_view: dict, live_log_placeholder) -> None:
    chapter_options = book_view["chapter_options"]
    if not chapter_options:
        st.info("当前还没有章节。")
        return

    option_map = {item["path"]: item["label"] for item in chapter_options}
    selected_chapter = st.selectbox(
        "选择章节",
        options=list(option_map.keys()),
        format_func=lambda value: option_map[value],
        key="chapter-reader-select",
    )
    chapter_content = read_artifact_text(book_path, selected_chapter)
    related_lore = matching_lore_for_chapter(book_path, selected_chapter)
    chapter_word_count = _chapter_character_count(chapter_content)

    view_mode = st.radio(
        "阅读语言",
        options=["原文", "译文"],
        horizontal=True,
        key="chapter-reader-view-mode",
        label_visibility="collapsed",
    )

    left, right = st.columns([1.3, 1])
    with left:
        if view_mode == "译文":
            _render_chapter_translation_view(book_path, selected_chapter, live_log_placeholder)
        else:
            st.markdown(f"#### 阅读视图 <span style='font-size:0.9rem;font-weight:400;color:#6b7280;'>（约 {chapter_word_count} 字）</span>", unsafe_allow_html=True)
            st.markdown(chapter_content)
    with right:
        if related_lore:
            st.markdown("#### 对应档案")
            lore_content = read_artifact_text(book_path, related_lore)
            try:
                lore = json.loads(lore_content)
                if lore.get("summary_text"):
                    st.caption("**本章摘要**")
                    st.write(lore["summary_text"])
                if lore.get("semantic_tags"):
                    st.caption("**标签**：" + " · ".join(lore["semantic_tags"]))
                if lore.get("character_status_changes"):
                    st.caption("**人物状态变化**")
                    for line in lore["character_status_changes"]:
                        st.write(f"- {line}")
                opened = (lore.get("plot_threads") or {}).get("opened", [])
                if opened:
                    st.caption("**新开线索**")
                    for t in opened:
                        st.write(f"- {t.get('description', '')}")
                with st.expander("完整档案 JSON", expanded=False):
                    st.json(lore)
            except json.JSONDecodeError:
                st.code(lore_content, language="json")
        with st.expander("原始 Markdown（复制用）", expanded=False):
            st.code(chapter_content, language="markdown")
        _render_fragment_rewrite(book_path, selected_chapter, str(book_view.get("summary", {}).get("prompt_preset_id", "default")))


_TRANS_LANG_LABELS = {"zh": "中文", "en": "英文"}


def _render_chapter_translation_view(book_path: str, selected_chapter: str, live_log_placeholder) -> None:
    """译文视图：默认原文，切到此处时若无译文则自动翻译；提供刷新与过时提示。"""
    st.markdown("#### 译文视图")
    if not GEMINI_API_KEY:
        st.warning("未检测到 GEMINI_API_KEY，无法翻译。")
        return

    refresh = st.button(
        "🔄 刷新翻译",
        key=f"trans-refresh-{selected_chapter}",
        help="强制按最新原文重新翻译并覆盖译文",
    )
    log_area = st.empty()
    state = get_chapter_translation(book_path, selected_chapter)

    if refresh:
        result = _run_live_action(
            log_area, heading="正在刷新翻译...",
            runner=lambda lc: translate_chapter(book_path, selected_chapter, force=True, log_callback=lc),
        )
        if not result.success:
            st.error("翻译失败，请查看上方日志。")
            return
        state = get_chapter_translation(book_path, selected_chapter)
    elif not state["exists"]:
        result = _run_live_action(
            log_area, heading="正在翻译章节...",
            runner=lambda lc: translate_chapter(book_path, selected_chapter, log_callback=lc),
        )
        if not result.success:
            st.error("翻译失败，请查看上方日志或点击「🔄 刷新翻译」重试。")
            return
        state = get_chapter_translation(book_path, selected_chapter)

    if not state["exists"]:
        st.info("暂无译文。")
        return

    if state["stale"]:
        st.warning("⚠ 原文已变动，此译文可能过时。点「🔄 刷新翻译」按最新原文重新生成。")

    src, tgt = state.get("source_lang", ""), state.get("target_lang", "")
    caption = "译文"
    if src and tgt:
        caption += f"（{_TRANS_LANG_LABELS.get(src, src)} → {_TRANS_LANG_LABELS.get(tgt, tgt)}）"
    if state.get("translated_at"):
        caption += f" · {state['translated_at']}"
    st.caption(caption)
    st.markdown(state["body"])


def _render_fragment_rewrite(book_path: str, selected_chapter: str, prompt_preset_id: str) -> None:
    with st.expander("✏️ 局部重写（选中片段 + 修改意见）", expanded=False):
        st.caption("从正文中复制不满意的段落，粘贴到下方，填写修改意见后点击局部重写。")
        fragment = st.text_area("需要修改的片段（从正文完整复制）", height=160, key=f"frag-{selected_chapter}")
        instruction = st.text_input("修改意见", placeholder="例如：男主反应太速食，改为控制欲波动而非直给", key=f"instr-{selected_chapter}")
        log_area = st.empty()
        if st.button("局部重写", key=f"frag-rewrite-{selected_chapter}", disabled=not GEMINI_API_KEY or not fragment.strip()):
            if not instruction.strip():
                st.warning("请填写修改意见。")
            else:
                try:
                    result = _run_live_action(
                        log_area, heading="局部重写中...",
                        runner=lambda lc: rewrite_chapter_fragment(
                            book_path, selected_chapter, fragment, instruction,
                            prompt_preset_id=prompt_preset_id,
                            log_callback=lc,
                        ),
                    )
                except Exception as exc:
                    _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
                else:
                    _set_last_action_result(result)
                st.rerun()


def _chapter_character_count(chapter_content: str) -> int:
    content_lines = chapter_content.splitlines()
    if content_lines and content_lines[0].lstrip().startswith("#"):
        content_lines = content_lines[1:]
    content = "".join(content_lines)
    return sum(1 for char in content if not char.isspace())


def _render_chapter_outline_editor(book_path: str, selected_artifact: str) -> None:
    """章节产物细纲编辑区：加载→修改→保存，重生成正文时按最新细纲创作。"""
    state_key = f"artifact_outline::{selected_artifact}"
    loaded_flag = f"artifact_outline_loaded::{selected_artifact}"

    with st.expander("📝 章节细纲（重生成前可修改，保存后按最新细纲重写正文）", expanded=False):
        if st.button("加载当前细纲", key=f"load-outline-{selected_artifact}",
                     use_container_width=True):
            try:
                result = get_artifact_chapter_outline(book_path, selected_artifact)
                if result.success and result.payload:
                    st.session_state[state_key] = str(result.payload.get("outline_text", ""))
                    st.session_state[loaded_flag] = True
                    if result.payload.get("has_override"):
                        st.session_state[f"{loaded_flag}::src"] = "已保存的作者审定版"
                    else:
                        st.session_state[f"{loaded_flag}::src"] = "细纲缓存模板（尚未人工修改）"
                else:
                    _set_last_action(kind="error", message=result.message, logs=result.logs)
            except Exception as exc:
                _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
            st.rerun()

        if st.session_state.get(loaded_flag):
            src = st.session_state.get(f"{loaded_flag}::src", "")
            if src:
                st.caption(f"来源：{src}")
            edited = st.text_area(
                "编辑细化大纲",
                value=str(st.session_state.get(state_key, "")),
                height=420,
                key=f"outline-edit-{selected_artifact}",
                label_visibility="collapsed",
            )
            if st.button("保存细纲修改", key=f"save-outline-{selected_artifact}",
                         type="primary", use_container_width=True):
                try:
                    save_result = save_artifact_chapter_outline(book_path, selected_artifact, edited)
                    _set_last_action(
                        kind="success" if save_result.success else "error",
                        message=save_result.message + "（点击下方「重新生成当前产物」按最新细纲重写正文）"
                        if save_result.success else save_result.message,
                        logs=save_result.logs,
                    )
                    if save_result.success:
                        st.session_state[state_key] = edited
                        st.session_state[f"{loaded_flag}::src"] = "已保存的作者审定版"
                except Exception as exc:
                    _set_last_action(kind="error", message=str(exc), logs=traceback.format_exc())
                st.rerun()
        else:
            st.caption("点击「加载当前细纲」查看并编辑本章细纲。")


def _render_artifact_editor(book_path: str, book_view: dict, live_log_placeholder) -> None:
    artifact_catalog = book_view["artifact_catalog"]
    artifact_options: list[str] = []
    labels: dict[str, str] = {}
    for category, items in artifact_catalog.items():
        if category == "数据库":
            continue
        for item in items:
            artifact_options.append(item)
            labels[item] = f"[{category}] {item}"

    if not artifact_options:
        st.info("没有可编辑的产物。")
        return

    selected_artifact = st.selectbox(
        "选择产物",
        options=artifact_options,
        format_func=lambda value: labels[value],
        key="artifact-editor-select",
    )
    if selected_artifact == "element_data.json":
        st.warning("element_data.json 是旧版元素快照，当前角色/地点/物品以数据库 tab 中的 database.db 状态为准。")
    artifact_content = read_artifact_text(book_path, selected_artifact)

    with st.form("artifact-editor-form"):
        edited_content = st.text_area("编辑内容", value=artifact_content, height=560)
        submitted = st.form_submit_button("保存产物")

    # ── 章节细纲编辑：重生成前可修改细纲，保存后按最新细纲重写正文 ──────────
    if is_chapter_artifact(selected_artifact):
        _render_chapter_outline_editor(book_path, selected_artifact)

    preview_left, preview_right = st.columns(2)
    with preview_left:
        st.markdown("#### 文件预览")
        if selected_artifact.endswith(".json"):
            try:
                st.json(json.loads(edited_content))
            except json.JSONDecodeError as exc:
                st.error(f"JSON 格式错误：{exc}")
        elif selected_artifact.endswith(".md"):
            st.markdown(edited_content)
        else:
            st.code(edited_content, language="text")
    with preview_right:
        st.markdown("#### 文件信息")
        st.code(selected_artifact, language="text")
        can_regen = is_regeneratable_artifact(selected_artifact)
        regenerate_clicked = st.button(
            "重新生成当前产物",
            key=f"artifact-regenerate-{selected_artifact}",
            use_container_width=True,
            disabled=not can_regen,
        )
        if not can_regen:
            st.caption("仅支持重生成 world_setting.json / .md 和章节正文。")
        elif is_chapter_artifact(selected_artifact):
            st.caption("重生成会优先按上方保存的细纲创作。如需改细纲，先在上方「章节细纲」编辑并保存。"
                       "仅当重生成的是全书最后一章时，才会同步更新 lore/记忆/数据库；中间章仅重写正文。")
        # 就近渲染实时日志：章节/总纲重生成是长任务，日志必须显示在按钮下方。
        # 全局 live_log_placeholder 在所有 tab 之上，在本 tab 内点击时用户看不到它刷新，
        # 会误以为"没执行"。这里用本地占位符让进度就近可见。
        regenerate_log_placeholder = st.empty()
        if regenerate_clicked:
            try:
                result = _run_live_action(
                    regenerate_log_placeholder,
                    heading=f"正在重生成 {selected_artifact}...",
                    runner=lambda log_callback: regenerate_artifact(
                        book_path,
                        selected_artifact,
                        prompt_preset_id=str(book_view.get("summary", {}).get("prompt_preset_id", "default")),
                        log_callback=log_callback,
                    ),
                )
            except Exception as exc:
                _set_last_action(
                    kind="error",
                    message=str(exc),
                    logs=traceback.format_exc(),
                )
            else:
                _set_last_action_result(result)
            st.rerun()

    if submitted:
        try:
            save_artifact_text(book_path, selected_artifact, edited_content)
        except Exception as exc:
            _set_last_action(
                kind="error",
                message=f"保存失败：{exc}",
                logs=traceback.format_exc(),
            )
        else:
            _set_last_action(kind="success", message=f"已保存 {selected_artifact}。", logs="")
            st.rerun()


def _render_database_tab(book_path: str, book_view: dict) -> None:
    db_state = book_view["db_state"]
    protagonist = db_state.get("protagonist", {})
    st.markdown("### 数据库总览")

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("主角", 1 if protagonist else 0)
    col2.metric("配角", len(db_state.get("supporting_characters", [])))
    col3.metric("反派", len(db_state.get("villains", [])))
    col4.metric("地点 / 物品", f"{len(db_state.get('locations', []))} / {len(db_state.get('items', []))}")

    with st.expander("主角状态预览", expanded=True):
        st.json(protagonist or {"message": "暂无数据"})

    table_summaries = list_database_tables(book_path)
    table_options = [item["name"] for item in table_summaries]
    table_map = {item["name"]: item for item in table_summaries}
    selected_table = st.selectbox(
        "选择数据表",
        options=table_options,
        format_func=lambda value: f"{table_map[value]['label']} · {value} ({table_map[value]['row_count']} 行)",
        key="database-table-select",
    )
    table_data = get_database_table(book_path, selected_table)
    st.caption(
        "主键："
        + ", ".join(table_data["primary_key"])
        + ("；JSON 字段：" + ", ".join(table_data["json_columns"]) if table_data["json_columns"] else "")
    )

    edited_rows = st.data_editor(
        table_data["rows"],
        key=f"database-table-editor-{selected_table}",
        use_container_width=True,
        hide_index=True,
        num_rows="dynamic",
        disabled=table_data["readonly_columns"],
        column_config=_database_column_config(table_data),
    )

    col_save, col_reset = st.columns([1, 1])
    if col_save.button("保存表格变更", key=f"database-save-{selected_table}", type="primary", use_container_width=True):
        try:
            rows = _records_from_editor(edited_rows)
            result = save_database_table(book_path, selected_table, rows)
        except Exception as exc:
            _set_last_action(
                kind="error",
                message=f"数据库表保存失败：{exc}",
                logs=traceback.format_exc(),
            )
        else:
            _set_last_action(
                kind="success",
                message=f"已保存 {table_data['label']}：{result['saved_rows']} 行，删除 {result['deleted_rows']} 行。",
                logs="",
            )
            st.rerun()
    if col_reset.button("放弃未保存修改", key=f"database-reset-{selected_table}", use_container_width=True):
        st.rerun()

    with st.expander("全量运行态预览（只读）", expanded=False):
        st.json(db_state)


def _render_health_and_logs_tab(book_path: str) -> None:
    st.markdown("### 健康检查")
    report = get_book_health_report(book_path)
    summary = report["summary"]
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("状态", report["status"])
    col2.metric("错误", summary.get("error", 0))
    col3.metric("警告", summary.get("warning", 0))
    col4.metric("章节 / Lore", f"{summary.get('chapters', 0)} / {summary.get('lore_records', 0)}")

    if report["issues"]:
        st.dataframe(
            [
                {
                    "severity": item["severity"],
                    "code": item["code"],
                    "message": item["message"],
                    "detail": json.dumps(item.get("detail"), ensure_ascii=False) if item.get("detail") is not None else "",
                }
                for item in report["issues"]
            ],
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.success("当前未发现产物/数据库一致性问题。")

    st.markdown("### 章节生成状态")
    states = get_generation_state_history(book_path, limit=20)
    if states:
        selected_state = st.selectbox(
            "选择生成状态记录",
            options=list(range(len(states))),
            format_func=lambda index: f"{states[index].get('status', '')} · {states[index].get('run_id', states[index].get('path', ''))}",
            key="generation-state-select",
        )
        st.json(states[selected_state])
    else:
        st.info("暂无章节生成状态记录。")

    st.markdown("### LLM 调用日志")
    logs = get_llm_run_log_history(book_path, limit=20)
    if logs:
        selected_log = st.selectbox(
            "选择 LLM 调用日志",
            options=list(range(len(logs))),
            format_func=lambda index: (
                f"{logs[index].get('status', '')} · "
                f"{logs[index].get('operation', '')} · "
                f"{logs[index].get('caller', {}).get('function', '')} · "
                f"{logs[index].get('duration_ms', 0)}ms"
            ),
            key="llm-log-select",
        )
        log_detail = logs[selected_log]["detail"]
        st.caption(logs[selected_log]["path"])
        st.json(log_detail)
    else:
        st.info("暂无 LLM 调用日志。生成/初始化时会自动记录。")


def _database_column_config(table_data: dict[str, Any]) -> dict[str, Any]:
    config: dict[str, Any] = {}
    for column in table_data["primary_key"]:
        config[column] = st.column_config.TextColumn(column, help="主键字段，不能为空")
    for column in table_data["json_columns"]:
        config[column] = st.column_config.TextColumn(column, help="请输入合法 JSON", width="large")
    for column in table_data["integer_columns"]:
        config[column] = st.column_config.NumberColumn(column, step=1, format="%d")
    for column in table_data["readonly_columns"]:
        config[column] = st.column_config.TextColumn(column)
    return config


def _records_from_editor(value: Any) -> list[dict[str, Any]]:
    if hasattr(value, "to_dict"):
        return value.to_dict("records")
    if isinstance(value, list):
        return [dict(item) for item in value if isinstance(item, dict)]
    return []


def _render_prompt_binding_tab(book_path: str, book_view: dict, prompt_presets: list[dict[str, Any]]) -> None:
    st.markdown("### 当前书籍 Prompt 配置")
    st.write("这里管理当前书籍绑定的 Prompt 预设；更细粒度的预设新建和模板编辑请使用侧边栏顶部的 Prompt 编辑按钮。")

    prompt_preset_ids = [preset["id"] for preset in prompt_presets]
    current_prompt_preset_id = str(book_view.get("summary", {}).get("prompt_preset_id", "default"))
    current_prompt_preset = book_view.get("prompt_preset", {})

    left, right = st.columns([1.1, 0.9])
    with left:
        st.markdown("#### 当前绑定")
        st.json(
            {
                "id": current_prompt_preset.get("id", current_prompt_preset_id),
                "name": current_prompt_preset.get("name", current_prompt_preset_id),
                "description": current_prompt_preset.get("description", ""),
                "source_preset_id": current_prompt_preset.get("source_preset_id", ""),
                "updated_at": current_prompt_preset.get("updated_at", ""),
            }
        )
    with right:
        with st.form("book-prompt-binding-tab-form"):
            selected_book_prompt_preset_id = st.selectbox(
                "切换当前书籍 Prompt 预设",
                options=prompt_preset_ids,
                index=_safe_index(prompt_preset_ids, current_prompt_preset_id),
                format_func=lambda value: _prompt_preset_label(value, prompt_presets),
                key="book-prompt-binding-tab-select",
            )
            bind_submitted = st.form_submit_button("保存当前书籍预设", use_container_width=True)

        if bind_submitted:
            try:
                update_book_prompt_preset(book_path, selected_book_prompt_preset_id)
            except Exception as exc:
                _set_last_action(kind="error", message=f"绑定 Prompt 预设失败：{exc}", logs=traceback.format_exc())
            else:
                _set_last_action(kind="success", message="已更新当前书籍的 Prompt 预设。", logs="")
                st.rerun()

        if st.button("打开 Prompt 编辑弹窗", key="open-prompt-editor-from-tab", use_container_width=True):
            st.session_state[PROMPT_EDITOR_OPEN_KEY] = True
            st.rerun()


def _render_book_operations_tab(book_path: str, book_view: dict) -> None:
    summary = book_view["summary"]
    st.markdown("### 书籍操作")
    st.write("这里集中放置书籍级操作。当前提供删除书籍，后续可继续扩展更多维护动作。")

    st.markdown("#### 当前书籍")
    st.json(
        {
            "title": summary["title"],
            "path": book_path,
            "chapter_count": summary["chapter_count"],
            "volume_count": summary["volume_count"],
            "artifact_count": summary["artifact_count"],
            "updated_at": summary["updated_at"],
        }
    )

    with st.expander("危险操作", expanded=True):
        st.warning("删除书籍会移除当前书籍目录下的全部章节、设定、数据库和日志文件，且无法恢复。")
        confirmed = st.checkbox(
            f"我确认删除《{summary['title']}》及其全部文件",
            key=f"confirm-delete-book-{summary['id']}",
        )
        if st.button(
            "删除书籍",
            key=f"delete-book-{summary['id']}",
            use_container_width=True,
            disabled=not confirmed,
        ):
            try:
                result = delete_book(book_path)
            except Exception as exc:
                _set_last_action(kind="error", message=f"删除书籍失败：{exc}", logs=traceback.format_exc())
            else:
                if st.session_state.get("selected_book_path") == book_path:
                    st.session_state.pop("selected_book_path", None)
                _set_last_action(kind="success", message=f"已删除书籍：{result['title']}。", logs="")
                st.rerun()


def _render_prompt_editor(book_path: str | None, book_view: dict | None, prompt_presets: list[dict[str, Any]]) -> None:
    st.markdown("### Prompt 预设工作区")
    st.write("可以在这里维护多套 agent Prompt，并编辑各套预设的具体模板。")

    prompt_preset_map = {preset["id"]: preset for preset in prompt_presets}
    prompt_preset_ids = list(prompt_preset_map.keys())

    with st.expander("新建 Prompt 预设", expanded=False):
        with st.form("create-prompt-preset-form"):
            preset_name = st.text_input("预设名称", placeholder="例如：冷峻黑暗流")
            preset_description = st.text_area("预设说明（可选）", height=100)
            source_preset_id = st.selectbox(
                "克隆来源",
                options=prompt_preset_ids,
                index=_default_prompt_preset_index(prompt_preset_ids),
                format_func=lambda value: _prompt_preset_label(value, prompt_presets),
                key="prompt-preset-source-select",
            )
            create_submitted = st.form_submit_button("创建预设")

        if create_submitted:
            try:
                created = create_prompt_preset_copy(
                    name=preset_name,
                    description=preset_description,
                    source_preset_id=source_preset_id,
                )
            except Exception as exc:
                _set_last_action(kind="error", message=f"创建 Prompt 预设失败：{exc}", logs=traceback.format_exc())
            else:
                st.session_state["prompt-editor-preset-id"] = created["meta"]["id"]
                _set_last_action(kind="success", message=f"已创建 Prompt 预设：{created['meta']['name']}。", logs="")
                st.rerun()

    selected_preset_id = st.selectbox(
        "编辑的 Prompt 预设",
        options=prompt_preset_ids,
        index=_default_prompt_editor_index(prompt_preset_ids, book_view),
        format_func=lambda value: _prompt_preset_label(value, prompt_presets),
        key="prompt-editor-preset-id",
    )
    preset_detail = get_prompt_preset_detail(selected_preset_id)
    preset_meta = preset_detail["meta"]

    with st.form("prompt-preset-meta-form"):
        preset_name = st.text_input(
            "预设名称",
            value=preset_meta.get("name", ""),
            disabled=selected_preset_id == "default",
        )
        preset_description = st.text_area("预设说明", value=preset_meta.get("description", ""), height=100)
        meta_submitted = st.form_submit_button("保存预设信息")

    if meta_submitted:
        try:
            update_prompt_preset_info(
                selected_preset_id,
                name=preset_name if selected_preset_id != "default" else None,
                description=preset_description,
            )
        except Exception as exc:
            _set_last_action(kind="error", message=f"保存预设信息失败：{exc}", logs=traceback.format_exc())
        else:
            _set_last_action(kind="success", message="已保存 Prompt 预设信息。", logs="")
            st.rerun()

    templates = preset_detail["templates"]
    template_names = list(templates.keys())
    if not template_names:
        st.error("当前 Prompt 预设没有加载到 Agent Prompt 模板。")
        st.json(
            {
                "selected_preset_id": selected_preset_id,
                "preset_detail_keys": list(preset_detail.keys()),
                "preset_meta": preset_meta,
            }
        )
        return

    st.caption(f"当前预设：{selected_preset_id}；可编辑模板数：{len(template_names)}")

    selected_template_name = st.selectbox(
        "选择 Agent Prompt",
        options=template_names,
        format_func=_format_template_name,
        key=f"prompt-template-select-{selected_preset_id}",
    )
    if selected_template_name not in templates:
        selected_template_name = template_names[0]
    template_config = templates[selected_template_name]

    st.caption("支持直接编辑 system/user prompt 文本，以及对应的 json schema。保存后，新绑定该预设的书籍会使用新版本。")

    with st.form("prompt-template-edit-form"):
        edited_config: dict[str, Any] = {}
        for field_name, field_value in template_config.items():
            label = _format_prompt_field_name(field_name)
            if field_name == "json_schema":
                edited_text = st.text_area(
                    label,
                    value=json.dumps(field_value, ensure_ascii=False, indent=2),
                    height=320,
                    key=f"prompt-field-{selected_preset_id}-{selected_template_name}-{field_name}",
                )
                edited_config[field_name] = edited_text
            else:
                edited_text = st.text_area(
                    label,
                    value=str(field_value),
                    height=220,
                    key=f"prompt-field-{selected_preset_id}-{selected_template_name}-{field_name}",
                )
                edited_config[field_name] = edited_text

        template_submitted = st.form_submit_button("保存当前模板")

    if template_submitted:
        try:
            normalized_config = {}
            for field_name, field_value in edited_config.items():
                if field_name == "json_schema":
                    normalized_config[field_name] = json.loads(field_value)
                else:
                    normalized_config[field_name] = field_value
            save_prompt_template_config(selected_preset_id, selected_template_name, normalized_config)
        except Exception as exc:
            _set_last_action(kind="error", message=f"保存 Prompt 模板失败：{exc}", logs=traceback.format_exc())
        else:
            _set_last_action(kind="success", message=f"已保存 {_format_template_name(selected_template_name)}。", logs="")
            st.rerun()


def _render_last_action() -> None:
    action = st.session_state.get("last_action")
    if not action:
        return

    if action["kind"] == "success":
        st.success(action["message"])
    else:
        st.error(action["message"])

    if action.get("logs"):
        with st.expander("查看运行日志", expanded=action["kind"] == "error"):
            st.code(action["logs"], language="text")


def _run_action(
    book_path: str,
    action: str,
    goal: str,
    prompt_preset_id: str,
    live_log_placeholder,
    *,
    chapter_count: int = 1,
) -> None:
    try:
        result = _run_live_action(
            live_log_placeholder,
            heading="正在执行工作流...",
            runner=lambda log_callback: run_book_action(
                book_path,
                action,
                main_story_goal=goal,
                chapter_count=chapter_count,
                prompt_preset_id=prompt_preset_id,
                log_callback=log_callback,
            ),
        )
    except Exception as exc:
        _set_last_action(
            kind="error",
            message=str(exc),
            logs=traceback.format_exc(),
        )
    else:
        _set_last_action_result(result)
    st.rerun()


def _run_live_action(live_log_placeholder, heading: str, runner):
    live_log_placeholder.empty()
    with live_log_placeholder.container():
        status = st.status(heading, expanded=True)
        log_box = st.empty()
        log_box.code("等待日志输出...", language="text")

        def on_log_update(logs: str) -> None:
            summary = _latest_log_summary(logs)
            status.update(label=summary or heading, state="running", expanded=True)
            log_box.code(_trim_logs(logs), language="text")

        result = runner(on_log_update)
        status.update(
            label=result.message,
            state="complete" if result.success else "error",
            expanded=not result.success,
        )
        if result.logs:
            log_box.code(_trim_logs(result.logs), language="text")
        else:
            log_box.code("没有日志输出。", language="text")
        return result


def _latest_log_summary(logs: str) -> str:
    for line in reversed(logs.splitlines()):
        stripped = line.strip()
        if stripped:
            return stripped[:160]
    return ""


def _trim_logs(logs: str, max_chars: int = 16000) -> str:
    if len(logs) <= max_chars:
        return logs
    return "... 日志过长，以下为最新输出 ...\n" + logs[-max_chars:]


def _set_last_action_result(result) -> None:
    _set_last_action(
        kind="success" if result.success else "error",
        message=result.message,
        logs=result.logs,
    )


def _set_last_action(*, kind: str, message: str, logs: str) -> None:
    st.session_state["last_action"] = {
        "kind": kind,
        "message": message,
        "logs": logs,
    }


def _default_book_index(paths: list[str]) -> int:
    selected_path = st.session_state.get("selected_book_path")
    if selected_path in paths:
        return paths.index(selected_path)
    return 0


def _default_prompt_preset_index(prompt_preset_ids: list[str]) -> int:
    return _safe_index(prompt_preset_ids, "default")


def _default_chars_per_chapter(prompt_presets: list[dict[str, Any]]) -> int:
    """建书表单「每章最低字数」的默认值：取默认预设的建议字数，缺失回退 3000。"""
    for preset in prompt_presets:
        if preset.get("id") == "default":
            try:
                return int(preset.get("chars_per_chapter") or 3000)
            except (TypeError, ValueError):
                return 3000
    return 3000


def _prompt_preset_label(prompt_preset_id: str, prompt_presets: list[dict[str, Any]]) -> str:
    for preset in prompt_presets:
        if preset["id"] == prompt_preset_id:
            return f"{preset['name']} ({preset['id']})"
    return prompt_preset_id


def _default_prompt_editor_index(prompt_preset_ids: list[str], book_view: dict | None) -> int:
    selected_preset_id = st.session_state.get("prompt-editor-preset-id")
    if selected_preset_id in prompt_preset_ids:
        return prompt_preset_ids.index(selected_preset_id)
    if book_view:
        book_prompt_preset_id = str(book_view.get("summary", {}).get("prompt_preset_id", "default"))
        if book_prompt_preset_id in prompt_preset_ids:
            return prompt_preset_ids.index(book_prompt_preset_id)
    return _default_prompt_preset_index(prompt_preset_ids)


def _format_template_name(template_name: str) -> str:
    return template_name.replace("_prompt", "").replace("_", " ").title()


def _format_prompt_field_name(field_name: str) -> str:
    return field_name.replace("_", " ").title()


def _safe_index(values: list[str], selected: str) -> int:
    if selected in values:
        return values.index(selected)
    return 0


if __name__ == "__main__":
    main()
