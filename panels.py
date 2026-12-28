"""工作台创作控件。每个镜头使用稳定 ID，排序后仍关联原素材。"""

import os
import random
import re
import subprocess
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import streamlit as st

import ark
import media
import models
import planner
import video_api
import video_models as videos
from storage import (
    ASSETS,
    DATA,
    ROOT,
    SETTINGS,
    ProjectError,
    fingerprint,
    output_folder,
    pick_file,
    pick_folder,
    read,
    save_upload,
    write,
)

state = st.session_state
DEFAULT_CAPTIONS = {
    "enabled": True,
    "font": "微软雅黑 · 粗体",
    "position": 70,
    "mode": "整句显示",
    "pop": False,
    "color": "#FFFFFF",
    "size": 60,
    "border": "#000000",
    "stroke": 1.5,
    "background": False,
    "bg": "#000000",
    "round": False,
}
POSITIONS = {"自定义位置": None, "顶部": 10, "居中": 50, "底部": 90}
ENCODER_HELP = {
    "H.264": "默认推荐 · libx264 / CPU，兼容性好，导出 MP4",
    "HEVC": "H.265 · 适合压缩高清画面，导出 MP4",
    "HEVC (Alpha)": "透明通道 · 需要支持透明层的 x265，导出 MOV",
    "HEVC (422)": "10 位 4:2:2 · 适合后期制作，导出 MOV",
    "AV1": "高压缩率 · 软件编码耗时较长，导出 MP4",
    "RLE": "支持透明通道 · 文件较大，导出 MOV",
}


def heading(text, icon):
    st.markdown(f":material/{icon}: **{text}**")


def init():
    state.setdefault("scenes", [])
    state.setdefault("script", None)
    state.setdefault("script_version", 0)
    state.setdefault("synced_script", "")
    # 容器只向映射目录导出，不读取宿主 Windows 的文件夹设置。
    if os.name != "nt":
        state.folder = os.environ.get("VIDEO_AGENT_OUTPUT") or str(DATA / "exports")
    elif "folder" not in state:
        try:
            settings = read(SETTINGS, {})
            if not isinstance(settings, dict) or not isinstance(settings.get("folder", ""), str):
                raise ProjectError("保存位置格式无效。")
            state.folder = settings.get("folder", "")
        except ProjectError:
            state.folder = ""
            st.warning("无法读取上次保存位置，请在导出前重新选择文件夹。")
    state.setdefault("target", 30)
    state.setdefault("transition", "无转场")
    state.setdefault("transition_duration", 0.4)
    state.setdefault("audio_edits", {})
    state.setdefault("ducking", False)
    state.setdefault("ordered", True)
    state.setdefault("ratio", "16:9")
    state.setdefault("project_name", "未命名项目")
    state.setdefault("characters", [])
    state.setdefault("music_file", "")
    state.setdefault("session", 0)
    state.setdefault("model", "")
    state.setdefault("music_volume", 20)
    state.setdefault("narration_file", "")
    # 初次加载时隐藏的音频标签可能还没有返回分段按钮的值。
    if state.get("mode") not in {"上传音频", "无配音"}:
        state.mode = state.get("last_audio_mode", "无配音")
    state.setdefault("volume", 100)
    for key, value in DEFAULT_CAPTIONS.items():
        state.setdefault("sub_" + key, value)


def error(exc):
    st.error(str(exc) if isinstance(exc, (OSError, ProjectError)) else "请检查输入文件和参数。")


# 编辑器与历史任务共用的必填字段。旧版可选设置在 restore 中补默认值。
PROJECT_FIELDS = (
    "topic",
    "target",
    "model",
    "ratio",
    "resolution",
    "codec",
    "source",
    "scenes",
    "language",
    "paragraphs",
    "notes",
    "count",
)


def validate_project(cfg):
    """先校验再改会话，避免损坏的草稿把当前分镜覆盖到一半。"""
    invalid = ProjectError("项目记录不完整或版本不兼容，当前编辑内容已保留。")
    if not isinstance(cfg, dict) or not set(PROJECT_FIELDS).issubset(cfg):
        raise invalid
    for field, low, high in (("target", 1, 60), ("paragraphs", 1, 10), ("count", 0, 30)):
        if type(cfg[field]) is not int or not low <= cfg[field] <= high:
            raise invalid
    if any(
        not isinstance(cfg.get(k, ""), str)
        for k in ("topic", "notes", "model", "project_name", "video_base")
    ):
        raise invalid
    if cfg["ratio"] not in ("16:9", "9:16", "1:1") or cfg["codec"] not in tuple(media.CODECS):
        raise invalid
    if cfg["source"] not in (None, videos.LOCAL, videos.ARK, *videos.FAMILIES):
        raise invalid
    if not all(isinstance(cfg.get(k, {}), dict) for k in ("audio", "captions", "shot_notes")):
        raise invalid
    if cfg["language"] not in ("简体中文", "中文", "English", "日本語"):
        raise invalid
    if (
        cfg["source"] in videos.FAMILIES
        and cfg["model"]
        and cfg["model"] not in videos.FAMILIES[cfg["source"]]
    ):
        raise invalid
    if not isinstance(cfg.get("resolution"), str) or not isinstance(cfg.get("role", ""), str):
        raise invalid
    # 先检查会直接传给控件的值，避免重跑时才报错，覆盖未保存的编辑。
    if cfg.get("transition", "无转场") not in tuple(media.TRANSITIONS):
        raise invalid
    duration = cfg.get("transition_duration", 0.4)
    if type(duration) not in (int, float) or not 0.2 <= duration <= 1:
        raise invalid
    if not isinstance(cfg.get("ordered", True), bool):
        raise invalid
    if any(not isinstance(v, str) for v in cfg.get("shot_notes", {}).values()):
        raise invalid
    style = {**DEFAULT_CAPTIONS, **cfg.get("captions", {})}
    for field, default in DEFAULT_CAPTIONS.items():
        value = style.get(field, default)
        if type(value) is not type(default) and not (field == "stroke" and type(value) is int):
            raise invalid
    if not (0 <= style["position"] <= 100 and 24 <= style["size"] <= 120 and 0 <= style["stroke"] <= 6):
        raise invalid
    if style["mode"] not in ("整句显示", "逐词显示") or not all(
        re.fullmatch(r"#[0-9a-fA-F]{6}", style[k]) for k in ("color", "border", "bg")
    ):
        raise invalid
    audio = cfg.get("audio", {})
    for name, maximum in (("volume", 200), ("music_volume", 100)):
        level = audio.get(name, 0)
        if type(level) is not int or not 0 <= level <= maximum:
            raise invalid
    if not isinstance(audio.get("ducking", False), bool):
        raise invalid
    for field in ("voice_edit", "music_edit"):
        edit = audio.get(field, {})
        if not isinstance(edit, dict) or any(
            type(x) not in (int, float) or not 0 <= x < float("inf") for x in edit.values()
        ):
            raise invalid
    rows, roles = cfg["scenes"], cfg.get("characters", [])
    if not isinstance(rows, list) or len(rows) > 30 or not isinstance(roles, list):
        raise invalid
    for group in (rows, roles):
        seen = set()
        for item in group:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not item["id"]
                or item["id"] in seen
            ):
                raise invalid
            seen.add(item["id"])
    for row in rows:
        if type(row.get("seconds")) is not int or not 1 <= row["seconds"] <= 60:
            raise invalid
        if not isinstance(row.get("prompt"), str) or not isinstance(row.get("text", ""), str):
            raise invalid
        if row.get("cast") is not None and (
            not isinstance(row["cast"], list) or not all(isinstance(k, str) for k in row["cast"])
        ):
            raise invalid
        if not isinstance(row.get("reference", True), bool):
            raise invalid
        if row.get("revision", 0) != 0 and not isinstance(row["revision"], str):
            raise invalid
        parts = row.get("parts", [])
        if not isinstance(parts, list) or any(type(p) is not int for p in parts):
            raise invalid
        row.setdefault("media", "")
        row.setdefault("reference", True)
        row.setdefault("revision", 0)
    for role in roles:
        if not isinstance(role.get("description"), str) or not isinstance(role.get("name", ""), str):
            raise invalid
        role.setdefault("ref", "")
    files = [cfg.get("ref", ""), audio.get("file", ""), audio.get("music", "")]
    files.extend(r["media"] for r in rows)
    files.extend(r["ref"] for r in roles)
    if any(
        not isinstance(name, str) or (name and (Path(name).name != name or name == ".."))
        for name in files
    ):
        raise invalid
    script = cfg.get("script")
    if script is not None:
        if (
            not isinstance(script, dict)
            or not isinstance(script.get("sections"), list)
            or not script["sections"]
            or not isinstance(script.get("style"), str)
        ):
            raise invalid
        for part in script["sections"]:
            if not isinstance(part, dict) or not all(
                isinstance(part.get(k), str) for k in ("text", "prompt")
            ):
                raise invalid


def restore(cfg):
    validate_project(cfg)
    state.session += 1
    state.project_name = cfg.get("project_name") or cfg.get("topic", "")[:18] or "未命名项目"
    state.selected_shot = cfg.get("selected_shot")
    state.shot_notes = cfg.get("shot_notes", {})
    state.pop("movie_cache", None)
    state.script_version += 1
    state.script = cfg.get("script")
    state.synced_script = cfg.get("synced_script", "")
    state.pop("active_role", None)
    state.pop("proposal", None)
    state.pop("prompt_preview", None)
    state.pop("tail_preview", None)
    state.pop("tail_editor", None)
    state.pop("plan", None)
    for name in PROJECT_FIELDS:
        state[name] = cfg[name]
    # 兼容只有背景音乐的版本，不把当前页面的录音和字幕样式带入其他草稿。
    audio = cfg.get("audio", {})
    state.mode = "上传音频" if audio.get("mode") == "上传音频" else "无配音"
    state.narration_file = audio.get("file", "") if state.mode == "上传音频" else ""
    state.volume = audio.get("volume", 100)
    state.transition = cfg.get("transition", "无转场")
    state.transition_duration = float(cfg.get("transition_duration", 0.4))
    state.ducking = audio.get("ducking", False)
    state.audio_edits = {
        "voice_" + state.narration_file: audio.get("voice_edit", {}),
        "music_" + audio.get("music", ""): audio.get("music_edit", {}),
    }
    state.pop("mix_preview", None)
    for key, default in DEFAULT_CAPTIONS.items():
        state["sub_" + key] = cfg.get("captions", {}).get(key, default)
    state.position_name = "自定义位置"
    if media.FONTS and state.sub_font not in media.FONTS:
        state.sub_font = next(iter(media.FONTS))
    state.music_file = audio.get("music", "")
    state.music_volume = audio.get("music_volume", 20)
    if state.language == "中文":
        state.language = "简体中文"
    state.pop("import_board", None)
    state.pop("result", None)
    state["music_mode"] = "上传音乐" if state.music_file else audio.get("music_mode", "无背景音乐")
    old = {"id": uuid4().hex, "description": cfg.get("role", ""), "ref": cfg.get("ref", "")}
    state.characters = cfg.get("characters", [old] if old["description"] or old["ref"] else [])
    state.video_choice = cfg["model"] or None
    if cfg["source"] and cfg["source"] != videos.LOCAL:
        source = cfg["source"]
        if source == videos.ARK:
            gateway = "火山方舟"
        elif source in videos.NATIVE_MODELS:
            gateway = source
        else:
            gateway = "Modelflare"
        state["video_url_" + gateway] = cfg.get("video_base", ark.implicit_base(source))
    state.last_source = cfg["source"]
    state.last_model = cfg["model"]
    state.output_choice = cfg.get("output_choice", cfg["resolution"])
    state.shot_quality = cfg.get("shot_quality") or (
        cfg["resolution"] if cfg["source"] == videos.ARK else videos.default_resolution(cfg["source"])
    )
    state["ordered"] = cfg.get("ordered", True)
    for item in state.scenes:
        item.setdefault("text", "")
        for field in ("text", "prompt", "seconds", "reference", "cast", "changes_"):
            state.pop(field + item["id"], None)


def folder_panel():
    with st.popover("保存位置", icon=":material/folder_open:", width="stretch"):
        if os.name != "nt":
            st.text(f"容器导出目录 · {state.folder}")
            st.caption("默认映射到项目的「成片」文件夹。也可在任务管理中下载成片。")
            return
        st.caption("成片导出目录")
        if st.button(
            "更换文件夹" if state.folder else "选择文件夹",
            icon=":material/folder_open:",
            width="stretch",
        ):
            try:
                choice = pick_folder(state.folder)
                if choice:
                    selected = str(output_folder(choice))
                    write(SETTINGS, {"folder": selected})
                    state.folder = selected
                    st.toast("保存位置已更新")
            except subprocess.SubprocessError:
                st.error("未能打开 Windows 文件夹选择器，请重试。")
            except (OSError, ProjectError) as exc:
                error(exc)
        if state.folder:
            st.text("已选文件夹 · " + (Path(state.folder).name or Path(state.folder).anchor))
            if st.button("打开文件夹", width="stretch"):
                try:
                    os.startfile(output_folder(state.folder))
                except (OSError, ProjectError) as exc:
                    error(exc)
        else:
            st.caption("首次导出前请选择文件夹，之后会记住你的选择。")


# 与 Streamlit 使用同一份前端模块。加载失败时不挂载会报错的控件。
# 探测只传递布尔状态，不通过组件传输文件或接收本机路径。
_uploader = next(
    (Path(st.__file__).parent / "static" / "static" / "js").glob("FileUploader.*.js"), None
)
_probe = st.components.v2.component(
    "nivo_upload_check",
    js="""
export default function({data, setStateValue}) {
    let active = true;
    const url = new URL(data, document.baseURI).href;
    import(url).then(
        () => { if (active) setStateValue("ready", true); },
        () => { /* 保留本地选择器。初次渲染失败时不触发额外重跑。 */ }
    );
    return () => { active = false; };
}
""",
)


def upload_check():
    # 容器无法打开宿主机的 Windows 对话框，直接使用浏览器上传。
    if os.name != "nt":
        state.browser_upload = True
        return
    state.browser_upload = False
    if _uploader:
        with st.container(key="upload_probe"):
            result = _probe(
                key="upload_check", data="static/js/" + _uploader.name, on_ready_change=lambda: None
            )
            state.browser_upload = result.ready is True


def choose_file(label, key, types, limit):
    if state.browser_upload:

        def changed():
            # 只有明确点掉文件才移除素材，切换音乐来源或恢复草稿时保留原文件。
            state["removed_" + key] = state.get(key) is None

        return st.file_uploader(label, type=types, key=key, max_upload_size=limit, on_change=changed)
    st.caption(label)
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        clicked = st.button("选择文件", key="win_" + key, icon=":material/folder_open:")
        st.caption("/".join(t.upper() for t in types if t != "jpeg") + f" · 最大 {limit} MB")
    if not clicked:
        return None
    try:
        path = pick_file(types)
        if not path:
            return None
        if path.suffix.lower().lstrip(".") not in types or not path.is_file():
            raise ProjectError("请选择列表中的文件格式。")
        if not 0 < path.stat().st_size <= limit * 1024**2:
            raise ProjectError(f"文件为空或超过 {limit} MB，请重新选择。")
        from io import BytesIO

        item = BytesIO(path.read_bytes())
        item.name = path.name
        item.file_id = uuid4().hex
        return item
    except (OSError, subprocess.SubprocessError, ProjectError) as exc:
        st.error(str(exc) if isinstance(exc, ProjectError) else "无法打开所选文件，请检查权限后重试。")
        return None


def upload(label, key, types, saved):
    widget = f"{key}_{state.session}_{state.get('version_' + key, 0)}"
    item = choose_file(label, widget, types, 10 if key.startswith("role_pic") else 200)
    marker = "uploaded_" + widget
    if item and state.get(marker) != item.file_id:
        try:
            candidate = save_upload(item)
            kind = "audio" if key in {"dub", "bgmusic"} else "video"
            duration = media.inspect(ASSETS / candidate, kind)
            if key.startswith("media") and duration and candidate != saved:
                # 编辑器按整秒编排，仅在更换视频时采用素材时长，之后允许手动覆盖。
                state.clip_length = (key.removeprefix("media"), duration)
            saved = candidate
            state[marker] = item.file_id
        except (OSError, ValueError, SyntaxError):
            st.error("无法读取该文件，请检查格式或重新选择。")
    elif item is None and state.pop("removed_" + widget, False):
        state.pop(marker, None)
        return ""
    return saved


def replace_board(rows, keep_script=False):
    if not keep_script:
        state.script = None
        state.synced_script = ""
        state.pop("proposal", None)
    state.scenes = rows
    state.selected_shot = rows[0]["id"] if rows else None
    state.pop("shot_notes", None)
    state.pop("prompt_preview", None)
    state.pop("tail_preview", None)
    state.pop("tail_editor", None)
    state.pop("plan", None)
    st.rerun()


def credentials(provider, default, env, kind):
    # 更换根地址时使用独立输入框，服务商的环境变量只用于原厂地址。
    endpoint = kind + "_url_" + provider
    address = state.setdefault(endpoint, default).strip().rstrip("/")
    secret = st.text_input(
        "API Key",
        type="password",
        autocomplete="off",
        key=kind + "_key_" + fingerprint([provider, address]),
    ).strip()
    base_help = "如使用兼容接口，请先改地址，再填写该接口的密钥。"
    if kind == "video":
        base_help = "请使用与 API Key 的签发站点或工作空间相匹配的地址。改地址后，再填写对应密钥。"
        international = videos.LEGACY_NATIVE_BASES.get(provider)
        if provider == videos.MINIMAX_API:
            international = "https://api.minimax.io"
        if international:
            base_help += f"\n\n中国站 `{default}`，国际站 `{international}`。"
    url = (
        st.text_input("Base URL", key=endpoint, help=base_help)
        .strip()
        .rstrip("/")
    )
    if address != url:
        st.rerun()
    if env and url == default and not secret:
        secret = os.getenv(env, "").strip()
        if secret:
            st.caption("已读取环境变量 " + env)
    return url, secret


def connection(provider, base, key, selected, source=None):
    """同步与测试共用目录请求。失败不覆盖上次成功的列表，也不提交生成任务。"""
    token = "catalog_" + fingerprint([provider, base, key])
    if source in videos.NATIVE_MODELS:
        if st.button("测试模型连接", key="test_" + provider, width="stretch"):
            try:
                with st.spinner("正在做只读连接检查…"):
                    video_api.connection(source, ark.validate_base(base), key)
            except ProjectError as exc:
                state.pop(token, None)
                error(exc)
            else:
                state[token] = datetime.now().strftime("%m-%d %H:%M")
        if state.get(token):
            check_type = "账户接口" if source == videos.KLING_AI else "只读接口"
            st.success(f"{check_type}连接成功。具体模型开通状态请查看服务商控制台。")
        st.caption("模型列表依据官方 API 文档。连接测试执行只读查询，不会创建生成任务。")
        return []
    a, b = st.columns(2)
    test = a.button("测试模型连接", key="test_" + provider, width="stretch")
    sync = b.button("同步模型", key="sync_" + provider, width="stretch", icon=":material/sync:")
    info = state.get(token)
    if test or sync:
        try:
            with st.spinner("正在读取模型目录…"):
                names = (
                    ark.catalog(key, base)["models"] if source == videos.ARK else models.catalog(provider, base, key)
                )
            info = state[token] = (names, datetime.now().strftime("%m-%d %H:%M"))
        except ProjectError as exc:
            error(exc)
        else:
            if test and selected and videos.account_model(selected) not in names:
                st.warning("目录已连接，未列出当前模型。请核对名称或接入点权限。")
            elif test:
                st.success("目录连接成功" + ("，已找到该模型。" if selected else "。"))
    if info:
        st.caption(f"已同步 {len(info[0])} 项 · {info[1]} · 仅查询目录，不发起生成")
        return info[0]
    return []


def config_title(name):
    left, right = st.columns([3, 1], vertical_alignment="center")
    left.write("**" + name + "**")
    right.caption("✓ 已选")


def text_config(provider):
    if not provider:
        return "", "", ""
    base, preset, env = models.PRESETS[provider]
    with st.expander(
        provider + " · 文案配置",
        expanded=not bool(os.environ.get(env)),
        key="provider_config_" + provider,
    ):
        config_title(provider)
        url, secret = credentials(provider, base, env, "text")
        slot = st.empty()
        field = "llm_" + fingerprint([provider, url])
        names = connection(provider, url, secret, state.get(field, preset))
        options = names or [preset, *models.ALTERNATIVES.get(provider, [])]
        current = state.get(field, preset)
        if current and current not in options:
            options = [*options, current]
        model = slot.selectbox(
            "模型名称",
            options,
            key=field,
            index=options.index(current) if current else None,
            accept_new_options=True,
            help="可输入模型 ID。填写密钥后点击同步，获取此账号的模型目录。",
        )
        if not names:
            st.caption("当前为预设列表，填写密钥后可同步账号模型。")
        elif model and model not in names:
            st.caption("当前名称未出现在目录中，可下拉选择已同步的模型。")
        return url, model or "", secret


def characters():
    with st.container(horizontal=True, vertical_alignment="center", key="role_header"):
        st.markdown("**角色管理**", width="stretch")
        add_role = st.button("添加角色", icon=":material/add:", type="tertiary", key="add_role")
    if add_role:
        state.active_role = uuid4().hex
        state.characters.append({"id": state.active_role, "name": "", "description": "", "ref": ""})
    roles = state.characters
    if not roles:
        st.caption("添加角色后，可为每个人填写设定、上传参考图，再按镜头选角。")
        state.role = state.ref = ""
        return
    with st.container(key="cast_list"):
        # 活动卡片放在最上面，其余角色的编号、引用顺序和 ID 都不变。
        for i, role in sorted(
            enumerate(roles, 1), key=lambda p: p[1]["id"] != state.get("active_role")
        ):
            uid = role["id"]
            active = state.get("active_role") == uid
            prefix = f"{state.session}_{uid}"
            if active:
                role["name"] = state.get("name_" + prefix, role.get("name", ""))
                role["description"] = state.get("description_" + prefix, role["description"])
            with st.container(border=True, key="character_" + uid):
                path = ASSETS / role["ref"]
                picture = bool(role["ref"] and path.is_file())
                preview, title, remove = st.columns([1, 4.8, 1], vertical_alignment="center")
                if picture:
                    preview.image(str(path), width=36)
                else:
                    preview.html(f'<div class="actor-id">{i:02d}</div>')
                name = role.get("name", "").strip() or role["description"].strip()[:8]
                label = name or f"角色 {i:02d}"
                if role["ref"] and not picture:
                    label += " · 图片丢失"
                if title.button(
                    label,
                    key="fold_" + uid,
                    icon=":material/expand_less:" if active else ":material/chevron_right:",
                    icon_position="right",
                    type="tertiary",
                    width="stretch",
                ):
                    state.active_role = None if active else uid
                    st.rerun()
                if remove.button(
                    "",
                    icon=":material/delete:",
                    key="remove_" + uid,
                    help="删除该角色",
                    width="stretch",
                ):
                    roles.pop(i - 1)
                    for scene in state.scenes:
                        if scene.get("cast") is not None:
                            scene["cast"] = [k for k in scene["cast"] if k != uid]
                    st.rerun()
                if not active:
                    continue
                role["name"] = st.text_input(
                    "角色名称",
                    role.get("name", ""),
                    key="name_" + prefix,
                    placeholder="例如，林夏（童年）",
                    max_chars=32,
                )
                role["description"] = st.text_area(
                    "角色设定",
                    role["description"],
                    key="description_" + prefix,
                    placeholder="外貌、服装、年龄、人物关系，例如与角色 01 是同一个人的不同年龄",
                    height=90,
                )
                upload_id = "role_pic_" + uid
                ref = upload("角色参考图（可选）", upload_id, ["jpg", "png", "jpeg"], role["ref"])
                if ref != role["ref"]:
                    role["ref"] = ref
                    st.rerun()
                if role["ref"]:
                    if not picture:
                        st.warning("参考图丢失，请移除或重新上传。")
                    if st.button("移除参考图", key="clear_pic_" + uid):
                        role["ref"] = ""
                        state["version_" + upload_id] = state.get("version_" + upload_id, 0) + 1
                        st.rerun()
    state.role = "\n".join(
        f"角色{i}：{planner.role_text(r)}" for i, r in enumerate(roles, 1) if planner.role_text(r)
    )
    state.ref = next((r["ref"] for r in roles if r["ref"]), "")
    if state.ref:
        st.caption("AI 按文字设定选角。方舟可使用角色参考图，Vidu Q2 Pro / Turbo 可使用一张首帧图。")


def writing():
    heading("创作设定", "auto_awesome")
    providers = list(models.PRESETS)
    prior = state.get("provider")
    provider = models.PROVIDER_ALIASES.get(prior, prior)
    if prior != provider or (provider is not None and provider not in providers):
        state.provider = provider if provider in providers else None
    provider = st.selectbox(
        "文案模型", providers, key="provider", index=None, placeholder="请选择模型"
    )
    url, model, secret = text_config(provider)
    st.text_area(
        "创作主题", key="topic", placeholder="想拍什么？例如，清晨穿过城市的第一班地铁", height=96
    )
    characters()
    with st.expander("高级设置", icon=":material/settings:"):
        st.selectbox("文案语言", ["简体中文", "English", "日本語"], key="language")
        st.slider("文案段落数量", 1, 10, key="paragraphs")
        st.number_input("分镜数量（0 为自动）", 0, 30, key="count")
        st.text_area("创作要求", key="notes", placeholder="节奏、光影、镜头运动和叙事风格")
        st.caption("段落决定文案和提示词的份数，分镜决定要生成几段画面。")
    generate = st.button(
        "用 AI 生成分镜", icon=":material/auto_awesome:", type="primary", width="stretch"
    )
    return (provider, url, model, secret), generate


def story_inputs():
    # 防止预览期间切换模型、改动文案或编辑镜头后误用过时的替换内容。
    return fingerprint(
        [
            state.topic,
            state.characters,
            state.script,
            state.target,
            state.count,
            state.paragraphs,
            state.notes,
            state.language,
            state.ratio,
            state.source,
            state.model,
            state.scenes,
        ]
    )


def generate_board(settings, rebuild=False):
    provider, url, model, secret = settings
    try:
        if not provider:
            raise ProjectError("请先选择文案模型并完成配置。")
        with st.spinner("正在编排镜头与出镜角色…" if rebuild else "正在生成创作稿与分镜…"):
            script, rows = planner.plan(
                url,
                model,
                secret,
                state.topic,
                state.characters,
                state.language,
                state.paragraphs,
                state.count,
                state.target,
                state.notes,
                state.ratio,
                provider,
                videos.limit(state.source, state.model),
                state.script if rebuild else None,
            )
        if rebuild:
            # 按原镜号保留本地素材和显式选角。确认后才替换下方编辑内容。
            for row, previous in zip(rows, state.scenes):
                for field in ("id", "media", "reference", "revision"):
                    row[field] = previous[field]
                if previous.get("manual_cast"):
                    row.update(cast=previous["cast"], manual_cast=True)
        if state.scenes or state.script:
            state.proposal = {
                "script": script,
                "rows": rows,
                "rebuild": rebuild,
                "inputs": story_inputs(),
            }
        else:
            apply_story(script, rows)
    except ProjectError as exc:
        error(exc)


def apply_story(script, rows):
    # 切换到新分镜会触发整页重跑，在下一轮显示一次完成提示。
    state.story_notice = f"已生成 {len(script['sections'])} 段文案、{len(rows)} 个分镜，共 {sum(row['seconds'] for row in rows)} 秒"
    state.script = script
    state.script_version += 1
    state.synced_script = fingerprint(script)
    state.pop("proposal", None)
    state.pop("import_board", None)
    for row in rows:
        for field in ("text", "prompt", "seconds", "reference", "cast", "changes_"):
            state.pop(field + row["id"], None)
    replace_board(rows, keep_script=True)


def story_editor(settings, generate):
    if notice := state.pop("story_notice", None):
        st.toast(notice, icon=":material/check_circle:")
    script = state.script
    rebuild = False
    if script:
        sections = script["sections"]
        version = str(state.script_version)
        with st.expander(
            f"创作文案与提示词 · {len(sections)} 段",
            expanded=False,
            key="story_" + version,
            icon=":material/article:",
        ):
            words, prompts, style = st.tabs(["完整文案", "分段提示词", "整体风格与一致性"])
            columns = min(2, len(sections))
            word_columns = words.columns(columns)
            prompt_columns = prompts.columns(columns)
            for i, part in enumerate(sections, 1):
                matches = [f"{j:02d}" for j, s in enumerate(state.scenes, 1) if i in s.get("parts", [])]
                tag = "镜头 " + "、".join(matches) if matches else "尚未对应镜头"
                for panel, field, label in (
                    (word_columns[(i - 1) % columns], "text", "文案"),
                    (prompt_columns[(i - 1) % columns], "prompt", "提示词"),
                ):
                    part[field] = panel.text_area(
                        f"第 {i} 段{label}　·　{tag}",
                        part[field],
                        key=f"story_{version}_{field}_{i}",
                        height=85 if field == "text" else 110,
                    )
            script["style"] = style.text_area(
                "全片色调、画风、人物一致性和运镜", script["style"], key="style_" + version
            )
            if fingerprint(script) != state.synced_script:
                st.info("创作稿已修改，当前镜头仍保留原内容。确认重新编排后，修改才会用于视频。")
            st.caption(
                "重新编排会调用文案模型，沿用当前创作稿和高级设置中的分镜数量。重新生成整篇请点「用 AI 生成分镜」。"
            )
            copy, export, update = st.columns([1, 1, 2])
            content = planner.script_text(script)
            with copy.popover("复制全文", width="stretch"):
                st.caption("点击文本右上角的复制图标。")
                st.code(content, language=None, wrap_lines=True)
            export.download_button(
                "导出创作稿", content.encode("utf-8-sig"), "创作稿.txt", "text/plain", width="stretch"
            )
            rebuild = update.button("根据修改重新编排分镜", icon=":material/refresh:", width="stretch")
    if generate or rebuild:
        state.pop("proposal", None)
        generate_board(settings, rebuild)
    if state.get("proposal"):
        pending = state.proposal
        if pending["inputs"] != story_inputs():
            state.pop("proposal")
            st.warning("创作内容或镜头设置已改变，原预览已取消，现有分镜已保留。")
            return
        rows = pending["rows"]
        with st.container(border=True):
            st.markdown(
                f"**预览已生成 · {len(pending['script']['sections'])} 段文案、{len(rows)} 个分镜，共 {sum(r['seconds'] for r in rows)} 秒 · 待确认**"
            )
            st.caption(
                "确认后替换现有镜头文字，按相同镜号保留本地素材与手动选角，超出新镜头数的旧镜头会移除。"
                if pending["rebuild"]
                else "确认后替换整份创作稿和分镜，包括现有镜头的素材关联。"
            )
            with st.expander("预览替换内容"):
                st.text(planner.script_text(pending["script"]))
                for i, row in enumerate(rows, 1):
                    st.text(f"镜头 {i:02d} · {row['seconds']} 秒\n{row['text']}\n{row['prompt']}")
            yes, no = st.columns(2)
            if yes.button("确认替换", width="stretch", type="primary"):
                apply_story(pending["script"], rows)
            if no.button("保留原稿", width="stretch"):
                state.pop("proposal")
                st.rerun()


def quality_label(value):
    return {"2k": "2K", "4k": "4K", "1440p": "2K · 1440p", "2160p": "4K · 2160p"}.get(value, value)


def video(preview_header):
    source = st.selectbox(
        "视频服务商",
        [videos.ARK, *videos.FAMILIES, videos.LOCAL],
        format_func=videos.service_label,
        index=None,
        placeholder="请选择服务商",
        key="source",
    )
    if state.get("last_source") != source:
        state.video_choice = None
        state.shot_quality = None
        state.last_source = source
    key = ""
    state.model = ""
    state.video_base = ""
    if not source:
        st.selectbox(
            "视频模型", [""], index=None, placeholder="先选择服务商", disabled=True, key="empty_video"
        )
    elif source != videos.LOCAL:
        native = source == videos.ARK
        default = ark.default_base(source)
        if source in videos.NATIVE_CONFIG:
            provider = source
            env = videos.NATIVE_CONFIG[source][1]
        else:
            provider = "火山方舟" if native else "Modelflare"
            env = "ARK_API_KEY" if native else "MODELFLARE_VIDEO_API_KEY"
        with st.expander(provider + " · 视频配置", expanded=True, key="video_config_" + provider):
            config_title(provider)
            base, key = credentials(provider, default, env, "video")
            if base != default:
                try:
                    ark.validate_base(base)
                except ProjectError as exc:
                    error(exc)
                    base = ""
                    key = ""
            state.video_base = base
            slot = st.empty()
            selected = state.get("video_choice")
            names = connection(provider, base, key, selected, source)
            options = dict(videos.ARK_OPTIONS if native else videos.FAMILIES[source])
            if native:
                for name in names:
                    if name.startswith(
                        ("doubao-seedance-2-0", "doubao-seedance-2-5", "doubao-seedance-2-6")
                    ):
                        options.setdefault(name, name)
                if selected:
                    options.setdefault(selected, selected)
            if names:
                options = dict(sorted(options.items(), key=lambda p: videos.account_model(p[0]) not in names))
            state.model = (
                slot.selectbox(
                    "视频模型",
                    list(options),
                    key="video_choice",
                    index=None,
                    placeholder="",
                    format_func=lambda x: options.get(x, x),
                    accept_new_options=native,
                    help="可选模型或输入方舟接入点 ID。" if native else "仅显示本工具已适配的模型。",
                )
                or ""
            )
            if state.model:
                st.caption("模型名称 · " + videos.account_model(state.model))
                if names and videos.account_model(state.model) not in names:
                    st.warning("账号目录未列出当前模型，请核对权限。")
        if state.model:
            choices = videos.resolutions(source, state.model)
            if state.get("shot_quality") not in choices:
                state.shot_quality = videos.default_resolution(source, state.model)
            st.selectbox("分镜生成分辨率", choices, key="shot_quality", format_func=quality_label)
            if not state.model.startswith("ep-"):
                lowest, highest = quality_label(choices[0]), quality_label(choices[-1])
                st.caption(
                    f"原生分辨率固定为 {lowest}。" if len(choices) == 1
                    else f"原生分辨率最低 {lowest}，最高 {highest}。"
                )
            if state.model.startswith("ep-"):
                st.caption("接入点未标明底层模型，按通用 720p 提交。")
            elif source in videos.GATEWAY_MODELS:
                st.caption("文生视频 · 每镜生成 5 秒，按分镜时长裁切。")
            elif source == videos.BAILIAN and (
                state.model.startswith(("happy", "wan3", "wan2.7"))
            ) and ".maas.aliyuncs.com" not in state.video_base:
                st.caption("如模型提示需要工作空间端点，请把 Base URL 改为百炼控制台给出的地域工作空间地址。")
            elif source == videos.VIDU and state.model in videos.IMAGE_REQUIRED:
                st.caption("图生视频 · 每镜选择一个带参考图的角色，并启用参考图作为首帧。")
            elif source == videos.PIXVERSE and state.model == "v5.5" and base == default:
                st.caption("V5.5 的档位来自国际站文档。拍我中国站的文生视频可选 V7。")
            elif state.model == videos.SEEDANCE_DRAFT:
                st.caption("仅生成 480p 样片，可预览、拼接和导出样片。")
            elif source == videos.MINIMAX_API and state.model.startswith("MiniMax-Hailuo"):
                st.caption("按接口生成 6 秒素材。本地按成片比例裁切。")
    st.checkbox("按分镜顺序播放", key="ordered", help="关闭后可在「分镜工具」中点击「随机重排分镜」。")
    with preview_header:
        title, a, b = st.columns([5, 1.2, 1.6], vertical_alignment="center")
        title.markdown(":material/slideshow: **画面预览**")
        a.selectbox("视频比例", ["16:9", "9:16", "1:1"], key="ratio", label_visibility="collapsed")
    outputs = ["480p", "720p", "768p", "1080p", "1440p", "2160p"]
    if state.model:
        outputs.insert(0, "跟随分镜")
        if not state.get("last_model") and not state.get("manual_output"):
            state.output_choice = "跟随分镜"
    else:
        state.shot_quality = None
    if state.get("output_choice") not in outputs:
        state.output_choice = outputs[0] if state.model else "1080p"
    state.last_model = state.model

    def output_changed():
        state.manual_output = state.output_choice != "跟随分镜"

    output = b.selectbox(
        "成片分辨率",
        outputs,
        key="output_choice",
        format_func=quality_label,
        on_change=output_changed,
        label_visibility="collapsed",
    )
    native_size = {"2k": "1440p", "4k": "2160p"}.get(state.shot_quality, state.shot_quality)
    state.resolution = native_size if output == "跟随分镜" else output
    width, height = media.dimensions(state)
    st.caption(
        f"成片 {width} × {height}"
        + (" · 本地缩放，不改变模型生成规格" if native_size and native_size != state.resolution else "")
    )
    st.slider("目标成片时长（秒）", 1, 60, key="target")
    effect, duration = st.columns([3, 2])
    effect.selectbox(
        "转场效果",
        list(media.TRANSITIONS),
        key="transition",
        help="从上一镜的最后一帧过渡到下一镜，字幕按原镜头切换。",
    )
    duration.number_input(
        "转场时长（秒）",
        0.2,
        1.0,
        step=0.1,
        format="%.1f",
        key="transition_duration",
        disabled=state.transition == "无转场",
    )
    if state.transition != "无转场":
        st.caption("两镜之间生效，最多占下一镜时长的一半，不缩短成片。")
    st.selectbox(
        "视频编码器",
        list(media.CODECS),
        key="codec",
        format_func=lambda c: "H.264（默认推荐）" if c == "H.264" else c,
    )
    st.caption(ENCODER_HELP[state.codec])
    try:
        media.check_codec(state.codec)
    except ProjectError as exc:
        error(exc)
    return key


def edit_audio(kind, filename, label):
    """按音轨和素材分别记住剪辑点，替换文件不会带入上一段的时间范围。"""
    if not filename or not (ASSETS / filename).is_file():
        return {}
    try:
        length = media.audio_length(ASSETS / filename)
    except (ProjectError, OSError, ValueError) as exc:
        error(exc)
        return {}
    length = round(length, 3)
    token = kind + "_" + filename
    values = state.audio_edits.get(token, {})
    edited = {}
    with st.expander(label + "裁剪与淡入淡出"):
        left, right = st.columns(2)
        for col, key, title, default, limit in (
            (left, "start", "开始（秒）", 0.0, length),
            (right, "end", "结束（秒）", length, length),
            (left, "fade_in", "淡入（秒）", 0.0, 60.0),
            (right, "fade_out", "淡出（秒）", 0.0, 60.0),
        ):
            widget = f"trim_{state.session}_{token}_{key}"
            state.setdefault(widget, float(values.get(key, default)))
            edited[key] = col.number_input(title, 0.0, limit, step=0.1, format="%.3f", key=widget)
        span = edited["end"] - edited["start"]
        if round(span, 3) < 0.01:
            st.error("结束时间应晚于开始时间，至少保留 0.01 秒。")
        elif kind == "voice" and span > 60:
            st.warning("配音最多 60 秒，请缩短选中片段。")
        else:
            note = "片段循环至片尾，整段只淡入淡出一次。" if kind == "music" else "从成片开头播放一次。"
            st.caption(f"已选 {span:.2f} 秒 · {note}")
    state.audio_edits[token] = edited
    return edited


def audio():
    mode = st.segmented_control(
        "配音方式", ["上传音频", "无配音"], key="mode", required=True, width="stretch"
    )
    state.last_audio_mode = mode
    if mode == "上传音频":
        state.narration_file = upload(
            "上传配音文件", "dub", ["mp3", "wav", "m4a", "aac", "flac"], state.narration_file
        )
        if state.narration_file and (ASSETS / state.narration_file).is_file():
            st.audio(str(ASSETS / state.narration_file))
            if st.button("移除配音", key="clear_dub"):
                state.narration_file = ""
                state.version_dub = state.get("version_dub", 0) + 1
                st.rerun()
    voice_file = state.narration_file if mode == "上传音频" else ""
    voice_edit = edit_audio("voice", voice_file, "配音")
    st.slider("配音音量", 0, 200, step=5, format="%d%%", key="volume", disabled=mode == "无配音")
    config = {"mode": mode, "volume": state.volume, "file": voice_file, "voice_edit": voice_edit}
    st.divider()
    music = st.selectbox(
        "背景音乐来源", ["无背景音乐", "上传音乐", "从本地曲库随机选取"], key="music_mode"
    )
    chosen = ""
    if music == "上传音乐":
        chosen = upload(
            "上传背景音乐", "bgmusic", ["mp3", "wav", "m4a", "flac", "aac"], state.music_file
        )
        state.music_file = chosen
    elif music == "从本地曲库随机选取":
        options = [
            p
            for p in (ROOT / "音乐").glob("*")
            if p.suffix.lower() in {".mp3", ".wav", ".m4a", ".flac"}
        ]
        if options:
            if st.button("换一首") or state.get("song") not in options:
                state.song = random.choice(options)
            chosen = save_upload_from_library(state.song)
        else:
            st.caption(f"将自己的曲目放入 {ROOT / '音乐'} 后刷新。")
    if chosen and (ASSETS / chosen).is_file():
        st.audio(str(ASSETS / chosen))
        if music == "上传音乐" and st.button("移除背景音乐", key="clear_bgm"):
            state.music_file = ""
            state.version_bgmusic = state.get("version_bgmusic", 0) + 1
            st.rerun()
    music_edit = edit_audio("music", chosen, "音乐")
    st.slider("背景音乐音量", 0, 100, step=5, format="%d%%", key="music_volume", disabled=not chosen)
    both = bool(voice_file and chosen and state.volume and state.music_volume)
    ducking = st.checkbox(
        "人声出现时自动降低背景音乐音量",
        key="ducking",
        disabled=not both,
        help="配音和背景音乐均有声时可用。根据配音轨响度降低音乐音量，停顿时逐渐恢复。建议使用干净的人声录音。",
    )
    config.update(
        music=chosen,
        music_volume=state.music_volume,
        music_mode=music,
        music_edit=music_edit,
        ducking=ducking and both,
    )
    if voice_file or chosen:
        rows = state.scenes or [{"seconds": state.target}]
        token = fingerprint([config, [s["seconds"] for s in rows]])
        if state.get("mix_preview", (None,))[0] != token:
            state.pop("mix_preview", None)
        if st.button(
            "试听混音",
            icon=":material/headphones:",
            width="stretch",
            help="上方播放器试听原文件。这里按成片时长试听裁剪、音量和淡入淡出，无分镜时使用目标时长。",
        ):
            try:
                state.mix_preview = (token, media.audio_preview(rows, config))
            except (ProjectError, ValueError, OSError) as exc:
                error(exc)
        if "mix_preview" in state:
            st.audio(state.mix_preview[1], format="audio/wav")
    else:
        state.pop("mix_preview", None)
    return config


def save_upload_from_library(path):
    from io import BytesIO

    buffer = BytesIO(path.read_bytes())
    buffer.name = path.name
    return save_upload(buffer)


def reset_captions():
    for key, value in DEFAULT_CAPTIONS.items():
        state["sub_" + key] = value
    state.position_name = "自定义位置"


def subtitles():
    if not media.FONTS:
        st.warning("未找到支持的中文字体，字幕暂不可用。请安装微软雅黑、黑体或宋体后重启。")
        return dict(DEFAULT_CAPTIONS, enabled=False)
    enabled = st.toggle("启用字幕", key="sub_enabled")
    disabled = not enabled
    if state.sub_font not in media.FONTS:
        state.sub_font = next(iter(media.FONTS))
    st.selectbox("字幕字体", list(media.FONTS), key="sub_font", disabled=disabled)
    # 下拉列表和当前值都使用对应字体预览，导出使用同一字体文件。
    rules = []
    for i, label in enumerate(media.FONTS):
        family = label.split(" · ")[0]
        weight = 700 if "粗体" in label else 300 if "细体" in label else 400
        css = f'font-family:"{family}",sans-serif!important;font-weight:{weight}!important;font-size:17px!important'
        rules.append(
            f'body:has(.st-key-sub_font input[aria-expanded=true]) [role=option][data-key="{i}"] [data-item-hl] {{{css}}}'
        )
        if label == state.sub_font:
            rules.append(f".st-key-sub_font input {{{css}}}")
    st.html("<style>" + "".join(rules) + "</style>")
    align, offset = st.columns(2)
    pos = align.selectbox("字幕位置", list(POSITIONS), key="position_name", disabled=disabled)
    if POSITIONS[pos] is not None:
        state.sub_position = POSITIONS[pos]
    offset.number_input(
        "距顶部（%）", 0, 100, key="sub_position", disabled=disabled or POSITIONS[pos] is not None
    )
    display, effect = st.columns(2)
    display.selectbox("字幕显示方式", ["整句显示", "逐词显示"], key="sub_mode", disabled=disabled)
    effect.selectbox(
        "字幕入场动画",
        [False, True],
        format_func=lambda v: "弹入" if v else "无动画",
        key="sub_pop",
        disabled=disabled,
    )
    a, b = st.columns([1, 2])
    a.color_picker("字幕颜色", key="sub_color", disabled=disabled)
    b.slider("字幕大小", 24, 120, key="sub_size", disabled=disabled)
    a, b = st.columns([1, 2])
    a.color_picker("描边颜色", key="sub_border", disabled=disabled)
    b.slider("描边粗细", 0.0, 6.0, step=0.25, key="sub_stroke", disabled=disabled)
    a, b = st.columns(2)
    back = a.toggle("字幕背景", key="sub_background", disabled=disabled)
    b.color_picker("字幕背景颜色", key="sub_bg", disabled=disabled or not back)
    if back:
        st.checkbox("圆角半透明背景", key="sub_round", disabled=disabled)
    else:
        state.sub_round = state.get("sub_round", False)
    st.button("恢复默认字幕设置", on_click=reset_captions, width="stretch")
    return {k: state["sub_" + k] for k in DEFAULT_CAPTIONS}
