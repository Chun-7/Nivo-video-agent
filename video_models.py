"""按服务商约定保存模型规格。Modelflare 采用原项目已适配的固定时长文生视频参数。"""

from urllib.parse import urljoin, urlsplit

import requests

from storage import ProjectError, staging

ARK = "火山方舟 · Seedance"
LOCAL = "本地素材"
BAILIAN = "阿里云百炼"
KLING_AI = "Kling AI"
MINIMAX_API = "MiniMax 开放平台"
VIDU = "Vidu 开放平台"
PIXVERSE = "PixVerse Platform"
SAND = "Sand AI"
SEEDANCE_DRAFT = "doubao-seedance-2-5-260628:draft"
WAN = "通义万相 · Wan"
MINIMAX = "MiniMax · 海螺"
KLING = "可灵 · Kling"
HORSE = "HappyHorse"
GATEWAY = "https://modelflare.dev/v1/videos"
ARK_OPTIONS = {
    "doubao-seedance-2-6-261215": "Seedance 2.6",
    "doubao-seedance-2-6-flash-261215": "Seedance 2.6 Flash",
    "doubao-seedance-2-5-flash-261115": "Seedance 2.5 Flash",
    "doubao-seedance-2-5-260628": "Seedance 2.5",
    SEEDANCE_DRAFT: "Seedance 2.5（样片模式）",
    "doubao-seedance-2-0-260128": "Seedance 2.0",
    "doubao-seedance-2-0-fast-260128": "Seedance 2.0 Fast",
    "doubao-seedance-2-0-mini-260615": "Seedance 2.0 Mini",
}
GATEWAY_MODELS = {
    WAN: {"wan3.0-video-prime": "Wan 3.0 Prime", "wan3.0-video": "Wan 3.0", "wan2.7-t2v": "Wan 2.7"},
    MINIMAX: {"MiniMax-H3": "MiniMax H3"},
    KLING: {
        "kling-3.0": "Kling 3.0",
        "kling-3.0-omni": "Kling Video 3.0 Omni",
        "kling-3.0-turbo": "Kling 3.0 Turbo",
        "kling-2.6": "Kling 2.6",
        "kling-2.5-turbo": "Kling 2.5 Turbo",
        "kling-o1": "Kling O1",
    },
    HORSE: {"happyhorse-1.1-t2v": "HappyHorse 1.1"},
}


NATIVE_MODELS = {
    BAILIAN: {
        "happywan": "HappyWan",
        "happywan-prime": "HappyWan Prime",
        "wan3.0-video": "Wan 3.0",
        "wan3.0-video-prime": "Wan 3.0 Prime",
        "wan2.7-t2v": "Wan 2.7",
        "wan2.6-t2v": "Wan 2.6",
        "wan2.5-t2v-preview": "Wan 2.5 Preview",
        "wan2.2-t2v-plus": "Wan 2.2 Plus",
        "happyhorse-1.1-t2v": "HappyHorse 1.1",
        "happyhorse-1.0-t2v": "HappyHorse 1.0",
    },
    KLING_AI: {
        "kling-4.5-preview": "Kling 4.5 Preview",
        "kling-4.0": "Kling 4.0",
        "kling-4.0-flash": "Kling 4.0 Flash",
    },
    MINIMAX_API: {
        "MiniMax-H3": "MiniMax H3",
        "MiniMax-H3-Highspeed": "MiniMax H3 Highspeed",
        "MiniMax-H3-Max": "MiniMax H3 Max",
        "MiniMax-Hailuo-2.3": "MiniMax Hailuo 2.3",
        "MiniMax-Hailuo-02": "MiniMax Hailuo 02",
    },
    VIDU: {
        "viduq2": "Vidu Q2",
        "viduq2-pro": "Vidu Q2 Pro",
        "viduq2-turbo": "Vidu Q2 Turbo",
        "viduq3-pro": "Vidu Q3 Pro",
    },
    PIXVERSE: {"v7": "PixVerse V7", "v5.5": "PixVerse V5.5"},
    SAND: {"magi-2": "MAGI-2"},
}
FAMILIES = {**NATIVE_MODELS, **GATEWAY_MODELS}

NATIVE_CONFIG = {
    BAILIAN: ("https://dashscope.aliyuncs.com/api/v1", "DASHSCOPE_API_KEY"),
    KLING_AI: ("https://api-beijing.klingai.com", "KLING_API_KEY"),
    MINIMAX_API: ("https://api.minimax.cn", "MINIMAX_API_KEY"),
    VIDU: ("https://api.vidu.cn/ent/v2", "VIDU_API_KEY"),
    PIXVERSE: ("https://app-api.pixverseai.cn/openapi/v2", "PIXVERSE_API_KEY"),
    SAND: ("https://api.sandai.cn", "SAND_API_KEY"),
}
# 这些地址是旧版任务未保存 base 字段时使用的端点。
LEGACY_NATIVE_BASES = {
    KLING_AI: "https://api-singapore.klingai.com",
    VIDU: "https://api.vidu.com/ent/v2",
    PIXVERSE: "https://app-api.pixverse.ai/openapi/v2",
    SAND: "https://api.sand.ai",
}
IMAGE_REQUIRED = {"viduq2-pro", "viduq2-turbo"}


def service_label(source):
    return f"Modelflare · {source}" if source in GATEWAY_MODELS else source


def account_model(model):
    return model.removesuffix(":draft")


def native_limit(source, model):
    if source == BAILIAN:
        if model.startswith("happywan"):
            return 45
        if model.startswith("wan3"):
            return 30
        if model.startswith("wan2.2"):
            return 5
        return 15 if model.startswith(("happyhorse", "wan2.6", "wan2.7")) else 10
    if source == KLING_AI:
        return {"kling-4.5-preview": 45, "kling-4.0": 30, "kling-4.0-flash": 20}[model]
    if source == MINIMAX_API:
        return 6 if model.startswith("MiniMax-Hailuo") else 15
    if source == VIDU:
        return 16 if model == "viduq3-pro" else 10
    if source == PIXVERSE:
        return 60 if model == "v7" else 8
    return 30


def generation_duration(source, model, seconds):
    if source in GATEWAY_MODELS:
        return 5
    if source not in NATIVE_MODELS:
        return max(4, seconds)
    if source == BAILIAN:
        if model.startswith(("wan2.2", "wan2.5")):
            return next(value for value in (5, 10, 15) if value >= seconds)
        return max(3 if model.startswith("happyhorse") else 2, seconds)
    if source == MINIMAX_API:
        if model.startswith("MiniMax-Hailuo"):
            return 6
        return max(5 if model == "MiniMax-H3-Max" else 4, seconds)
    if source == PIXVERSE and model == "v5.5":
        return 5 if seconds <= 5 else 8
    return max(4 if source == SAND else 3 if source in {KLING_AI, PIXVERSE} else 1, seconds)


def native_resolutions(source, model):
    hd = ("720p", "1080p")
    if source == BAILIAN:
        if model == "happywan-prime":
            return ("480p", *hd, "4k")
        if model == "wan2.2-t2v-plus":
            return ("480p", "1080p")
        if model in {"wan2.6-t2v", "wan2.7-t2v", "happyhorse-1.0-t2v"}:
            return hd
        return ("480p", *hd)
    if source == KLING_AI:
        return {
            "kling-4.5-preview": ("480p", "1080p"),
            "kling-4.0": (*hd, "4k"),
            "kling-4.0-flash": ("720p",),
        }[model]
    if source == MINIMAX_API:
        if model.startswith("MiniMax-Hailuo"):
            return ("768p", "1080p")
        return {
            "MiniMax-H3": ("768p", "2k"),
            "MiniMax-H3-Highspeed": ("480p", "768p"),
            "MiniMax-H3-Max": ("480p", "768p"),
        }[model]
    if source == VIDU:
        return ("540p", *hd)
    if source == PIXVERSE:
        return ("480p", *hd, "2k") if model == "v7" else ("360p", "540p", *hd)
    return ("1080p",)


def limit(source, model):
    if source == LOCAL:
        return 60
    if source in NATIVE_MODELS:
        return native_limit(source, model) if model in NATIVE_MODELS[source] else 60
    if source in GATEWAY_MODELS:
        return 5
    return 15 if (model or "").startswith(("ep-", "doubao-seedance-2-0")) else 30


def resolutions(source, model):
    """模型接口的真实规格，独立于本机编码尺寸。"""
    hd = ("720p", "1080p")
    if source == ARK:
        if model == SEEDANCE_DRAFT:
            return ("480p",)
        if model.startswith("ep-"):
            return ("720p",)  # 接入点 ID 不含底层版本，选用公共规格。
        if not model.startswith(("doubao-seedance-2-6", "doubao-seedance-2-5", "doubao-seedance-2-0")):
            return ("720p",)
        if model.startswith("doubao-seedance-2-6"):
            return ("480p", *hd) if "flash" in model else (*hd, "4k")
        if any(tag in model for tag in ("flash", "fast", "mini")):
            return ("480p", "720p")
        return ("480p", *hd, "4k")
    if model not in FAMILIES.get(source, {}):
        raise ProjectError("视频模型与服务商不匹配，请重新选择。")
    if source in NATIVE_MODELS:
        return native_resolutions(source, model)
    if source == MINIMAX:
        return ("768p", "2k")
    if model.startswith("wan3"):
        return ("480p", *hd)
    if model in {"kling-3.0", "kling-3.0-omni"}:
        return (*hd, "4k")
    return hd


def default_resolution(source, model=None):
    preferred = "768p" if source in {MINIMAX, MINIMAX_API} else "720p"
    if model:
        options = resolutions(source, model)
        return preferred if preferred in options else options[-1]
    return preferred


def profile(source, model, selected=None):
    # 保留旧任务的 std / 768P 缓存键，切换规格时使用独立的任务指纹。
    selected = selected or default_resolution(source, model)
    if selected not in resolutions(source, model):
        raise ProjectError("该模型不支持所选的分镜分辨率，请重新选择。")
    if source == MINIMAX:
        return selected.upper()
    if source == KLING and model != "kling-3.0-turbo":
        return {"720p": "std", "1080p": "pro", "4k": "4k"}[selected]
    return selected


def payload(spec):
    source, model = spec["source"], spec["model"]
    resolution = spec.get("resolution") or profile(source, model)
    ratio, prompt = spec["ratio"], spec["prompt"]
    if source == MINIMAX:
        return {
            "model": model,
            "duration": 5,
            "resolution": resolution,
            "ratio": ratio,
            "content": [{"type": "text", "text": prompt}],
        }
    if model == "kling-3.0-turbo":
        return {
            "model": model,
            "contents": [{"type": "prompt", "text": prompt}],
            "settings": {"duration": 5, "resolution": resolution, "aspect_ratio": ratio},
        }
    if model == "kling-3.0-omni" and resolution == "4k":
        return {
            "model": model,
            "prompt": prompt,
            "duration": 5,
            "resolution": "4k",
            "aspect_ratio": ratio,
            "sound": "off",
        }
    if source == KLING:
        return {
            "model_name": model,
            "prompt": prompt,
            "duration": "5",
            "mode": resolution,
            "aspect_ratio": ratio,
            "sound": "off",
        }
    params = {"duration": 5, "resolution": resolution.upper(), "ratio": ratio}
    if source == WAN:
        params["prompt_extend"] = False
        if model.startswith("wan3"):
            params["audio"] = False
    return {"model": model, "input": {"prompt": prompt}, "parameters": params}


def download(url, headers, movie, validate):
    # 仅网关的 /content 端点使用 Authorization，跳到对象存储时清空凭据。
    for hop in range(6):
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ProjectError("视频下载地址无效，已保存任务 ID。")
        with requests.get(
            url,
            headers=headers if hop == 0 else {},
            stream=True,
            allow_redirects=False,
            timeout=(15, 120),
        ) as response:
            if response.status_code in {301, 302, 303, 307, 308}:
                url = urljoin(url, response.headers["Location"])
                continue
            if response.status_code != 200:
                raise ProjectError("视频下载失败，请用原任务续查。")
            with staging(movie) as temp:
                with temp.open("wb") as output:
                    for chunk in response.iter_content(512 * 1024):
                        if output.tell() + len(chunk) > 512 * 1024 * 1024:
                            raise ProjectError("单镜结果超过 512 MB。")
                        output.write(chunk)
                validate(temp)
            return movie
    raise ProjectError("视频下载重定向次数过多。")
