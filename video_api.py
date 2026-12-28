"""Read-only connection checks and asynchronous requests for native video APIs."""

import re
from time import time_ns
from urllib.parse import urlsplit
from uuid import uuid4

import requests

import video_models as video
from storage import ProjectError


def headers(source, key):
    if source == video.PIXVERSE:
        return {"API-KEY": key, "Ai-trace-id": str(uuid4())}
    scheme = "Token" if source == video.VIDU else "Bearer"
    result = {"Authorization": f"{scheme} {key}"}
    if source == video.BAILIAN:
        result["X-DashScope-Async"] = "enable"
    return result


def checked(source, data):
    """Several services report application errors inside HTTP 200."""
    failed = (
        (source == video.PIXVERSE and data["ErrCode"] != 0)
        or (source in {video.BAILIAN, video.KLING_AI, video.VIDU, video.SAND}
            and data.get("code") not in (None, 0, "0", "Success"))
        or bool(data.get("base_resp", {}).get("status_code", 0))
    )
    if failed:
        raise ValueError("Provider returned an error envelope")
    return data


def connection_code(source, payload):
    error = payload.get("error")
    base_resp = payload.get("base_resp")
    account = payload.get("data")
    codes = [payload.get("code"), payload.get("ErrCode")]
    if isinstance(base_resp, dict):
        codes.append(base_resp.get("status_code"))
    if source == video.KLING_AI and isinstance(account, dict):
        codes.append(account.get("code"))
    if isinstance(error, dict):
        codes.append(error.get("code"))
        if source == video.MINIMAX_API:
            # 新版 MiniMax 视频 API 把数字业务码放在错误信息末尾。
            match = re.search(r"\(([0-9]+)\)\s*$", str(error.get("message", "")))
            if match:
                codes.append(match.group(1))
        codes.append(error.get("type"))
    return next((code for code in codes if code not in (None, "", 0, "0", "Success")), None)


def connection(source, base, key):
    if not key:
        raise ProjectError("请填写当前视频服务商的 API Key。")
    path = {
        video.BAILIAN: "/tasks",
        video.KLING_AI: "/account/costs",
        video.MINIMAX_API: "/v2/query/video_generation",
        video.VIDU: "/credits",
        video.PIXVERSE: "/account/balance",
        video.SAND: "/v1/balance",
    }[source]
    params = {
        video.BAILIAN: {"page_no": 1, "page_size": 1},
        video.MINIMAX_API: {"page_num": 1, "page_size": 1},
    }.get(source)
    request_headers = headers(source, key)
    label = "Kling 账户查询" if source == video.KLING_AI else f"{source} 只读查询"
    if source == video.KLING_AI:
        end_time = time_ns() // 1_000_000
        params = {"start_time": end_time - 86_400_000, "end_time": end_time}
        request_headers["Content-Type"] = "application/json"
    elif source == video.VIDU:
        request_headers["Content-Type"] = "application/json"
    elif source == video.PIXVERSE and urlsplit(base).hostname == "app-api.pixverseai.cn":
        # 拍我开放平台文档提供带鉴权的模板列表作为只读查询。
        path = "/video/effects/templates/list"
        params = {"type": "1"}
    try:
        response = requests.get(
            base + path, params=params, headers=request_headers,
            timeout=(5, 15), allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise ProjectError(f"{label}未收到 HTTP 响应，请检查网络或代理设置。") from exc

    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    code = connection_code(source, payload)
    response_fields = {
        video.BAILIAN: {"data", "output"},
        video.KLING_AI: {"data"},
        video.MINIMAX_API: {"items", "tasks", "data", "task_list"},
        video.VIDU: {"remains", "packages"},
        video.PIXVERSE: {"Resp"},
        video.SAND: {"availableBalance", "balance", "available_balance", "total_balance", "data", "balances"},
    }[source]
    valid_response = bool(response_fields.intersection(payload))
    if source == video.KLING_AI:
        valid_response = payload.get("code") in (0, "0") and isinstance(payload.get("data"), dict)
    elif source == video.PIXVERSE:
        valid_response = payload.get("ErrCode") in (0, "0") and isinstance(payload.get("Resp"), dict)
    if response.status_code == 200 and code is None and valid_response and not payload.get("error"):
        return

    request_id = (
        payload.get("request_id") or payload.get("requestId") or payload.get("RequestId")
        or response.headers.get("X-Request-ID")
    )
    if source == video.PIXVERSE and not request_id:
        request_detail = f"Ai-trace-id {request_headers['Ai-trace-id']}"
    else:
        request_detail = f"request_id {request_id or '未返回'}"
    code_label = "Kling 错误码" if source == video.KLING_AI else "服务商错误码"
    hint = ""
    if response.status_code == 401:
        hint = "请核对 Base URL 是否匹配 API Key 的签发站点或工作空间。"
    elif response.status_code == 200 and code is None:
        hint = "服务商返回的格式与只读接口文档不符。"
    raise ProjectError(
        f"{label}失败（HTTP {response.status_code}，{code_label} {code or '未返回'}，{request_detail}）。{hint}"
    )


def create_request(base, spec, image_url):
    source, model = spec["source"], spec["model"]
    prompt, duration = spec["prompt"], spec["duration"]
    ratio, resolution = spec["ratio"], spec["resolution"]
    if source == video.BAILIAN:
        params = {"duration": duration, "resolution": resolution.upper(), "ratio": ratio}
        if model.startswith(("happywan", "wan3", "wan2.7")):
            params["audio"] = False
        if model.startswith(("wan2.2", "wan2.5", "wan2.6")):
            # Earlier Wan releases use physical dimensions rather than resolution + aspect ratio.
            sizes = {
                "480p": {"16:9": "832*480", "9:16": "480*832", "1:1": "624*624"},
                "720p": {"16:9": "1280*720", "9:16": "720*1280", "1:1": "960*960"},
                "1080p": {"16:9": "1920*1080", "9:16": "1080*1920", "1:1": "1440*1440"},
            }
            params = {"size": sizes[resolution][ratio], "prompt_extend": False}
            if not model.startswith("wan2.2"):
                params["duration"] = duration
                if model.startswith("wan2.6"):
                    params["audio"] = False
        return base + "/services/aigc/video-generation/video-synthesis", {
            "model": model, "input": {"prompt": prompt}, "parameters": params,
        }
    if source == video.KLING_AI:
        route = "omni-video" if model == "kling-4.0-flash" else "text-to-video"
        return f"{base}/{route}/{model}", {
            "contents": [{"type": "prompt", "text": prompt}],
            "settings": {"duration": duration, "aspect_ratio": ratio, "resolution": resolution},
        }
    if source == video.MINIMAX_API:
        body = {"model": model, "duration": duration, "resolution": resolution.upper()}
        if model.startswith("MiniMax-Hailuo"):
            return base + "/v1/video_generation", {**body, "prompt": prompt}
        return base + "/v2/video_generation", {
            **body, "content": [{"type": "text", "text": prompt}], "ratio": ratio,
        }
    if source == video.VIDU:
        body = {
            "model": model, "prompt": prompt, "duration": duration, "resolution": resolution,
        }
        if model in video.IMAGE_REQUIRED:
            return base + "/img2video", {**body, "images": [image_url(spec["ref"])]}
        return base + "/text2video", {**body, "aspect_ratio": ratio, "audio": False}
    if source == video.PIXVERSE:
        body = {
            "model": model, "prompt": prompt, "duration": duration,
            "aspect_ratio": ratio, "quality": resolution,
        }
        if model == "v7":
            body["generate_audio_switch"] = False
        return base + "/video/text/generate", body
    return base + "/compatible/ark/api/v3/contents/generations/tasks", {
        "model": model, "content": [{"type": "text", "text": prompt}],
        "duration": duration, "ratio": ratio, "resolution": resolution, "generate_audio": False,
    }


def receipt(source, data):
    data = checked(source, data)
    if source == video.PIXVERSE:
        return str(data["Resp"]["video_id"])
    if source == video.BAILIAN:
        return data["output"]["task_id"]
    if source == video.KLING_AI:
        task = data["data"]
        if isinstance(task, list):
            task = task[0]
        return task.get("id") or task["task_id"]
    return data.get("task_id") or data["id"]


def get(base, path, source, key, params=None):
    response = requests.get(
        base + path, headers=headers(source, key), params=params,
        timeout=(10, 45), allow_redirects=False,
    )
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("Unexpected HTTP status")
    return checked(source, response.json())


def poll(base, spec, key, task_id):
    source, model = spec["source"], spec["model"]
    if source == video.BAILIAN:
        item = get(base, "/tasks/" + task_id, source, key)["output"]
        status = item["task_status"].lower()
        return status, item.get("video_url")
    if source == video.KLING_AI:
        items = get(base, "/tasks", source, key, {"task_ids": task_id})["data"]
        if isinstance(items, dict):
            items = items["tasks"]
        item = next(
            (item for item in items if str(item.get("id") or item.get("task_id")) == task_id),
            None,
        )
        if item is None:
            raise ValueError("Requested task is absent")
        status = item["status"].lower()
        return status, item["outputs"][0]["url"] if status == "succeeded" else None
    if source == video.MINIMAX_API:
        if model.startswith("MiniMax-Hailuo"):
            item = get(base, "/v1/query/video_generation", source, key, {"task_id": task_id})
            status = item["status"].lower()
            if status == "success":
                file = get(base, "/v1/files/retrieve", source, key, {"file_id": item["file_id"]})
                return status, file["file"]["download_url"]
            return status, None
        item = get(base, "/v2/query/video_generation/" + task_id, source, key)
        item = item.get("task") or item
        return item["status"].lower(), (item.get("content") or {}).get("url")
    if source == video.VIDU:
        item = get(base, f"/tasks/{task_id}/creations", source, key)
        status = str(item.get("state") or item["status"]).lower()
        return status, item["creations"][0]["url"] if status == "success" else None
    if source == video.PIXVERSE:
        item = get(base, "/video/result/" + task_id, source, key)["Resp"]
        status = {1: "success", 5: "processing", 7: "failed", 8: "failed"}.get(item["status"])
        if status is None:
            raise ValueError("Unknown PixVerse status")
        return status, item.get("url")
    item = get(base, "/compatible/ark/api/v3/contents/generations/tasks/" + task_id, source, key)
    return item["status"].lower(), (item.get("content") or {}).get("video_url")
