"""使用本机 FFmpeg 处理画面和混音，所有子进程均使用参数数组。"""

import io
import json
import math
import os
import re
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from storage import ASSETS, ProjectError, staging

FPS = 25
SAMPLE_RATE = 48000
TRANSITIONS = {
    "无转场": None,
    "交叉淡化": "fade",
    "淡入黑场": "fadeblack",
    "向左擦除": "wipeleft",
    "向右滑动": "slideright",
    "圆形展开": "circleopen",
}
CODECS = {
    "H.264": ("libx264", "yuv420p", ".mp4", ["-preset", "veryfast", "-crf", "18"]),
    "HEVC": ("libx265", "yuv420p", ".mp4", ["-preset", "fast", "-tag:v", "hvc1"]),
    "HEVC (Alpha)": ("libx265", "yuva420p", ".mov", ["-tag:v", "hvc1"]),
    "HEVC (422)": ("libx265", "yuv422p10le", ".mov", ["-preset", "fast", "-tag:v", "hvc1"]),
    "AV1": ("libaom-av1", "yuv420p", ".mp4", ["-cpu-used", "8", "-crf", "32", "-row-mt", "1"]),
    "RLE": ("qtrle", "argb", ".mov", []),
}


FONT_DIR = (
    Path(os.environ["WINDIR"]) / "Fonts"
    if os.name == "nt"
    else Path("/usr/share/fonts/truetype/wqy")
)
FONTS = {
    name: filename
    for name, filename in {
        "微软雅黑 · 粗体": "msyhbd.ttc",
        "微软雅黑": "msyh.ttc",
        "微软雅黑 · 细体": "msyhl.ttc",
        "黑体": "simhei.ttf",
        "宋体": "simsun.ttc",
        "楷体": "simkai.ttf",
        "仿宋": "simfang.ttf",
        "等线": "Deng.ttf",
        "等线 · 粗体": "Dengb.ttf",
        "幼圆": "SIMYOU.TTF",
        "隶书": "SIMLI.TTF",
        "华文行楷": "STXINGKA.TTF",
        "华文新魏": "STXINWEI.TTF",
        "华文宋体": "STSONG.TTF",
        "华文楷体": "STKAITI.TTF",
        "华文中宋": "STZHONGS.TTF",
        "华文细黑": "STXIHEI.TTF",
        "华文仿宋": "STFANGSO.TTF",
        "华文彩云": "STCAIYUN.TTF",
        "华文琥珀": "STHUPO.TTF",
        "华文隶书": "STLITI.TTF",
        "方正舒体": "FZSTK.TTF",
        "方正姚体": "FZYTK.TTF",
        "文泉驿正黑": "wqy-zenhei.ttc",
        "文泉驿微米黑": "wqy-microhei.ttc",
    }.items()
    if (FONT_DIR / filename).is_file()
}


def run(args, cwd=None):
    try:
        result = subprocess.run(
            [str(a) for a in args],
            check=False,  # 下方按退出码解析 FFmpeg 的具体错误，保留中文提示。
            capture_output=True,
            timeout=3600,
            cwd=cwd,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as exc:
        raise ProjectError(f"找不到 {args[0]}，请检查 FFmpeg 安装路径。") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProjectError("媒体处理超时，请检查素材大小。") from exc
    if result.returncode:
        error = result.stderr.decode("utf-8", "replace").strip()
        if "does not support alpha" in error:
            raise ProjectError("本机 x265 不支持透明通道，透明素材可选择 RLE。")
        raise ProjectError("媒体处理失败 " + error[:360])
    return result.stdout


def ffmpeg(*args, cwd=None):
    return run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", *args], cwd)


def inspect(path, kind):
    raw = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-show_entries",
            "format=duration,format_name:stream=codec_type,duration",
            "-of",
            "json",
            path,
        ]
    )
    data = json.loads(raw)
    fmt = data.get("format", {})
    allowed = {
        "mov",
        "mp4",
        "matroska",
        "webm",
        "mp3",
        "wav",
        "flac",
        "aac",
        "png_pipe",
        "jpeg_pipe",
        "webp_pipe",
        "image2",
    }
    if not allowed.intersection(fmt.get("format_name", "").split(",")):
        raise ProjectError("请使用独立的图片、视频或音频文件。")
    stream = next((s for s in data.get("streams", []) if s["codec_type"] == kind), None)
    if stream is None:
        raise ProjectError("素材中缺少所需的音轨或画面。")
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        with Image.open(path) as image:
            image.verify()
        return 0
    duration = float(stream.get("duration") or fmt.get("duration") or 0)
    if not math.isfinite(duration) or duration <= 0:
        raise ProjectError("素材时长无效。")
    return duration


def codec_args(name):
    codec, pix, _, extra = CODECS[name]
    return ["-c:v", codec, "-pix_fmt", pix, "-threads", "4", *extra]


@lru_cache
def check_codec(name):
    with tempfile.TemporaryDirectory() as directory:
        out = Path(directory) / ("check" + CODECS[name][2])
        pix = CODECS[name][1]
        ffmpeg(
            "-f",
            "lavfi",
            "-i",
            f"color=black@0.5:s=128x128:r=25,format={pix}",
            "-frames:v",
            "2",
            *codec_args(name),
            out,
        )
        inspect(out, "video")
        actual = (
            run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=pix_fmt",
                    "-of",
                    "csv=p=0",
                    out,
                ]
            )
            .decode()
            .strip()
        )
        if name == "HEVC (Alpha)" and "yuva" not in actual:
            raise ProjectError("本机无法验证 HEVC 透明通道，可选 RLE。")
        if name == "HEVC (422)" and "422" not in actual:
            raise ProjectError("本机不支持 4:2:2 编码。")
    return True


def transition_settings(cfg):
    name = cfg.get("transition", "无转场")
    duration = float(cfg.get("transition_duration", 0.4))
    if name not in TRANSITIONS or not 0.2 <= duration <= 1:
        raise ProjectError("请重新选择转场效果和时长。")
    return TRANSITIONS[name], duration


@lru_cache(maxsize=64)
def audio_length(path):
    # 上传文件按内容哈希命名，更换文件时缓存键也会改变。
    return inspect(path, "audio")


def audio_window(path, edit):
    if not Path(path).is_file():
        raise ProjectError("找不到音频文件，请重新上传。")
    length = audio_length(Path(path))
    start = float(edit.get("start", 0))
    end = float(edit.get("end", length))
    if not 0 <= start < end <= length + 0.001 or round(end - start, 6) < 0.01:
        raise ProjectError("请检查音频裁剪范围，结束时间需比开始时间至少晚 0.01 秒。")
    if any(not 0 <= float(edit.get(k, 0)) <= 60 for k in ("fade_in", "fade_out")):
        raise ProjectError("淡入和淡出时长应在 0 到 60 秒之间。")
    return start, round(min(end, length) - start, 6)


def timeline(scenes, audio):
    seconds = [s["seconds"] for s in scenes]
    if audio.get("music_mode") in {"上传音乐", "从本地曲库随机选取"} and not audio.get("music"):
        raise ProjectError("请选择音乐文件，或切换为无背景音乐。")
    if audio.get("music"):
        audio_window(ASSETS / audio["music"], audio.get("music_edit", {}))
    if audio.get("mode", "无配音") == "无配音":
        return seconds, None
    if audio["mode"] != "上传音频" or not audio.get("file"):
        raise ProjectError("请上传配音文件，或选择无配音。")
    voice = ASSETS / audio["file"]
    # 向上取整到下一视频帧，防止导出时截掉配音末尾。
    _, duration = audio_window(voice, audio.get("voice_edit", {}))
    end = math.ceil(duration * FPS - 1e-8) / FPS
    if not seconds:
        raise ProjectError("请先添加镜头。")
    seconds[-1] += max(0, end - sum(seconds))
    if sum(seconds) > 60:
        raise ProjectError("配音超过 60 秒，请在音频设置中裁剪配音。")
    return seconds, voice


def caption_layout(text, style, width, height, frames):
    scale = min(width, height) / 1080
    size = max(12, round(style["size"] * scale))
    stroke = round(style["stroke"] * scale)
    font = ImageFont.truetype(str(FONT_DIR / FONTS[style["font"]]), size)
    chunks = []
    for line in text.splitlines():
        current = ""
        for char in line.strip():
            if current and (font.getlength(current + char) > width * 0.86 or current[-1] in "。！？!?"):
                chunks.append(current.strip())
                current = ""
            current += char
        if current.strip():
            chunks.append(current.strip())
    if style["mode"] == "逐词显示":
        chunks = [
            word for line in chunks for word in re.findall(r"[A-Za-z0-9]+[^\w\s]*|[^\s][^\w\s]*", line)
        ]
    chunks = [s for s in chunks if s]
    if not chunks or len(chunks) > frames:
        raise ProjectError("字幕过密，请延长镜头或改用整句显示。")
    return size, font, stroke, chunks


def caption_layers(text, style, width, height, frames):
    """预览和成片共用同一套字体、分句、入场动画与逐帧计时。"""
    size, font, stroke, chunks = caption_layout(text, style, width, height, frames)
    band = 2 * (size + stroke + 2)
    center = (width // 2, band // 2)
    y = max(0, min(height - band, round(height * style["position"] / 100) - band // 2))
    total = sum(map(len, chunks))
    chars = previous = 0
    for index, chunk in enumerate(chunks, 1):
        chars += len(chunk)
        end = index + round((frames - len(chunks)) * chars / total)
        length = end - previous
        previous = end
        layer = Image.new("RGBA", (width, band))
        draw = ImageDraw.Draw(layer)
        box = draw.textbbox(center, chunk, font=font, anchor="mm", stroke_width=stroke)
        if style["background"]:
            pad = max(4, size // 4)
            x0, y0, x1, y1 = box
            draw.rounded_rectangle(
                (x0 - pad, y0 - pad, x1 + pad, y1 + pad),
                radius=pad if style["round"] else 0,
                fill=style["bg"] + ("99" if style["round"] else "FF"),
            )
        draw.text(
            center,
            chunk,
            font=font,
            anchor="mm",
            fill=style["color"],
            stroke_width=stroke,
            stroke_fill=style["border"],
        )
        scales = [0.82, 0.94, 1.03][: max(0, length - 1)] if style["pop"] else []
        for factor in [*scales, 1]:
            frame = layer
            if factor != 1:
                small = layer.resize(
                    (round(width * factor), round(band * factor)), Image.Resampling.LANCZOS
                )
                frame = Image.new("RGBA", layer.size)
                frame.paste(small, ((width - small.width) // 2, (band - small.height) // 2))
            duration = 1 if factor != 1 else length - len(scales)
            yield y, frame, duration


def caption_track(text, style, width, height, frames, work):
    entries = []
    layers = caption_layers(text, style, width, height, frames)
    for index, (y, frame, duration) in enumerate(layers):
        name = f"title-{index}.png"
        frame.save(work / name)
        entries.extend([f"file '{name}'", f"duration {duration / FPS:.6f}"])
    entries.append(entries[-2])
    (work / "titles.txt").write_text("\n".join(entries) + "\n", encoding="ascii")
    return y


@lru_cache(maxsize=12)
def preview_background(source, w, h):
    if source:
        # 同成片一样居中裁切，只解码首帧，避免每次拖动字号都重新读视频。
        data = ffmpeg(
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            source,
            "-frames:v",
            "1",
            "-vf",
            f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "pipe:1",
        )
        return Image.open(io.BytesIO(data)).convert("RGBA")
    colors = Image.new("RGB", (2, 2))
    colors.putdata([(78, 101, 157), (147, 150, 185), (33, 41, 64), (53, 64, 98)])
    return colors.resize((w, h), Image.Resampling.BILINEAR).convert("RGBA")


def caption_preview(text, style, dimensions_px, seconds, source=None):
    """在成片分辨率上排版，再缩放到预览窗。限制动画长度，避免长字幕拖慢界面。"""
    width, height = dimensions_px
    ratio = min(1120 / width, 820 / height, 1)
    w, h = round(width * ratio), round(height * ratio)
    backdrop = preview_background(source, w, h)
    frames = round(seconds * FPS)
    if not style["enabled"]:
        stream = io.BytesIO()
        backdrop.convert("RGB").save(stream, "WEBP", quality=92)
        return stream.getvalue()
    layers = caption_layers(text, style, width, height, frames)
    pictures, delays = [], []
    for y, layer, duration in layers:
        image = backdrop.copy()
        band = layer.resize((w, round(layer.height * ratio)), Image.Resampling.LANCZOS)
        image.alpha_composite(band, (0, round(y * ratio)))
        pictures.append(image.convert("RGB"))
        delays.append(round(1000 * duration / FPS))
        if sum(delays) >= 6000 or len(pictures) >= 48:
            break
    # 动态字幕在浏览器循环播放，静态字幕只需一张图。
    stream = io.BytesIO()
    pictures[0].save(
        stream,
        "WEBP",
        save_all=True,
        append_images=pictures[1:],
        duration=delays,
        loop=0,
        quality=92,
        method=2,
    )
    return stream.getvalue()


def render_scene(source, scene, seconds, cfg, out, previous=None, last_frame=None):
    width, height = dimensions(cfg)
    frames = round(seconds * FPS)
    codec = cfg["codec"]
    alpha = codec in {"HEVC (Alpha)", "RLE"}
    fmt = "rgba" if alpha else ("yuv422p10le" if codec == "HEVC (422)" else "yuv420p")
    filters = (
        f"[0:v]fps={FPS},scale={width}:{height}:force_original_aspect_ratio=increase:"
        f"force_divisible_by=2,crop={width}:{height},setsar=1,format={fmt}"
    )
    still = source.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    inputs = ["-loop", "1", "-framerate", str(FPS)] if still else ["-stream_loop", "-1"]
    inputs += ["-protocol_whitelist", "file,pipe", "-i", source]
    style = cfg.get("captions", {})
    extra_output = []
    caption_index = 1
    effect, duration = transition_settings(cfg)
    if effect and previous:
        # 用前镜未加字幕的尾帧衔接下一镜。转场占用下一镜的开头，不改变镜头时码和总长。
        duration = min(round(duration * FPS), frames // 2) / FPS
        inputs.extend(["-loop", "1", "-framerate", str(FPS), "-i", previous])
        caption_index += 1
        timing = f"settb=1/{FPS},setpts=PTS-STARTPTS"
        if os.name != "nt":
            # 容器的 FFmpeg 7 会在 setpts 后丢失帧率标记，xfade 要求两路恒定帧率。
            timing += f",fps={FPS}"
        filters += (
            f",{timing}[next];"
            f"[1:v]setsar=1,format={fmt},{timing}[prev];"
            f"[prev][next]xfade=transition={effect}:duration={duration}:offset=0,format={fmt}"
        )
    if effect and last_frame:
        filters += (
            f",trim=end_frame={frames},split=2[main][clean];"
            f"[clean]trim=start_frame={frames - 1},setpts=PTS-STARTPTS[tail];[main]null"
        )
        extra_output = [
            "-map",
            "[tail]",
            "-frames:v",
            "1",
            "-c:v",
            "png",
            "-threads",
            "1",
            "-update",
            "1",
            last_frame,
        ]
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        if style.get("enabled") and scene.get("text", "").strip():
            y = caption_track(scene["text"], style, width, height, frames, Path(tmp))
            inputs.extend(["-f", "concat", "-i", "titles.txt"])
            overlay = "rgb" if alpha else ("yuv422p10" if codec == "HEVC (422)" else "yuv420")
            filters += (
                f"[base];[base][{caption_index}:v]overlay=0:{y}:format={overlay}:eof_action=repeat"
            )
        ffmpeg(
            *inputs,
            "-filter_complex",
            filters + "[v]",
            "-map",
            "[v]",
            "-an",
            "-frames:v",
            frames,
            *codec_args(codec),
            out,
            *extra_output,
            cwd=tmp,
        )


def dimensions(cfg):
    side = int(cfg["resolution"].rstrip("p"))
    # 480p 和 768p 等规格的长边取偶数，满足 H.264 / HEVC 的采样要求。
    long_side = 2 * round(side * 8 / 9)
    return {"9:16": (side, long_side), "16:9": (long_side, side), "1:1": (side, side)}[cfg["ratio"]]


def mix_tracks(voice, audio, duration, first_input):
    """试听和导出使用同一混音链，配音只播一次，背景音乐循环选中的片段。"""
    inputs, filters, tracks = [], [], []
    music = ASSETS / audio["music"] if audio.get("music") else None
    for name, path, volume in (("voice", voice, "volume"), ("music", music, "music_volume")):
        if not path:
            continue
        edit = audio.get(name + "_edit", {})
        start, length = audio_window(path, edit)
        length = min(duration, length)
        inputs += ["-protocol_whitelist", "file,pipe", "-ss", start, "-t", length, "-i", path]
        index = first_input + len(tracks)
        samples = round(length * SAMPLE_RATE)
        chain = [
            f"[{index}:a:0]aresample={SAMPLE_RATE}",
            "aformat=sample_fmts=fltp:channel_layouts=stereo",
            f"atrim=end_sample={samples}",
            "asetpts=N/SR/TB",
        ]
        if name == "music" and length < duration:
            chain.extend([f"aloop=loop=-1:size={samples}", f"atrim=duration={duration}"])
        # 淡入淡出只作用在整段的开头和结尾，避免每次音乐循环都有音量起伏。
        span = duration if name == "music" else length
        fade_in, fade_out = (float(edit.get(key, 0)) for key in ("fade_in", "fade_out"))
        if fade_in + fade_out > span:
            fade_in = span * fade_in / (fade_in + fade_out)
            fade_out = span - fade_in
        if fade_in:
            chain.append(f"afade=t=in:st=0:d={fade_in:.6f}")
        if fade_out:
            chain.append(f"afade=t=out:st={span - fade_out:.6f}:d={fade_out:.6f}")
        chain += [
            f"volume={audio[volume] / 100}",
            f"apad=whole_dur={duration}",
            f"atrim=duration={duration}",
        ]
        filters.append(",".join(chain) + f"[{name}]")
        tracks.append(f"[{name}]")

    if len(tracks) == 2:
        if audio.get("ducking"):
            # 配音送一路到侧链检测响度。停顿时逐渐恢复音乐，不改变原配音。
            filters += [
                "[voice]asplit=2[spoken][key]",
                "[music][key]sidechaincompress=threshold=0.015:ratio=8:attack=15:release=350[bed]",
            ]
            tracks = ["[spoken]", "[bed]"]
        filters.append("".join(tracks) + "amix=inputs=2:normalize=0,alimiter=limit=0.96:latency=1[mix]")
        tracks = ["[mix]"]
    options = ["-filter_complex", ";".join(filters), "-map", tracks[0]] if tracks else []
    return inputs, options


def audio_preview(scenes, audio):
    durations, voice = timeline(scenes, audio)
    duration = sum(durations)
    if not 0 < duration <= 60:
        raise ProjectError("试听时长需在 60 秒以内，请调整分镜。")
    inputs, options = mix_tracks(voice, audio, duration, 0)
    if not inputs:
        raise ProjectError("请先选择配音或背景音乐。")
    return ffmpeg(*inputs, *options, "-t", duration, "-f", "wav", "pipe:1")


def assemble(clips, voice, audio, duration, dest, work):
    (work / "clips.txt").write_text("\n".join(f"file '{p.name}'" for p in clips), encoding="ascii")
    sources, mix = mix_tracks(voice, audio, duration, 1)
    inputs = ["-f", "concat", "-i", "clips.txt", *sources]
    options = ["-map", "0:v", "-c:v", "copy"]
    if mix:
        options += [*mix, "-c:a", "aac", "-b:a", "192k"]
    with staging(dest) as temp:
        ffmpeg(*inputs, *options, "-t", duration, "-movflags", "+faststart", temp, cwd=work)
        if abs(inspect(temp, "video") - duration) > 0.12:
            raise ProjectError("成片时长校验失败，请核对输入素材。")
