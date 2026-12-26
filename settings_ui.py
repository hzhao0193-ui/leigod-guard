"""DPI-aware Tkinter settings window for Leigod Guard."""

from __future__ import annotations

import ctypes
import subprocess
import threading
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

from config_store import (
    APP_DIR,
    AppConfig,
    is_autostart_enabled,
    is_leigod_running,
    load_config,
    resolve_pythonw,
    save_config,
    set_autostart,
    setup_logging,
    stop_leigod_client,
)
import leigod_api

logger = setup_logging()

EXTRACT_JS = 'copy(JSON.parse(localStorage.getItem("account_token")).account_token)'
LEIGOD_VIP_URL = "https://vip.leigod.com/user.html"


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class SettingsApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("雷神加速器守护 - 账号与设置")
        self.root.resizable(False, False)
        self.root.configure(padx=16, pady=14)

        self.cfg = load_config()
        self.token_var = tk.StringVar(value=self.cfg.account_token)
        self.show_token_var = tk.BooleanVar(value=False)
        self.phone_var = tk.StringVar()
        self.password_var = tk.StringVar()
        self.pause_on_shutdown_var = tk.BooleanVar(value=self.cfg.pause_on_shutdown)
        self.autostart_var = tk.BooleanVar(value=is_autostart_enabled())
        self.kill_client_var = tk.BooleanVar(value=self.cfg.kill_client_on_pause)

        self.status_title_var = tk.StringVar(value="状态：正在检测...")
        self.status_detail_var = tk.StringVar(value="剩余时长：--  |  雷神客户端：--")
        self.hint_var = tk.StringVar(value="")

        self._build_ui()
        self._refresh_status()

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass

        # ---- Status Header ----
        status_frame = ttk.LabelFrame(self.root, text="当前状态", padding=(12, 8))
        status_frame.pack(fill="x", pady=(0, 10))

        self.status_label = ttk.Label(
            status_frame,
            textvariable=self.status_title_var,
            font=("Microsoft YaHei UI", 11, "bold"),
        )
        self.status_label.pack(anchor="w")

        ttk.Label(
            status_frame,
            textvariable=self.status_detail_var,
            foreground="#475569",
        ).pack(anchor="w", pady=(3, 0))

        # ---- Section 1: Token Config (Recommended) ----
        token_frame = ttk.LabelFrame(self.root, text="1. Token 配置（推荐，避免验证码限制）", padding=(12, 10))
        token_frame.pack(fill="x", pady=(0, 10))

        guide = ttk.Label(
            token_frame,
            text=(
                "① 打开雷神官网并登录 → ② 按 F12 打开 Console 控制台 → "
                "③ 粘贴下方提取代码并回车（Token 会自动复制到剪贴板）"
            ),
            wraplength=500,
            foreground="#334155",
        )
        guide.pack(anchor="w", pady=(0, 8))

        btn_row = ttk.Frame(token_frame)
        btn_row.pack(fill="x", pady=(0, 8))
        ttk.Button(btn_row, text="打开雷神官网", command=lambda: webbrowser.open(LEIGOD_VIP_URL)).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(btn_row, text="复制控制台提取代码", command=self._copy_extract_js).pack(side="left")

        ttk.Label(token_frame, text="account_token：").pack(anchor="w")
        entry_row = ttk.Frame(token_frame)
        entry_row.pack(fill="x", pady=(3, 8))

        self.token_entry = ttk.Entry(entry_row, textvariable=self.token_var, width=54, show="*")
        self.token_entry.pack(side="left", fill="x", expand=True)
        ttk.Checkbutton(
            entry_row,
            text="显示",
            variable=self.show_token_var,
            command=self._toggle_token_visibility,
        ).pack(side="left", padx=(8, 0))

        action_row = ttk.Frame(token_frame)
        action_row.pack(fill="x")
        ttk.Button(action_row, text="测试连接 / 刷新状态", command=self._refresh_status).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(action_row, text="立即暂停时长", command=self._pause_now).pack(side="left")

        # ---- Section 2: Optional Password Login ----
        login_frame = ttk.LabelFrame(
            self.root,
            text="2. 手机号 + 密码获取 Token（可选，不保存密码）",
            padding=(12, 10),
        )
        login_frame.pack(fill="x", pady=(0, 10))

        grid = ttk.Frame(login_frame)
        grid.pack(fill="x")
        ttk.Label(grid, text="手机号：").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(grid, textvariable=self.phone_var, width=20).grid(row=0, column=1, sticky="w", padx=(0, 14), pady=2)
        ttk.Label(grid, text="密码：").grid(row=0, column=2, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(grid, textvariable=self.password_var, width=20, show="*").grid(
            row=0, column=3, sticky="w", padx=(0, 10), pady=2
        )
        ttk.Button(grid, text="获取 Token", command=self._login_get_token).grid(row=0, column=4, sticky="w", pady=2)

        ttk.Label(
            login_frame,
            text="注：若官方接口触发极验/风控，请直接改用上方「方式 1」提取 Token。",
            foreground="#64748B",
            font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w", pady=(6, 0))

        # ---- Section 3: Guard Options ----
        guard_frame = ttk.LabelFrame(self.root, text="3. 守护与关机保护设置", padding=(12, 10))
        guard_frame.pack(fill="x", pady=(0, 10))

        ttk.Checkbutton(
            guard_frame,
            text="关机 / 重启 / 注销前自动检测并暂停雷神加速器时长",
            variable=self.pause_on_shutdown_var,
        ).pack(anchor="w", pady=2)
        ttk.Checkbutton(
            guard_frame,
            text="开机自动启动托盘守护进程（推荐开启，确保随时监听关机）",
            variable=self.autostart_var,
        ).pack(anchor="w", pady=2)
        ttk.Checkbutton(
            guard_frame,
            text="一键暂停后同时关闭雷神客户端进程 (leigod.exe)",
            variable=self.kill_client_var,
        ).pack(anchor="w", pady=2)

        # ---- Bottom Bar ----
        bottom = ttk.Frame(self.root)
        bottom.pack(fill="x", pady=(4, 0))
        ttk.Button(bottom, text="保存设置", command=self._save_settings).pack(side="left", padx=(0, 8))
        ttk.Button(bottom, text="启动/确保托盘运行", command=self._start_tray).pack(side="left", padx=(0, 8))
        ttk.Button(bottom, text="关闭窗口", command=self.root.destroy).pack(side="right")

        ttk.Label(
            self.root,
            textvariable=self.hint_var,
            foreground="#0F766E",
            wraplength=520,
        ).pack(anchor="w", pady=(8, 0))

    def _toggle_token_visibility(self) -> None:
        self.token_entry.configure(show="" if self.show_token_var.get() else "*")

    def _copy_extract_js(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(EXTRACT_JS)
        self.hint_var.set("已复制提取代码！在雷神官网 Console 控制台粘贴并回车即可。")

    def _set_hint(self, text: str) -> None:
        self.root.after(0, lambda: self.hint_var.set(text))

    def _refresh_status(self) -> None:
        token = self.token_var.get().strip()
        running_local = is_leigod_running()
        client_text = "运行中" if running_local else "未运行"

        if not token:
            self.status_title_var.set("状态：尚未配置 account_token")
            self.status_detail_var.set(f"剩余时长：--  |  雷神客户端：{client_text}")
            return

        self.status_title_var.set("状态：正在查询雷神服务器...")

        def worker() -> None:
            info = leigod_api.get_user_info(token, timeout=5.0)

            def update_ui() -> None:
                if info.ok:
                    if info.is_paused is True:
                        self.status_title_var.set("状态：已暂停（不会消耗时长）")
                        self.status_label.configure(foreground="#059669")
                    elif info.is_paused is False:
                        self.status_title_var.set("状态：加速中（正在消耗时长！）")
                        self.status_label.configure(foreground="#EA580C")
                    else:
                        self.status_title_var.set("状态：已连接（暂停状态未知）")
                        self.status_label.configure(foreground="#334155")
                    acct = f"  |  账号：{info.mobile_num}" if info.mobile_num else ""
                    self.status_detail_var.set(
                        f"剩余时长：{info.expiry_text}{acct}  |  雷神客户端：{client_text}"
                    )
                    self.hint_var.set("连接正常，可点击「保存设置」并启动托盘守护。")
                elif info.token_expired:
                    self.status_title_var.set("状态：Token 已过期，请重新提取")
                    self.status_label.configure(foreground="#DC2626")
                    self.status_detail_var.set(f"剩余时长：--  |  雷神客户端：{client_text}")
                    self.hint_var.set(info.message)
                else:
                    self.status_title_var.set("状态：查询失败")
                    self.status_label.configure(foreground="#DC2626")
                    self.status_detail_var.set(f"剩余时长：--  |  雷神客户端：{client_text}")
                    self.hint_var.set(info.message)

            self.root.after(0, update_ui)

        threading.Thread(target=worker, daemon=True).start()

    def _pause_now(self) -> None:
        token = self.token_var.get().strip()
        if not token:
            messagebox.showwarning("提示", "请先填入有效的 account_token。", parent=self.root)
            return

        self.hint_var.set("正在发送暂停请求...")

        def worker() -> None:
            res = leigod_api.pause_time(token, timeout=5.0)
            extra = ""
            if res.ok and self.kill_client_var.get() and is_leigod_running():
                _, kill_msg = stop_leigod_client()
                extra = f"\n{kill_msg}"

            def done() -> None:
                if res.ok:
                    msg = ("账号本已处于暂停状态。" if res.already_paused else "雷神加速器时长已成功暂停！") + extra
                    self.hint_var.set(msg.replace("\n", " "))
                    messagebox.showinfo("暂停成功", msg, parent=self.root)
                    self._refresh_status()
                else:
                    self.hint_var.set(f"暂停失败：{res.message}")
                    messagebox.showerror("暂停失败", res.message, parent=self.root)

            self.root.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def _login_get_token(self) -> None:
        phone = self.phone_var.get().strip()
        pwd = self.password_var.get()
        if not phone or not pwd:
            messagebox.showwarning("提示", "请输入手机号和密码。", parent=self.root)
            return

        self.hint_var.set("正在尝试登录获取 Token（不会保存密码）...")

        def worker() -> None:
            res = leigod_api.login_with_password(phone, pwd, timeout=8.0)

            def done() -> None:
                # Immediately clear password field so plaintext password never lingers in memory/UI.
                self.password_var.set("")
                if res.ok and res.account_token:
                    self.token_var.set(res.account_token)
                    self.hint_var.set("登录成功，已自动填入 Token！请点击「保存设置」。")
                    self._refresh_status()
                else:
                    self.hint_var.set(res.message)
                    title = "需要官网手动提取 Token" if res.needs_captcha else "登录失败"
                    messagebox.showwarning(title, res.message, parent=self.root)

            self.root.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def _save_settings(self) -> None:
        cfg = AppConfig(
            account_token=self.token_var.get().strip(),
            pause_on_shutdown=self.pause_on_shutdown_var.get(),
            kill_client_on_pause=self.kill_client_var.get(),
            check_interval_minutes=self.cfg.check_interval_minutes,
            shutdown_timeout_sec=self.cfg.shutdown_timeout_sec,
        )
        try:
            save_config(cfg)
            set_autostart(self.autostart_var.get())
            self.cfg = cfg
            logger.info(
                "Settings saved: has_token=%s, pause_on_shutdown=%s, autostart=%s, kill_client=%s",
                bool(cfg.account_token),
                cfg.pause_on_shutdown,
                self.autostart_var.get(),
                cfg.kill_client_on_pause,
            )
            self.hint_var.set("设置已保存！如托盘已在运行，配置会自动热重载。")
            messagebox.showinfo("已保存", "配置已保存成功。", parent=self.root)
        except Exception as exc:
            logger.error("Failed to save settings: %s", exc)
            messagebox.showerror("保存失败", str(exc), parent=self.root)

    def _start_tray(self) -> None:
        pythonw = resolve_pythonw()
        script = str(APP_DIR / "leigod_guard.py")
        try:
            subprocess.Popen([pythonw, script, "--tray"], cwd=str(APP_DIR), close_fds=True)
            self.hint_var.set("已启动/确保托盘守护在后台运行，请查看右下角系统托盘。")
        except Exception as exc:
            messagebox.showerror("启动失败", str(exc), parent=self.root)


def open_settings() -> int:
    _enable_dpi_awareness()
    root = tk.Tk()
    SettingsApp(root)
    root.mainloop()
    return 0
