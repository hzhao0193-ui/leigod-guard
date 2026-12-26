"""Configuration persistence, logging, autostart registry, and Leigod process helpers."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import winreg

IS_FROZEN = bool(getattr(sys, "frozen", False))
APP_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
LOG_DIR = APP_DIR / "logs"
LOG_PATH = LOG_DIR / "leigod_guard.log"
ASSETS_DIR = APP_DIR / "assets"

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "LeigodGuard"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


@dataclass
class AppConfig:
    account_token: str = ""
    pause_on_shutdown: bool = True
    kill_client_on_pause: bool = False
    check_interval_minutes: int = 30
    shutdown_timeout_sec: float = 4.0

    @classmethod
    def from_dict(cls, raw: dict) -> "AppConfig":
        token = str(raw.get("account_token") or "").strip()
        pause_on_shutdown = bool(raw.get("pause_on_shutdown", True))
        kill_client_on_pause = bool(raw.get("kill_client_on_pause", False))
        try:
            interval = int(raw.get("check_interval_minutes", 30))
        except (TypeError, ValueError):
            interval = 30
        interval = max(1, min(1440, interval))
        try:
            timeout = float(raw.get("shutdown_timeout_sec", 4.0))
        except (TypeError, ValueError):
            timeout = 4.0
        timeout = max(2.0, min(15.0, timeout))
        return cls(
            account_token=token,
            pause_on_shutdown=pause_on_shutdown,
            kill_client_on_pause=kill_client_on_pause,
            check_interval_minutes=interval,
            shutdown_timeout_sec=timeout,
        )


def resolve_pythonw() -> str:
    """Find pythonw.exe next to the current Python interpreter."""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    if candidate.exists():
        return str(candidate)
    if exe.name.lower() == "pythonw.exe":
        return str(exe)
    return str(exe)


def load_config(path: Path | None = None) -> AppConfig:
    target = path or CONFIG_PATH
    if not target.exists():
        return AppConfig()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return AppConfig.from_dict(data)
    except Exception:
        pass
    return AppConfig()


def save_config(cfg: AppConfig, path: Path | None = None) -> None:
    target = path or CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    # Only persist safe configuration fields (never plaintext passwords).
    payload = asdict(cfg)
    payload["account_token"] = payload["account_token"].strip()
    content = json.dumps(payload, ensure_ascii=False, indent=2)

    fd, tmp_name = tempfile.mkstemp(prefix=".cfg_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def get_config_mtime(path: Path | None = None) -> float:
    target = path or CONFIG_PATH
    try:
        return target.stat().st_mtime
    except OSError:
        return 0.0


def build_self_command(*args: str) -> list[str]:
    """Return argv to launch this app (works both from source and PyInstaller exe)."""
    if IS_FROZEN:
        return [str(Path(sys.executable).resolve()), *args]
    return [resolve_pythonw(), str(APP_DIR / "leigod_guard.py"), *args]


def build_autostart_command() -> str:
    if IS_FROZEN:
        return f'"{Path(sys.executable).resolve()}" --tray'
    pythonw = resolve_pythonw()
    script = APP_DIR / "leigod_guard.py"
    return f'"{pythonw}" "{script}" --tray'


def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            return bool(value)
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        RUN_REG_PATH,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_READ,
    ) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, build_autostart_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_REG_NAME)
            except FileNotFoundError:
                pass


def is_leigod_running() -> bool:
    """Return True if leigod.exe is currently running."""
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq leigod.exe", "/NH"],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="ignore",
            timeout=4,
            creationflags=CREATE_NO_WINDOW,
        )
        return "leigod.exe" in (proc.stdout or "").lower()
    except Exception:
        return False


def stop_leigod_client() -> tuple[bool, str]:
    """Terminate leigod.exe process tree when the user explicitly opts in."""
    if not is_leigod_running():
        return True, "雷神客户端当前未运行"
    try:
        proc = subprocess.run(
            ["taskkill", "/IM", "leigod.exe", "/T", "/F"],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="ignore",
            timeout=6,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode == 0 or not is_leigod_running():
            return True, "已关闭雷神客户端进程"
        detail = (proc.stderr or proc.stdout or "").strip()
        return False, f"关闭雷神客户端失败: {detail or f'exit {proc.returncode}'}"
    except Exception as exc:
        return False, f"关闭雷神客户端异常: {exc}"


def setup_logging(name: str = "leigod_guard") -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(
        LOG_PATH,
        maxBytes=1_024_000,
        backupCount=3,
        encoding="utf-8",
    )
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    return logger
