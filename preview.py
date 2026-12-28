"""分镜条与本地预览。只读取已有素材，预览渲染不会触发模型请求或写入导出目录。"""

import base64
import io
import tempfile
from functools import lru_cache
from pathlib import Path

import streamlit as st
from PIL import Image

import ark
import media
from storage import ASSETS, ROOT, ProjectError, fingerprint

state = st.session_state
COVER = ROOT / "cover.png"
_component = st.components.v2.component(
    "nivo_preview", js=(ROOT / "preview.js").read_text(encoding="utf-8")
)


def selected_index():
    for i, shot in enumerate(state.scenes):
        if shot["id"] == state.get("selected_shot"):
            return i
    return 0


def pick(uid):
    if uid and uid != state.get("selected_shot") and any(s["id"] == uid for s in state.scenes):
        state.selected_shot = uid
        st.rerun()


def sources(cfg, key):
    # 仅对已核对的快照显示现有模型缓存，不凭相似提示词复用其他项目的镜头。
    plan = state.get("plan")
    if plan and plan["identity"] != fingerprint([cfg, fingerprint(key)]):
        plan = None
    files = []
    for i, row in enumerate(cfg["scenes"]):
        path = ASSETS / row["media"] if row["media"] else None
        if not path and plan and plan["actions"][i] == "复用":
            path = ark.paths(plan["specs"][i])[1]
        files.append(path if path and path.is_file() else None)
    return files


@lru_cache(maxsize=60)
def thumbnail(path):
    stream = io.BytesIO()
    media.preview_background(path, 352, 198).convert("RGB").save(stream, "JPEG", quality=83)
    return "data:image/jpeg;base64," + base64.b64encode(stream.getvalue()).decode("ascii")


def filmstrip(rows, files, active):
    cards = []
    for row, path in zip(rows, files):
        image = ""
        if path:
            try:
                image = thumbnail(path)
            except (OSError, ValueError):
                pass
        cards.append(
            {
                "id": row["id"],
                "seconds": row["seconds"],
                "image": image,
                "hint": (row.get("text", "").strip() or row["prompt"].strip())[:36],
                "label": "素材不可用"
                if row["media"] and not image
                else ("待生成" if row["prompt"].strip() else "待添加素材"),
            }
        )
    result = _component(
        key="filmstrip",
        data={"kind": "strip", "cards": cards, "active": active},
        on_pick_change=lambda: None,
    )
    pick(result.pick)


def proxy(cfg, paths, lengths, voice, webm=False):
    """中央播放器仅预览画面、转场和混音，不改动正式导出的字幕配置。"""
    preview_cfg = dict(cfg, codec="H.264", resolution="360p", captions={"enabled": False})
    effect, _ = media.transition_settings(cfg)
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        clips = []
        blank = work / "blank.png"
        if None in paths:
            Image.new("RGB", (16, 16), "#101626").save(blank)
        previous = None
        for i, (row, source, seconds) in enumerate(zip(cfg["scenes"], paths, lengths)):
            target = work / f"shot-{i}.mp4"
            tail = work / f"tail-{i}.png" if effect and i + 1 < len(paths) else None
            media.render_scene(source or blank, row, seconds, preview_cfg, target, previous, tail)
            clips.append(target)
            previous = tail
        final = work / "preview.mp4"
        media.assemble(clips, voice, cfg["audio"], sum(lengths), final, work)
        if webm:
            # 部分浏览器不提供 H.264 解码器，仅转码预览，导出仍按所选编码器执行。
            target = work / "preview.webm"
            media.ffmpeg(
                "-i",
                final,
                "-c:v",
                "libvpx-vp9",
                "-deadline",
                "realtime",
                "-cpu-used",
                "7",
                "-threads",
                "4",
                "-b:v",
                "0",
                "-crf",
                "31",
                "-c:a",
                "libopus",
                target,
            )
            return target.read_bytes(), "video/webm"
        return final.read_bytes(), "video/mp4"


def preview_frame(source, size, text="", style=None, seconds=1):
    """分开缓存干净首帧与字幕试样，调整样式时不重置播放器。"""
    key = "caption_cache" if text else "poster_cache"
    token = fingerprint([str(source), size, text, style, seconds])
    if state.get(key, (None,))[0] != token:
        frame = media.caption_preview(text, style or {"enabled": False}, size, seconds, source)
        state[key] = (token, "data:image/webp;base64," + base64.b64encode(frame).decode("ascii"))
    return state[key]


def player(cfg, files, subtitle_tab):
    rows = cfg["scenes"]
    active = selected_index()
    current = rows[active] if rows else {}
    paths = files or [None]
    source = paths[active]
    style = cfg["captions"]
    durations = [row["seconds"] for row in rows]
    error = ""
    voice = None
    if rows:
        try:
            durations, voice = media.timeline(rows, cfg["audio"])
        except (OSError, ValueError) as exc:
            error = str(exc)
    if sum(durations) > 60:
        error = "预览最多 60 秒，请先调整分镜时长。"
    size = media.dimensions(cfg)
    poster_key, poster = "", ""
    if source:
        try:
            poster_key, poster = preview_frame(source, size)
        except (OSError, ValueError) as exc:
            st.warning(f"暂时无法预览该镜头。{exc}")
            return

    if style["enabled"]:
        sample = subtitle_tab.expander("字幕效果预览", key="subtitle_sample", on_change="rerun")
        if sample.open:
            text = current.get("text", "").strip() or "那年夏天，风从海上来。"
            seconds = durations[active] if rows else 5
            try:
                background = source or (COVER if COVER.is_file() else None)
                _, image = preview_frame(background, size, text, style, seconds)
                sample.html(
                    f'<img src="{image}" alt="字幕效果预览" '
                    'style="display:block;width:100%;max-height:260px;object-fit:contain">'
                )
            except (OSError, ValueError) as exc:
                sample.warning(f"暂时无法预览字幕。{exc}")

    offsets = []
    elapsed = 0
    for row, duration in zip(rows, durations):
        offsets.append({"id": row["id"], "start": elapsed})
        elapsed += duration
    token = fingerprint(
        [
            offsets,
            durations,
            list(map(str, files)),
            cfg["ratio"],
            cfg["transition"],
            cfg["transition_duration"],
            cfg["audio"],
        ]
    )
    if state.get("movie_cache", (None,))[0] != token:
        state.pop("movie_cache", None)
    url = ""
    if "movie_cache" in state:
        url = st.runtime.get_instance().media_file_mgr.add(
            state.movie_cache[1], state.movie_cache[2], "nivo-local-preview"
        )
    request = state.pop("play_from", None)
    autoplay = request and request[0] == token and bool(url)
    data = {
        "retry": bool(state.get("preview_error")),
        "kind": "player",
        "id": token,
        "poster": poster,
        "posterKey": poster_key,
        "movie": url,
        "active": active,
        "shots": offsets,
        "duration": elapsed,
        "play": bool(autoplay),
        "start": request[1] if autoplay else (offsets[active]["start"] if rows else 0),
    }
    result = _component(
        key="player", data=data, on_pick_change=lambda: None, on_play_change=lambda: None
    )
    pick(result.pick)
    if result.play and result.play.get("id") == token and rows and not url:
        try:
            if error:
                raise ProjectError(error)
            start = max(0, min(elapsed, float(result.play["time"])))
            with st.spinner("正在本机合成预览，缺少素材的镜头暂用空白画面…"):
                state.movie_cache = (
                    token,
                    *proxy(cfg, files, durations, voice, bool(result.play.get("webm"))),
                )
            state.play_from = (token, start)
            st.rerun()
        except (OSError, ValueError) as exc:
            state.preview_error = str(exc)
            st.rerun()
    if message := state.pop("preview_error", None):
        st.toast("预览失败。" + message, icon=":material/error:")
