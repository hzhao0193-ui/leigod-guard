"""Leigod Accelerator (雷神加速器) Web API client using Python stdlib only."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

HOSTS = (
    "https://webapi.leigod.com",
    "https://webapi.nn.com",
)

COMMON_PARAMS = {
    "os_type": "4",
    "region_code": "1",
    "src_channel": "guanwang",
    "lang": "zh_CN",
}

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Origin": "https://www.leigod.com",
    "Referer": "https://www.leigod.com/",
    "Content-Type": "application/json;charset=UTF-8",
    "Accept": "application/json, text/plain, */*",
}

DEFAULT_SIGN_KEY = "5C5A639C20665313622F51E93E3F2783"

CODE_OK = 0
CODE_ALREADY_PAUSED = 400803
EXPIRED_CODES = {400006, 400007}


@dataclass
class UserStatus:
    ok: bool
    is_paused: bool | None = None
    pause_status_id: int | None = None
    mobile_num: str = ""
    expiry_text: str = "未知"
    token_expired: bool = False
    code: int | None = None
    message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PauseResult:
    ok: bool
    already_paused: bool = False
    token_expired: bool = False
    code: int | None = None
    message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class LoginResult:
    ok: bool
    account_token: str = ""
    needs_captcha: bool = False
    code: int | None = None
    message: str = ""


def _is_token_expired(code: int | None, message: str) -> bool:
    if code in EXPIRED_CODES:
        return True
    msg = message or ""
    return any(keyword in msg for keyword in ("失效", "过期", "重新登录", "登录已"))


def _format_duration_seconds(seconds: int) -> str:
    if seconds <= 0:
        return "0 分钟"
    hours, rem = divmod(seconds, 3600)
    minutes = rem // 60
    if hours >= 24:
        days, rem_hours = divmod(hours, 24)
        return f"{days} 天 {rem_hours} 小时 {minutes} 分钟"
    if hours > 0:
        return f"{hours} 小时 {minutes} 分钟"
    return f"{minutes} 分钟"


def _format_expiry_text(data: dict[str, Any]) -> str:
    """Format remaining time defensively across Leigod API field variants."""
    expiry_time = data.get("expiry_time")
    if isinstance(expiry_time, str) and expiry_time.strip():
        return expiry_time.strip()

    for key in ("expiry_time_samp", "exp_time", "expiry_time"):
        value = data.get(key)
        if value is None or value == "":
            continue
        try:
            num = int(float(value))
        except (TypeError, ValueError):
            continue
        if num <= 0:
            continue
        # If it looks like a Unix timestamp (> year 2001), format as delta if future else datetime.
        if num > 1_000_000_000:
            now = int(time.time())
            if num > now:
                return f"约 {_format_duration_seconds(num - now)}"
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(num))
        return _format_duration_seconds(num)

    return "未知"


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _open_url(req: urllib.request.Request, timeout: float, use_proxy: bool = False):
    """Open URL directly (bypassing Windows/env proxy) by default, or via system proxy."""
    if use_proxy:
        return urllib.request.urlopen(req, timeout=timeout)
    return _DIRECT_OPENER.open(req, timeout=timeout)


def _post_json(
    path: str,
    payload: dict[str, Any],
    timeout: float = 5.0,
    include_common_params: bool = True,
    retries: int = 1,
    allow_proxy_fallback: bool = True,
) -> tuple[int, dict[str, Any] | None, str]:
    """POST JSON directly first (bypassing system proxy), with fallback across hosts and optional proxy fallback.

    Returns (http_status, parsed_json_or_none, error_or_raw_text).
    """
    query = f"?{urllib.parse.urlencode(COMMON_PARAMS)}" if include_common_params else ""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    # Split total timeout budget across hosts so shutdown latency stays bounded.
    per_host_timeout = max(1.0, float(timeout))
    if len(HOSTS) > 1:
        primary_timeout = max(1.0, float(timeout) * 0.6)
        fallback_timeout = max(1.0, float(timeout) * 0.4 + 0.5)
        timeouts = [primary_timeout, fallback_timeout]
    else:
        timeouts = [per_host_timeout]

    last_status = 0
    last_error = "网络请求失败"
    rounds = max(1, int(retries))

    def _attempt(url: str, host_timeout: float, use_proxy: bool) -> tuple[bool, int, dict[str, Any] | None, str]:
        req = urllib.request.Request(url, data=body, headers=DEFAULT_HEADERS, method="POST")
        try:
            with _open_url(req, timeout=host_timeout, use_proxy=use_proxy) as resp:
                status = getattr(resp, "status", 200)
                raw_text = resp.read().decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(raw_text)
                    if isinstance(parsed, dict):
                        return True, status, parsed, ""
                    return True, status, None, raw_text[:300]
                except json.JSONDecodeError:
                    return True, status, None, raw_text[:300]
        except urllib.error.HTTPError as exc:
            raw_text = ""
            try:
                raw_text = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if exc.code >= 500:
                return False, exc.code, None, f"服务器错误 HTTP {exc.code}"
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, dict):
                    return True, exc.code, parsed, ""
            except json.JSONDecodeError:
                pass
            return True, exc.code, None, raw_text[:300] or f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            via = "代理" if use_proxy else "直连"
            return False, 0, None, f"网络连接异常({via}): {exc}"

    # 1. Always try direct connection across hosts (avoids dead localhost proxy during shutdown).
    for round_idx in range(rounds):
        if round_idx > 0:
            time.sleep(0.35)
        for idx, host in enumerate(HOSTS):
            url = f"{host}{path}{query}"
            host_timeout = timeouts[min(idx, len(timeouts) - 1)]
            done, status, parsed, err = _attempt(url, host_timeout, use_proxy=False)
            if done:
                return status, parsed, err
            if status:
                last_status = status
            last_error = err

    # 2. If direct failed everywhere and a system/env proxy is configured, try primary host once via proxy.
    if allow_proxy_fallback and urllib.request.getproxies():
        proxy_timeout = min(2.0, per_host_timeout)
        url = f"{HOSTS[0]}{path}{query}"
        done, status, parsed, err = _attempt(url, proxy_timeout, use_proxy=True)
        if done:
            return status, parsed, err
        if status:
            last_status = status
        last_error = err

    return last_status, None, last_error


def generate_sign(params: dict[str, Any], secret_key: str = DEFAULT_SIGN_KEY) -> str:
    """Compute lowercase MD5 signature over ASCII-sorted parameters + secret key."""
    sorted_items = sorted(params.items(), key=lambda kv: kv[0])
    query_string = "&".join(f"{k}={v}" for k, v in sorted_items if v is not None)
    full_string = f"{query_string}&key={secret_key}"
    return hashlib.md5(full_string.encode("utf-8")).hexdigest()


def get_user_info(account_token: str, timeout: float = 5.0) -> UserStatus:
    """Query account pause state and remaining duration."""
    token = (account_token or "").strip()
    if not token:
        return UserStatus(ok=False, message="未配置 account_token")

    status, data, err = _post_json(
        "/api/user/info",
        {"account_token": token, "lang": "zh_CN"},
        timeout=timeout,
    )
    if data is None:
        return UserStatus(ok=False, code=status or None, message=err or "接口返回非 JSON 数据")

    code = data.get("code")
    msg = str(data.get("msg") or data.get("message") or "")
    if code != CODE_OK:
        expired = _is_token_expired(code, msg)
        if expired and not msg:
            msg = "Token 已失效或过期，请重新获取"
        return UserStatus(
            ok=False,
            token_expired=expired,
            code=code,
            message=msg or f"查询失败 (code={code})",
            raw=data,
        )

    user_data = data.get("data") if isinstance(data.get("data"), dict) else {}
    pause_raw = user_data.get("pause_status_id")
    pause_id: int | None = None
    is_paused: bool | None = None
    if pause_raw is not None:
        try:
            pause_id = int(pause_raw)
            is_paused = pause_id == 1
        except (TypeError, ValueError):
            pause_id = None
            is_paused = None

    mobile = str(user_data.get("mobile_num") or user_data.get("nickname") or "")
    expiry_text = _format_expiry_text(user_data)
    status_text = "已暂停" if is_paused is True else ("加速中" if is_paused is False else "状态未知")

    return UserStatus(
        ok=True,
        is_paused=is_paused,
        pause_status_id=pause_id,
        mobile_num=mobile,
        expiry_text=expiry_text,
        token_expired=False,
        code=code,
        message=msg or status_text,
        raw=data,
    )


def pause_time(account_token: str, timeout: float = 4.0, retries: int = 1) -> PauseResult:
    """Pause Leigod acceleration time. Treats code 400803 as already paused (success)."""
    token = (account_token or "").strip()
    if not token:
        return PauseResult(ok=False, message="未配置 account_token，请先配置账号")

    status, data, err = _post_json(
        "/api/user/pause",
        {"account_token": token, "lang": "zh_CN"},
        timeout=timeout,
        retries=retries,
    )
    if data is None:
        return PauseResult(ok=False, code=status or None, message=err or "接口返回非 JSON 数据")

    code = data.get("code")
    msg = str(data.get("msg") or data.get("message") or "")

    if code == CODE_OK:
        return PauseResult(
            ok=True,
            already_paused=False,
            code=code,
            message=msg or "雷神加速器时长已暂停",
            raw=data,
        )

    if code == CODE_ALREADY_PAUSED:
        return PauseResult(
            ok=True,
            already_paused=True,
            code=code,
            message=msg or "账号已处于暂停状态",
            raw=data,
        )

    expired = _is_token_expired(code, msg)
    if expired and not msg:
        msg = "Token 已失效或过期，请重新获取"

    return PauseResult(
        ok=False,
        already_paused=False,
        token_expired=expired,
        code=code,
        message=msg or f"暂停失败 (code={code})",
        raw=data,
    )


def login_with_password(
    username: str,
    password: str,
    country_code: str = "86",
    timeout: float = 8.0,
) -> LoginResult:
    """Optional helper for legacy password login; falls back gracefully when CAPTCHA/WAF triggers."""
    user = (username or "").strip()
    pwd = password or ""
    if not user or not pwd:
        return LoginResult(ok=False, message="请输入手机号和密码")

    pwd_md5 = hashlib.md5(pwd.encode("utf-8")).hexdigest()
    ts = int(time.time())
    payload: dict[str, Any] = {
        "account_token": None,
        "country_code": int(country_code) if str(country_code).isdigit() else 86,
        "lang": "zh_CN",
        "os_type": 4,
        "password": pwd_md5,
        "region_code": 1,
        "src_channel": "guanwang",
        "ts": ts,
        "user_type": "0",
        "username": user,
    }
    payload["sign"] = generate_sign(
        {k: v for k, v in payload.items() if v is not None}
    )

    status, data, err = _post_json(
        "/api/auth/login/v1",
        payload,
        timeout=timeout,
        include_common_params=False,
    )

    if data is None:
        hint = "官方接口触发人机验证或风控限制" if status in (403, 418) or "html" in err.lower() else err
        return LoginResult(
            ok=False,
            needs_captcha=True,
            code=status or None,
            message=(
                f"{hint}。请点击上方「打开雷神官网」登录后，"
                "按 F12 在 Console 运行提取代码获取 account_token。"
            ),
        )

    code = data.get("code")
    msg = str(data.get("msg") or data.get("message") or "")
    if code == CODE_OK:
        login_info = (data.get("data") or {}).get("login_info") or {}
        token = str(login_info.get("account_token") or (data.get("data") or {}).get("account_token") or "")
        if token:
            return LoginResult(
                ok=True,
                account_token=token,
                code=code,
                message="登录成功，已自动填入 account_token",
            )
        return LoginResult(
            ok=False,
            code=code,
            message="登录返回成功但未包含 account_token，请手动从官网提取。",
        )

    needs_captcha = any(k in msg for k in ("验证", "极验", "captcha", "风控", "滑块"))
    if needs_captcha:
        msg = (
            f"{msg or '需要人机验证'}。请直接点击上方「打开雷神官网」登录后，"
            "使用浏览器 Console 提取 account_token。"
        )
    return LoginResult(
        ok=False,
        needs_captcha=needs_captcha,
        code=code,
        message=msg or f"登录失败 (code={code})",
    )
