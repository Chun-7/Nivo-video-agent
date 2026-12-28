"""把创作意图、画面描述或导出的分镜转换为统一的镜头表。"""

import json
import math
import re
from uuid import uuid4

import models
from storage import ProjectError


def shot(text="", prompt="", seconds=5):
    return {
        "id": uuid4().hex,
        "text": text,
        "prompt": prompt,
        "seconds": seconds,
        "reference": True,
        "media": "",
        "revision": 0,
    }


def distribute(scenes, target):
    if not scenes or len(scenes) > target:
        raise ProjectError("每镜至少 1 秒，请减少镜头数或增加时长。")
    base, extra = divmod(target, len(scenes))
    for i, item in enumerate(scenes):
        item["seconds"] = base + int(i < extra)
    return scenes


def template(count):
    return "\n\n".join(f"【镜头 {i}】\n字幕：\n画面：\n秒数：5" for i in range(1, count + 1))


def parse_template(raw):
    blocks = re.split(r"(?m)^【镜头\s*\d+】[ \t]*\r?$", raw)[1:]
    rows = []
    for i, block in enumerate(blocks, 1):
        fields = {}
        for line in block.splitlines():
            if line.strip():
                match = re.fullmatch(r"\s*(字幕|画面|秒数)\s*[:：](.*)", line)
                if not match or match[1] in fields:
                    raise ProjectError(f"第 {i} 镜格式有误，请保留画面和秒数字段。")
                fields[match[1]] = match[2].strip()
        if not (fields.get("字幕") or fields.get("画面")):
            continue
        if not re.fullmatch(r"[1-9]\d?", fields.get("秒数", "")) or int(fields["秒数"]) > 60:
            raise ProjectError(f"第 {i} 镜的秒数应为 1–60 的整数。")
        rows.append(shot(fields.get("字幕", ""), fields.get("画面", ""), int(fields["秒数"])))
    if not rows:
        raise ProjectError("请先在模板的画面或字幕一栏填写内容。")
    return rows


def parse_board(raw, target):
    raw = re.sub(r"^```(?:json)?\s*|```$", "", raw.strip()).strip()
    if not raw:
        raise ProjectError("请先填写分镜内容。")
    if raw.startswith("【镜头"):
        scenes = parse_template(raw)
    elif raw.startswith(("[", "{")):
        try:
            rows = json.loads(raw)
            if isinstance(rows, dict):
                rows = rows["scenes"]
            if not isinstance(rows, list):
                raise TypeError
            scenes = []
            for row in rows:
                text, prompt = row.get("text", ""), row["prompt"]
                duration = row.get("seconds", 5)
                if not isinstance(text, str) or not isinstance(prompt, str):
                    raise TypeError
                if type(duration) is not int or not 1 <= duration <= 60:
                    raise ValueError
                scenes.append(shot(text.strip(), prompt.strip(), duration))
        except (ValueError, KeyError, AttributeError, TypeError) as exc:
            raise ProjectError(
                "分镜格式错误。每镜需有 prompt，可含 text 和 1–60 的整数 seconds。"
            ) from exc
    else:
        scenes = []
        for line in raw.splitlines():
            if line.strip():
                voice, sep, prompt = line.partition("|")
                scenes.append(shot(voice.strip() if sep else "", (prompt if sep else voice).strip()))
        distribute(scenes, target)
    if not 1 <= len(scenes) <= 30:
        raise ProjectError("一次可导入 1–30 个镜头。")
    return scenes


def retime(rows, target, limits):
    """按原比例分配整数秒，各镜至少一秒，受模型时长限制。"""
    if not rows or len(rows) != len(limits) or not len(rows) <= target <= sum(limits):
        raise ProjectError(f"现有镜头可安排 {len(rows)}–{sum(limits)} 秒。请调整镜头数或目标时长。")
    weights = [r["seconds"] for r in rows]
    # 最高平均数法，最多只需分配 60 秒。全部算完才写回。
    times = [1] * len(rows)
    for _ in range(target - len(rows)):
        candidates = (i for i, t in enumerate(times) if t < limits[i])
        i = max(candidates, key=lambda j: weights[j] / (2 * times[j] + 1))
        times[i] += 1
    for row, seconds in zip(rows, times):
        row["seconds"] = seconds


def timecode(seconds):
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def section_map(paragraphs, count):
    """按叙事顺序覆盖全文，多段可合镜，一段也可拆成多镜。"""
    groups = [[] for _ in range(count)]
    n = max(paragraphs, count)
    for i in range(n):
        groups[i * count // n].append(1 + i * paragraphs // n)
    return groups


def role_text(role):
    return "，".join(filter(None, [role.get("name", "").strip(), role["description"].strip()]))


def required(value):
    if not isinstance(value, str) or not value.strip():
        raise ProjectError("文案、风格或提示词为空，请补齐内容后重试。")
    return value.strip()


def validate_script(raw, paragraphs):
    parts = raw["sections"]
    if not isinstance(parts, list) or len(parts) != paragraphs:
        raise ProjectError(f"需要 {paragraphs} 段文案及提示词，模型返回的段落数不符。")
    return {
        "style": required(raw["style"]),
        "sections": [{"text": required(p["text"]), "prompt": required(p["prompt"])} for p in parts],
    }


def request_text(settings, instruction, inputs):
    """文案模型只接收文字，不发送本地素材或文件名。"""
    provider, base, model, key = settings
    if not provider or not model:
        raise ProjectError("请先选择文案模型并配置连接。")
    try:
        result = models.complete(
            provider, base, model, key, instruction, json.dumps(inputs, ensure_ascii=False)
        )
        parsed = json.loads(re.sub(r"^\x60{3}(?:json)?\s*|\x60{3}$", "", result.strip(), flags=re.IGNORECASE))
        if not isinstance(parsed, dict):
            raise TypeError
        return parsed
    except ProjectError as exc:
        raise ProjectError(f"{provider} · {exc}") from exc
    except (ValueError, KeyError, AttributeError, IndexError, TypeError, RecursionError) as exc:
        raise ProjectError("模型回复格式不完整，已保留原分镜。请重试。") from exc


def shot_prompt(settings, item, direction, characters, ratio, style, *, brief=None):
    """为指定镜头生成或改写提示词。brief 提供从头生成时所需的创作背景。"""
    chosen = item.get("cast")
    roles = [role_text(role) for role in characters if chosen is None or role["id"] in chosen]
    inputs = {"角色": roles, "镜头时长": item["seconds"], "画幅": ratio, "整体风格": style}
    if brief is not None:
        if not direction.strip() and not any(brief.values()) and not any(roles):
            raise ProjectError("请填写创作主题，或在「如何修改」中描述这个镜头想拍的画面。")
        inputs.update(brief)
        inputs["本镜要求"] = direction.strip()
        task = "为这个镜头生成一条可直接用于视频生成的画面提示词，描述主体、动作、场景、光线和运镜。"
    else:
        if not item["prompt"].strip():
            raise ProjectError("请先填写或生成此镜的画面提示词。")
        if not direction.strip():
            raise ProjectError("请填写如何修改，例如“把远景改成特写”。")
        inputs.update({"原画面提示词": item["prompt"], "修改要求": direction.strip()})
        task = "按修改要求改写这个镜头的画面提示词，保留未要求变更的人物特征、时长和画幅。"
    result = request_text(
        settings, task + '只返回 JSON 对象 {"prompt":"完整提示词"}。不要添加字幕、水印或解释。', inputs
    )
    updated = required(result.get("prompt"))
    if len(updated) > 2000:
        raise ProjectError("新提示词超过 2000 字，请要求模型精简后再试。")
    return updated


def plan(
    base,
    model,
    key,
    topic,
    characters,
    language,
    paragraphs,
    count,
    target,
    notes,
    ratio,
    provider="DeepSeek",
    limit=30,
    script=None,
):
    """一次请求同时取得创作稿和分镜。重排时锁定用户编辑后的创作稿。"""
    if not model.strip() or (not topic.strip() and script is None):
        raise ProjectError("请填写创作主题和文案模型。")
    if script is not None:
        paragraphs = len(script["sections"])
        script = validate_script(script, paragraphs)
    count = count or min(target, max(paragraphs, math.ceil(target / min(5, limit))))
    minimum = math.ceil(target / limit)
    if not minimum <= count <= min(30, target):
        raise ProjectError(
            f"当前模型每镜最多 {limit} 秒，目标 {target} 秒需 {minimum}–{min(30, target)} 镜，请调整分镜数量。"
        )
    groups = section_map(paragraphs, count)
    roles = {i: role_text(c) or f"角色{i}" for i, c in enumerate(characters, 1)}
    instruction = (
        f"你是分镜导演。只回复 JSON 对象，先规划 {paragraphs} 个叙事段落，再按指定映射编排 {count} 镜。"
        f"全片 {target} 秒，画幅 {ratio}。文案用{language}，文案按每秒约三字规划。"
        "按输入的镜头对应段落顺序逐镜编排。合镜时用连贯动作或转场串起所有段落，拆镜时连续划分旁白，不重复朗读。提示词只描述画面，不要求画面模型绘制字幕。"
        f"scenes 数组必须有 {count} 项。每项包含 text（该镜旁白和字幕），prompt（完整可执行的画面提示词，含景别、动作、光线和运镜，避免水印），"
        f"seconds（1至{limit}整数秒，总和严格等于{target}），cast（只列本镜出现的角色编号，整数数组，无人或没有角色时填 []）。"
        "角色必须从输入角色表中选择，依据姓名、年龄、人物关系与剧情判断。不同年龄的同一人物只选本镜对应的年龄版本。"
        "用姓名和具体特征指代人物，不要用编号或引用不存在的图片。风格单独填写，避免在镜头中重复。"
    )
    if script is None:
        instruction += (
            f"顶层还必须返回 style（统一画风、色彩、运镜与人物一致性要求字符串），sections（恰好 {paragraphs} 项）。"
            "每段必须有 text（本段完整旁白）和 prompt（独立的本段画面提示词），每段一组，不能只返回镜头。"
        )
    else:
        instruction += "沿用给出的创作稿原文和画面提示词，仅返回含 scenes 的对象，禁止重写段落。"
    data = {"主题": topic, "角色表": roles, "补充要求": notes, "镜头对应段落": groups}
    if script is not None:
        data["创作稿"] = script
    raw = request_text((provider, base, model, key), instruction, data)
    if script is None:
        try:
            script = validate_script(raw, paragraphs)
        except (KeyError, TypeError) as exc:
            raise ProjectError("模型返回的创作稿不完整，请重试。") from exc
    rows = read_scenes(raw, count, target, limit, characters, script["style"])
    for row, parts in zip(rows, groups):
        row["parts"] = parts
        # 合镜保留用户的段落原文，拆镜时按模型划分的文字显示。
        if count <= paragraphs:
            row["text"] = "\n".join(script["sections"][i - 1]["text"] for i in parts)
        else:
            row["text"] = required(row["text"])
    return script, rows


def read_scenes(raw, count, target, limit, characters, style):
    """整片和局部续写使用相同的角色、镜头及时长校验。"""
    scenes = raw.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != count:
        raise ProjectError(f"模型未返回要求的 {count} 个镜头，请重试。")
    rows = []
    for number, scene in enumerate(scenes, 1):
        if not isinstance(scene, dict):
            raise ProjectError(f"镜头 {number} 格式错误。")
        seconds = scene.get("seconds")
        if type(seconds) is not int or not 1 <= seconds <= 60:
            raise ProjectError(f"镜头 {number} 时长无效。")
        cast = scene.get("cast", [] if not characters else None)
        if not isinstance(cast, list) or any(
            type(i) is not int or not 1 <= i <= len(characters) for i in cast
        ):
            raise ProjectError(f"镜头 {number} 的出镜角色编号无效，请重试。")
        prompt = required(scene.get("prompt"))
        text = scene.get("text", "")
        if not isinstance(text, str):
            raise ProjectError(f"第 {number} 镜字幕格式错误。")
        row = shot(text.strip(), (style + "\n" + prompt).strip(), seconds)
        row["cast"] = [characters[i - 1]["id"] for i in dict.fromkeys(cast)]
        rows.append(row)
    if sum(s["seconds"] for s in rows) != target or max(s["seconds"] for s in rows) > limit:
        retime(rows, target, [limit] * count)
    return rows


def tail_size(keep, remaining, limit, requested):
    """只分配剩余时间。设置的总镜数不可行时，按大约五秒一镜规划。"""
    if remaining <= 0:
        raise ProjectError("已保留的镜头达到或超过目标时长，请先调大目标时长或缩短镜头。")
    minimum = math.ceil(remaining / limit)
    maximum = min(remaining, 30 - keep)
    if minimum > maximum:
        raise ProjectError("剩余镜头名额不足，请减少保留的镜头数或缩短目标时长。")
    if minimum <= requested - keep <= maximum:
        return requested - keep
    return min(maximum, math.ceil(remaining / min(5, limit)))


def continue_board(
    settings,
    *,
    start,
    remaining,
    count,
    limit,
    characters,
    topic,
    direction,
    notes,
    style,
    ratio,
    language,
):
    # 前面的镜头可以只有素材，没有提示词。只向模型提供时间范围和创作设定。
    instruction = (
        f"你是分镜导演。只规划从第 {start} 秒起的后续 {remaining} 秒，按 {ratio} 画幅，用{language}写画面提示词。"
        f"只回复 JSON 对象，scenes 数组必须恰好有 {count} 项。每项包含 text（本镜旁白和字幕），prompt（景别、主体、动作、光线和运镜），"
        f"seconds（1至{limit}整数秒，总和为{remaining}），cast（本镜角色编号整数数组，无人则 []）。"
        "按后续要求发展并收束故事。不要重写开场，不要假设见过原视频。没有主题时用自然环境过渡收尾。"
        "人物用姓名和外貌描述，保持角色一致。画面提示词不含字幕或水印，不重复整体风格。"
    )
    raw = request_text(
        settings,
        instruction,
        {
            "主题": topic,
            "后续要求": direction.strip(),
            "创作要求": notes,
            "整体风格": style,
            "角色表": {i: role_text(c) or f"角色{i}" for i, c in enumerate(characters, 1)},
        },
    )
    return read_scenes(raw, count, remaining, limit, characters, style)


def script_text(script):
    blocks = ["整体风格与一致性\n" + script["style"]]
    for i, part in enumerate(script["sections"], 1):
        blocks.append(f"第 {i} 段\n文案：{part['text']}\n画面提示词：{part['prompt']}")
    return "\n\n".join(blocks)
