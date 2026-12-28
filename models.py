"""文本接口、Gemini 图文请求和 Claude Code 本地订阅入口。"""

import json
import os
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

import requests

from storage import ProjectError

GPT = "GPT"
CLAUDE = "Claude"
GEMINI = "Gemini"
DOUBAO = "豆包"
QWEN = "千问"
MINIMAX = "MiniMax"
CLI = "Claude Code"
PRESETS = {
    GPT: ("https://api.openai.com/v1", "gpt-5.4-mini", "OPENAI_API_KEY"),
    CLAUDE: ("https://api.anthropic.com/v1", "claude-sonnet-5-6", "ANTHROPIC_API_KEY"),
    GEMINI: ("https://generativelanguage.googleapis.com/v1beta", "gemini-4-neon", "GEMINI_API_KEY"),
    "DeepSeek": ("https://api.deepseek.com", "deepseek-flash", "DEEPSEEK_API_KEY"),
    DOUBAO: ("https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-2-0-lite-260428", "ARK_API_KEY"),
    QWEN: ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.7-plus", "DASHSCOPE_API_KEY"),
    "Kimi": ("https://api.moonshot.cn/v1", "kimi-k3.1-pro", "MOONSHOT_API_KEY"),
    "GLM": ("https://open.bigmodel.cn/api/paas/v4", "glm-5.3-flash", "ZHIPU_API_KEY"),
    MINIMAX: ("https://api.minimax.cn/anthropic/v1", "MiniMax-M3.1-Flash", "MINIMAX_API_KEY"),
    "Grok": ("https://api.grok.com/v1", "grok-4.7", "XAI_API_KEY"),
}
PROVIDER_ALIASES = {
    "OpenAI": GPT,
    "Anthropic Claude": CLAUDE,
    "Google Gemini": GEMINI,
    "通义千问": QWEN,
}
MODEL_PREFIXES = {
    GPT: ("gpt-", "o1", "o3", "o4", "chatgpt-"),
    CLAUDE: ("claude-",),
    GEMINI: ("gemini-",),
    "DeepSeek": ("deepseek-",),
    DOUBAO: ("doubao-seed-", "doubao-pro-", "doubao-lite-", "ep-"),
    QWEN: ("qwen",),
    "Kimi": ("kimi-", "moonshot-v1"),
    "GLM": ("glm-",),
    MINIMAX: ("minimax-m",),
    "Grok": ("grok-",),
}


def claude_code(model, instruction, prompt):
    executable = shutil.which("claude")
    if not executable:
        raise ProjectError("未找到 Claude Code。请安装并登录 claude，或选择 Anthropic Claude API。")
    if not re.fullmatch(r"[\w.-]+", model):
        raise ProjectError("Claude Code 模型名只能包含字母、数字、点、下划线或短横线。")
    # 与 MoneyPrinterTurbo 同样隔离项目钩子、工具和可能改变计费账号的变量。
    env = {
        k: v
        for k, v in os.environ.items()
        if k in {"ANTHROPIC_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"}
        or (
            not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CODE_SKIP_"))
            and k not in {"AWS_BEARER_TOKEN_BEDROCK", "CLAUDE_CODE_GATEWAY_TOKEN_FILE_DESCRIPTOR"}
        )
    }
    with tempfile.TemporaryDirectory() as temp:
        try:
            result = subprocess.run(
                [
                    executable,
                    "-p",
                    "--output-format",
                    "json",
                    "--tools",
                    "",
                    "--safe-mode",
                    "--model",
                    model,
                    "--system-prompt",
                    "Return only the requested JSON.",
                ],
                input=instruction + "\n" + prompt,
                text=True,
                encoding="utf8",
                env=env,
                cwd=temp,
                check=False,  # 同时检查命令退出码与 Claude Code 返回的 is_error。
                capture_output=True,
                timeout=150,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            body = json.loads(result.stdout)
            if result.returncode or body.get("is_error"):
                raise ValueError
            return body["result"]
        except (
            OSError,
            subprocess.TimeoutExpired,
            ValueError,
            AttributeError,
            KeyError,
            TypeError,
        ) as exc:
            raise ProjectError(
                "Claude Code 调用失败，请检查登录、订阅额度与 --safe-mode 支持。"
            ) from exc


def request_json(url, headers, payload):
    try:
        result = requests.post(
            url, headers=headers, json=payload, timeout=(12, 150), allow_redirects=False
        )
    except requests.exceptions.ProxyError as exc:
        raise ProjectError("无法通过代理连接模型服务，请检查代理是否可用。") from exc
    except requests.exceptions.SSLError as exc:
        raise ProjectError("模型接口的 TLS 连接失败，请检查接口地址、证书和系统时间。") from exc
    except requests.exceptions.ConnectTimeout as exc:
        raise ProjectError("连接模型服务超时，请检查网络和 Base URL。") from exc
    except requests.Timeout as exc:
        raise ProjectError("等待模型回复超时，服务端可能仍在处理，请先核对请求记录再重试。") from exc
    except requests.ConnectionError as exc:
        raise ProjectError("无法连接模型服务或连接已中断，请检查网络和接口地址。") from exc
    except requests.RequestException as exc:
        raise ProjectError("模型请求失败，请检查网络和接口地址。") from exc
    if result.status_code != 200:
        hints = {
            400: "请核对模型 ID 和请求参数。",
            401: "请核对当前服务商的 API Key。",
            402: "请核对模型服务余额和额度。",
            403: "请核对账号和模型访问权限。",
            404: "请核对 Base URL 和模型 ID。",
            429: "请检查请求频率及可用额度，稍后再试。",
        }
        hint = hints.get(result.status_code, "请检查模型服务状态和接口地址。")
        raise ProjectError(f"模型接口返回 HTTP {result.status_code}。{hint}")
    try:
        return result.json()
    except ValueError as exc:
        raise ProjectError("模型接口返回了无法解析的数据，请检查 Base URL 和代理设置。") from exc


def gemini(model, key, parts, base=None):
    if not key or not re.fullmatch(r"[\w.-]+", model):
        raise ProjectError("请填写有效的 Gemini 密钥和模型 ID。")
    result = request_json(
        f"{base or PRESETS[GEMINI][0]}/models/{model}:generateContent",
        {"x-goog-api-key": key},
        {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json"},
        },
    )
    output = result["candidates"][0]
    if output.get("finishReason", "STOP") != "STOP":
        raise ProjectError("Gemini 的回复不完整，请精简要求后再试。")
    return "".join(p.get("text", "") for p in output["content"]["parts"] if not p.get("thought"))


def complete(provider, base, model, key, instruction, inputs):
    provider = PROVIDER_ALIASES.get(provider, provider)
    if provider == CLI:
        return claude_code(model, instruction, inputs)
    check_base(base, key)
    base = base.rstrip("/")
    if provider == GEMINI:
        return gemini(model, key, [{"text": instruction + "\n" + inputs}], base)
    if provider == "Grok":
        result = request_json(
            base + "/responses",
            {"Authorization": "Bearer " + key},
            {"model": model, "instructions": instruction, "input": inputs},
        )
        if result.get("status") != "completed":
            raise ProjectError("Grok 没有返回完整文案，请稍后重试。")
        return "".join(
            part["text"]
            for item in result.get("output", [])
            if item["type"] == "message"
            for part in item["content"]
            if part["type"] == "output_text"
        )
    messages = [{"role": "user", "content": inputs}]
    if provider in {CLAUDE, MINIMAX}:
        result = request_json(
            base + "/messages",
            {"x-api-key": key, "anthropic-version": "2023-06-01"},
            {"model": model, "max_tokens": 8192, "system": instruction, "messages": messages},
        )
        if result.get("stop_reason") in {"max_tokens", "refusal"} or result.get("type") == "error":
            raise ProjectError("Claude 未返回完整分镜。")
        return "".join(c["text"] for c in result["content"] if c["type"] == "text")
    messages.insert(0, {"role": "system", "content": instruction})
    headers = {"Authorization": "Bearer " + key} if key else {}
    result = request_json(
        base + "/chat/completions", headers, {"model": model, "messages": messages}
    )
    if result.get("base_resp", {}).get("status_code", 0):
        raise ProjectError("模型服务拒绝请求，请检查模型权限和余额。")
    choice = result["choices"][0]
    if choice.get("finish_reason") in {"length", "content_filter"}:
        raise ProjectError("模型输出不完整，请缩减创作要求后再试。")
    return choice["message"]["content"]


def check_base(base, key):
    try:
        url = urlsplit(base)
        _ = url.port
        if url.username or url.password or url.query or url.fragment:
            raise ValueError
    except ValueError as exc:
        raise ProjectError("请检查 Base URL，只填写接口根地址。") from exc
    local = url.hostname in {"localhost", "127.0.0.1"}
    if not url.hostname or (url.scheme != "https" and not (url.scheme == "http" and local)):
        raise ProjectError("请填写 HTTPS 接口地址，本机服务可使用 HTTP。")
    if not key and not local:
        raise ProjectError("请先填写 API Key。")


# 未连接时提供可编辑的示例，账号目录独立于预设，按服务商和密钥分开缓存。
ALTERNATIVES = {
    "DeepSeek": ["deepseek-v4-pro"],
    GEMINI: ["gemini-4-hydrogen", "gemini-3.8-flash"],
    CLAUDE: ["claude-sonnet-5", "claude-haiku-5-5"],
    QWEN: ["qwen3.8-flash", "qwen-plus"],
    "Kimi": ["kimi-k3.1-pro-highspeed", "kimi-k3"],
    GPT: ["gpt-6.3-astra", "gpt-5.5"],
    "GLM": ["glm-5.3", "glm-5.4"],
    MINIMAX: ["MiniMax-M3"],
}


def catalog_error(response, data):
    error = data.get("error")
    error = error if isinstance(error, dict) else {}
    code = error.get("code") or error.get("status") or error.get("type") or data.get("code")
    request_id = data.get("request_id") or response.headers.get("request-id") or response.headers.get("x-request-id")
    details = [f"HTTP {response.status_code}"]
    for label, value in (("错误码", code), ("request_id", request_id)):
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", str(value or "")):
            details.append(f"{label} {value}")
    hint = {
        400: "请核对接口参数及服务商支持的地区。",
        401: "请核对 API Key 与 Base URL 是否属于同一服务商、站点或工作空间。",
        403: "请核对 API Key 权限和服务商支持的地区。",
        404: "请核对 Base URL 及该地址是否提供模型目录。",
        429: "请检查请求频率和账号额度。",
    }.get(response.status_code, "请核对服务商状态和接口地址。")
    return ProjectError(f"模型目录查询失败（{'，'.join(details)}）。{hint}")


def catalog(provider, base, key):
    """只发目录 GET。处理 Gemini 和 Claude 的分页，不把请求或密钥回显到页面。"""
    provider = PROVIDER_ALIASES.get(provider, provider)
    check_base(base, key)
    base = base.rstrip("/")
    catalog_url = base + "/models"
    host = urlsplit(base).hostname
    qwen_workspace = (
        provider == QWEN and base.endswith("/compatible-mode/v1")
        and (host.endswith(".maas.aliyuncs.com") or host == "dashscope-us.aliyuncs.com")
    )
    headers = {"Authorization": "Bearer " + key} if key else {}
    params = {}
    if qwen_workspace:
        catalog_url = base.removesuffix("/compatible-mode/v1") + "/api/v1/models"
        params = {"providers": "qwen", "page_no": 1, "page_size": 20}
    elif provider == GEMINI:
        headers = {"x-goog-api-key": key}
        params["pageSize"] = 100
    elif provider in {CLAUDE, MINIMAX}:
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        params["limit"] = 100
    entries = {}
    try:
        for _ in range(20):
            response = requests.get(
                catalog_url,
                headers=headers,
                params=dict(params),
                timeout=(5, 12),
                allow_redirects=False,
            )
            try:
                data = response.json()
            except ValueError:
                data = {}
            if response.status_code != 200:
                raise catalog_error(response, data if isinstance(data, dict) else {})
            if isinstance(data, dict) and (data.get("error") or data.get("success") is False):
                raise catalog_error(response, data)
            rows = data["output"]["models"] if qwen_workspace else data["models" if provider == GEMINI else "data"]
            for row in rows:
                if provider == GEMINI:
                    if "generateContent" not in row.get(
                        "supportedGenerationMethods", ["generateContent"]
                    ):
                        continue
                    name = row["name"].removeprefix("models/")
                else:
                    name = row["model" if qwen_workspace else "id"]
                prefixes = MODEL_PREFIXES.get(provider)
                if prefixes and not name.lower().startswith(prefixes):
                    continue
                if provider != "Modelflare" and any(
                    tag in name.lower()
                    for tag in (
                        "embedding",
                        "-tts",
                        "-image",
                        "whisper",
                        "moderation",
                        "-audio",
                        "-realtime",
                        "rerank",
                        "transcribe",
                        "dall-e",
                        "sora-",
                        "veo-",
                        "seedance",
                        "seedream",
                        "-live",
                        "-imagine",
                    )
                ):
                    continue
                entries[name] = (
                    float(row.get("created") or 0) if str(row.get("created")).isdigit() else 0
                )
            if qwen_workspace and params["page_no"] * params["page_size"] < data["output"]["total"]:
                params["page_no"] += 1
            elif provider == GEMINI and data.get("nextPageToken"):
                params["pageToken"] = data["nextPageToken"]
            elif provider in {CLAUDE, MINIMAX} and data.get("has_more"):
                params["after_id"] = data["last_id"]
            else:
                break
        else:
            raise ProjectError("目录分页过多，请直接填写模型 ID。")
    except ProjectError:
        raise
    except requests.exceptions.ProxyError as exc:
        raise ProjectError("无法经当前代理读取模型目录，请检查 Nivo 进程使用的代理设置。") from exc
    except requests.exceptions.SSLError as exc:
        raise ProjectError("模型目录的 TLS 连接失败，请检查接口地址、证书和系统时间。") from exc
    except requests.Timeout as exc:
        raise ProjectError("读取模型目录超时，请检查网络和 Base URL。") from exc
    except (requests.RequestException, AttributeError, ValueError, KeyError, TypeError) as exc:
        raise ProjectError("无法读取模型目录，请核对地址和网络，或手动填写模型 ID。") from exc
    if not entries:
        raise ProjectError("目录没有返回可选模型，可手动填写模型 ID。")
    return sorted(entries, key=entries.get, reverse=True)
