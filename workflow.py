"""核对、付费确认和后台执行共用一份计划。任务快照只记录公开参数。"""

import math
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import ark
import media
import planner
import video_models as video
from storage import (
    ASSETS,
    TASKS,
    ProjectError,
    digest,
    fingerprint,
    lock,
    output_folder,
    staging,
    write,
)


def validate_video(path):
    duration = media.inspect(path, "video")
    if duration < 0.1:
        raise ProjectError("下载的视频没有可播放的画面。")
    media.ffmpeg("-xerror", "-i", path, "-map", "0:v:0", "-f", "null", "-")


def build_spec(cfg, scene, seconds, key):
    if scene["media"]:
        media.inspect(ASSETS / scene["media"], "video")
        return None
    if cfg["source"] == "本地素材":
        raise ProjectError("请为每个镜头选择本地图片或视频。")
    if not cfg["source"] or not cfg["model"]:
        raise ProjectError("请先选择视频服务商和视频模型，或为每个镜头上传本地素材。")
    if not key or not scene["prompt"].strip():
        raise ProjectError("请填写视频服务密钥和每镜的画面提示词。")
    model = cfg["model"].strip()
    source = cfg["source"]
    if source == video.ARK and not re.fullmatch(
        r"(doubao-seedance-2-[056][\w.-]*|ep-[a-zA-Z0-9-]+)", video.account_model(model)
    ):
        raise ProjectError("当前接口适配 Seedance 2.0、2.5、2.6 及其接入点，请核实模型版本。")
    if source != video.ARK and model not in video.FAMILIES.get(source, {}):
        raise ProjectError("视频模型与服务商不匹配，请重新选择。")
    maximum = video.limit(source, model)
    if seconds > maximum:
        raise ProjectError(f"该模型当前每镜最多 {maximum} 秒，请拆分过长的镜头。")
    characters = cfg.get("characters")
    if characters is None:
        characters = [{"id": "legacy", "description": cfg["role"], "ref": cfg["ref"]}]
    chosen = scene.get("cast")
    cast = [(i, c) for i, c in enumerate(characters, 1) if chosen is None or c["id"] in chosen]
    prompt = scene["prompt"].strip()
    use_images = source == video.ARK and scene["reference"]
    refs = []
    descriptions = []
    for i, role in cast:
        desc = planner.role_text(role)
        if use_images and role["ref"]:
            refs.append(role["ref"])
            desc += f"（外貌参考 @图片{len(refs)}）"
        if desc:
            descriptions.append(f"角色{i}：{desc}。")
    if len(characters) == 1 and cast:
        # 单角色保持原提示词及账单缓存兼容。
        desc = planner.role_text(characters[0])
        prompt = ("以图片1为角色参考。" if refs else "") + (desc + "。" if desc else "") + prompt
    else:
        prompt = "".join(descriptions) + prompt
    if refs:
        maximum_refs = (
            9 if model.startswith(("ep-", "doubao-seedance-2-0")) else 10 if "flash" in model else 30
        )
        if len(refs) > maximum_refs:
            raise ProjectError(f"该模型每镜最多使用 {maximum_refs} 张角色参考图，请调整出镜角色。")
        if sum((ASSETS / name).stat().st_size for name in refs) > 47 * 1024 * 1024:
            raise ProjectError("该镜参考图合计过大，请压缩图片后重试。")
        for name in refs:
            ark.reference_url(name)
    if source == video.VIDU and model in video.IMAGE_REQUIRED:
        refs = [role["ref"] for _, role in cast if role["ref"]]
        if not scene["reference"] or len(refs) != 1:
            raise ProjectError("Vidu Q2 Pro / Turbo 需要一张首帧图。请为此镜选一个带参考图的角色并启用参考图。")
        ark.reference_url(refs[0])
    if len(prompt) > 2000:
        raise ProjectError("单镜画面描述超过 2000 字，请精简。")
    spec = {
        "prompt": prompt,
        "ref": refs[0] if refs else "",
        "account": fingerprint(key),
        "model": model,
        "ratio": cfg["ratio"],
        "duration": video.generation_duration(source, model, math.ceil(seconds)),
        "resolution": video.profile(
            source,
            model,
            cfg.get("shot_quality") or (cfg["resolution"] if source == video.ARK else None),
        ),
        "revision": scene["revision"],
        "shot": scene["id"],
    }

    # 默认端点变更后，已保存的任务仍按原地址计算指纹和续查。
    implicit = ark.implicit_base(source)
    if cfg.get("video_base", implicit) != implicit:
        spec["base"] = ark.validate_base(cfg["video_base"])
    if len(refs) > 1:
        spec["refs"] = refs
    if source in video.FAMILIES:
        spec["source"] = source
    return spec


def prepare(cfg, key):
    scenes = cfg["scenes"]
    if not scenes or len(scenes) > 30 or any(not 1 <= s["seconds"] <= 60 for s in scenes):
        raise ProjectError("请设置 1–30 个镜头，每镜 1–60 秒。")
    if sum(s["seconds"] for s in scenes) > 60:
        raise ProjectError("当前分镜合计超过 60 秒，请缩短镜头。")
    output_folder(cfg["folder"])
    media.check_codec(cfg["codec"])
    media.transition_settings(cfg)
    identity = fingerprint([cfg, fingerprint(key)])
    durations, voice = media.timeline(scenes, cfg["audio"])
    style = cfg.get("captions", {})
    if style.get("enabled"):
        for scene, seconds in zip(scenes, durations):
            if scene.get("text", "").strip():
                media.caption_layout(
                    scene["text"], style, *media.dimensions(cfg), round(seconds * media.FPS)
                )
    specs = [build_spec(cfg, s, d, key) for s, d in zip(scenes, durations)]
    actions = [ark.state(spec) if spec else "本地" for spec in specs]
    return {
        "identity": identity,
        "durations": durations,
        "voice": str(voice or ""),
        "specs": specs,
        "actions": actions,
    }


def new_task(cfg, plan, key, executor: ThreadPoolExecutor, *, approved=False):
    if "待核实" in plan["actions"] or ("新建" in plan["actions"] and not approved):
        raise ProjectError("还有待核实或未确认费用的镜头。")
    if plan["identity"] != fingerprint([cfg, fingerprint(key)]):
        raise ProjectError("配置已变化，请重新核对。")
    task = TASKS / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:8])
    task.mkdir(parents=True)
    write(task / "project.json", cfg)
    write(task / "status.json", {"stage": "排队中", "progress": 0})
    executor.submit(execute, task, cfg, plan, key)
    return task


def execute(task, cfg, plan, key):
    # 未拿到锁的调用不能改写进度，也不能清理另一进程仍在使用的片段。
    with lock(task / "job.lock", 0):
        _execute_locked(task, cfg, plan, key)


def _execute_locked(task, cfg, plan, key):
    def report(message, progress=0, **extra):
        write(task / "status.json", dict(stage=message, progress=progress, **extra))

    clips = []
    suffix = media.CODECS[cfg["codec"]][2]
    try:
        count = len(cfg["scenes"])
        effect, _ = media.transition_settings(cfg)
        previous = None
        for i, scene in enumerate(cfg["scenes"]):
            progress = int(i * 88 / count)
            label = f"镜头 {i + 1}/{count}"
            spec = plan["specs"][i]
            seconds = plan["durations"][i]
            if spec:
                # 曾经核对为复用/续查的镜头，缓存丢失时不能静默变成新付费调用。
                report(label + " · 获取视频", progress)
                source = ark.obtain(
                    spec,
                    key,
                    validate_video,
                    lambda msg, label=label, progress=progress: report(label + " · " + msg, progress),
                    allow_submit=plan["actions"][i] == "新建",
                )
            else:
                source = ASSETS / scene["media"]
            report(label + " · 渲染画面与字幕", progress)
            clip = task / (f"scene-{i}" + suffix)
            tail = task / f"scene-{i}-tail.png" if effect and i + 1 < count else None
            media.render_scene(source, scene, seconds, cfg, clip, previous, tail)
            if previous:
                previous.unlink(missing_ok=True)
            previous = tail
            clips.append(clip)
        report("正在合并画面、混音与导出", 92)
        final = task / ("final" + suffix)
        write(task / "timing.json", plan["durations"])
        media.assemble(clips, plan["voice"], cfg["audio"], sum(plan["durations"]), final, task)
        dest = Path(cfg["folder"]) / (task.name + suffix)
        with staging(dest) as temp:
            shutil.copyfile(final, temp)
            if digest(final) != digest(temp):
                raise ProjectError("成片复制校验失败，可从任务管理下载。")
        report("已完成", 100, done=True, output=str(dest))
    except (ProjectError, OSError) as exc:
        report("生成中断", error=str(exc), done=True)
    except Exception as exc:
        # 页面只显示异常类型，后台 Future 保留原始异常，便于排查。
        report("生成中断", error=type(exc).__name__, done=True)
        raise
    finally:
        for path in list(task.glob("scene-*")) + [task / "clips.txt"]:
            path.unlink(missing_ok=True)
