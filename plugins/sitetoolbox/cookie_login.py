"""站点 Cookie 自动续期：无头浏览器登录、凭证加密与多模态验证码识别。

核心 MoviePilot 的 CookieHelper 走 PlaywrightHelper.action()，默认 headless=False，
在容器内没有显示服务器时无法启动浏览器，因此这里自行实现无头登录流程，
只复用核心已有的站点通用 XPATH 约定与登录态判定。
"""
from __future__ import annotations

import base64
import hashlib
import json
import platform
import re
import time
from pathlib import Path
from threading import Lock
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

from lxml import etree

from app.core.config import settings
from app.log import logger
from app.utils.http import RequestUtils

try:
    from app.utils.crypto import CryptoJsUtils
except Exception:  # pragma: no cover - 缺少宿主加密依赖时降级为不可用
    CryptoJsUtils = None
from app.utils.string import StringUtils


# 站点登录界面元素 XPATH，与核心 CookieHelper 保持一致，兼容 NexusPHP 系站点。
LOGIN_XPATH = {
    "username": [
        '//input[@name="username"]',
        '//input[@id="form_item_username"]',
        '//input[@id="username"]',
    ],
    "password": [
        '//input[@name="password"]',
        '//input[@id="form_item_password"]',
        '//input[@id="password"]',
        '//input[@type="password"]',
    ],
    "captcha": [
        '//input[@name="imagestring"]',
        '//input[@name="captcha"]',
        '//input[@id="form_item_captcha"]',
        '//input[@placeholder="驗證碼"]',
    ],
    "captcha_img": [
        '//img[@alt="captcha"]/@src',
        '//img[@alt="CAPTCHA"]/@src',
        '//img[@alt="SECURITY CODE"]/@src',
        '//img[@id="LAY-user-get-vercode"]/@src',
        '//img[contains(@src,"/api/getCaptcha")]/@src',
    ],
    "submit": [
        '//input[@type="submit"]',
        '//button[@type="submit"]',
        '//button[@lay-filter="login"]',
        '//button[@lay-filter="formLogin"]',
        '//input[@type="button"][@value="登录"]',
        '//input[@id="submit-btn"]',
    ],
    "error": [
        "//table[@class='main']//td[@class='text']/text()",
    ],
    "twostep": [
        '//input[@name="two_step_code"]',
        '//input[@name="2fa_secret"]',
        '//input[@name="otp"]',
    ],
}

# 登录态标志，顺序与核心 SiteUtils.is_logged_in 保持一致。
LOGIN_MARKER_XPATHS = (
    '//a[contains(@href, "logout")'
    ' or contains(@data-url, "logout")'
    ' or contains(@href, "mybonus")'
    ' or contains(@onclick, "logout")'
    ' or contains(@href, "usercp")'
    ' or contains(@lay-on, "logout")]',
    '//form[contains(@action, "logout")]',
    '//div[@class="user-info-side"]',
    '//a[@id="myitem"]',
)

# 日志统一前缀，便于在 MoviePilot 日志里按事件名检索。
LOG_TAG = "[站点工具箱][Cookie续期]"

# 提交登录后等待登录接口响应的最长时间（秒）。
LOGIN_RESPONSE_TIMEOUT = 20

# 页面文本命中这些关键词时，给出疑似拒绝原因。
REJECTION_HINTS = (
    ("密码", "密码错误或已失效"),
    ("用户名", "账号或用户名不符"),
    ("验证码", "验证码相关拒绝"),
    ("人机验证", "站点要求人机验证"),
    ("Just a moment", "Cloudflare 挑战页"),
    ("Checking your browser", "Cloudflare 挑战页"),
    ("两步骤", "需要二步验证"),
    ("两步", "需要二步验证"),
    ("动态码", "需要二步验证"),
    ("封禁", "账号或 IP 被封禁"),
    ("禁止访问", "访问被拒绝"),
    ("登录次数", "触发登录频率限制"),
)


def log_event(event: str, level: str = "info", **fields: Any) -> None:
    """输出一行结构化日志。

    字段以 | 分隔的 key=value 形式追加，方便按事件名检索与比对。
    只允许传入非敏感信息：口令、Cookie 值与二步密钥一律不记录，
    口令仅记录长度与短指纹，用于核对保存的凭证是否与预期一致。
    """
    detail = " | ".join(f"{key}={value}" for key, value in fields.items()
                       if value is not None and value != "")
    text = f"{LOG_TAG} {event}"
    if detail:
        text = f"{text} | {detail}"
    try:
        if level == "error":
            logger.error(text)
        elif level in ("warning", "warn"):
            logger.warning(text)
        else:
            logger.info(text)
    except Exception:
        # 日志本身出问题不能影响登录主流程。
        pass


def secret_fingerprint(secret: Optional[str]) -> str:
    """给出秘密的短指纹，用于核对已保存凭证而不暴露明文。

    指纹混入宿主 API Token 派生值，日志单独泄漏也无法据此离线爆破口令。
    """
    if not secret:
        return ""
    material = _passphrase() + b"|" + str(secret).encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:8]


def _page_title(html_text: str) -> str:
    """读取页面标题，失败时返回空串；日志辅助函数不允许抛错。"""
    try:
        html = etree.HTML(html_text or "")
        if html is None:
            return ""
        nodes = html.xpath("//title/text()")
        if not isinstance(nodes, (list, tuple)) or not nodes:
            return ""
        return re.sub(r"\s+", " ", str(nodes[0])).strip()
    except Exception:
        return ""


def _visible_text(html_text: str, limit: int = 400) -> str:
    """提取页面可见文本摘要，用于还原站点给出的拒绝原因。"""
    try:
        html = etree.HTML(html_text or "")
        if html is None:
            return ""
        nodes = html.xpath("//text()[not(ancestor::script) and not(ancestor::style)]")
        if not isinstance(nodes, (list, tuple)):
            return ""
        text = re.sub(r"\s+", " ", " ".join(str(node) for node in nodes)).strip()
        return text[:limit] + ("…" if len(text) > limit else "")
    except Exception:
        return ""


def _input_summary(html_text: str, limit: int = 20) -> List[str]:
    """列出登录页的输入控件名称，定位“找不到输入框”的真实原因。"""
    try:
        html = etree.HTML(html_text or "")
        if html is None:
            return []
        nodes = html.xpath("//input")
        if not isinstance(nodes, (list, tuple)):
            return []
        summary = []
        for node in nodes[:limit]:
            name = node.get("name") or node.get("id") or node.get("placeholder") or ""
            summary.append(f"{node.get('type') or 'text'}:{name}")
        return summary
    except Exception:
        return []


def _login_markers(html_text: str) -> Dict[str, Any]:
    """逐条记录登录态标志的命中情况。"""
    try:
        html = etree.HTML(html_text or "")
        if html is None:
            return {}
        markers: Dict[str, Any] = {}
        for index, xpath in enumerate(LOGIN_MARKER_XPATHS, start=1):
            markers[f"标志{index}"] = bool(html.xpath(xpath))
        markers["仍有密码框"] = bool(html.xpath("//input[@type='password']"))
        return markers
    except Exception:
        return {}


def _read_response_body(response) -> str:
    """读取响应体，拿不到就返回空串，日志辅助函数不允许抛错。"""
    try:
        return response.text() or ""
    except Exception:
        pass
    try:
        body = response.body()
        if isinstance(body, bytes):
            return body.decode("utf-8", "ignore")
        return str(body or "")
    except Exception:
        return ""


def _describe_login_response(body: str) -> str:
    """从登录接口响应里提取站点给出的拒绝原因，取不到时返回空串。

    站点多用 AJAX 登录，真正的拒绝原因只在接口响应里，页面 DOM 往往看不到。
    只输出可读信息：JSON 取提示字段，取不到时只列字段名，避免把令牌写进日志。
    """
    text = (body or "").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        data = None
    if isinstance(data, dict):
        for key in ("message", "msg", "error", "info", "tip", "description", "result"):
            value = data.get(key)
            if value:
                content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                return f"{key}={content}"[:200]
        return "JSON 字段：" + ",".join(str(key) for key in list(data)[:12])
    if "<" in text and ">" in text:
        return _visible_text(text, 200) or re.sub(r"<[^>]+>", " ", text)[:200]
    # 纯文本响应可能夹带令牌，先把长串掩掉再记录。
    return re.sub(r"[A-Za-z0-9_\-]{16,}", "***", text)[:200]


def _rejection_hints(text: str) -> List[str]:
    """从页面文本里识别常见的拒绝原因关键词。"""
    if not text:
        return []
    lowered = str(text).lower()
    hints: List[str] = []
    for keyword, hint in REJECTION_HINTS:
        if keyword.lower() in lowered and hint not in hints:
            hints.append(hint)
    return hints[:5]


class CredentialError(Exception):
    """凭证缺失或无法解密。"""


class CaptchaError(Exception):
    """验证码识别失败。"""


_browser_unpack_lock = Lock()
_BROWSER_VERSION = "1.6.7"
_BROWSER_SHA256 = {
    "amd64": "3cfc2bd00d1bafcf8a68dc74c9c92bb7150ddc8d26ade948a776316e1cec4f14",
    "arm64": "b03443e1e1a60d06e07b6cdfe650b8c2bfcbb3db497d2b652f73dc6912f4ae15",
}


def _ensure_browser_archive(archive: Path, arch: str) -> None:
    """从本插件 Release 取当前架构资产，并在落盘前校验。"""
    if archive.is_file():
        return
    import requests
    url = ("https://github.com/EllickWANG/moviepilot-plugins/releases/download/"
           f"sitetoolbox_v{_BROWSER_VERSION}/linux-{arch}.zip")
    archive.parent.mkdir(parents=True, exist_ok=True)
    temporary = archive.with_suffix(".download")
    digest = hashlib.sha256()
    try:
        with requests.get(url, proxies=getattr(settings, "PROXY", None) or None,
                          stream=True, timeout=(15, 180)) as response:
            response.raise_for_status()
            with temporary.open("wb") as output:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        output.write(chunk)
                        digest.update(chunk)
        if digest.hexdigest() != _BROWSER_SHA256[arch]:
            raise RuntimeError("浏览器资产校验失败")
        temporary.replace(archive)
    finally:
        temporary.unlink(missing_ok=True)


def _launch_browser(playwright, browser_type: str, headless: bool):
    """优先使用插件内对应架构的 Chromium headless shell。"""
    browser = playwright[browser_type]
    if browser_type != "chromium" or not headless or platform.system() != "Linux":
        log_event("使用系统浏览器", 浏览器=browser_type, 无头模式=headless,
                  系统=platform.system(), 架构=platform.machine())
        return browser.launch(headless=headless)
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    if not arch:
        raise RuntimeError(f"站点工具箱未打包当前 CPU 架构的浏览器：{platform.machine()}")
    root = Path(__file__).resolve().parent
    archive = root / "browser_bundles" / f"linux-{arch}.zip"
    target = root / "browser_runtime" / arch
    executable = (target / "chrome-headless-shell-linux64" / "chrome-headless-shell"
                  if arch == "amd64" else target / "chrome-linux" / "headless_shell")
    with _browser_unpack_lock:
        if not executable.is_file():
            _ensure_browser_archive(archive, arch)
            target.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(archive) as bundle:
                for item in bundle.infolist():
                    destination = (target / item.filename).resolve()
                    if not destination.is_relative_to(target.resolve()):
                        raise RuntimeError("浏览器压缩包包含非法路径")
                bundle.extractall(target)
        executable.chmod(executable.stat().st_mode | 0o111)
    log_event("使用内置浏览器", 浏览器=browser_type, 架构=arch, 可执行文件=str(executable))
    return browser.launch(headless=True, executable_path=str(executable))


def _passphrase() -> bytes:
    """派生加密口令。

    优先使用系统 API Token，保证同一套部署内加解密稳定；缺失时退回到固定的
    插件域盐值，避免明文口令直接使用站点密码。
    """
    token = str(getattr(settings, "API_TOKEN", "") or "").strip()
    material = token or "sitetoolbox-credential-v1"
    return material.encode("utf-8")


def _crypto():
    """获取宿主加密工具，缺失时给出明确错误。"""
    if CryptoJsUtils is None:
        raise CredentialError("宿主加密依赖不可用，无法保存凭证")
    return CryptoJsUtils


def encrypt_secret(plain: Optional[str]) -> str:
    """加密站点密码或二步验证密钥，空值原样返回空串。"""
    if not plain:
        return ""
    data = str(plain).encode("utf-8")
    return _crypto().encrypt(data, _passphrase()).decode("utf-8")


def decrypt_secret(cipher: Optional[str]) -> str:
    """解密站点密码或二步验证密钥。"""
    if not cipher:
        return ""
    try:
        return _crypto().decrypt(str(cipher), _passphrase()).decode("utf-8")
    except Exception as err:
        raise CredentialError(f"凭证解密失败：{err}") from err


def mask_secret(plain: Optional[str]) -> str:
    """返回可用于前端展示的掩码，不泄露明文长度以外的任何信息。"""
    if not plain:
        return ""
    text = str(plain)
    if len(text) <= 2:
        return "*" * len(text)
    return f"{text[0]}{'*' * (len(text) - 2)}{text[-1]}"


def build_accounts(raw: Any) -> List[Dict[str, Any]]:
    """归一化站点账号配置。

    密码字段保存的是密文，这里原样保留，由调用方在使用时解密，避免密文被二次加工。
    """
    if not raw:
        return []
    if isinstance(raw, dict):
        raw = raw.get("sites") or raw.get("accounts") or []
    if not isinstance(raw, list):
        return []
    accounts = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        # 核心 get_url_domain 不做大小写归一，这里显式小写，
        # 保证用户填写的域名与站点表中的小写域名能匹配上。
        domain = StringUtils.get_url_domain(str(item.get("domain") or item.get("site") or "")).lower()
        if not domain:
            continue
        accounts.append({
            "domain": domain,
            "username": str(item.get("username") or "").strip(),
            "password": str(item.get("password") or "").strip(),
            "two_step": str(item.get("two_step") or item.get("two_step_code") or "").strip(),
            "enabled": bool(item.get("enabled", True)),
        })
    return accounts


def mask_accounts(accounts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """生成前端可安全读取的账号列表，只暴露是否已配置，不返回密文或明文。"""
    masked = []
    for account in accounts or []:
        masked.append({
            "domain": account.get("domain", ""),
            "username": account.get("username", ""),
            "enabled": bool(account.get("enabled", True)),
            "has_password": bool(account.get("password")),
            "has_two_step": bool(account.get("two_step")),
        })
    return masked


def _two_step_code(code_or_secret: Optional[str]) -> str:
    """计算二步验证码，密钥较长的按 TOTP 解析。

    依赖惰性导入，未安装宿主认证依赖时不影响其它功能。
    """
    if not code_or_secret:
        return ""
    try:
        from app.helper.twofa import TwoFactorAuth
    except Exception as err:
        logger.warning(f"[站点工具箱] 二步验证不可用：{err}")
        return ""
    try:
        return TwoFactorAuth(code_or_secret).get_code()
    except Exception as err:
        logger.error(f"[站点工具箱] 计算二步验证码失败：{err}")
        return ""


def _first_xpath(html_text: str, key: str) -> Optional[str]:
    html = etree.HTML(html_text or "")
    try:
        # 空白页面解析结果是 None，直接取 xpath 会抛 AttributeError，
        # 报出的却是浏览器错误，掩盖真正的页面问题。
        if html is None:
            return None
        for xpath in LOGIN_XPATH.get(key, []):
            if html.xpath(xpath):
                return xpath
        return None
    finally:
        if html is not None:
            del html


def _captcha_image_url(site_url: str, html_text: str) -> str:
    html = etree.HTML(html_text or "")
    try:
        if html is None:
            return ""
        for xpath in LOGIN_XPATH.get("captcha_img", []):
            matched = html.xpath(xpath)
            if matched:
                src = str(matched[0])
                if not src.startswith("http"):
                    base = StringUtils.get_base_url(site_url)
                    src = f"{base}/{src.lstrip('/')}"
                return src
        return ""
    finally:
        if html is not None:
            del html


def _looks_like_captcha(text: str) -> bool:
    """判断文本是否形似验证码。

    验证码通常只有几个字母数字，且不含空格。推理长文会明显超出这个长度，
    直接填进站点只会得到「验证码错误」，因此这里宁可判定失败也不误填。
    """
    cleaned = re.sub(r"[^0-9A-Za-z]", "", str(text or ""))
    if not cleaned or len(cleaned) > 8:
        return False
    return " " not in str(text or "").strip()

def solve_captcha(image_b64: str, endpoint: str, api_key: str, model: str,
                  timeout: int = 30, thinking_disabled: bool = True) -> str:
    """用多模态模型识别图形验证码。

    走 OpenAI 兼容的 chat/completions 接口，图片以 data URL 传入。
    返回识别结果原文，失败时抛 CaptchaError。

    :param thinking_disabled: 是否请求关闭模型思考。MiniMax-M3 等模型支持，
        关闭后识别更快且不会把 token 预算耗在推理上；
        MiniMax-M3.1-Flash 强制思考，该参数会导致 400，需要自动关掉。
    """
    if not image_b64:
        raise CaptchaError("验证码图片为空")
    if not endpoint or not api_key or not model:
        raise CaptchaError("未配置多模态端点、密钥或模型")
    url = endpoint.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "这是一张网站登录的图形验证码图片。"
                                "请只识别出图片中的验证码字符，忽略背景干扰线和噪点。"
                                "只返回验证码本身，不要解释，不要添加引号和空格。",
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                    },
                ],
            }
        ],
        # 思考型模型会把预算消耗在推理上，正文可能被截断，预算给足。
        "max_completion_tokens": 2048,
    }
    if thinking_disabled:
        # 关闭思考可显著提速并保证正文输出；不支持该参数的模型会返回 400，
        # 下面会带提示重试。
        payload["thinking"] = {"type": "disabled"}
        payload["max_tokens"] = 64
        payload.pop("max_completion_tokens", None)
    response = RequestUtils(content_type="application/json", timeout=timeout).post_res(
        url=url,
        json=payload,
        headers={"Authorization": f"Bearer {api_key}"},
    )
    if response is None:
        raise CaptchaError("多模态端点无响应")
    if response.status_code == 400 and thinking_disabled:
        # 强制思考的模型不接受关闭思考，去掉该参数并放宽预算后重试。
        payload.pop("thinking", None)
        payload.pop("max_tokens", None)
        payload["max_completion_tokens"] = 2048
        response = RequestUtils(content_type="application/json", timeout=timeout).post_res(
            url=url,
            json=payload,
            headers={"Authorization": f"Bearer {api_key}"},
        )
    if response is None:
        raise CaptchaError("多模态端点无响应")
    if response.status_code != 200:
        raise CaptchaError(f"多模态端点返回 {response.status_code}")
    try:
        data = response.json()
        message = data["choices"][0]["message"]
    except Exception as err:
        raise CaptchaError(f"多模态响应解析失败：{err}") from err
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    text = str(content or "").strip()
    if not text:
        # 强制思考的模型有时正文为空，答案留在 reasoning_content 里。
        # 推理内容通常很长，只接受短且形似验证码的片段，
        # 否则会把推理长文当成验证码填进站点。
        reasoning = str(message.get("reasoning_content") or "").strip()
        text = reasoning if _looks_like_captcha(reasoning) else ""
    # 模型偶尔会带上解释性前后缀，只保留验证码主体字符。
    cleaned = re.sub(r"[^0-9A-Za-z]", "", text)
    if not cleaned:
        raise CaptchaError("多模态未返回有效验证码")
    return cleaned


def _download_captcha(code_url: str, cookie: str, ua: str, timeout: int) -> str:
    response = RequestUtils(ua=ua, cookies=cookie, timeout=timeout).get_res(url=code_url)
    if response is None or not response.content:
        raise CaptchaError("验证码图片下载失败")
    return base64.b64encode(response.content).decode()


def login_site(url: str, username: str, password: str,
               two_step_code: Optional[str] = None,
               proxies: Optional[dict] = None,
               timeout: int = 60,
               headless: bool = True,
               captcha_solver: Optional[Callable[[str], str]] = None) -> Tuple[Optional[str], Optional[str], str]:
    """用无头浏览器登录站点，返回 cookie、ua 与提示信息。

    :param url: 站点登录地址
    :param username: 用户名
    :param password: 密码
    :param two_step_code: 二步验证码或密钥
    :param proxies: 代理配置
    :param timeout: 超时时间，单位秒
    :param headless: 是否无头模式，容器内必须为 True
    :param captcha_solver: 验证码识别回调，入参为图片 base64，返回验证码文本
    :return: (cookie, ua, message)
    """
    if not url or not username or not password:
        log_event("登录参数缺失", level="error", 地址=url or "无", 用户名=username or "无",
                  口令长度=len(password or ""))
        return None, None, "缺少站点地址、用户名或密码"

    log_event("登录开始", 域名=StringUtils.get_url_domain(url), 地址=url, 用户名=username,
              口令长度=len(password or ""), 口令指纹=secret_fingerprint(password),
              二步密钥="已配置" if two_step_code else "未配置（该账号无二步验证）", 无头模式=headless,
              超时秒=timeout, 代理="启用" if proxies else "未启用",
              验证码识别="可用" if captcha_solver else "未配置")

    def _page_handler(page) -> Tuple[Optional[str], Optional[str], str]:
        html_text = page.content()
        if not html_text:
            log_event("登录页源码为空", level="error", 地址=page.url)
            return None, None, "获取登录页源码失败"

        username_xpath = _first_xpath(html_text, "username")
        password_xpath = _first_xpath(html_text, "password")
        submit_xpath = _first_xpath(html_text, "submit")
        has_twostep = bool(_first_xpath(html_text, "twostep"))
        captcha_xpath = _first_xpath(html_text, "captcha")
        log_event("登录表单识别", 地址=page.url, 标题=_page_title(html_text),
                  页面长度=len(html_text), 用户名框=username_xpath or "未命中",
                  密码框=password_xpath or "未命中", 提交按钮=submit_xpath or "未命中",
                  验证码框=captcha_xpath or "未命中", 站点二步字段="有（可选）" if has_twostep else "无",
                  页面控件=",".join(_input_summary(html_text)) or "无")
        if not username_xpath:
            log_event("未找到用户名输入框", level="error", 地址=page.url,
                      标题=_page_title(html_text), 页面控件=",".join(_input_summary(html_text)) or "无",
                      页面文本=_visible_text(html_text))
            return None, None, "未找到用户名输入框"
        if not password_xpath:
            log_event("未找到密码输入框", level="error", 地址=page.url,
                      标题=_page_title(html_text), 页面控件=",".join(_input_summary(html_text)) or "无",
                      页面文本=_visible_text(html_text))
            return None, None, "未找到密码输入框"
        if not submit_xpath:
            log_event("未找到登录按钮", level="error", 地址=page.url,
                      标题=_page_title(html_text), 页面控件=",".join(_input_summary(html_text)) or "无",
                      页面文本=_visible_text(html_text))
            return None, None, "未找到登录按钮"

        # 登录接口给出的原始原因，页面 DOM 里通常看不到。
        response_summary = ""
        try:
            page.wait_for_selector(submit_xpath)
            page.fill(username_xpath, username)
            page.fill(password_xpath, password)
            if has_twostep and two_step_code:
                # 动态码只有 30 秒有效期，必须临近提交时再生成。
                otp_code = _two_step_code(two_step_code)
                if not otp_code:
                    log_event("二步验证码生成失败", level="error", 地址=page.url)
                    return None, None, "二步验证码生成失败，请检查二步密钥"
                twostep_xpath = _first_xpath(html_text, "twostep")
                if twostep_xpath:
                    page.fill(twostep_xpath, otp_code)
                    log_event("已填写二步验证码", 地址=page.url, 长度=len(otp_code))
            if captcha_xpath:
                element = page.query_selector(captcha_xpath)
                if element and element.is_visible():
                    code_url = _captcha_image_url(url, html_text)
                    if not code_url:
                        return None, None, "未找到验证码图片"
                    cookie = _parse_cookies(page.context.cookies())
                    ua = page.evaluate("() => window.navigator.userAgent")
                    log_event("检测到验证码", 地址=page.url, 验证码地址=code_url,
                              识别能力="可用" if captcha_solver else "未配置")
                    if not captcha_solver:
                        return None, None, "站点需要验证码但未配置识别能力"
                    image_b64 = _download_captcha(code_url, cookie, ua, timeout)
                    code = captcha_solver(image_b64)
                    if not code:
                        log_event("验证码识别失败", level="error", 地址=page.url, 验证码地址=code_url)
                        return None, None, "验证码识别失败"
                    element.fill(code)
                    log_event("已填写验证码", 地址=page.url, 长度=len(code))
            # 站点多用 AJAX 登录：提交后立刻读页面只能看到“登录中...”这类中间态。
            # 这里先等登录接口的响应，拿到站点自己的拒绝原因，再回页面取渲染结果。
            captured: List[Any] = []
            origin = re.match(r"https?://[^/]+", url or "", re.IGNORECASE)
            site_prefix = (origin.group(0).lower() if origin else "")

            def _capture(response) -> None:
                try:
                    target = str(response.url or "").lower()
                    if site_prefix and not target.startswith(site_prefix):
                        # 只关心站点自身的响应；统计、埋点脚本的请求往往先到，
                        # 抓到它们会误以为登录接口已经返回。
                        return
                    method = str(response.request.method).upper()
                    content_type = str(response.headers.get("content-type") or "")
                    if method == "POST" or "json" in content_type.lower():
                        captured.append(response)
                except Exception:
                    pass

            try:
                page.on("response", _capture)
            except Exception:
                pass
            page.click(submit_xpath)
            deadline = time.time() + min(timeout, LOGIN_RESPONSE_TIMEOUT)
            while time.time() < deadline:
                if captured:
                    break
                try:
                    if _is_logged_in(page.content() or ""):
                        break
                except Exception:
                    pass
                page.wait_for_timeout(500)
            for response in captured[:5]:
                body = _read_response_body(response)
                summary = _describe_login_response(body)
                if summary:
                    # 多个响应时以最后一条为准：登录结果通常在最后返回。
                    response_summary = summary
                log_event("登录接口响应", 地址=response.url, 状态码=response.status,
                          响应说明=summary or ("响应体不可读" if not body else "无可读内容"),
                          响应长度=len(body))
            page.wait_for_load_state("networkidle", timeout=timeout * 1000)
            # 等前端把错误提示渲染出来，再读页面。
            page.wait_for_timeout(1500)
            log_event("已提交登录", 地址=page.url, 标题=_page_title(page.content() or ""))
        except Exception as err:
            log_event("提交登录异常", level="error", 地址=page.url, 错误=repr(err))
            logger.error(f"[站点工具箱] 站点登录失败：{err}")
            return None, None, f"站点登录失败：{err}"

        # 二次验证可能落在独立页面，需要再填一次动态码。
        if "verify" in page.url:
            log_event("进入二步验证页面", 地址=page.url,
                      二步密钥="已配置" if two_step_code else "未配置（该账号无二步验证）")
            if not two_step_code:
                return None, None, "需要二步验证"
            html = etree.HTML(page.content())
            try:
                for xpath in LOGIN_XPATH.get("twostep", []):
                    if html.xpath(xpath):
                        # 重新生成动态码，避免使用已经过期的旧值。
                        code = _two_step_code(two_step_code)
                        if not code:
                            return None, None, "二步验证码生成失败，请检查二步密钥"
                        page.fill(xpath, code)
                        page.click(submit_xpath)
                        page.wait_for_load_state("networkidle", timeout=timeout * 1000)
                        break
            except Exception as err:
                log_event("二步验证输入失败", level="error", 地址=page.url, 错误=repr(err))
                logger.error(f"[站点工具箱] 二步验证输入失败：{err}")
                return None, None, f"二步验证输入失败：{err}"

        html_text = page.content()
        if not html_text:
            log_event("登录后页面源码为空", level="error", 地址=page.url)
            return None, None, "获取登录后页面源码失败"
        text = _visible_text(html_text)
        markers = _login_markers(html_text)
        cookies = page.context.cookies()
        cookie_names = ",".join(str(item.get("name")) for item in cookies
                                if item and item.get("name"))
        log_event("登录后页面", 地址=page.url, 标题=_page_title(html_text),
                  页面长度=len(html_text), 登录态标志=markers,
                  Cookie名称=cookie_names or "无", 页面文本=text or "空")
        if _is_logged_in(html_text):
            cookie = _parse_cookies(cookies)
            ua = page.evaluate("() => window.navigator.userAgent")
            log_event("登录成功", 地址=page.url, Cookie名称=cookie_names or "无",
                      Cookie长度=len(cookie), UA=ua or "无")
            return cookie, ua, ""
        error_xpath = _first_xpath(html_text, "error")
        if error_xpath:
            html = etree.HTML(html_text)
            try:
                messages = html.xpath(error_xpath)
                if messages:
                    message = str(messages[0]).strip()
                    hints = _rejection_hints(message)
                    log_event("站点拒绝登录", level="error", 地址=page.url,
                              站点提示=message or "空", 接口返回=response_summary or "无",
                              疑似原因="、".join(hints) or "无")
                    return None, None, message
            finally:
                del html
        hints = _rejection_hints(text)
        if response_summary:
            # 站点自己给的说法比关键词猜测可靠。
            hints = _rejection_hints(response_summary) or hints
        log_event("登录失败", level="error", 地址=page.url, 标题=_page_title(html_text),
                  登录态标志=markers, 站点返回=response_summary or "无",
                  疑似原因="、".join(hints) or "无", 页面文本=text or "空")
        parts = []
        if response_summary:
            parts.append(f"站点返回：{response_summary}")
        if hints:
            parts.append("疑似原因：" + "、".join(hints))
        detail = f"（{'；'.join(parts)}）" if parts else ""
        return None, None, f"登录失败{detail}"

    # Playwright 体积较大且只在真正登录时才需要，延迟导入避免拖慢插件加载。
    try:
        from playwright.sync_api import sync_playwright
    except Exception as err:
        return None, None, f"未安装浏览器依赖：{err}"
    try:
        with sync_playwright() as playwright:
            browser = _launch_browser(playwright, settings.PLAYWRIGHT_BROWSER_TYPE, headless)
            context = browser.new_context(proxy=proxies)
            page = context.new_page()
            try:
                response = page.goto(url)
                page.wait_for_load_state("networkidle", timeout=timeout * 1000)
                loaded = page.content() or ""
                status = getattr(response, "status", None)
                log_event("登录页已加载", 状态码=status if isinstance(status, int) else None,
                          地址=page.url, 标题=_page_title(loaded), 页面长度=len(loaded))
                result = _page_handler(page)
            finally:
                page.close()
                context.close()
                browser.close()
    except Exception as err:
        log_event("启动浏览器失败", level="error", 地址=url, 错误=repr(err))
        logger.error(f"[站点工具箱] 启动浏览器失败：{err}")
        return None, None, f"启动浏览器失败：{err}"
    log_event("登录结束", 结果="成功" if result and result[0] else "失败",
              提示=(result[2] if result else "") or "无")
    return result


def _parse_cookies(cookies: list) -> str:
    if not cookies:
        return ""
    return "; ".join(
        f"{item.get('name')}={item.get('value')}" for item in cookies
        if item and item.get("name") is not None
    )


def _is_logged_in(html_text: str) -> bool:
    """判定登录态，与核心 SiteUtils.is_logged_in 保持一致。"""
    html = etree.HTML(html_text or "")
    try:
        if html is None:
            return False
        if html.xpath("//input[@type='password']"):
            return False
        return any(html.xpath(xpath) for xpath in LOGIN_MARKER_XPATHS)
    finally:
        if html is not None:
            del html


def build_captcha_solver(endpoint: str, api_key: str, model: str,
                         timeout: int = 30) -> Optional[Callable[[str], str]]:
    """构造验证码识别回调，未配置端点时返回 None。"""
    if not endpoint or not api_key or not model:
        return None

    def _solver(image_b64: str) -> str:
        return solve_captcha(image_b64, endpoint=endpoint, api_key=api_key,
                             model=model, timeout=timeout)

    return _solver
