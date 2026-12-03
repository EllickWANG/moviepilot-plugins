"""站点 Cookie 自动续期的端到端流程：保存账号、检测失效、重新登录并写回。"""

from __future__ import annotations

import copy
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from apscheduler.triggers.cron import CronTrigger
from fastapi import Depends, HTTPException, Request, Response


ROOT = Path(__file__).resolve().parents[1]


class PluginBaseStub:
    def __init__(self, storage=None):
        self.storage = storage if storage is not None else {}
        self.config = {}
        self.systemmessage = Mock()

    def get_data(self, key):
        return copy.deepcopy(self.storage.get(key))

    def save_data(self, key, value):
        self.storage[key] = copy.deepcopy(value)

    def update_config(self, config):
        self.config = copy.deepcopy(config)
        return True


class FakeCrypto:
    """可逆的对称加密替身，验证落库内容不含明文。"""

    @staticmethod
    def encrypt(message: bytes, passphrase: bytes) -> bytes:
        import base64
        return base64.b64encode(b"Salted__" + passphrase[:4] + b":" + message)

    @staticmethod
    def decrypt(encrypted, passphrase: bytes) -> bytes:
        import base64
        raw = base64.b64decode(encrypted)
        return raw.split(b":", 1)[1]


class FakeStringUtils:

    @staticmethod
    def get_url_domain(url: str) -> str:
        host = str(url or "").replace("https://", "").replace("http://", "").split("/")[0]
        parts = host.split(".")
        return ".".join(parts[-2:]) if len(parts) >= 2 else host

    @staticmethod
    def get_base_url(url: str) -> str:
        host = str(url or "").replace("https://", "").replace("http://", "").split("/")[0]
        return f"https://{host}"


def load_plugin():
    """只替换宿主依赖，加载完整插件以验证实际调用路径。"""
    modules = {}
    site_oper = Mock()
    site_oper.return_value.list_order_by_pri.return_value = []
    dependencies = {
        # 使用真实 APScheduler 的 CronTrigger，非法表达式才会真正抛错。
        "apscheduler.triggers.cron": {"CronTrigger": CronTrigger},
        "fastapi": {"Body": lambda default=None: default, "Depends": Depends,
                    "HTTPException": HTTPException, "Request": Request, "Response": Response},
        "lxml": {"etree": Mock()},
        "app.schemas": {"Response": types.SimpleNamespace},
        "app.core.config": {"settings": types.SimpleNamespace(USER_AGENT="ua", PROXY={}, PROXY_SERVER=None, API_TOKEN="token")},
        "app.db.site_oper": {"SiteOper": site_oper},
        "app.db.systemconfig_oper": {"SystemConfigOper": Mock()},
        "app.db.user_oper": {"get_current_active_superuser": Mock()},
        "app.helper.downloader": {"DownloaderHelper": Mock()},
        "app.helper.rss": {"RssHelper": Mock()},
        "app.helper.sites": {"SitesHelper": Mock()},
        "app.helper.cloudflare": {"under_challenge": lambda html: False},
        "app.helper.twofa": {"TwoFactorAuth": Mock()},
        "app.log": {"logger": Mock()},
        "app.plugins": {"_PluginBase": PluginBaseStub},
        "app.schemas.types": {"SystemConfigKey": Mock()},
        "app.utils.crypto": {"CryptoJsUtils": FakeCrypto},
        "app.utils.http": {"RequestUtils": Mock()},
        "app.utils.string": {"StringUtils": FakeStringUtils},
        "app.utils.site": {"SiteUtils": Mock()},
    }
    for name, attributes in dependencies.items():
        parts = name.split(".")
        for index in range(1, len(parts) + 1):
            prefix = ".".join(parts[:index])
            if prefix not in modules:
                modules[prefix] = types.ModuleType(prefix)
                modules[prefix].__path__ = []
                if index > 1:
                    setattr(modules[".".join(parts[:index - 1])], parts[index - 1], modules[prefix])
        modules[name].__dict__.update(attributes)
    path = ROOT / "plugins.v2/sitetoolbox/__init__.py"
    spec = importlib.util.spec_from_file_location("sitetoolbox_cookie_flow", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**modules, "sitetoolbox_cookie_flow": module}):
        spec.loader.exec_module(module)
    return module


PLUGIN = load_plugin()


def site(site_id=1, domain="example.club", cookie="old=1"):
    return types.SimpleNamespace(
        id=site_id, name="示例站点", domain=domain, url=f"https://{domain}",
        cookie=cookie, ua="ua", proxy=None, public=None, is_active=True, timeout=15,
    )


class CookieFlowTest(unittest.TestCase):
    def setUp(self):
        self.storage = {}
        self.plugin = PLUGIN.sitetoolbox(self.storage)
        self.updates = []
        self.site_oper = Mock()
        self.site_oper.return_value.update = Mock(side_effect=lambda sid, payload: self.updates.append((sid, payload)))
        patcher = patch.object(PLUGIN, "SiteOper", self.site_oper)
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch.object(PLUGIN.sitetoolbox, "_uninstall_error_capture"):
            self.plugin.init_plugin({"enabled": False, "cookie_login_enabled": True})

    def test_account_site_options_use_existing_site_and_account_domain(self):
        existing_site = site(site_id=24, domain="login.Example.club", cookie="private_cookie=1")
        self.site_oper.return_value.list_order_by_pri.return_value = [existing_site]
        with patch.object(PLUGIN, "_downloader_options", return_value=[]):
            response = PLUGIN._api_options()
        self.assertTrue(response.success)
        self.assertEqual(response.data["sites"], [{
            "value": 24,
            "title": "示例站点 (login.Example.club)",
            "mteam": False,
            "domain": "example.club",
        }])

    def test_account_password_is_encrypted_and_never_returned(self):
        accounts = [{"domain": "Example.club", "username": "u", "password": "plain-pw", "two_step": "TOTP"}]
        with patch.object(PLUGIN, "encrypt_secret", return_value="CIPHER") as encrypt:
            saved = self.plugin._save_site_accounts(accounts)
        self.assertTrue(encrypt.called)
        self.assertEqual(saved[0]["domain"], "example.club")
        # 落库的是密文，不含明文。
        stored = self.storage["site_accounts"]
        self.assertNotIn("plain-pw", str(stored))
        self.assertEqual(stored[0]["password"], "CIPHER")
        # 前端读取只拿到掩码信息。
        masked = PLUGIN.mask_accounts(saved)
        self.assertTrue(masked[0]["has_password"])
        self.assertNotIn("password", masked[0])

    def test_config_snapshot_never_contains_credentials(self):
        self.plugin._save_site_accounts([{"domain": "example.club", "username": "u", "password": "CIPHER"}])
        snapshot = self.plugin._settings_snapshot()
        self.assertNotIn("site_accounts", snapshot)
        self.assertNotIn("captcha_api_key", snapshot)

    def test_reveal_returns_only_requested_credential_and_disables_caching(self):
        self.plugin._save_site_accounts([{"domain": "example.club", "username": "u", "password": "fixture-password"}])
        self.plugin._captcha_api_key = "fixture-key"
        data = PLUGIN._api_site_accounts().data
        self.assertTrue(data["has_api_key"])
        self.assertNotIn("fixture-key", str(data))
        request = Request({"type": "http", "headers": [(b"authorization", b"Bearer fixture-session")]})
        for payload, expected in (({"kind": "password", "domain": "example.club"}, "fixture-password"),
                                  ({"kind": "api_key"}, "fixture-key")):
            with self.subTest(payload=payload):
                response = Response()
                result = PLUGIN._api_reveal_credential(request, response, payload, types.SimpleNamespace(is_active=True))
                self.assertEqual(result.data, {"value": expected})
                self.assertEqual(response.headers["cache-control"], "no-store")

    def test_reveal_rejects_api_token_and_inactive_session(self):
        for headers, active in (([(b"x-api-key", b"fixture-token")], True),
                                ([(b"authorization", b"Bearer fixture-session")], False)):
            with self.subTest(active=active), self.assertRaises(HTTPException) as error:
                PLUGIN._api_reveal_credential(Request({"type": "http", "headers": headers}), Response(),
                                              {"kind": "api_key"}, types.SimpleNamespace(is_active=active))
            self.assertEqual(error.exception.status_code, 403)

    def test_expired_cookie_triggers_relogin_and_writeback(self):
        self.plugin._save_site_accounts([{"domain": "example.club", "username": "u", "password": "CIPHER"}])
        target = site()
        self.site_oper.return_value.list_order_by_pri.return_value = [target]
        with patch.object(PLUGIN, "_check_site_cookie",
                      return_value={"state": "error", "message": "Cookie 已失效", "needs_login": True}), \
             patch.object(PLUGIN, "_relogin_site", return_value={"state": "success", "message": "已重新登录并更新 Cookie"}) as relogin:
            results = PLUGIN._check_and_relogin_sites([1])
        self.assertTrue(relogin.called)
        self.assertEqual(results[0]["state"], "success")

    def test_manual_check_retries_site_in_backoff(self):
        self.plugin._save_site_accounts([{"domain": "example.club", "username": "u", "password": "CIPHER"}])
        self.site_oper.return_value.list_order_by_pri.return_value = [site()]
        PLUGIN._record_relogin_attempt(self.plugin, 1, False)
        PLUGIN._record_relogin_attempt(self.plugin, 1, False)
        expired = {"state": "error", "message": "Cookie 已失效", "needs_login": True}
        with patch.object(PLUGIN, "_check_site_cookie", return_value=expired), \
             patch.object(PLUGIN, "_relogin_site", return_value={"state": "success", "message": "已重新登录并更新 Cookie"}) as relogin:
            skipped = PLUGIN._check_and_relogin_sites([1])
            self.assertFalse(relogin.called)
            self.assertIn("退避中", skipped[0]["message"])
            retried = PLUGIN._check_and_relogin_sites([1], force_relogin=True)
        self.assertTrue(relogin.called)
        self.assertEqual(retried[0]["state"], "success")

    def test_valid_cookie_is_not_relogged(self):
        self.plugin._save_site_accounts([{"domain": "example.club", "username": "u", "password": "CIPHER"}])
        target = site()
        self.site_oper.return_value.list_order_by_pri.return_value = [target]
        with patch.object(PLUGIN, "_check_site_cookie", return_value={"state": "success", "message": "Cookie 有效"}), \
             patch.object(PLUGIN, "_relogin_site") as relogin:
            results = PLUGIN._check_and_relogin_sites([1])
        self.assertFalse(relogin.called)
        self.assertEqual(results[0]["state"], "success")

    def test_cloudflare_challenge_never_triggers_relogin(self):
        # Cloudflare 验证中不是 Cookie 失效，反复重登会触发站点风控。
        self.plugin._save_site_accounts([{"domain": "example.club", "username": "u", "password": "CIPHER"}])
        target = site()
        self.site_oper.return_value.list_order_by_pri.return_value = [target]
        challenge = {"state": "warning", "message": "站点处于 Cloudflare 验证中，无法判定登录态"}
        with patch.object(PLUGIN, "_check_site_cookie", return_value=challenge), \
             patch.object(PLUGIN, "_relogin_site") as relogin:
            results = PLUGIN._check_and_relogin_sites([1])
        self.assertFalse(relogin.called)
        self.assertEqual(results[0]["state"], "warning")

    def test_site_without_cookie_still_gets_logged_in(self):
        # 还没登录过的站点属于待续期，需要用已保存账号登录。
        self.plugin._save_site_accounts([{"domain": "example.club", "username": "u", "password": "CIPHER"}])
        target = site(cookie="")
        self.site_oper.return_value.list_order_by_pri.return_value = [target]
        pending = {"state": "warning", "message": "未配置 Cookie", "needs_login": True}
        with patch.object(PLUGIN, "_check_site_cookie", return_value=pending), \
             patch.object(PLUGIN, "_relogin_site", return_value={"state": "success", "message": "已重新登录并更新 Cookie"}) as relogin:
            results = PLUGIN._check_and_relogin_sites([1])
        self.assertTrue(relogin.called)
        self.assertEqual(results[0]["state"], "success")

    def test_expired_cookie_without_account_is_reported_not_relogged(self):
        target = site()
        self.site_oper.return_value.list_order_by_pri.return_value = [target]
        expired = {"state": "error", "message": "Cookie 已失效", "needs_login": True}
        with patch.object(PLUGIN, "_check_site_cookie", return_value=expired), \
             patch.object(PLUGIN, "_relogin_site") as relogin:
            results = PLUGIN._check_and_relogin_sites([1])
        self.assertFalse(relogin.called)
        self.assertIn("未配置账号", results[0]["message"])

    def test_public_sites_are_skipped(self):
        target = site()
        target.public = 1
        self.site_oper.return_value.list_order_by_pri.return_value = [target]
        with patch.object(PLUGIN, "_check_site_cookie") as check:
            results = PLUGIN._check_and_relogin_sites([1])
        self.assertFalse(check.called)
        self.assertEqual(results, [])

    def test_relogin_writes_cookie_and_ua_back(self):
        target = site()
        with patch.object(PLUGIN, "decrypt_secret", return_value="plain-pw"), \
             patch.object(PLUGIN, "login_site", return_value=("new=1", "new-ua", "")) as login:
            result = PLUGIN._relogin_site(target, {"domain": "example.club", "username": "u", "password": "CIPHER"})
        self.assertTrue(login.called)
        self.assertEqual(result["state"], "success")
        self.assertEqual(len(self.updates), 1)
        site_id, payload = self.updates[0]
        self.assertEqual(site_id, 1)
        self.assertEqual(payload, {"cookie": "new=1", "ua": "new-ua"})

    def test_failed_login_does_not_write_empty_cookie(self):
        target = site()
        with patch.object(PLUGIN, "decrypt_secret", return_value="plain-pw"), \
             patch.object(PLUGIN, "login_site", return_value=(None, None, "密码错误")):
            result = PLUGIN._relogin_site(target, {"domain": "example.club", "username": "u", "password": "CIPHER"})
        self.assertEqual(result["state"], "error")
        self.assertEqual(self.updates, [])

    def test_decrypt_error_is_reported_without_crashing(self):
        target = site()
        with patch.object(PLUGIN, "decrypt_secret", side_effect=ValueError("bad")):
            result = PLUGIN._relogin_site(target, {"domain": "example.club", "username": "u", "password": "CIPHER"})
        self.assertEqual(result["state"], "error")
        self.assertIn("凭证读取失败", result["message"])


class AccountMatchTest(unittest.TestCase):
    def test_exact_domain_match(self):
        accounts = {"example.club": {"domain": "example.club"}}
        self.assertIsNotNone(PLUGIN._match_account(accounts, "example.club"))

    def test_subdomain_falls_back_to_suffix_match(self):
        accounts = {"m-team.cc": {"domain": "m-team.cc"}}
        self.assertIsNotNone(PLUGIN._match_account(accounts, "kp.m-team.cc"))

    def test_unrelated_domain_does_not_match(self):
        accounts = {"example.club": {"domain": "example.club"}}
        self.assertIsNone(PLUGIN._match_account(accounts, "other.club"))
        self.assertIsNone(PLUGIN._match_account(accounts, "notexample.club"))

    def test_empty_domain_returns_none(self):
        accounts = {"example.club": {"domain": "example.club"}}
        self.assertIsNone(PLUGIN._match_account(accounts, ""))


class ScheduledJobTest(unittest.TestCase):
    def setUp(self):
        self.storage = {}
        self.plugin = PLUGIN.sitetoolbox(self.storage)

    def configure(self, **overrides):
        with patch.object(PLUGIN.sitetoolbox, "_uninstall_error_capture"), \
             patch.object(PLUGIN.sitetoolbox, "_install_error_capture"), \
             patch.object(PLUGIN.sitetoolbox, "_get_error_records"), \
             patch.object(PLUGIN.sitetoolbox, "_apply_indexers"):
            self.plugin.init_plugin({"enabled": True, **overrides})

    def test_cookie_job_is_registered_when_enabled(self):
        self.configure(cookie_login_enabled=True, cookie_login_cron="0 */4 * * *")
        ids = [job["id"] for job in self.plugin.get_service()]
        self.assertIn("sitetoolbox_cookie_login", ids)

    def test_cookie_job_survives_disabling_the_monitor_plan(self):
        # 关闭统一监控不应连带停掉 Cookie 续期。
        self.configure(cookie_login_enabled=True, cookie_login_cron="0 */4 * * *",
                      monitor_enabled=False, monitor_modules=[])
        ids = [job["id"] for job in self.plugin.get_service()]
        self.assertIn("sitetoolbox_cookie_login", ids)
        self.assertNotIn("sitetoolbox_monitor", ids)

    def test_cookie_job_is_absent_when_disabled(self):
        self.configure(cookie_login_enabled=False)
        ids = [job["id"] for job in self.plugin.get_service()]
        self.assertNotIn("sitetoolbox_cookie_login", ids)

    def test_plugin_disabled_registers_nothing(self):
        self.configure(enabled=False, cookie_login_enabled=True, cookie_login_cron="0 */4 * * *")
        self.assertEqual(self.plugin.get_service(), [])


class CaptchaConfigTest(unittest.TestCase):
    def setUp(self):
        self.storage = {}
        self.plugin = PLUGIN.sitetoolbox(self.storage)
        with patch.object(PLUGIN.sitetoolbox, "_uninstall_error_capture"):
            self.plugin.init_plugin({"enabled": False})

    def test_saved_api_key_is_used_by_the_instance(self):
        # 回归：只更新类属性时，实例属性仍是旧值，验证码识别会一直不可用。
        response = PLUGIN._api_save_captcha_config({"api_key": "sk-test"})
        self.assertTrue(response.success)
        self.assertTrue(response.data["has_api_key"])
        self.assertEqual(self.plugin._captcha_api_key, "sk-test")
        self.assertEqual(self.storage["captcha_api_key"], "sk-test")
        solver = PLUGIN.build_captcha_solver("https://api.example.com/v1",
                                             self.plugin._captcha_api_key, "m")
        self.assertIsNotNone(solver)

    def test_empty_api_key_keeps_the_stored_one(self):
        self.plugin._captcha_api_key = "sk-existing"
        response = PLUGIN._api_save_captcha_config({"api_key": ""})
        self.assertTrue(response.success)
        self.assertEqual(self.plugin._captcha_api_key, "sk-existing")


class CronValidationTest(unittest.TestCase):
    def test_invalid_cron_falls_back_to_default(self):
        self.assertEqual(PLUGIN._validated_cron("0 */4 * * *", "0 */4 * * *"), "0 */4 * * *")
        self.assertEqual(PLUGIN._validated_cron("99 * * * *", "0 */4 * * *"), "0 */4 * * *")
        self.assertEqual(PLUGIN._validated_cron("0 3 * * 7", "0 */4 * * *"), "0 */4 * * *")
        self.assertEqual(PLUGIN._validated_cron("", "0 */4 * * *"), "0 */4 * * *")
        self.assertEqual(PLUGIN._validated_cron("0 3 * * 0", "0 */4 * * *"), "0 3 * * 0")

    def test_invalid_cron_does_not_drop_other_plugin_jobs(self):
        # 回归：非法 Cron 曾让 get_service 抛异常，宿主会清空该插件全部服务。
        storage = {}
        plugin = PLUGIN.sitetoolbox(storage)
        with patch.object(PLUGIN.sitetoolbox, "_uninstall_error_capture"), \
             patch.object(PLUGIN.sitetoolbox, "_install_error_capture"), \
             patch.object(PLUGIN.sitetoolbox, "_get_error_records"), \
             patch.object(PLUGIN.sitetoolbox, "_apply_indexers"):
            plugin.init_plugin({"enabled": True, "cookie_login_enabled": True,
                                "cookie_login_cron": "99 * * * *",
                                "monitor_enabled": True,
                                "monitor_modules": ["rss"]})
        ids = [job["id"] for job in plugin.get_service()]
        self.assertIn("sitetoolbox_monitor", ids)


class BackoffTest(unittest.TestCase):
    def setUp(self):
        self.storage = {}
        self.plugin = PLUGIN.sitetoolbox(self.storage)

    def test_failures_trigger_backoff_and_success_clears_it(self):
        PLUGIN._record_relogin_attempt(self.plugin, 7, False)
        PLUGIN._record_relogin_attempt(self.plugin, 7, False)
        self.assertTrue(PLUGIN._in_relogin_backoff(self.plugin, 7))
        PLUGIN._record_relogin_attempt(self.plugin, 7, True)
        self.assertFalse(PLUGIN._in_relogin_backoff(self.plugin, 7))

    def test_single_failure_does_not_block_retries(self):
        PLUGIN._record_relogin_attempt(self.plugin, 8, False)
        self.assertFalse(PLUGIN._in_relogin_backoff(self.plugin, 8))

