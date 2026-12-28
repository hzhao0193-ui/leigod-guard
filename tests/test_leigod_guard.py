"""Unit tests for Leigod Guard (stdlib unittest + mock)."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import config_store  # noqa: E402
import leigod_api  # noqa: E402
import win_tray  # noqa: E402


class _FakeResponse:
    def __init__(self, body: str, status: int = 200) -> None:
        self._body = body.encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class TestLeigodApi(unittest.TestCase):
    def test_pause_time_success_code_0(self) -> None:
        with patch(
            "leigod_api._open_url",
            return_value=_FakeResponse(json.dumps({"code": 0, "msg": "操作成功"})),
        ):
            res = leigod_api.pause_time("tok_123")
        self.assertTrue(res.ok)
        self.assertFalse(res.already_paused)
        self.assertFalse(res.token_expired)
        self.assertEqual(res.code, 0)

    def test_pause_time_already_paused_code_400803(self) -> None:
        with patch(
            "leigod_api._open_url",
            return_value=_FakeResponse(json.dumps({"code": 400803, "msg": "账号已经停止加速"})),
        ):
            res = leigod_api.pause_time("tok_123")
        self.assertTrue(res.ok)
        self.assertTrue(res.already_paused)
        self.assertEqual(res.code, 400803)

    def test_pause_time_expired_token_code_400006(self) -> None:
        with patch(
            "leigod_api._open_url",
            return_value=_FakeResponse(json.dumps({"code": 400006, "msg": "账号未登录"})),
        ):
            res = leigod_api.pause_time("tok_old")
        self.assertFalse(res.ok)
        self.assertTrue(res.token_expired)
        self.assertEqual(res.code, 400006)

    def test_pause_time_fallback_to_nn_domain(self) -> None:
        called_urls: list[str] = []

        def fake_open(req, timeout=0, use_proxy=False):
            called_urls.append(req.full_url)
            self.assertFalse(use_proxy)
            if "webapi.leigod.com" in req.full_url:
                raise urllib.error.URLError("primary down")
            return _FakeResponse(json.dumps({"code": 0, "msg": "ok"}))

        with patch("leigod_api._open_url", side_effect=fake_open):
            res = leigod_api.pause_time("tok_123", timeout=4.0)

        self.assertTrue(res.ok)
        self.assertEqual(len(called_urls), 2)
        self.assertIn("webapi.leigod.com", called_urls[0])
        self.assertIn("webapi.nn.com", called_urls[1])

    def test_direct_connection_first_even_with_system_proxy(self) -> None:
        attempts: list[tuple[str, bool]] = []

        def fake_open(req, timeout=0, use_proxy=False):
            attempts.append((req.full_url, use_proxy))
            return _FakeResponse(json.dumps({"code": 0, "msg": "ok"}))

        with (
            patch("leigod_api.urllib.request.getproxies", return_value={"https": "http://127.0.0.1:7890"}),
            patch("leigod_api._open_url", side_effect=fake_open),
        ):
            res = leigod_api.pause_time("tok_123", timeout=4.0)

        self.assertTrue(res.ok)
        self.assertEqual(len(attempts), 1)
        self.assertFalse(attempts[0][1])

    def test_proxy_fallback_after_direct_failure(self) -> None:
        attempts: list[tuple[str, bool]] = []

        def fake_open(req, timeout=0, use_proxy=False):
            attempts.append((req.full_url, use_proxy))
            if not use_proxy:
                raise urllib.error.URLError("direct failed")
            return _FakeResponse(json.dumps({"code": 0, "msg": "ok via proxy"}))

        with (
            patch("leigod_api.urllib.request.getproxies", return_value={"https": "http://127.0.0.1:7890"}),
            patch("leigod_api._open_url", side_effect=fake_open),
        ):
            res = leigod_api.pause_time("tok_123", timeout=4.0)

        self.assertTrue(res.ok)
        self.assertEqual(len(attempts), 3)
        self.assertFalse(attempts[0][1])
        self.assertFalse(attempts[1][1])
        self.assertTrue(attempts[2][1])
        self.assertIn("webapi.leigod.com", attempts[2][0])

    def test_pause_time_retries_transient_error(self) -> None:
        calls = 0

        def fake_open(req, timeout=0, use_proxy=False):
            nonlocal calls
            calls += 1
            if calls <= 2:
                raise urllib.error.URLError("transient teardown blip")
            return _FakeResponse(json.dumps({"code": 0, "msg": "ok on retry"}))

        with (
            patch("leigod_api.time.sleep", return_value=None),
            patch("leigod_api.urllib.request.getproxies", return_value={}),
            patch("leigod_api._open_url", side_effect=fake_open),
        ):
            res = leigod_api.pause_time("tok_123", timeout=4.0, retries=2)

        self.assertTrue(res.ok)
        self.assertEqual(calls, 3)

    def test_pause_time_both_hosts_fail(self) -> None:
        with (
            patch("leigod_api.urllib.request.getproxies", return_value={}),
            patch("leigod_api._open_url", side_effect=urllib.error.URLError("offline")),
        ):
            res = leigod_api.pause_time("tok_123", timeout=2.0)
        self.assertFalse(res.ok)
        self.assertIn("网络", res.message)

    def test_get_user_info_paused_and_running(self) -> None:
        paused_payload = {
            "code": 0,
            "data": {
                "pause_status_id": 1,
                "mobile_num": "138****8000",
                "expiry_time": "2027-01-01 12:00:00",
            },
        }
        with patch(
            "leigod_api._open_url",
            return_value=_FakeResponse(json.dumps(paused_payload)),
        ):
            status = leigod_api.get_user_info("tok_123")
        self.assertTrue(status.ok)
        self.assertTrue(status.is_paused)
        self.assertEqual(status.pause_status_id, 1)
        self.assertEqual(status.expiry_text, "2027-01-01 12:00:00")

        running_payload = {
            "code": 0,
            "data": {
                "pause_status_id": 0,
                "exp_time": 7260,
            },
        }
        with patch(
            "leigod_api._open_url",
            return_value=_FakeResponse(json.dumps(running_payload)),
        ):
            status = leigod_api.get_user_info("tok_123")
        self.assertTrue(status.ok)
        self.assertFalse(status.is_paused)
        self.assertEqual(status.pause_status_id, 0)
        self.assertEqual(status.expiry_text, "2 小时 1 分钟")

    def test_get_user_info_expired(self) -> None:
        with patch(
            "leigod_api._open_url",
            return_value=_FakeResponse(json.dumps({"code": 400007, "msg": "登录已过期"})),
        ):
            status = leigod_api.get_user_info("tok_old")
        self.assertFalse(status.ok)
        self.assertTrue(status.token_expired)

    def test_generate_sign_deterministic(self) -> None:
        params = {"b": "2", "a": "1", "c": None}
        expected = hashlib.md5(b"a=1&b=2&key=MYKEY").hexdigest()
        self.assertEqual(leigod_api.generate_sign(params, secret_key="MYKEY"), expected)

    def test_login_with_password_success(self) -> None:
        body = json.dumps({"code": 0, "data": {"login_info": {"account_token": "tok_new"}}})
        with patch("leigod_api._open_url", return_value=_FakeResponse(body)):
            res = leigod_api.login_with_password("13800138000", "secret")
        self.assertTrue(res.ok)
        self.assertEqual(res.account_token, "tok_new")
        self.assertFalse(res.needs_captcha)

    def test_login_with_password_waf_non_json_fallback(self) -> None:
        err = urllib.error.HTTPError(
            url="https://webapi.leigod.com/api/auth/login/v1",
            code=418,
            msg="Teapot",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b"<html>blocked</html>"),
        )
        with patch("leigod_api._open_url", side_effect=err):
            res = leigod_api.login_with_password("13800138000", "secret")
        self.assertFalse(res.ok)
        self.assertTrue(res.needs_captcha)
        self.assertIn("account_token", res.message)


class TestConfigStore(unittest.TestCase):
    def test_save_load_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = config_store.AppConfig(
                account_token="  abc_token  ",
                pause_on_shutdown=False,
                kill_client_on_pause=True,
                check_interval_minutes=15,
                shutdown_timeout_sec=6.0,
            )
            config_store.save_config(cfg, path)
            loaded = config_store.load_config(path)
            self.assertEqual(loaded.account_token, "abc_token")
            self.assertFalse(loaded.pause_on_shutdown)
            self.assertTrue(loaded.kill_client_on_pause)
            self.assertEqual(loaded.check_interval_minutes, 15)
            self.assertEqual(loaded.shutdown_timeout_sec, 6.0)

    def test_load_corrupt_json_recovers_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("{not valid json", encoding="utf-8")
            loaded = config_store.load_config(path)
            self.assertEqual(loaded.account_token, "")
            self.assertTrue(loaded.pause_on_shutdown)
            self.assertFalse(loaded.kill_client_on_pause)


class TestShutdownHook(unittest.TestCase):
    def test_shutdown_pause_dedupe(self) -> None:
        called = False

        def fake_pause(token: str, timeout: float):
            nonlocal called
            called = True
            return leigod_api.PauseResult(ok=True, message="ok")

        cfg = config_store.AppConfig(account_token="tok_123", pause_on_shutdown=True)
        ok, msg, new_ts = win_tray.handle_shutdown_pause(cfg, last_ts=100.0, now=110.0, pause_fn=fake_pause)
        self.assertTrue(ok)
        self.assertFalse(called)
        self.assertEqual(new_ts, 100.0)
        self.assertIn("跳过重复", msg)

    def test_shutdown_pause_disabled(self) -> None:
        called = False

        def fake_pause(token: str, timeout: float):
            nonlocal called
            called = True
            return leigod_api.PauseResult(ok=True, message="ok")

        cfg = config_store.AppConfig(account_token="tok_123", pause_on_shutdown=False)
        ok, msg, _ = win_tray.handle_shutdown_pause(cfg, last_ts=0.0, now=200.0, pause_fn=fake_pause)
        self.assertTrue(ok)
        self.assertFalse(called)
        self.assertIn("跳过", msg)

    def test_shutdown_pause_missing_token(self) -> None:
        cfg = config_store.AppConfig(account_token="", pause_on_shutdown=True)
        ok, msg, _ = win_tray.handle_shutdown_pause(cfg, last_ts=0.0, now=200.0)
        self.assertFalse(ok)
        self.assertIn("未配置", msg)

    def test_shutdown_pause_invokes_api_and_updates_ts(self) -> None:
        seen: list[tuple[str, float]] = []

        def fake_pause(token: str, timeout: float):
            seen.append((token, timeout))
            return leigod_api.PauseResult(ok=True, already_paused=False, message="暂停成功")

        cfg = config_store.AppConfig(
            account_token="tok_xyz",
            pause_on_shutdown=True,
            shutdown_timeout_sec=4.5,
        )
        ok, msg, new_ts = win_tray.handle_shutdown_pause(cfg, last_ts=0.0, now=500.0, pause_fn=fake_pause)
        self.assertTrue(ok)
        self.assertEqual(seen, [("tok_xyz", 4.5)])
        self.assertEqual(new_ts, 500.0)
        self.assertIn("自动暂停成功", msg)

    def test_shutdown_pause_failure_does_not_update_ts(self) -> None:
        calls = 0

        def fake_pause(token: str, timeout: float):
            nonlocal calls
            calls += 1
            if calls == 1:
                return leigod_api.PauseResult(ok=False, message="WinError 10061")
            return leigod_api.PauseResult(ok=True, already_paused=False, message="暂停成功")

        cfg = config_store.AppConfig(account_token="tok_xyz", pause_on_shutdown=True)
        ok1, msg1, ts1 = win_tray.handle_shutdown_pause(cfg, last_ts=0.0, now=500.0, pause_fn=fake_pause)
        self.assertFalse(ok1)
        self.assertEqual(ts1, 0.0)
        self.assertIn("失败", msg1)

        # Simulated WM_ENDSESSION 1s later must retry instead of skipping.
        ok2, msg2, ts2 = win_tray.handle_shutdown_pause(cfg, last_ts=ts1, now=501.0, pause_fn=fake_pause)
        self.assertTrue(ok2)
        self.assertEqual(ts2, 501.0)
        self.assertEqual(calls, 2)
        self.assertIn("自动暂停成功", msg2)


if __name__ == "__main__":
    unittest.main()
