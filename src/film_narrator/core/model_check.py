"""OpenAI 兼容端点的配置校验与连通性探测。

模型自由化之后，最常见的失败是「填完才发现 key 不对、模型名不存在、地址少了 /v1」，
而这类错误在正式生成里要跑掉几十秒和一次真实计费才看得见。这里把校验和探测做成纯函数，
供 CLI（film-narrator doctor --models）与创作台共用，不产生任何持久化副作用。
"""

from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.request
from urllib.parse import urlsplit

TIMEOUT = 20
MAX_BYTES = 4096
_TIPS = {
    400: "请求不被接受，检查模型 ID 与参数",
    401: "API Key 无效",
    403: "账号无权访问该模型",
    404: "模型 ID 或接口路径不存在",
    408: "服务端超时",
    422: "请求参数不被接受",
    429: "触发限流，稍后再试",
    500: "服务端错误",
    502: "网关错误",
    503: "服务不可用",
}


PROVIDER_HOSTS = (("ark", ("volces", "/ark")), ("dashscope", ("dashscope", "aliyuncs")))


def provider(base: str) -> str:
    """按接口地址识别服务商。只有这两家的思考开关字段我们确定，其余端点不发送。"""
    b = str(base or "").lower()
    for name, marks in PROVIDER_HOSTS:
        if any(m in b for m in marks):
            return name
    return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """跟随重定向会把 Authorization 带到别的主机，探测一律不跟随。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def validate_base(base: str) -> str:
    """接口地址必须 HTTPS（本机允许 HTTP），且不带认证信息、查询串或 /chat/completions。"""
    value = base.strip().rstrip("/")
    try:
        url = urlsplit(value)
        local = url.hostname in ("localhost", "127.0.0.1", "::1")
        ok = bool(url.hostname) and (url.scheme == "https" or (local and url.scheme == "http"))
        ok = ok and url.port != 0 and url.username is None and not url.query and not url.fragment
    except ValueError:
        ok = False
    if (
        not ok
        or "\\" in value
        or any(c.isspace() for c in value)
        or value.endswith("/chat/completions")
        or "169.254." in value
    ):
        raise ValueError(
            "请填写 HTTPS Base URL，本机可用 HTTP，请勿包含认证信息、查询串或 /chat/completions"
        )
    return value


def validate_model(model: str) -> str:
    value = model.strip()
    if not value or value.startswith("-") or any(ord(c) < 32 for c in value):
        raise ValueError("请填写模型 ID")
    if len(value) > 120:
        raise ValueError("模型 ID 过长")
    return value


def _reason(exc: urllib.error.URLError) -> str:
    why = getattr(exc, "reason", None)
    if isinstance(why, ssl.SSLError):
        return "证书校验失败"
    if isinstance(why, ConnectionRefusedError):
        return "端口拒绝连接"
    if isinstance(why, TimeoutError):
        return "连接超时"
    if isinstance(why, OSError) and why.strerror:
        return str(why.strerror)
    return str(why or exc)[:80]


_CODE_HINTS = {"ModelNotOpen": "账号未开通该模型，请到服务商控制台开通",
               "SetLimitExceeded": "该模型用量已达上限并被暂停",
               "InvalidApiKey": "API Key 无效",
               "AuthenticationError": "API Key 无效或未授权"}


def _http_detail(exc: urllib.error.HTTPError) -> str:
    """从错误响应体里取服务商自己的 code/message，取不到就返回空串。"""
    try:
        raw = exc.read(2048).decode("utf-8", "ignore")
        err = (json.loads(raw) or {}).get("error") or {}
    except Exception:
        return ""
    if isinstance(err, str):
        err = {"message": err}
    code = str(err.get("code") or "")
    msg = str(err.get("message") or "")
    hint = _CODE_HINTS.get(code) or msg[:90]
    return f"{code}（{hint}）" if code and hint and hint != code else (code or hint)


def probe(model: str, base: str, key: str, timeout: int = TIMEOUT) -> tuple[bool, str]:
    """发一条 1 token 的最小请求，只判定端点、密钥与模型名是否可用。"""
    if not key or not key.isascii() or not key.isprintable():
        return False, "请填写 API Key"
    body = json.dumps(
        {"model": model, "messages": [{"role": "user", "content": "ping"}],
         "max_tokens": 1, "stream": False}
    ).encode()
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            resp.read(MAX_BYTES)
        return True, "可用"
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            return False, "接口返回重定向，请填写最终的 API 地址"
        # 同一状态码在不同服务商含义不同（方舟的 404 是"未开通"而不是"模型名写错"），
        # 所以优先透传服务端自己的错误码与说明，猜的文案只兜底。
        # 注意响应体只能读一次，先存下来再拼文案。
        detail = _http_detail(exc) or _TIPS.get(exc.code, "")
        return False, f"HTTP {exc.code}" + (f"：{detail}" if detail else "")
    except urllib.error.URLError as exc:
        return False, f"无法连接（{_reason(exc)}）"
    except socket.timeout:
        return False, "连接超时，请稍后重试"
    except (OSError, ValueError) as exc:
        return False, f"探测失败：{str(exc)[:80]}"
