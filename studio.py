"""视频 Agent 的 Streamlit 入口。界面重跑只显示状态，付费请求由后台任务持有。"""

import json
import os
import random
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import streamlit as st

import ark
import director
import panels
import planner
import preview
import video_models as videos
import workflow
from storage import ASSETS, DATA, TASKS, ProjectError, fingerprint, read, write

st.set_page_config(page_title="Nivo V1.0 · 视频创作", page_icon=":material/movie:", layout="wide")
st.html(Path(__file__).with_name("studio.css"))
state = st.session_state
DRAFT = DATA / "draft.json"


@st.cache_resource
def worker():
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix="video-agent")


def show_result(task):
    status = read(task / "status.json", {})
    if not status.get("done"):
        st.info(status.get("stage", "未完成") + "。如生成进程已停止，可载入任务后重新核对并续查。")
    if status.get("error"):
        st.error(status["error"])
    if status.get("output"):
        st.success("已导出到 " + status["output"])
    for file in task.glob("final.*"):
        if file.suffix == ".mp4":
            with st.container(width=380):
                st.video(str(file))
        st.download_button(
            "下载成片",
            lambda path=file: path.read_bytes(),
            file_name=task.name + file.suffix,
            key="download_" + task.name,
        )
        # 审片属于可选步骤，记录损坏或审核失败时仍可下载和打开成片。
        try:
            director.review_movie(task, file, state)
        except (ProjectError, OSError) as exc:
            st.warning(f"审片暂不可用，成片仍可下载。{exc}")
        if os.name == "nt" and st.button("打开任务目录", key="open_" + task.name):
            os.startfile(task)


@st.fragment(run_every=2)
def progress(task):
    status = read(task / "status.json", {})
    if status.get("done"):
        state.pop("active", None)
        state["result"] = task
        st.rerun()
    st.progress(status.get("progress", 0), text=status.get("stage", "排队中"))


def history():
    with st.popover("任务管理", icon=":material/history:", width="stretch"):
        if DRAFT.is_file() and st.button("恢复上次保存的草稿", width="stretch"):
            try:
                panels.restore(read(DRAFT))
            except ProjectError as exc:
                panels.error(exc)
            else:
                st.rerun()
        tasks = sorted((p.parent for p in TASKS.glob("*/project.json")), reverse=True)
        if not tasks:
            st.caption("暂无生成任务")
            return
        chosen = st.selectbox("历史任务", tasks, format_func=lambda p: p.name)
        try:
            info = read(chosen / "status.json", {})
            cfg = read(chosen / "project.json")
            if not isinstance(info, dict) or not isinstance(cfg, dict) or "topic" not in cfg:
                raise ProjectError("历史记录不完整，请选择其他任务。")
        except ProjectError as exc:
            panels.error(exc)
            return
        st.text(cfg["topic"] or "手工分镜")
        st.caption(info.get("stage", "未完成"))
        if st.button("载入此任务的分镜和参数", width="stretch"):
            try:
                panels.restore(cfg)
            except ProjectError as exc:
                panels.error(exc)
            else:
                st.rerun()
        if st.button("查看结果", width="stretch"):
            state["result"] = chosen
            st.rerun()


def move(i, offset):
    rows = state.scenes
    rows[i], rows[i + offset] = rows[i + offset], rows[i]


def board_input():
    """文件先解析预览，确认后才替换正在编辑的镜头。"""
    with st.popover("导入分镜", icon=":material/file_open:", width="stretch"):
        st.caption("已有分镜可以直接导入 JSON，或下载 TXT 模板，填好画面、字幕和秒数再导入。")
        st.download_button(
            "下载 TXT 模板",
            planner.template(3).encode("utf-8-sig"),
            file_name="分镜填写模板.txt",
            mime="text/plain",
        )
        file = panels.choose_file(
            "选择 TXT 或 JSON 文件",
            f"board_file_{state.session}_{state.get('board_version', 0)}",
            ["txt", "json"],
            2,
        )
        if file:
            try:
                raw = file.getvalue().decode("utf-8-sig")
                if file.name.lower().endswith(".json") and not raw.lstrip().startswith(("[", "{")):
                    raise ProjectError("请选择导出的分镜 JSON 文件。")
                rows = planner.parse_board(raw, state.target)
                state.import_board = (file.name, rows)
            except (ValueError, RecursionError) as exc:
                state.pop("import_board", None)
                st.error(
                    str(exc)
                    if isinstance(exc, ProjectError)
                    else "无法解析文件，请检查格式和 UTF-8 编码。"
                )
        elif state.browser_upload:
            state.pop("import_board", None)
        if state.get("import_board"):
            name, rows = state.import_board
            st.text(name)
            st.caption(f"已识别 {len(rows)} 镜，共 {sum(r['seconds'] for r in rows)} 秒。")
            if st.button("替换当前分镜" if state.scenes else "载入分镜", width="stretch"):
                state.pop("import_board", None)
                state.board_version = state.get("board_version", 0) + 1
                panels.replace_board(rows)


def edit_prompt(settings, item, visual, changes):
    uid = item["id"]
    notes = state.setdefault("shot_notes", {})
    state.setdefault("changes_" + uid, notes.get(uid, ""))
    direction = changes.text_area(
        "如何修改",
        placeholder="例如，改为雨夜，镜头缓慢推进。",
        key="changes_" + uid,
        height=76,
    )
    notes[uid] = direction
    generate = visual.button(
        "生成此镜提示词",
        key="generate_prompt_" + uid,
        width="stretch",
        help="使用文案模型为这一镜生成画面提示词。先预览，再决定是否应用。",
    )
    rewrite = changes.button(
        "修改此镜",
        key="edit_" + uid,
        width="stretch",
        help="按「如何修改」中的要求改写现有提示词。",
    )
    script = state.script or {}
    sections = script.get("sections", [])
    brief = {
        "主题": state.topic.strip(),
        "创作要求": state.notes.strip(),
        "对应段落的画面描述": [
            sections[number - 1]["prompt"]
            for number in item.get("parts", [])
            if 1 <= number <= len(sections)
        ],
        "此镜文案": item["text"],
    }
    style = script.get("style", "")
    inputs = fingerprint([item, direction, state.characters, state.ratio, brief, style, settings[:3]])
    if generate or rewrite:
        state.pop("prompt_preview", None)
        with visual:
            try:
                with st.spinner("正在生成此镜提示词…" if generate else "正在改写此镜提示词…"):
                    result = planner.shot_prompt(
                        settings,
                        item,
                        direction,
                        state.characters,
                        state.ratio,
                        style,
                        brief=brief if generate else None,
                    )
                state.prompt_preview = (uid, inputs, result)
            except ProjectError as exc:
                panels.error(exc)
    preview = state.get("prompt_preview")
    if not preview or preview[0] != uid:
        return
    if preview[1] != inputs:
        state.pop("prompt_preview", None)
        return
    with visual, st.container(border=True):
        st.caption("画面提示词预览")
        st.text(preview[2])
        if item["media"]:
            st.caption("当前镜头优先使用本地素材。要按新提示词生成视频，请先清除该镜头的素材。")
        yes, no = st.columns(2)
        if yes.button("应用提示词", key="apply_" + uid, width="stretch"):
            state.revision_request = (uid, preview[2])
            state.pop("prompt_preview", None)
            st.rerun()
        if no.button("取消", key="cancel_" + uid, width="stretch"):
            state.pop("prompt_preview", None)
            st.rerun()


def tail_editor(settings, rows, keep):
    """先显示替换范围，确认前不改动任何已有镜头或本地素材。"""
    start = sum(r["seconds"] for r in rows[:keep])
    remaining = state.target - start
    limit = videos.limit(state.source, state.model)
    count = planner.tail_size(keep, remaining, limit, state.count)
    uid = rows[keep - 1]["id"]
    st.markdown(f"**保留前 {keep} 镜 · 已用 {start} 秒 · 余下 {remaining} 秒安排 {count} 镜**")
    removed = rows[keep:]
    if removed:
        local = sum(bool(r["media"]) for r in removed)
        st.warning(
            f"确认后将替换后面 {len(removed)} 个旧镜头，其中 {local} 个关联本地素材。原始文件仍会保留。"
        )
    st.caption(
        "沿用主题、角色和风格，无需填写前文。文案模型不会读取原视频或前面镜头的提示词。生成预览可能产生文案费用。"
    )
    direction = st.text_input(
        "后续想拍什么（选填）",
        placeholder="例如，接着拍主人公推门走出车站，最后停在城市远景",
        key="direction_" + uid,
    )
    inputs = fingerprint([panels.story_inputs(), uid, direction, settings[:3]])
    preview = state.get("tail_preview")
    if preview and preview["inputs"] != inputs:
        state.pop("tail_preview", None)
        preview = None
        st.caption("设置或镜头已变化，请重新生成预览。")
    left, right = st.columns(2)
    if right.button("取消续写", key="cancel_tail_" + uid, width="stretch"):
        state.pop("tail_editor", None)
        state.pop("tail_preview", None)
        st.rerun()
    if left.button(
        "重新生成预览" if preview else "生成后续预览", key="gen_tail_" + uid, width="stretch"
    ):
        with st.spinner("正在编排剩余时间内的镜头…"):
            new = planner.continue_board(
                settings,
                start=start,
                remaining=remaining,
                count=count,
                limit=limit,
                characters=state.characters,
                topic=state.topic,
                direction=direction,
                notes=state.notes,
                style=(state.script or {}).get("style", ""),
                ratio=state.ratio,
                language=state.language,
            )
        state.tail_preview = preview = {"inputs": inputs, "rows": new}
    if preview:
        cursor = start
        for i, row in enumerate(preview["rows"], keep + 1):
            end = cursor + row["seconds"]
            st.markdown(f"**镜头 {i:02d}　{planner.timecode(cursor)} – {planner.timecode(end)}**")
            if row["text"]:
                st.text(row["text"])
            st.text(row["prompt"])
            cursor = end
        if st.button(
            "确认替换后续分镜" if removed else "确认添加后续分镜",
            key="apply_tail_" + uid,
            type="primary",
            width="stretch",
        ):
            state.pop("proposal", None)
            panels.replace_board(rows[:keep] + preview["rows"], keep_script=True)


def add_shot():
    remaining = state.target - sum(s["seconds"] for s in state.scenes)
    shot = planner.shot(seconds=max(1, min(5, remaining)))
    state.scenes.append(shot)
    state.selected_shot = shot["id"]
    st.rerun()


def board_tools(rows):
    with st.container(key="board_tools"):
        header, add, imports, save, tools = st.columns(
            [5.6, 1.1, 1.2, 1.1, 1.15], vertical_alignment="center"
        )
        total = sum(r["seconds"] for r in rows)
        header.html(
            f'<div class="board-title"><i></i><b>分镜编辑</b><span>{len(rows)} 镜头　·　{total} 秒</span></div>'
        )
        if add.button("添加镜头", icon=":material/add:", disabled=len(rows) >= 30, width="stretch"):
            add_shot()
        with imports:
            board_input()
        with tools.popover("分镜工具", icon=":material/tune:", width="stretch"):
            director.guide(state)
            rescale = st.button(
                "按比例调整", disabled=not rows, width="stretch", help="按原有节奏调整到目标总时长"
            )
            if st.button("均分目标时长", disabled=not rows, width="stretch") or rescale:
                try:
                    if rescale:
                        limit = videos.limit(state.source, state.model) if state.model else 60
                        planner.retime(
                            rows, state.target, [60 if row["media"] else limit for row in rows]
                        )
                    else:
                        planner.distribute(rows, state.target)
                    for row in rows:
                        state["seconds" + row["id"]] = row["seconds"]
                    state.pop("plan", None)
                    st.rerun()
                except ProjectError as exc:
                    panels.error(exc)
            if not state.ordered and len(rows) > 1 and st.button("随机重排分镜"):
                random.shuffle(rows)
                state.pop("plan", None)
                st.rerun()
        export = [{k: s[k] for k in ("text", "prompt", "seconds")} for s in rows]
        save.download_button(
            "导出分镜",
            json.dumps({"scenes": export}, ensure_ascii=False),
            file_name="分镜.json",
            mime="application/json",
            width="stretch",
            disabled=not rows,
            icon=":material/file_upload:",
            on_click="ignore",
        )


def edit_board(settings, rows):
    if not rows:
        state.pop("plan", None)
        count = state.count or max((state.target + 4) // 5, min(state.target, state.paragraphs))
        with st.container(key="empty_board"):
            st.markdown("**从第一个镜头开始**")
            st.caption("可在左侧生成分镜，或添加镜头、导入已有的 TXT / JSON 文件。")
            if st.button(
                f"创建 {count} 个空白镜头",
                icon=":material/view_week:",
                disabled=count > state.target,
                key="empty_create",
            ):
                panels.replace_board(
                    planner.distribute([planner.shot() for _ in range(count)], state.target)
                )
        return
    i = preview.selected_index()
    item = rows[i]
    uid = state.selected_shot = item["id"]
    start = sum(s["seconds"] for s in rows[:i])
    with st.container(border=True, key="scene_" + uid):
        left, visual, changes, source = st.columns([1.32, 5.1, 3.05, 1.58])
        left.markdown(f"**镜头 {i + 1:02d}**")
        for field in ("seconds", "prompt", "reference"):
            state.setdefault(field + uid, item[field])
        end = start + item["seconds"]
        left.markdown(f"**{planner.timecode(start)} – {planner.timecode(end)}**")
        item["seconds"] = left.number_input("镜头时长（秒）", 1, 60, key="seconds" + uid)
        if item.get("parts"):
            left.caption("对应第 " + "、".join(map(str, item["parts"])) + " 段")
        item["prompt"] = visual.text_area(
            "画面提示词",
            placeholder="如：闹钟特写，晨光穿过窗帘，镜头缓慢拉远。",
            key="prompt" + uid,
            height=76,
        )
        if state.characters and state.source != videos.LOCAL and not item["media"]:
            labels = {
                r["id"]: f"角色{i} " + (r.get("name") or r["description"][:10])
                for i, r in enumerate(state.characters, 1)
            }
            choices = list(labels)
            saved = item.get("cast")
            # None 表示全部，显式子集按固定 ID 关联，删除角色不会把图片挪给另一个人。
            included = choices if saved is None else [k for k in choices if k in saved]
            state["cast" + uid] = included

            def update_cast(row=item):
                row["cast"] = list(state["cast" + row["id"]])
                row["manual_cast"] = True

            visual.multiselect(
                "出镜角色", choices, key="cast" + uid, format_func=labels.get, on_change=update_cast
            )
            if state.ref and (
                state.source == videos.ARK
                or (state.source == videos.VIDU and state.model in videos.IMAGE_REQUIRED)
            ):
                item["reference"] = visual.checkbox("使用角色参考图", key="reference" + uid)
        edit_prompt(settings, item, visual, changes)
        with source:
            previous = item["media"]
            item["media"] = panels.upload(
                "本地素材（优先）",
                "media" + uid,
                ["jpg", "jpeg", "png", "webp", "mp4", "mov", "webm"],
                item["media"],
            )
            if previous != item["media"]:
                state.pop("plan", None)
                st.rerun()
            if item["media"]:
                path = ASSETS / item["media"]
                if not path.is_file():
                    st.error("素材丢失，请重新上传。")
                else:
                    st.caption("已使用本地素材 · 可在上方预览")
                if st.button("清除素材", key="clear" + uid):
                    item["media"] = ""
                    state["version_media" + uid] = state.get("version_media" + uid, 0) + 1
                    st.rerun()
        with st.container(key="shot_actions", horizontal=True, vertical_alignment="center"):
            st.button(
                "前移",
                icon=":material/arrow_back:",
                key="up" + uid,
                disabled=i == 0,
                on_click=move,
                args=(i, -1),
            )
            st.button(
                "后移",
                icon=":material/arrow_forward:",
                key="down" + uid,
                disabled=i == len(rows) - 1,
                on_click=move,
                args=(i, 1),
            )
            if st.button(
                "从此镜往后生成",
                key="tail_" + uid,
                icon=":material/playlist_add:",
                help="保留这一镜和前面的镜头，只生成余下时间的分镜预览。",
            ):
                state.tail_editor = uid
                state.pop("tail_preview", None)
                st.rerun()
            if not item["media"] and state.model:
                if st.button(
                    "重做视频",
                    key="again" + uid,
                    help="将此镜标为新版本，下一次核对并确认后才提交。",
                ):
                    item["revision"] = uuid4().hex
                if item["revision"]:
                    st.caption("独立版本 " + item["revision"][:5])
            if st.button("删除", key="del" + uid, icon=":material/delete:"):
                rows.pop(i)
                state.selected_shot = rows[min(i, len(rows) - 1)]["id"] if rows else None
                state.get("shot_notes", {}).pop(uid, None)
                if state.get("tail_editor") == uid:
                    state.pop("tail_editor", None)
                    state.pop("tail_preview", None)
                st.rerun()
        if state.get("tail_editor") == uid:
            try:
                with st.container(border=True):
                    tail_editor(settings, rows, i + 1)
            except ProjectError as exc:
                panels.error(exc)
                if st.button("关闭续写", key="close_tail_" + uid):
                    state.pop("tail_editor", None)
                    state.pop("tail_preview", None)
                    st.rerun()


def review(cfg, key, save, check):
    identity = fingerprint([cfg, fingerprint(key)])
    plan = state.get("plan")
    if plan and plan["identity"] != identity:
        state.pop("plan")
        plan = None
    if save:
        # 选中位置和未应用的修改要求仅随草稿保存，不参与生成任务与费用指纹。
        write(
            DRAFT,
            dict(cfg, selected_shot=state.get("selected_shot"), shot_notes=state.get("shot_notes", {})),
        )
        st.toast("已保存本地草稿", icon=":material/check_circle:")
    if check:
        state.pop("plan", None)
        try:
            with st.spinner("正在检查素材、音轨时长、字幕和编码器…"):
                plan = workflow.prepare(cfg, key)
                state.plan = plan
                state.confirm_id = uuid4().hex
        except (OSError, ValueError) as exc:
            panels.error(exc)
            return
    if not plan or "active" in state:
        return
    actions = plan["actions"]
    billed = sum(spec["duration"] for spec, action in zip(plan["specs"], actions) if action == "新建")
    with st.container(border=True):
        st.markdown(
            f"**预计成片 {sum(plan['durations']):.2f} 秒**　·　新建 {actions.count('新建')} 镜"
            f"　·　申请生成 {billed} 秒　·　复用 {actions.count('复用')} 镜　·　续查 {actions.count('续查')} 镜"
        )
        elapsed = 0.0
        for index, (action, spec, seconds) in enumerate(zip(actions, plan["specs"], plan["durations"])):
            detail = f"  /  请求 {spec['duration']} 秒" if spec else ""
            end = elapsed + seconds
            st.caption(
                f"镜头 {index + 1}　{action}　{elapsed:g}–{end:g} 秒　画面 {seconds:.2f} 秒{detail}"
            )
            elapsed = end
            if action == "复用":
                with st.expander(f"预览镜头 {index + 1}"):
                    st.video(str(ark.paths(spec)[1]))
            if action == "待核实":
                task_id = st.text_input("控制台任务 ID", key=f"remote{index}")
                if st.button("关联已提交任务", key=f"attach{index}"):
                    ark.attach(spec, task_id.strip())
                    state.pop("plan")
                    st.rerun()
        if "待核实" in actions:
            st.warning(
                "存在提交结果不明的镜头，请从服务商控制台补录 ID。确认未创建任务后也可选择重做视频。"
            )
            return
        consent = True
        if billed:
            spec = next(s for s in plan["specs"] if s)
            if spec.get("base"):
                st.text("视频接口 · " + spec["base"])
            st.write(
                f"{cfg['model']} · 素材 {panels.quality_label(cfg['shot_quality']) if cfg['shot_quality'] else spec['resolution']} · 成片 {cfg['resolution']} · {cfg['ratio']}"
            )
            cost = st.number_input(
                "估算单价（元/秒，选填，0 表示未知）", min_value=0.0, step=0.01, format="%.4f"
            )
            if cost:
                st.write(f"按填写的单价估算约 ¥{billed * cost:.2f}")
            st.caption("不同服务商按时长或用量计费，以服务商账单为准。")
            consent = st.checkbox(
                "我确认上述分镜及模型，允许提交产生费用的视频任务", key=state.confirm_id + str(cost)
            )
        if st.button("开始生成视频", disabled=not consent, type="primary"):
            state.active = workflow.new_task(
                deepcopy(cfg), plan, key, worker(), approved=bool(billed and consent)
            )
            state.pop("plan")
            state.pop("result", None)
            st.rerun()


def main():
    panels.init()
    panels.upload_check()
    if "clip_length" in state:
        uid, duration = state.pop("clip_length")
        seconds = min(60, max(1, int(duration + 0.5)))
        state["seconds" + uid] = seconds
        st.toast(f"原视频 {duration:.2f} 秒，镜头设为 {seconds} 秒，可手动调整。")
    if "revision_request" in state:
        uid, updated = state.pop("revision_request")
        state["prompt" + uid] = updated
        state.pop("changes_" + uid, None)
        state.get("shot_notes", {}).pop(uid, None)
        state.pop("plan", None)
        st.toast("已更新分镜，请重新核对后再生成。")
    with st.container(key="topbar"):
        title, project, tasks, folder, save_slot, check_slot = st.columns(
            [1.65, 5.6, 1.25, 1.25, 1.2, 1.5], vertical_alignment="center"
        )
        title.html('<div class="brand"><i></i><b>Nivo<span>V1.0</span></b></div>')
        with tasks:
            history()
        project.text_input(
            "项目名称",
            key="project_name",
            max_chars=48,
            placeholder="未命名项目",
            label_visibility="collapsed",
            icon=":material/edit:",
        )
        with folder:
            panels.folder_panel()
        save = save_slot.button("保存草稿", icon=":material/save:", width="stretch")
        check = check_slot.button(
            "核对并导出",
            icon=":material/ios_share:",
            type="primary",
            width="stretch",
            disabled="active" in state or not state.scenes,
            help="先核对镜头与费用，点击「开始生成视频」才会提交任务。",
        )
    review_area = st.container(key="review_area")
    # 同步上一轮控件，供导演检查分镜。
    for scene in state.scenes:
        scene.setdefault("text", "")
        for field in ("prompt", "seconds"):
            scene[field] = state.get(field + scene["id"], scene[field])
    with st.container(key="workspace"):
        a, b, c = st.columns([23, 54, 23], gap="small")
        with a.container(border=True, key="script_card"):
            settings, generate = panels.writing()
        with b.container(border=True, key="viewer"):
            preview_header = st.container(key="preview_header")
            player_slot = st.container(key="player_slot")
        with c.container(border=True, key="inspector"):
            video_tab, audio_tab, sub_tab = st.tabs(
                [
                    ":material/movie: 视频",
                    ":material/music_note: 音频",
                    ":material/closed_caption: 字幕",
                ],
                key="settings_tabs",
            )
            with video_tab:
                key = panels.video(preview_header)
            with audio_tab, st.container(key="audio_card"):
                audio = panels.audio()
            with sub_tab, st.container(key="caption_card"):
                captions = panels.subtitles()
    board = st.container(border=True, key="board")
    panels.story_editor(settings, generate)
    with board:
        board_tools(state.scenes)
        strip = st.container(key="shots")
        edit_board(settings, state.scenes)
    if state.script and not state.scenes:
        st.caption("创作稿已保留，可重新编排分镜。")
    cfg = {
        name: state[name]
        for name in (
            "project_name",
            "topic",
            "script",
            "synced_script",
            "role",
            "characters",
            "shot_quality",
            "video_base",
            "output_choice",
            "ref",
            "target",
            "model",
            "ratio",
            "resolution",
            "codec",
            "transition",
            "transition_duration",
            "source",
            "ordered",
            "scenes",
            "folder",
            "language",
            "paragraphs",
            "notes",
            "count",
        )
    }
    cfg.update(audio=audio, captions=captions)
    with review_area:
        review(cfg, key, save, check)
    files = preview.sources(cfg, key)
    if state.scenes:
        with strip:
            preview.filmstrip(state.scenes, files, preview.selected_index())
    with player_slot:
        preview.player(cfg, files, sub_tab)
    if "active" in state:
        progress(state.active)
    elif "result" in state:
        show_result(state.result)


try:
    main()
except (ProjectError, OSError, ValueError) as exc:
    panels.error(exc)
