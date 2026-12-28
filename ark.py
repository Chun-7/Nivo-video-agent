"""方舟目录与多服务商异步视频任务。沿用原项目的单次提交、按任务 ID 轮询约定。"""

import base64
import re
import time
from datetime import datetime
from urllib.parse import urlsplit

import requests
from PIL import Image

import video_api
import video_models as video
from storage import ASSETS, DATA, ProjectError, fingerprint, lock, read, write

BASE = "https://ark.cn-beijing.volces.com/api/v3"
DEFAULT_MODEL = "doubao-seedance-2-6-261215"
CACHE = DATA / "video"


def default_base(source):
    if source in video.NATIVE_CONFIG:
        return video.NATIVE_CONFIG[source][0]
    return BASE if source == video.ARK else video.GATEWAY.rsplit("/", 1)[0]


def implicit_base(source):
    return video.LEGACY_NATIVE_BASES.get(source) or default_base(source)


def validate_base(base):
    try:
        url = urlsplit(base)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError
        _ = url.port
    except ValueError as exc:
        raise ProjectError("视频 Base URL 需要填写 HTTPS 根地址，不包含密钥或查询参数。") from exc
    return base.rstrip("/")


def task_url(spec):
    source = spec.get("source", video.ARK)
    base = validate_base(spec.get("base", default_base(source)))
    return base + ("/videos" if source in video.GATEWAY_MODELS else "/contents/generations/tasks")


def catalog(key, base=BASE):
    if not key:
        raise ProjectError("请填写方舟 API Key。")
    try:
        response = requests.get(
            validate_base(base) + "/models",
            headers={"Authorization": "Bearer " + key},
            timeout=(10, 25),
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise ProjectError(f"模型目录返回 HTTP {response.status_code}，请核对账号权限。")
        entries = response.json()["data"]
        models = [
            item["id"]
            for item in entries
            if item.get("domain") == "VideoGeneration"
            or item.get("id", "").startswith("doubao-seedance-")
        ]
        if not models:
            raise ProjectError("未查到当前账号可见的视频模型。")
        return {
            "models": list(dict.fromkeys(models)),
            "updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
    except ProjectError:
        raise
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ProjectError("读取方舟目录失败，请检查网络。") from exc


def reference_url(name):
    path = ASSETS / name
    if path.stat().st_size > 10 * 1024 * 1024:
        raise ProjectError("角色参考图请控制在 10 MB 以内。")
    with Image.open(path) as image:
        if image.format not in {"JPEG", "PNG"}:
            raise ProjectError("参考图需要 PNG 或 JPG。")
        if (
            min(image.size) < 300
            or max(image.size) > 6000
            or not 0.4 <= image.width / image.height <= 2.5
        ):
            raise ProjectError("方舟参考图宽高须在 300–6000 像素之间，宽高比 0.4–2.5。")
        mime = Image.MIME[image.format]
        image.verify()
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def payload(spec):
    content = [{"type": "text", "text": spec["prompt"]}]
    for name in spec.get("refs") or ([spec["ref"]] if spec["ref"] else []):
        content.append(
            {
                "type": "image_url",
                "role": "reference_image",
                "image_url": {"url": reference_url(name)},
            }
        )
    body = {
        "model": video.account_model(spec["model"]),
        "content": content,
        "duration": spec["duration"],
        "ratio": spec["ratio"],
        "resolution": spec["resolution"],
        "generate_audio": False,
    }
    if spec["model"] == video.SEEDANCE_DRAFT:
        body["draft"] = True
    return body


def paths(spec):
    token = fingerprint(spec)
    return CACHE / (token + ".json"), CACHE / (token + ".mp4")


def state(spec):
    record, movie = paths(spec)
    receipt = read(record, {})
    if not isinstance(receipt, dict) or (
        "id" in receipt
        and (
            not isinstance(receipt["id"], str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{5,150}", receipt["id"])
        )
    ):
        raise ProjectError("视频任务回执损坏，请先核对服务商的任务记录。")
    if movie.is_file() and movie.stat().st_size:
        return "复用"
    if receipt.get("id"):
        return "续查"
    # 曾写过回执却没有明确结果时，禁止把它当成可直接提交的新任务。
    if receipt.get("pending") or (record.exists() and not receipt.get("rejected")):
        return "待核实"
    return "新建"


def attach(spec, task_id):
    record, _ = paths(spec)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{5,150}", task_id):
        raise ProjectError("任务 ID 格式错误。")
    with lock(record.with_suffix(".lock"), 0):
        if state(spec) != "待核实":
            raise ProjectError("任务状态已更新，请重新核对。")
        write(record, {"id": task_id})


def submit(spec, headers, record):
    source = spec.get("source", video.ARK)
    native = source in video.NATIVE_MODELS
    if native:
        base = validate_base(spec.get("base", implicit_base(source)))
        endpoint, body = video_api.create_request(base, spec, reference_url)
    else:
        endpoint = task_url(spec)
        body = video.payload(spec) if source in video.GATEWAY_MODELS else payload(spec)
    # 先写占位。崩溃、断网或响应不确定时阻止再次付费，允许补录控制台 ID。
    write(record, {"pending": True})
    try:
        response = requests.post(
            endpoint,
            headers=headers,
            json=body,
            timeout=(15, 90),
            allow_redirects=False,
        )
        if response.status_code in {400, 401, 403, 404, 422, 429}:
            write(record, {"rejected": response.status_code})
            raise ProjectError(f"视频服务拒绝请求 HTTP {response.status_code}，请核对权限和模型参数。")
        if not 200 <= response.status_code < 300:
            raise ValueError
        result = response.json()
        task_id = (
            video_api.receipt(source, result) if native else result.get("id") or result.get("task_id")
        )
        if not re.fullmatch(r"[a-zA-Z0-9_-]{5,150}", task_id):
            raise ValueError
    except ProjectError:
        raise
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ProjectError(
            "提交结果不确定，请先在视频服务商控制台检查扣费和任务 ID，再回到分镜核对。"
        ) from exc
    write(record, {"id": task_id})
    return task_id


def obtain(spec, key, check_video, report, *, allow_submit=False):
    record, movie = paths(spec)
    if not key or spec["account"] != fingerprint(key):
        raise ProjectError("视频账号已改变，请重新确认。")
    source = spec.get("source", video.ARK)
    native = source in video.NATIVE_MODELS
    headers = video_api.headers(source, key)
    with lock(record.with_suffix(".lock"), 0):
        action = state(spec)
        if action == "复用":
            try:
                check_video(movie)
                return movie
            except ProjectError as exc:
                # 仅续查原任务。新文件校验通过后再原子替换坏缓存。
                if not read(record, {}).get("id"):
                    raise ProjectError("缓存视频损坏且缺少原任务 ID，请核实后再重做此镜。") from exc
                allow_submit = False
                report("缓存校验失败，正在用原任务 ID 重新下载")
        if action == "待核实":
            raise ProjectError("请先核实上次提交结果。")
        task_id = read(record, {}).get("id")
        if not task_id:
            if not allow_submit:
                raise ProjectError("素材状态有变，请重新核对费用。")
            task_id = submit(spec, headers, record)
        gateway = source in video.GATEWAY_MODELS
        endpoint = validate_base(spec.get("base", implicit_base(source))) if native else task_url(spec)
        report(f"视频任务 {task_id}")
        deadline = time.monotonic() + 1800
        while time.monotonic() < deadline:
            try:
                if native:
                    status, url = video_api.poll(endpoint, spec, key, task_id)
                else:
                    result = requests.get(
                        f"{endpoint}/{task_id}", headers=headers, timeout=(10, 45),
                        allow_redirects=False,
                    )
                    result.raise_for_status()
                    item = result.json()
                    status = item["status"].lower()
                    if gateway:
                        url = f"{endpoint}/{task_id}/content"
                    else:
                        url = (item.get("content") or {}).get("video_url")
                if status in {"succeeded", "completed", "success"}:
                    if not isinstance(url, str) or not url:
                        raise ValueError("Missing video URL")
                    return video.download(url, headers if gateway else {}, movie, check_video)
                if status in {"failed", "fail", "error", "expired", "cancelled", "canceled"}:
                    raise ProjectError(f"任务 {task_id} 已终止（{status}）。核实后可单独重做此镜。")
                if status not in {
                    "queued", "pending", "running", "processing", "in_progress", "submitted", "queue",
                    "created", "preparing", "uploading",
                }:
                    raise ValueError
            except ProjectError:
                raise
            except (requests.RequestException, KeyError, ValueError, AttributeError, TypeError, IndexError) as exc:
                raise ProjectError(f"查询或下载失败，请重新核对后续查任务 {task_id}。") from exc
            time.sleep(5)
        raise ProjectError(f"等待超时，任务 {task_id} 可以续查。")
