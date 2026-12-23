"""极简 Chrome DevTools Protocol 客户端（裸 WebSocket，不依赖 Playwright）。

为什么不用 Playwright：Boss 直聘前端能检测到 Playwright 的 CDP 附着
（页面 JS 会主动 location -> about:blank）。直接用裸 WebSocket 发 CDP 命令，
浏览器侧看到的是一个"普通调试连接"，不会被识别，页面正常渲染。
"""
import json
import os
import time
import urllib.request
import websocket  # websocket-client

# WorkBuddy 沙箱会注入 http_proxy 并把 localhost 流量劫持到代理，导致到
# 127.0.0.1:9222 的 CDP 调用返回 502。本模块只连本机 CDP，必须绕过代理直连。
os.environ.setdefault("no_proxy", "127.0.0.1,localhost,0.0.0.0")
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost,0.0.0.0")


class CDPError(RuntimeError):
    pass


class Page:
    """一个页面(target)的 CDP 会话

    Chrome 偶尔会主动断开 devtools 的 WebSocket（Boss 页面尤其明显）。
    这里做透明重连：send() 发现连接已断就重连同一 target 再重发，
    调用方不用感知，也不会因为一次断连丢掉整个流程。
    """

    def __init__(self, ws_url, timeout=30, network=False):
        self.ws_url = ws_url
        self.timeout = timeout
        self.network = network
        self.events = []          # 收到的事件缓冲
        self.responses = []       # Network.responseReceived 记录
        self._pending = {}        # id -> result
        self._id = 0
        self._reconnects = 0
        self._open()

    def _open(self):
        self.ws = websocket.create_connection(self.ws_url, timeout=self.timeout,
                                              max_size=64 * 1024 * 1024,
                                              enable_multithread=True,
                                              suppress_origin=True)

    def _reconnect(self):
        """重连同一个 target，并重新打开需要的域"""
        try:
            self.ws.close()
        except Exception:
            pass
        self._pending.clear()
        self._open()
        self._reconnects += 1
        self._raw_send("Page.enable", {})
        if self.network:
            self._raw_send("Network.enable", {})

    def _raw_send(self, method, params):
        self._id += 1
        self.ws.send(json.dumps({"id": self._id, "method": method, "params": params or {}}))
        return self._id

    # ---------- 底层收发 ----------
    def _drain(self, deadline):
        """读一条消息; 事件入缓冲, 响应填 _pending。返回是否读到东西"""
        self.ws.settimeout(max(0.2, deadline - time.time()))
        try:
            raw = self.ws.recv()
        except Exception:
            return False
        if not raw:
            return False
        try:
            msg = json.loads(raw)
        except Exception:
            return True
        if "id" in msg:
            self._pending[msg["id"]] = msg
        else:
            self.events.append(msg)
            if msg.get("method") == "Network.responseReceived":
                p = msg.get("params", {})
                resp = p.get("response", {})
                self.responses.append({
                    "requestId": p.get("requestId"),
                    "url": resp.get("url"),
                    "status": resp.get("status"),
                    "mimeType": resp.get("mimeType"),
                })
        return True

    def send(self, method, params=None, wait=True):
        params = params or {}
        mid = None
        for attempt in range(3):
            if not getattr(self.ws, "connected", False):
                self._reconnect()
            try:
                mid = self._raw_send(method, params)
                break
            except Exception as e:
                if attempt >= 2:
                    raise CDPError(f"{method}: {str(e)[:80]}")
                self._reconnect()
                time.sleep(0.4)
        if not wait:
            return None
        deadline = time.time() + self.timeout
        retried = 0
        while time.time() < deadline:
            if mid in self._pending:
                msg = self._pending.pop(mid)
                if "error" in msg:
                    raise CDPError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            if not getattr(self.ws, "connected", True):
                # 断在半路：重连后重发
                if retried >= 2:
                    raise CDPError(f"{method}: connection lost")
                retried += 1
                self._reconnect()
                mid = self._raw_send(method, params)
                deadline = time.time() + self.timeout
                continue
            self._drain(deadline)
        raise CDPError(f"{method}: timeout")

    # ---------- 网络事件 ----------
    def clear_network(self):
        self.events.clear()
        self.responses.clear()

    def wait_response(self, url_part, timeout=25):
        """等待 URL 含 url_part 的响应, 返回 requestId"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            for r in self.responses:
                if url_part in (r.get("url") or ""):
                    return r["requestId"]
            self._drain(deadline)
        return None

    def get_body(self, request_id):
        """取响应体文本"""
        r = self.send("Network.getResponseBody", {"requestId": request_id})
        body = r.get("body") or ""
        if r.get("base64Encoded"):
            import base64
            body = base64.b64decode(body).decode("utf-8", "replace")
        return body

    def get_json(self, request_id):
        try:
            return json.loads(self.get_body(request_id))
        except Exception:
            return None

    # ---------- 常用封装 ----------
    def evaluate(self, expr, await_promise=False, retries=2):
        """页面主线程繁忙时 Runtime.evaluate 会超时，这里自动重试几次"""
        last = None
        for attempt in range(retries + 1):
            try:
                r = self.send("Runtime.evaluate", {
                    "expression": expr,
                    "returnByValue": True,
                    "awaitPromise": await_promise,
                    "userGesture": True,
                })
                res = r.get("result", {})
                if r.get("exceptionDetails"):
                    raise CDPError("JS 异常: " + json.dumps(
                        r["exceptionDetails"], ensure_ascii=False)[:300])
                return res.get("value")
            except CDPError as e:
                last = e
                if "timeout" not in str(e) or attempt >= retries:
                    raise
                time.sleep(1.5)
        raise last

    def navigate(self, url, wait=True):
        self.send("Page.navigate", {"url": url})
        if wait:
            self.wait_ready()

    def wait_ready(self, timeout=30):
        """等 document.readyState === 'complete'"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                st = self.evaluate("document.readyState")
                if st == "complete":
                    return True
            except CDPError:
                pass
            time.sleep(0.5)
        return False

    def url(self):
        try:
            return self.evaluate("location.href")
        except CDPError:
            return None

    def body_text(self):
        try:
            return (self.evaluate("document.body ? document.body.innerText : ''") or "").strip()
        except CDPError:
            return ""

    def html(self):
        try:
            return self.evaluate("document.documentElement.outerHTML") or ""
        except CDPError:
            return ""

    def screenshot(self, path):
        import base64
        r = self.send("Page.captureScreenshot", {"format": "png"})
        data = r.get("data")
        if data:
            with open(path, "wb") as f:
                f.write(base64.b64decode(data))
            return True
        return False

    # ---------- 鼠标/键盘 ----------
    def click_xy(self, x, y):
        for t in ("mousePressed", "mouseReleased"):
            self.send("Input.dispatchMouseEvent", {
                "type": t, "x": x, "y": y, "button": "left",
                "clickCount": 1, "buttons": 1 if t == "mousePressed" else 0,
            })
            time.sleep(0.05)

    def click_selector(self, selector):
        box = self.evaluate(f"""(() => {{
            const e = document.querySelector({json.dumps(selector)});
            if (!e) return null;
            const r = e.getBoundingClientRect();
            return {{x: r.x + r.width/2, y: r.y + r.height/2, w: r.width, h: r.height}};
        }})()""")
        if not box or box.get("w", 0) < 1:
            return False
        self.click_xy(box["x"], box["y"])
        return True

    def type_text(self, text):
        self.send("Input.insertText", {"text": text})

    def press_enter(self):
        for t in ("keyDown", "keyUp"):
            self.send("Input.dispatchKeyEvent", {
                "type": t, "key": "Enter", "code": "Enter",
                "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
                "text": "\r" if t == "keyDown" else "",
            })

    def scroll(self, dy, x=600, y=500):
        self.send("Input.dispatchMouseEvent", {
            "type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": dy,
        })

    # ---------- 浏览器级 ----------
    def cookies(self):
        try:
            r = self.send("Network.getCookies", {"urls": ["https://www.zhipin.com"]})
            return r.get("cookies", [])
        except CDPError:
            return []

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def list_targets(port=9222):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=10) as r:
        return json.load(r)


def find_page(port=9222, url_part="zhipin"):
    for t in list_targets(port):
        if t.get("type") == "page" and url_part in (t.get("url") or ""):
            return t
    return None


def _browser_ws(port=9222):
    """连到 browser 级 WebSocket（/json/version 的 webSocketDebuggerUrl）"""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=8) as r:
        v = json.load(r)
    return websocket.create_connection(v["webSocketDebuggerUrl"], timeout=20,
                                       enable_multithread=True, suppress_origin=True)


def _ws_create_target(url, port=9222, timeout=20, _tries=3):
    """用 WebSocket Target.createTarget 开新标签（稳定，避免 HTTP /json/new 500）。

    Chrome 同一浏览器实例连续开新标签偶发 "Failed to open a new tab"
    （read_state 关页后立即再开时有竞态），这里做几次重试。
    """
    last_err = None
    for attempt in range(_tries):
        try:
            tid = _ws_create_target_once(url, port, timeout)
            return _ws_fill_target(tid, url, port, timeout)
        except Exception as e:
            last_err = e
            time.sleep(1.0)
    raise last_err if last_err else CDPError("createTarget failed")


def _ws_create_target_once(url, port, timeout):
    ws = _browser_ws(port)
    try:
        ws.send(json.dumps({"id": 1, "method": "Target.createTarget",
                            "params": {"url": url}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1:
                err = msg.get("error")
                if err:
                    raise CDPError("createTarget error: " + str(err)[:200])
                tid = (msg.get("result") or {}).get("targetId")
                if not tid:
                    raise CDPError("createTarget no targetId")
                return tid
        raise CDPError("createTarget timeout")
    finally:
        try:
            ws.close()
        except Exception:
            pass


def _ws_fill_target(tid, url, port, timeout):
    """轮询 /json/list 补全 target 信息（含 webSocketDebuggerUrl）"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as r:
                for t in json.load(r):
                    if t.get("id") == tid:
                        return t
        except Exception:
            pass
        time.sleep(0.3)
    return {"id": tid, "type": "page", "url": url, "webSocketDebuggerUrl": ""}


def open_page(url, port=9222):
    """通过 CDP 开新标签（不经过 Playwright，避免被检测）。

    优先用 WebSocket Target.createTarget（连续调用稳定）；若失败回退 HTTP /json/new。
    """
    try:
        t = _ws_create_target(url, port)
        # 补全 webSocketDebuggerUrl：新 target 可能未上报，直接由 attach 用 id 定位
        return t
    except Exception:
        pass
    import urllib.parse
    q = urllib.parse.quote(url, safe="")
    req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{q}", method="PUT")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def attach(target, timeout=30, network=True):
    """连上某个 target 的页面会话。

    network=True 时才开 Network 域（录制 API 响应）；只做 DOM 读取时传 False，
    避免大量网络事件拖慢消息循环。
    """
    pg = Page(target["webSocketDebuggerUrl"], timeout=timeout, network=network)
    pg.send("Page.enable")
    if network:
        pg.send("Network.enable")
    return pg
