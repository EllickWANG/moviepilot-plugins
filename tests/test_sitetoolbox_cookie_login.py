"""站点 Cookie 自动续期：凭证加密、掩码、多模态识别与登录判定。"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import sys
import types
import unittest
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, relative: str, extra: dict | None = None):
    """只替换宿主依赖，加载被测模块。"""
    modules = {}
    dependencies = {
        "apscheduler.triggers.cron": {"CronTrigger": Mock()},
        "fastapi": {"Body": lambda default=None: default},
        "lxml": {"etree": Mock()},
        "app.schemas": {"Response": types.SimpleNamespace},
        "app.core.config": {"settings": types.SimpleNamespace(USER_AGENT="test", PROXY={}, API_TOKEN="test-token-value")},
        "app.db.site_oper": {"SiteOper": Mock()},
        "app.db.systemconfig_oper": {"SystemConfigOper": Mock()},
        "app.helper.downloader": {"DownloaderHelper": Mock()},
        "app.helper.rss": {"RssHelper": Mock()},
        "app.helper.sites": {"SitesHelper": Mock()},
        "app.helper.twofa": {"TwoFactorAuth": Mock()},
        "app.log": {"logger": Mock()},
        "app.plugins": {"_PluginBase": Mock()},
        "app.schemas.types": {"SystemConfigKey": Mock()},
        "app.utils.crypto": {"CryptoJsUtils": Mock()},
        "app.utils.http": {"RequestUtils": Mock()},
        "app.utils.string": {"StringUtils": Mock()},
        "playwright.sync_api": {"Page": Mock(), "sync_playwright": Mock()},
    }
    dependencies.update(extra or {})
    for name_, attributes in dependencies.items():
        parts = name_.split(".")
        for index in range(1, len(parts) + 1):
            prefix = ".".join(parts[:index])
            if prefix not in modules:
                modules[prefix] = types.ModuleType(prefix)
                modules[prefix].__path__ = []
                if index > 1:
                    setattr(modules[".".join(parts[:index - 1])], parts[index - 1], modules[prefix])
        modules[name_].__dict__.update(attributes)
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**modules, name: module}):
        spec.loader.exec_module(module)
    return module


class FakeCrypto:
    """可逆的对称加密替身，验证调用方不会把明文直接落库。"""

    @staticmethod
    def encrypt(message: bytes, passphrase: bytes) -> bytes:
        return base64.b64encode(b"ENC:" + passphrase[:4] + b":" + message)

    @staticmethod
    def decrypt(encrypted, passphrase: bytes) -> bytes:
        raw = base64.b64decode(encrypted)
        return raw.split(b":", 2)[2]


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


class FakeRequestUtils:
    """记录请求参数的最小实现。"""

    last = {}

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def post_res(self, url, json=None, **kwargs):
        FakeRequestUtils.last = {"url": url, "json": json, "kwargs": kwargs}
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"choices": [{"message": {"content": "aB3x"}}]}
        return response

    def get_res(self, url, **kwargs):
        response = Mock()
        response.content = b"\x89PNG-binary"
        response.status_code = 200
        response.text = "<html></html>"
        return response


def load_cookie_login():
    module = load_module(
        "sitetoolbox_cookie_login",
        "plugins.v2/sitetoolbox/cookie_login.py",
        {
            "app.utils.crypto": {"CryptoJsUtils": FakeCrypto},
            "app.utils.string": {"StringUtils": FakeStringUtils},
            "app.utils.http": {"RequestUtils": FakeRequestUtils},
        },
    )
    return module


LOGIN = load_cookie_login()
# 加密工具在真实环境由宿主提供，测试里直接注入替身，避免依赖模块级导入时机。
LOGIN._crypto = lambda: FakeCrypto


class CredentialTest(unittest.TestCase):
    def test_encrypt_decrypt_roundtrip(self):
        cipher = LOGIN.encrypt_secret("s3cret-pass")
        self.assertNotIn("s3cret-pass", cipher)
        self.assertEqual(LOGIN.decrypt_secret(cipher), "s3cret-pass")

    def test_empty_secret_stays_empty(self):
        self.assertEqual(LOGIN.encrypt_secret(""), "")
        self.assertEqual(LOGIN.encrypt_secret(None), "")
        self.assertEqual(LOGIN.decrypt_secret(""), "")

    def test_mask_secret_hides_middle(self):
        self.assertEqual(LOGIN.mask_secret("abcdef"), "a****f")
        self.assertEqual(LOGIN.mask_secret("ab"), "**")
        self.assertEqual(LOGIN.mask_secret(""), "")

    def test_decrypt_failure_raises_credential_error(self):
        with patch.object(LOGIN, "_crypto", return_value=Mock(decrypt=Mock(side_effect=ValueError("bad")))):
            with self.assertRaises(LOGIN.CredentialError):
                LOGIN.decrypt_secret("garbage")


class AccountTest(unittest.TestCase):
    def test_normalizes_domain_and_keeps_ciphertext(self):
        accounts = LOGIN.build_accounts([
            {"domain": "https://Example.club/login", "username": "u", "password": "CIPHER", "two_step": "TWO"},
        ])
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0]["domain"], "example.club")
        self.assertEqual(accounts[0]["password"], "CIPHER")
        self.assertTrue(accounts[0]["enabled"])

    def test_drops_entries_without_domain(self):
        self.assertEqual(LOGIN.build_accounts([{"username": "u"}]), [])
        self.assertEqual(LOGIN.build_accounts("not-a-list"), [])
        self.assertEqual(LOGIN.build_accounts(None), [])

    def test_mask_accounts_never_exposes_secrets(self):
        masked = LOGIN.mask_accounts([
            {"domain": "a.club", "username": "u", "password": "CIPHER", "two_step": "TWO"},
        ])
        self.assertTrue(masked[0]["has_password"])
        self.assertTrue(masked[0]["has_two_step"])
        self.assertNotIn("CIPHER", str(masked))
        self.assertNotIn("TWO", str(masked))


class CaptchaTest(unittest.TestCase):
    def test_sends_image_as_data_url_and_cleans_result(self):
        result = LOGIN.solve_captcha("QUJD", "https://api.example.com/v1", "key", "vision-model")
        self.assertEqual(result, "aB3x")
        payload = FakeRequestUtils.last["json"]
        self.assertEqual(payload["model"], "vision-model")
        content = payload["messages"][0]["content"]
        image_part = next(part for part in content if part["type"] == "image_url")
        self.assertTrue(image_part["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertIn("/chat/completions", FakeRequestUtils.last["url"])

    def test_strips_explanatory_text_from_model_reply(self):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"choices": [{"message": {"content": "验证码是: x7K2 \n"}}]}
        with patch.object(FakeRequestUtils, "post_res", return_value=response):
            self.assertEqual(LOGIN.solve_captcha("QUJD", "https://e.com", "k", "m"), "x7K2")

    def test_requires_full_configuration(self):
        with self.assertRaises(LOGIN.CaptchaError):
            LOGIN.solve_captcha("QUJD", "", "key", "model")
        with self.assertRaises(LOGIN.CaptchaError):
            LOGIN.solve_captcha("", "https://e.com", "key", "model")

    def test_solver_builder_requires_all_parts(self):
        self.assertIsNone(LOGIN.build_captcha_solver("", "k", "m"))
        self.assertIsNone(LOGIN.build_captcha_solver("https://e.com", "", "m"))
        self.assertIsNotNone(LOGIN.build_captcha_solver("https://e.com", "k", "m"))


class LoggedInTest(unittest.TestCase):
    def test_detects_login_state_by_page_markers(self):
        html = Mock()
        html.xpath = lambda expr: ["logout"] if "logout" in expr else []
        with patch.object(LOGIN.etree, "HTML", return_value=html):
            self.assertTrue(LOGIN._is_logged_in("<html></html>"))

    def test_password_input_means_not_logged_in(self):
        html = Mock()

        def xpath(expr):
            return ["pw"] if "password" in expr else ["logout"]

        html.xpath = xpath
        with patch.object(LOGIN.etree, "HTML", return_value=html):
            self.assertFalse(LOGIN._is_logged_in("<html></html>"))


class LoginPageTest(unittest.TestCase):
    def test_rejects_incomplete_parameters(self):
        cookie, ua, message = LOGIN.login_site("", "user", "pass")
        self.assertIsNone(cookie)
        self.assertIn("缺少站点地址", message)

    def test_optional_two_step_field_does_not_require_unconfigured_secret(self):
        page = Mock()
        page.content.return_value = "<html>login</html>"
        page.url = "https://example.club/index.php"
        page.evaluate.return_value = "test-ua"
        context = Mock()
        context.new_page.return_value = page
        context.cookies.return_value = [{"name": "sid", "value": "ok"}]
        page.context = context
        browser = Mock()
        browser.new_context.return_value = context
        manager = Mock()
        manager.__enter__ = Mock(return_value={"chromium": Mock()})
        manager.__exit__ = Mock(return_value=False)
        module = types.ModuleType("playwright.sync_api")
        module.sync_playwright = Mock(return_value=manager)
        xpaths = {"username": "//username", "password": "//password",
                  "submit": "//submit", "twostep": "//optional-otp"}
        with patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"),
                                      "playwright.sync_api": module}), \
             patch.object(LOGIN.settings, "PLAYWRIGHT_BROWSER_TYPE", "chromium", create=True), \
             patch.object(LOGIN, "_launch_browser", return_value=browser), \
             patch.object(LOGIN, "_first_xpath", side_effect=lambda _html, key: xpaths.get(key)), \
             patch.object(LOGIN, "_is_logged_in", return_value=True):
            cookie, ua, message = LOGIN.login_site("https://example.club", "user", "pass")
        self.assertEqual((cookie, ua, message), ("sid=ok", "test-ua", ""))
        self.assertEqual(page.fill.call_count, 2)


class BundledBrowserTest(unittest.TestCase):
    def test_downloads_only_matching_release_asset_and_verifies_hash(self):
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as bundle:
            bundle.writestr("chrome-linux/headless_shell", b"browser")
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.iter_content.return_value = [payload.getvalue()]
        requests = types.ModuleType("requests")
        requests.get = Mock(return_value=response)
        with tempfile.TemporaryDirectory() as directory, \
             patch.dict(sys.modules, {"requests": requests}), \
             patch.dict(LOGIN._BROWSER_SHA256, {"arm64": hashlib.sha256(payload.getvalue()).hexdigest()}):
            archive = Path(directory) / "browser_bundles" / "linux-arm64.zip"
            LOGIN._ensure_browser_archive(archive, "arm64")
            self.assertEqual(archive.read_bytes(), payload.getvalue())
            self.assertIn("linux-arm64.zip", requests.get.call_args.args[0])

    def test_selects_architecture_and_extracts_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle_dir = root / "browser_bundles"
            bundle_dir.mkdir()
            for arch, executable in (("amd64", "chrome-headless-shell-linux64/chrome-headless-shell"),
                                     ("arm64", "chrome-linux/headless_shell")):
                with zipfile.ZipFile(bundle_dir / f"linux-{arch}.zip", "w") as bundle:
                    bundle.writestr(executable, b"browser")
            browser = Mock()
            playwright = {"chromium": browser}
            with patch.object(LOGIN, "__file__", str(root / "cookie_login.py")), \
                 patch.object(LOGIN.platform, "system", return_value="Linux"):
                for machine, arch in (("x86_64", "amd64"), ("aarch64", "arm64")):
                    with patch.object(LOGIN.platform, "machine", return_value=machine):
                        LOGIN._launch_browser(playwright, "chromium", True)
                    path = Path(browser.launch.call_args.kwargs["executable_path"])
                    self.assertIn(arch, str(path))
                    self.assertTrue(path.is_file())
                    self.assertTrue(path.stat().st_mode & 0o111)


class DiagnosticLogTest(unittest.TestCase):
    """登录诊断日志：能还原站点拒绝原因，且不泄露口令与 Cookie 值。"""

    PASSWORD = "sup3r-secret-pw"
    COOKIE_VALUE = "cookie-secret-value"

    def setUp(self):
        LOGIN.logger.reset_mock()

    @staticmethod
    def logged_texts():
        texts = []
        for name in ("info", "warning", "error"):
            for call in getattr(LOGIN.logger, name).call_args_list:
                if call.args:
                    texts.append(str(call.args[0]))
        return texts

    @staticmethod
    def fake_page(cookie_value="ok", response_body=None, response_url="https://example.club/login.php"):
        page = Mock()
        page.content.return_value = "<html>login</html>"
        page.url = "https://example.club/index.php"
        page.evaluate.return_value = "test-ua"
        context = Mock()
        context.new_page.return_value = page
        context.cookies.return_value = [{"name": "sid", "value": cookie_value}]
        page.context = context
        browser = Mock()
        browser.new_context.return_value = context
        manager = Mock()
        manager.__enter__ = Mock(return_value={"chromium": Mock()})
        manager.__exit__ = Mock(return_value=False)
        module = types.ModuleType("playwright.sync_api")
        module.sync_playwright = Mock(return_value=manager)
        if response_body is not None:
            # 模拟站点用 AJAX 提交：点击时立刻返回登录接口响应。
            handlers = {}
            page.on = Mock(side_effect=lambda event, cb: handlers.__setitem__(event, cb))
            origin_click = page.click

            def click(*args, **kwargs):
                handlers["response"](FakeResponse(response_body, url=response_url))
                return origin_click(*args, **kwargs)

            page.click = Mock(side_effect=click)
        return page, module, browser

    def run_login(self, page, module, browser, logged_in, visible_text):
        xpaths = {"username": "//u", "password": "//p", "submit": "//s"}
        with patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"),
                                      "playwright.sync_api": module}), \
             patch.object(LOGIN.settings, "PLAYWRIGHT_BROWSER_TYPE", "chromium", create=True), \
             patch.object(LOGIN, "_launch_browser", return_value=browser), \
             patch.object(LOGIN, "_first_xpath", side_effect=lambda _html, key: xpaths.get(key)), \
             patch.object(LOGIN, "_is_logged_in", return_value=logged_in), \
             patch.object(LOGIN, "_visible_text", return_value=visible_text):
            return LOGIN.login_site("https://example.club", "user", self.PASSWORD)

    def test_rejection_hints_detect_common_reasons(self):
        self.assertIn("密码错误或已失效", LOGIN._rejection_hints("密码错误，请重新输入"))
        self.assertIn("需要二步验证", LOGIN._rejection_hints("请输入两步验证码"))
        self.assertIn("Cloudflare 挑战页", LOGIN._rejection_hints("Just a moment..."))
        self.assertEqual(LOGIN._rejection_hints(""), [])

    def test_fingerprint_never_exposes_the_secret(self):
        fingerprint = LOGIN.secret_fingerprint(self.PASSWORD)
        self.assertTrue(fingerprint)
        self.assertNotIn(self.PASSWORD, fingerprint)
        self.assertEqual(fingerprint, LOGIN.secret_fingerprint(self.PASSWORD))
        self.assertEqual(LOGIN.secret_fingerprint(""), "")

    def test_failed_login_reports_reason_without_leaking_password(self):
        page, module, browser = self.fake_page(response_body="")
        cookie, ua, message = self.run_login(page, module, browser, False, "密码错误，账号或密码不正确")
        self.assertIsNone(cookie)
        self.assertIn("疑似原因", message)
        self.assertIn("密码错误或已失效", message)
        texts = self.logged_texts()
        self.assertTrue(any("登录开始" in item for item in texts))
        self.assertTrue(any("登录失败" in item for item in texts))
        self.assertTrue(any("密码错误" in item for item in texts))
        for item in texts:
            self.assertNotIn(self.PASSWORD, item)

    def test_successful_login_logs_cookie_names_but_not_values(self):
        page, module, browser = self.fake_page(self.COOKIE_VALUE, response_body="")
        cookie, ua, message = self.run_login(page, module, browser, True, "")
        self.assertEqual(cookie, f"sid={self.COOKIE_VALUE}")
        texts = self.logged_texts()
        self.assertTrue(any("登录成功" in item for item in texts))
        for item in texts:
            self.assertNotIn(self.COOKIE_VALUE, item)
            self.assertNotIn(self.PASSWORD, item)

    def test_login_start_records_credential_fingerprint(self):
        page, module, browser = self.fake_page(response_body="")
        self.run_login(page, module, browser, True, "")
        starts = [item for item in self.logged_texts() if "登录开始" in item]
        self.assertTrue(starts)
        self.assertIn(LOGIN.secret_fingerprint(self.PASSWORD), starts[0])
        self.assertIn("口令长度", starts[0])

    def test_two_step_is_optional_in_the_log(self):
        # 没有二步密钥只代表该账号没有二步验证，不是失败原因。
        page, module, browser = self.fake_page(response_body="")
        self.run_login(page, module, browser, True, "")
        starts = [item for item in self.logged_texts() if "登录开始" in item]
        self.assertTrue(starts)
        self.assertIn("二步密钥=未配置", starts[0])


class FakeResponse:
    """模拟登录接口的响应对象。"""

    def __init__(self, body: str, url: str = "https://example.club/login.php", status: int = 200):
        self.url = url
        self.status = status
        self._body = body
        self.request = types.SimpleNamespace(method="POST")
        self.headers = {"content-type": "application/json"}

    def text(self) -> str:
        return self._body


class LoginResponseTest(unittest.TestCase):
    """登录接口响应：取出站点自己的拒绝原因，且不把令牌写进日志。"""

    PASSWORD = "sup3r-secret-pw"

    def setUp(self):
        LOGIN.logger.reset_mock()

    @staticmethod
    def logged_texts():
        texts = []
        for name in ("info", "warning", "error"):
            for call in getattr(LOGIN.logger, name).call_args_list:
                if call.args:
                    texts.append(str(call.args[0]))
        return texts

    def test_reads_message_field_from_json(self):
        self.assertEqual(LOGIN._describe_login_response('{"message":"密码错误"}'), "message=密码错误")

    def test_reads_error_field(self):
        self.assertIn("账号不存在", LOGIN._describe_login_response('{"error":"账号不存在"}'))

    def test_lists_field_names_without_values(self):
        summary = LOGIN._describe_login_response('{"token":"abcdef1234567890abcd","uid":9}')
        self.assertIn("token", summary)
        self.assertNotIn("abcdef1234567890abcd", summary)

    def test_reads_visible_text_from_html(self):
        self.assertIn("密码错误", LOGIN._describe_login_response("<html><body><p>密码错误</p></body></html>"))

    def test_masks_long_tokens_in_plain_text(self):
        summary = LOGIN._describe_login_response("failed token=abcdefghijklmnopqrstuvwxyz012345")
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz012345", summary)

    def test_empty_body_returns_empty(self):
        self.assertEqual(LOGIN._describe_login_response(""), "")

    def test_third_party_response_is_ignored(self):
        # 埋点脚本的响应先到，不能当成登录接口，也不能用它下结论。
        page, module, browser = DiagnosticLogTest.fake_page(
            self, response_body=json.dumps({"message": "tracking"}),
            response_url="https://www.google-analytics.com/g/collect")
        with patch.object(LOGIN, "LOGIN_RESPONSE_TIMEOUT", 0.3):
            cookie, ua, message = DiagnosticLogTest.run_login(self, page, module, browser, False, "登录中...")
        self.assertIsNone(cookie)
        self.assertNotIn("tracking", message)
        texts = self.logged_texts()
        self.assertFalse(any("登录接口响应" in item for item in texts))

    def test_captured_response_reason_is_reported(self):
        page, module, browser = DiagnosticLogTest.fake_page(self, response_body='{"message":"密码错误"}')
        cookie, ua, message = DiagnosticLogTest.run_login(self, page, module, browser, False, "登录中...")
        self.assertIsNone(cookie)
        self.assertIn("站点返回：message=密码错误", message)
        texts = self.logged_texts()
        self.assertTrue(any("登录接口响应" in item for item in texts))
        for item in texts:
            self.assertNotIn(self.PASSWORD, item)

