"""64-bit-safe native Win32 system tray and pre-shutdown guard for Leigod Accelerator."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import threading
import time
from typing import Callable

from config_store import (
    APP_DIR,
    AppConfig,
    LOG_PATH,
    build_self_command,
    get_config_mtime,
    is_autostart_enabled,
    is_leigod_running,
    load_config,
    save_config,
    set_autostart,
    setup_logging,
    stop_leigod_client,
)
from icons import ensure_icons
import leigod_api

logger = setup_logging()

# ---- Win32 64-bit-safe type aliases ----
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

# ---- Win32 Constants ----
ERROR_ALREADY_EXISTS = 183
WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_COMMAND = 0x0111
WM_TIMER = 0x0113
WM_APP = 0x8000
WM_TRAYICON = WM_APP + 20
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_STATE_UPDATE = WM_APP + 21
WM_BALLOON = WM_APP + 22

WS_OVERLAPPEDWINDOW = 0x00CF0000

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010

NIIF_NONE = 0x00000000
NIIF_INFO = 0x00000001
NIIF_WARNING = 0x00000002
NIIF_ERROR = 0x00000003

MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_CHECKED = 0x00000008
MF_SEPARATOR = 0x00000800

TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = 32512

TIMER_POLL_CONFIG = 1
TIMER_SELF_TEST = 2

MUTEX_NAME = "Local\\LeigodGuardTrayMutex"
WINDOW_CLASS_NAME = "LeigodGuardHiddenWindow"
WINDOW_TITLE = "LeigodGuard"

# Menu IDs
ID_PAUSE = 1001
ID_REFRESH = 1002
ID_PAUSE_SHUTDOWN = 1003
ID_SETTINGS = 1004
ID_TOGGLE_AUTOSTART = 1005
ID_TOGGLE_SHUTDOWN_GUARD = 1006
ID_OPEN_LOG = 1007
ID_EXIT = 1008


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
    ]


def handle_shutdown_pause(
    cfg: AppConfig,
    last_ts: float,
    now: float,
    pause_fn: Callable[..., leigod_api.PauseResult] = leigod_api.pause_time,
    dedupe_seconds: float = 30.0,
    timeout_override: float | None = None,
    retries: int = 2,
) -> tuple[bool, str, float]:
    """Execute pre-shutdown pause with deduplication (only dedupes after success).

    Returns (handled_ok, summary_message, updated_last_ts).
    """
    if last_ts > 0 and (now - last_ts) < dedupe_seconds:
        msg = "关机暂停已在近期执行过，跳过重复请求"
        logger.info(msg)
        return True, msg, last_ts

    if not cfg.pause_on_shutdown:
        msg = "已关闭「关机前自动暂停」开关，跳过"
        logger.info(msg)
        return True, msg, last_ts

    if not cfg.account_token.strip():
        msg = "未配置 account_token，无法在关机前暂停雷神时长"
        logger.warning(msg)
        return False, msg, now

    effective_timeout = cfg.shutdown_timeout_sec if timeout_override is None else timeout_override
    start = time.monotonic()
    if pause_fn is leigod_api.pause_time:
        result = pause_fn(cfg.account_token, timeout=effective_timeout, retries=retries)
    else:
        result = pause_fn(cfg.account_token, timeout=effective_timeout)
    elapsed_ms = int((time.monotonic() - start) * 1000)

    if result.ok:
        prefix = "关机前检测：雷神加速器本已处于暂停状态" if result.already_paused else "关机前自动暂停成功"
        msg = f"{prefix}（耗时 {elapsed_ms}ms）"
        logger.info("%s | detail=%s", msg, result.message)
        return True, msg, now

    # Do NOT advance last_ts on failure so WM_ENDSESSION gets a chance to retry.
    msg = f"关机前暂停失败（耗时 {elapsed_ms}ms）：{result.message}"
    logger.warning(msg)
    return False, msg, last_ts


def _configure_win32_apis():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    # kernel32
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    kernel32.SetProcessShutdownParameters.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.SetProcessShutdownParameters.restype = wintypes.BOOL

    # user32
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.DefWindowProcW.restype = LRESULT

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM

    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = LRESULT

    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL

    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t

    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL

    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU

    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL

    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL

    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL

    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE

    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = wintypes.HICON

    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL

    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT

    user32.ShutdownBlockReasonCreate.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.ShutdownBlockReasonCreate.restype = wintypes.BOOL

    user32.ShutdownBlockReasonDestroy.argtypes = [wintypes.HWND]
    user32.ShutdownBlockReasonDestroy.restype = wintypes.BOOL

    # shell32
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    return user32, kernel32, shell32


class TrayApp:
    def __init__(self, self_test_mode: bool = False) -> None:
        self.self_test_mode = self_test_mode
        self.user32, self.kernel32, self.shell32 = _configure_win32_apis()
        self.hinstance = self.kernel32.GetModuleHandleW(None)
        self.hwnd: wintypes.HWND | None = None
        self.mutex: wintypes.HANDLE | None = None
        self.wm_taskbar_created = self.user32.RegisterWindowMessageW("TaskbarCreated")

        self.cfg = load_config()
        self.cfg_mtime = get_config_mtime()
        self.last_shutdown_pause_ts = 0.0
        self.last_status_refresh_ts = 0.0
        self.expired_warned = False

        # UI state updated via main thread messages
        self.state_key = "unknown"  # "paused" | "running" | "unknown"
        self.status_label = "未配置" if not self.cfg.account_token else "检测中..."
        self.expiry_text = "未知"
        self._pending_balloon: tuple[str, str, int] | None = None
        self._lock = threading.Lock()
        self._action_busy = False

        self.icons: dict[str, wintypes.HICON] = {}
        self.owned_icons: list[wintypes.HICON] = []
        self._wndproc_ref: WNDPROC | None = None

    def _acquire_mutex(self) -> bool:
        mutex_name = f"{MUTEX_NAME}_SelfTest" if self.self_test_mode else MUTEX_NAME
        handle = self.kernel32.CreateMutexW(None, False, mutex_name)
        if not handle:
            logger.warning("CreateMutexW failed, err=%s", ctypes.get_last_error())
            return True
        self.mutex = handle
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            logger.info("检测到托盘守护已在运行，退出重复实例")
            self.kernel32.CloseHandle(handle)
            self.mutex = None
            return False
        return True

    def _load_icons(self) -> None:
        paths = ensure_icons()
        fallback = self.user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        for state in ("paused", "running", "unknown"):
            icon_handle = None
            path = paths.get(state)
            if path and path.exists():
                icon_handle = self.user32.LoadImageW(
                    None,
                    str(path),
                    IMAGE_ICON,
                    0,
                    0,
                    LR_LOADFROMFILE | LR_DEFAULTSIZE,
                )
            if icon_handle:
                self.icons[state] = icon_handle
                self.owned_icons.append(icon_handle)
            else:
                self.icons[state] = fallback

    def _make_nid(
        self,
        flags: int,
        tip: str | None = None,
        balloon_title: str = "",
        balloon_msg: str = "",
        balloon_flags: int = NIIF_INFO,
    ) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        if flags & NIF_MESSAGE:
            nid.uCallbackMessage = WM_TRAYICON
        if flags & NIF_ICON:
            nid.hIcon = self.icons.get(self.state_key) or self.icons.get("unknown")
        if flags & NIF_TIP:
            safe_tip = (tip or self._tooltip_text())[:127]
            nid.szTip = safe_tip
        if flags & NIF_INFO:
            nid.szInfoTitle = balloon_title[:63]
            nid.szInfo = balloon_msg[:255]
            nid.dwInfoFlags = balloon_flags
        return nid

    def _tooltip_text(self) -> str:
        guard = "关机保护:开" if self.cfg.pause_on_shutdown else "关机保护:关"
        return f"雷神守护 | {self.status_label} | {guard}"

    def _add_tray_icon(self) -> bool:
        nid = self._make_nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        return bool(self.shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))

    def _update_tray_icon(self) -> None:
        if not self.hwnd:
            return
        nid = self._make_nid(NIF_ICON | NIF_TIP)
        self.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _remove_tray_icon(self) -> None:
        if not self.hwnd:
            return
        nid = self._make_nid(0)
        self.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))

    def _show_balloon(self, title: str, message: str, flags: int = NIIF_INFO) -> None:
        if not self.hwnd:
            return
        nid = self._make_nid(NIF_INFO, balloon_title=title, balloon_msg=message, balloon_flags=flags)
        self.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _post_balloon(self, title: str, message: str, flags: int = NIIF_INFO) -> None:
        with self._lock:
            self._pending_balloon = (title, message, flags)
        if self.hwnd:
            self.user32.PostMessageW(self.hwnd, WM_BALLOON, 0, 0)

    def _post_state_update(self) -> None:
        if self.hwnd:
            self.user32.PostMessageW(self.hwnd, WM_STATE_UPDATE, 0, 0)

    def _refresh_status_async(self, notify_on_ok: bool = False) -> None:
        if not self.cfg.account_token.strip():
            self.state_key = "unknown"
            self.status_label = "未配置 Token"
            self.expiry_text = "未配置"
            self._post_state_update()
            if notify_on_ok:
                self._post_balloon("雷神守护", "尚未配置 account_token，请右键打开「账号与设置」", NIIF_WARNING)
            return

        def worker() -> None:
            info = leigod_api.get_user_info(self.cfg.account_token, timeout=5.0)
            self.last_status_refresh_ts = time.time()
            if info.ok:
                self.expired_warned = False
                self.expiry_text = info.expiry_text
                if info.is_paused is True:
                    self.state_key = "paused"
                    self.status_label = "已暂停"
                elif info.is_paused is False:
                    self.state_key = "running"
                    self.status_label = "加速中"
                else:
                    self.state_key = "unknown"
                    self.status_label = "状态未知"
                self._post_state_update()
                if notify_on_ok:
                    self._post_balloon(
                        "雷神状态已刷新",
                        f"当前状态：{self.status_label} | 剩余：{self.expiry_text}",
                        NIIF_INFO if self.state_key == "paused" else NIIF_WARNING,
                    )
            elif info.token_expired:
                self.state_key = "unknown"
                self.status_label = "Token 已过期"
                self.expiry_text = "需重新配置"
                self._post_state_update()
                if not self.expired_warned or notify_on_ok:
                    self.expired_warned = True
                    self._post_balloon(
                        "雷神 Token 已过期",
                        "请右键点击托盘图标 -> 「账号与设置」更新 account_token",
                        NIIF_WARNING,
                    )
            else:
                self.state_key = "unknown"
                self.status_label = "查询失败"
                self._post_state_update()
                if notify_on_ok:
                    self._post_balloon("状态查询失败", info.message, NIIF_ERROR)

        threading.Thread(target=worker, daemon=True).start()

    def _pause_async(self) -> None:
        with self._lock:
            if self._action_busy:
                return
            self._action_busy = True

        def worker() -> None:
            try:
                cfg = load_config()
                self.cfg = cfg
                if not cfg.account_token.strip():
                    self._post_balloon("雷神守护", "尚未配置 account_token，请右键打开「账号与设置」", NIIF_WARNING)
                    return

                res = leigod_api.pause_time(cfg.account_token, timeout=5.0)
                if res.ok:
                    self.state_key = "paused"
                    self.status_label = "已暂停"
                    self.expired_warned = False
                    extra = ""
                    if cfg.kill_client_on_pause and is_leigod_running():
                        killed, kill_msg = stop_leigod_client()
                        extra = f"\n{kill_msg}"
                        logger.info("Pause kill client result: %s | %s", killed, kill_msg)
                    msg = ("账号本已处于暂停状态" if res.already_paused else "雷神加速器时长已成功暂停") + extra
                    logger.info("Tray one-click pause OK: %s", msg.replace("\n", " | "))
                    self._post_state_update()
                    self._post_balloon("暂停成功", msg, NIIF_INFO)
                else:
                    if res.token_expired:
                        self.state_key = "unknown"
                        self.status_label = "Token 已过期"
                        self._post_state_update()
                    logger.warning("Tray one-click pause failed: %s", res.message)
                    self._post_balloon("暂停失败", res.message, NIIF_ERROR)
            finally:
                with self._lock:
                    self._action_busy = False

        threading.Thread(target=worker, daemon=True).start()

    def _spawn_script(self, *args: str) -> None:
        try:
            subprocess.Popen(
                build_self_command(*args),
                cwd=str(APP_DIR),
                close_fds=True,
            )
        except Exception as exc:
            logger.error("Failed to spawn %s: %s", args, exc)
            self._show_balloon("启动失败", str(exc), NIIF_ERROR)

    def _show_context_menu(self) -> None:
        if not self.hwnd:
            return
        menu = self.user32.CreatePopupMenu()
        if not menu:
            return
        try:
            header = f"状态：{self.status_label} | 剩余：{self.expiry_text}"
            self.user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, header)
            self.user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            self.user32.AppendMenuW(menu, MF_STRING, ID_PAUSE, "一键暂停雷神时长")
            self.user32.AppendMenuW(menu, MF_STRING, ID_REFRESH, "刷新当前状态")
            self.user32.AppendMenuW(menu, MF_STRING, ID_PAUSE_SHUTDOWN, "暂停时长并立即关机...")
            self.user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            self.user32.AppendMenuW(menu, MF_STRING, ID_SETTINGS, "账号与设置...")

            autostart_flags = MF_STRING | (MF_CHECKED if is_autostart_enabled() else 0)
            self.user32.AppendMenuW(menu, autostart_flags, ID_TOGGLE_AUTOSTART, "开机自动启动")

            guard_flags = MF_STRING | (MF_CHECKED if self.cfg.pause_on_shutdown else 0)
            self.user32.AppendMenuW(menu, guard_flags, ID_TOGGLE_SHUTDOWN_GUARD, "关机前自动暂停")

            self.user32.AppendMenuW(menu, MF_STRING, ID_OPEN_LOG, "查看运行日志")
            self.user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            self.user32.AppendMenuW(menu, MF_STRING, ID_EXIT, "退出守护")

            pt = POINT()
            self.user32.GetCursorPos(ctypes.byref(pt))
            self.user32.SetForegroundWindow(self.hwnd)
            self.user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON, pt.x, pt.y, 0, self.hwnd, None)
            self.user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        finally:
            self.user32.DestroyMenu(menu)

    def _on_command(self, cmd_id: int) -> None:
        if cmd_id == ID_PAUSE:
            self._pause_async()
        elif cmd_id == ID_REFRESH:
            self._refresh_status_async(notify_on_ok=True)
        elif cmd_id == ID_PAUSE_SHUTDOWN:
            self._spawn_script("--pause-and-shutdown", "--gui-confirm")
        elif cmd_id == ID_SETTINGS:
            self._spawn_script("--settings")
        elif cmd_id == ID_TOGGLE_AUTOSTART:
            target = not is_autostart_enabled()
            try:
                set_autostart(target)
                self._show_balloon(
                    "开机自启已更新",
                    "已开启开机自动启动托盘守护" if target else "已取消开机自动启动",
                    NIIF_INFO,
                )
            except Exception as exc:
                self._show_balloon("设置失败", str(exc), NIIF_ERROR)
        elif cmd_id == ID_TOGGLE_SHUTDOWN_GUARD:
            self.cfg.pause_on_shutdown = not self.cfg.pause_on_shutdown
            save_config(self.cfg)
            self.cfg_mtime = get_config_mtime()
            self._update_tray_icon()
            self._show_balloon(
                "关机保护已更新",
                "已开启关机前自动检测并暂停" if self.cfg.pause_on_shutdown else "已关闭关机前自动暂停",
                NIIF_INFO,
            )
        elif cmd_id == ID_OPEN_LOG:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            if not LOG_PATH.exists():
                LOG_PATH.write_text("", encoding="utf-8")
            try:
                subprocess.Popen(["notepad.exe", str(LOG_PATH)])
            except Exception as exc:
                logger.error("Failed to open log file: %s", exc)
        elif cmd_id == ID_EXIT:
            self._remove_tray_icon()
            if self.hwnd:
                self.user32.DestroyWindow(self.hwnd)

    def _on_timer(self, timer_id: int) -> None:
        if timer_id == TIMER_SELF_TEST:
            self.user32.KillTimer(self.hwnd, TIMER_SELF_TEST)
            logger.info("Win32 tray self-test timer fired cleanly")
            self._remove_tray_icon()
            if self.hwnd:
                self.user32.DestroyWindow(self.hwnd)
            return

        if timer_id == TIMER_POLL_CONFIG:
            new_mtime = get_config_mtime()
            if new_mtime != self.cfg_mtime:
                self.cfg_mtime = new_mtime
                old_token = self.cfg.account_token
                self.cfg = load_config()
                logger.info("Detected config.json update, reloaded configuration")
                self._update_tray_icon()
                if self.cfg.account_token != old_token:
                    self._refresh_status_async(notify_on_ok=False)

            interval_sec = max(60, self.cfg.check_interval_minutes * 60)
            if (
                self.cfg.account_token.strip()
                and self.last_status_refresh_ts > 0
                and (time.time() - self.last_status_refresh_ts) >= interval_sec
            ):
                self._refresh_status_async(notify_on_ok=False)

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == self.wm_taskbar_created and self.wm_taskbar_created != 0:
            self._add_tray_icon()
            return 0

        if msg == WM_QUERYENDSESSION:
            logger.info("收到 WM_QUERYENDSESSION，开始执行关机前自动暂停检测")
            self.user32.ShutdownBlockReasonCreate(hwnd, "正在检测并暂停雷神加速器时长...")
            try:
                self.cfg = load_config()
                _, _, self.last_shutdown_pause_ts = handle_shutdown_pause(
                    self.cfg,
                    self.last_shutdown_pause_ts,
                    time.time(),
                    timeout_override=max(self.cfg.shutdown_timeout_sec, 4.0),
                    retries=2,
                )
            except Exception as exc:
                logger.exception("WM_QUERYENDSESSION exception: %s", exc)
            finally:
                self.user32.ShutdownBlockReasonDestroy(hwnd)
            return 1

        if msg == WM_ENDSESSION:
            if wparam:
                logger.info("收到 WM_ENDSESSION(ending=True)")
                try:
                    self.cfg = load_config()
                    _, _, self.last_shutdown_pause_ts = handle_shutdown_pause(
                        self.cfg,
                        self.last_shutdown_pause_ts,
                        time.time(),
                        timeout_override=3.0,
                        retries=1,
                    )
                except Exception as exc:
                    logger.exception("WM_ENDSESSION exception: %s", exc)
                self._remove_tray_icon()
                self.user32.PostQuitMessage(0)
            return 0

        if msg == WM_TRAYICON:
            event = lparam & 0xFFFF
            if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._pause_async()
            elif event == WM_RBUTTONUP:
                self._show_context_menu()
            return 0

        if msg == WM_COMMAND:
            self._on_command(wparam & 0xFFFF)
            return 0

        if msg == WM_TIMER:
            self._on_timer(wparam)
            return 0

        if msg == WM_STATE_UPDATE:
            self._update_tray_icon()
            return 0

        if msg == WM_BALLOON:
            with self._lock:
                pending = self._pending_balloon
                self._pending_balloon = None
            if pending:
                self._show_balloon(*pending)
            return 0

        if msg == WM_CLOSE:
            self._remove_tray_icon()
            self.user32.DestroyWindow(hwnd)
            return 0

        if msg == WM_DESTROY:
            self._remove_tray_icon()
            self.user32.PostQuitMessage(0)
            return 0

        return int(self.user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def run(self) -> int:
        if not self._acquire_mutex():
            return 0

        # Ask Windows to notify us FIRST during shutdown/restart/logoff while networking is still up.
        if not self.kernel32.SetProcessShutdownParameters(0x3FF, 0):
            logger.warning("SetProcessShutdownParameters failed, err=%s", ctypes.get_last_error())

        self._load_icons()
        self._wndproc_ref = WNDPROC(self._wnd_proc)
        class_name = f"{WINDOW_CLASS_NAME}_{os.getpid()}" if self.self_test_mode else WINDOW_CLASS_NAME

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = self.hinstance
        wc.lpszClassName = class_name
        wc.hIcon = self.icons.get("unknown")

        atom = self.user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            logger.error("RegisterClassExW failed, err=%s", err)
            self._cleanup()
            return 1

        # Normal hidden top-level window (NOT HWND_MESSAGE, which misses WM_QUERYENDSESSION).
        hwnd = self.user32.CreateWindowExW(
            0,
            class_name,
            WINDOW_TITLE,
            WS_OVERLAPPEDWINDOW,
            0,
            0,
            0,
            0,
            None,
            None,
            self.hinstance,
            None,
        )
        if not hwnd:
            err = ctypes.get_last_error()
            logger.error("CreateWindowExW failed, err=%s", err)
            self.user32.UnregisterClassW(class_name, self.hinstance)
            self._cleanup()
            return 1

        self.hwnd = hwnd
        added = self._add_tray_icon()
        if not added:
            logger.warning("Shell_NotifyIconW(NIM_ADD) returned False, err=%s", ctypes.get_last_error())

        if self.self_test_mode:
            self.user32.SetTimer(hwnd, TIMER_SELF_TEST, 500, None)
        else:
            logger.info("雷神守护托盘已启动（关机保护=%s）", self.cfg.pause_on_shutdown)
            self.user32.SetTimer(hwnd, TIMER_POLL_CONFIG, 5000, None)
            self._refresh_status_async(notify_on_ok=False)

        msg = MSG()
        while True:
            ret = self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret == 0 or ret == -1:
                break
            self.user32.TranslateMessage(ctypes.byref(msg))
            self.user32.DispatchMessageW(ctypes.byref(msg))

        self.user32.KillTimer(hwnd, TIMER_POLL_CONFIG)
        self.user32.UnregisterClassW(class_name, self.hinstance)
        self._cleanup()
        return 0

    def _cleanup(self) -> None:
        for icon in self.owned_icons:
            try:
                self.user32.DestroyIcon(icon)
            except Exception:
                pass
        self.owned_icons.clear()
        if self.mutex:
            try:
                self.kernel32.CloseHandle(self.mutex)
            except Exception:
                pass
            self.mutex = None


def run_tray(self_test_mode: bool = False) -> int:
    app = TrayApp(self_test_mode=self_test_mode)
    return app.run()
