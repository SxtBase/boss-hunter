"""Boss 直聘反自动化对抗补丁 —— 在页面加载前注入, 抹掉 Playwright/headless 指纹。

Boss 前端会检测 navigator.webdriver / window.chrome / plugins / languages 等,
一旦判定为自动化就把页面刷成 about:blank 或弹极验。
"""

STEALTH_JS = r"""
// 1) 抹掉 navigator.webdriver
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });

// 2) 伪造 window.chrome
if (!window.chrome) { window.chrome = {}; }
window.chrome.runtime = window.chrome.runtime || {};
window.chrome.loadTimes = window.chrome.loadTimes || function(){};
window.chrome.csi = window.chrome.csi || function(){};

// 3) 伪造 plugins (headless 默认 0 个)
Object.defineProperty(navigator, 'plugins', {
  get: () => {
    const arr = [
      { name: 'PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
      { name: 'Chrome PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
      { name: 'Chromium PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
    ];
    arr.item = i => arr[i]; arr.namedItem = n => arr.find(x => x.name === n);
    return arr;
  }
});

// 4) 伪造 mimeTypes
Object.defineProperty(navigator, 'mimeTypes', { get: () => ({ length: 2, item: () => null, namedItem: () => null }) });

// 5) 语言
Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en'] });

// 6) hardwareConcurrency / deviceMemory 正常值
Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 });
Object.defineProperty(navigator, 'platform', { get: () => 'MacIntel' });
Object.defineProperty(navigator, 'vendor', { get: () => 'Google Inc.' });

// 7) permissions.query 的 notification 一致性
const origQuery = window.navigator.permissions && window.navigator.permissions.query;
if (origQuery) {
  window.navigator.permissions.query = (params) => (
    params && params.name === 'notifications'
      ? Promise.resolve({ state: Notification.permission })
      : origQuery.call(window.navigator.permissions, params)
  );
}

// 8) 去掉 CDP 痕迹
['__playwright', '__pw_manual', '__PW_inspect', 'cdc_adoQpoasnfa76pfcZLmcfl_Array'].forEach(k => {
  try { delete window[k]; } catch (e) {}
});

// 9) WebGL vendor/renderer 伪装成真实 Apple GPU
try {
  const getParam = WebGLRenderingContext.prototype.getParameter;
  WebGLRenderingContext.prototype.getParameter = function (p) {
    if (p === 37445) return 'Apple Inc.';
    if (p === 37446) return 'Apple M4 Max';
    return getParam.call(this, p);
  };
} catch (e) {}
"""


def apply(ctx):
    """给 Playwright BrowserContext 注入隐身脚本"""
    ctx.add_init_script(STEALTH_JS)
    return ctx


def new_stealth_context(pw, storage_state=None, headless=True, channel=None):
    """创建带隐身补丁的浏览器上下文, 返回 (browser, ctx)"""
    launch_kw = {
        "headless": headless,
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--disable-features=IsolateOrigins,site-per-process",
            "--no-default-browser-check",
            "--no-first-run",
            "--disable-dev-shm-usage",
        ],
        "ignore_default_args": ["--enable-automation"],
    }
    if channel:
        launch_kw["channel"] = channel
    browser = pw.chromium.launch(**launch_kw)
    ctx_kw = {
        "user_agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/138.0.0.0 Safari/537.36"),
        "viewport": {"width": 1440, "height": 900},
        "locale": "zh-CN",
        "timezone_id": "Asia/Shanghai",
        "device_scale_factor": 2,
        "is_mobile": False,
        "has_touch": False,
        "color_scheme": "light",
    }
    if storage_state:
        ctx_kw["storage_state"] = storage_state
    ctx = browser.new_context(**ctx_kw)
    apply(ctx)
    return browser, ctx
