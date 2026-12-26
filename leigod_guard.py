"""Main CLI & launcher entrypoint for Leigod Guard (雷神加速器一键暂停与关机守护)."""

from __future__ import annotations

import argparse
import ctypes
import subprocess
import sys
import time

from config_store import (
    CREATE_NO_WINDOW,
    is_leigod_running,
    load_config,
    set_autostart,
    setup_logging,
    stop_leigod_client,
)
import leigod_api

logger = setup_logging()

MB_OK = 0x00000000
MB_YESNO = 0x00000004
MB_ICONINFORMATION = 0x00000040
MB_ICONWARNING = 0x00000030
MB_ICONERROR = 0x00000010
IDYES = 6


def _msgbox(title: str, text: str, flags: int = MB_OK | MB_ICONINFORMATION) -> int:
    return int(ctypes.windll.user32.MessageBoxW(None, text, title, flags))


def _cmd_pause(args: argparse.Namespace) -> int:
    cfg = load_config()
    if not cfg.account_token.strip():
        msg = "尚未配置 account_token，请先运行「1_配置账号和设置.vbs」配置雷神账号。"
        print(msg)
        if args.gui_notify:
            _msgbox("雷神守护", msg, MB_OK | MB_ICONWARNING)
        return 1

    res = leigod_api.pause_time(cfg.account_token, timeout=5.0)
    if res.ok:
        msg = "账号本已处于暂停状态。" if res.already_paused else "雷神加速器时长已成功暂停！"
        if args.kill_client or cfg.kill_client_on_pause:
            if is_leigod_running():
                _, kill_msg = stop_leigod_client()
                msg = f"{msg} {kill_msg}"
        print(f"[成功] {msg}")
        logger.info("CLI pause OK: %s", msg)
        if args.gui_notify:
            _msgbox("雷神守护 - 暂停成功", msg, MB_OK | MB_ICONINFORMATION)
        return 0

    err = f"暂停失败：{res.message}"
    print(f"[失败] {err}")
    logger.warning("CLI pause failed: %s", err)
    if args.gui_notify:
        _msgbox("雷神守护 - 暂停失败", err, MB_OK | MB_ICONERROR)
    return 1


def _cmd_status() -> int:
    cfg = load_config()
    local_state = "运行中" if is_leigod_running() else "未运行"
    print(f"本地雷神客户端 (leigod.exe)：{local_state}")
    print(f"关机前自动暂停：{'开启' if cfg.pause_on_shutdown else '关闭'}")
    if not cfg.account_token.strip():
        print("账号状态：未配置 account_token")
        return 1

    info = leigod_api.get_user_info(cfg.account_token, timeout=5.0)
    if info.ok:
        state_text = "已暂停" if info.is_paused is True else ("加速中" if info.is_paused is False else "未知")
        print(f"账号状态：{state_text}")
        if info.mobile_num:
            print(f"账号标识：{info.mobile_num}")
        print(f"剩余时长：{info.expiry_text}")
        return 0

    tag = "Token 已过期" if info.token_expired else "查询失败"
    print(f"账号状态：{tag} - {info.message}")
    return 1


def _cmd_pause_and_shutdown(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.gui_confirm:
        ans = _msgbox(
            "雷神守护 - 暂停并关机",
            "确定要先暂停雷神加速器时长，然后立即关闭电脑吗？",
            MB_YESNO | MB_ICONWARNING,
        )
        if ans != IDYES:
            print("已取消关机。")
            return 0

    pause_ok = False
    detail = ""
    if not cfg.account_token.strip():
        detail = "尚未配置 account_token。"
    else:
        res = leigod_api.pause_time(cfg.account_token, timeout=max(5.0, cfg.shutdown_timeout_sec))
        pause_ok = res.ok
        detail = "账号本已处于暂停状态。" if (res.ok and res.already_paused) else res.message
        if pause_ok and cfg.kill_client_on_pause and is_leigod_running():
            _, kill_msg = stop_leigod_client()
            detail = f"{detail} {kill_msg}"

    if not pause_ok:
        warn = f"暂停雷神加速器失败：{detail}\n\n是否仍继续关机？"
        logger.warning("Pause-and-shutdown pause failed: %s", detail)
        if args.gui_confirm:
            ans = _msgbox("暂停失败", warn, MB_YESNO | MB_ICONERROR)
            if ans != IDYES:
                print("已取消关机。")
                return 1
        else:
            print(f"[警告] 暂停雷神加速器失败：{detail}")
            try:
                reply = input("是否仍继续关机？[y/N]: ").strip().lower()
            except EOFError:
                reply = "n"
            if reply not in ("y", "yes"):
                print("已取消关机。")
                return 1
    else:
        logger.info("Pause-and-shutdown pause OK: %s", detail)
        print(f"[成功] {detail}")

    print("即将在 3 秒后关闭电脑...")
    subprocess.run(
        ["shutdown", "/s", "/t", "3", "/c", "雷神加速器时长已暂停，即将关机"],
        creationflags=CREATE_NO_WINDOW,
    )
    return 0


def _cmd_test_shutdown_hook() -> int:
    from win_tray import handle_shutdown_pause

    cfg = load_config()
    ok, msg, _ = handle_shutdown_pause(cfg, 0.0, time.time())
    print(f"关机钩子测试结果：{'OK' if ok else '提示/未完成'} | {msg}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="雷神加速器一键暂停时长与关机前自动暂停守护工具",
    )
    parser.add_argument("--pause", action="store_true", help="立即暂停雷神加速器时长")
    parser.add_argument("--kill-client", action="store_true", help="配合 --pause 同时结束 leigod.exe")
    parser.add_argument("--gui-notify", action="store_true", help="使用系统弹窗显示执行结果")
    parser.add_argument("--status", action="store_true", help="查看当前加速状态和本地客户端状态")
    parser.add_argument("--pause-and-shutdown", action="store_true", help="暂停雷神时长后关机")
    parser.add_argument("--gui-confirm", action="store_true", help="使用图形弹窗确认关机操作")
    parser.add_argument("--tray", action="store_true", help="启动后台系统托盘与关机监听守护")
    parser.add_argument("--settings", action="store_true", help="打开账号与设置窗口")
    parser.add_argument("--test-shutdown-hook", action="store_true", help="模拟测试关机暂停钩子（不关机）")
    parser.add_argument("--self-test-tray", action="store_true", help="自检 Win32 托盘与消息循环后自动退出")
    parser.add_argument("--install-autostart", action="store_true", help="添加开机自启（当前用户 Run）")
    parser.add_argument("--uninstall-autostart", action="store_true", help="移除开机自启")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.install_autostart:
        set_autostart(True)
        print("已启用开机自动启动。")
        return 0
    if args.uninstall_autostart:
        set_autostart(False)
        print("已移除开机自动启动。")
        return 0
    if args.pause:
        return _cmd_pause(args)
    if args.status:
        return _cmd_status()
    if args.pause_and_shutdown:
        return _cmd_pause_and_shutdown(args)
    if args.test_shutdown_hook:
        return _cmd_test_shutdown_hook()
    if args.self_test_tray:
        from win_tray import run_tray

        return run_tray(self_test_mode=True)
    if args.settings:
        from settings_ui import open_settings

        return open_settings()
    if args.tray:
        from win_tray import run_tray

        return run_tray(self_test_mode=False)

    # Default behavior: open settings if not configured yet, otherwise launch tray guard.
    cfg = load_config()
    if not cfg.account_token.strip():
        from settings_ui import open_settings

        return open_settings()
    from win_tray import run_tray

    return run_tray(self_test_mode=False)


if __name__ == "__main__":
    raise SystemExit(main())
