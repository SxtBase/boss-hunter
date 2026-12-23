#!/usr/bin/env python3
"""
登录待命脚本:
  1. 有头浏览器打开 Boss 登录页, 自动点验证按钮
  2. 每 5 秒探测一次岗位列表页(触发 Boss 回调), 检测登录
  3. 检测到登录 -> 保存 state, 截图, 退出
  4. 超时 5 分钟退出
"""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boss_bot as bb

def main():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, args=["--start-maximized"])
        ctx = browser.new_context(
            user_agent=bb.UA, viewport={"width":1440,"height":900}, locale="zh-CN")
        page = ctx.new_page()
        try:
            page.goto("https://www.zhipin.com/", timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            if bb.is_logged_in(page):
                bb.save_state(ctx)
                bb.log("已登录,直接保存,退出")
                return
            # 安全验证页 -> 点验证按钮
            if "verify.html" in page.url or "安全验证" in (page.content() or ""):
                for vsel in ["text=点击按钮进行验证", "button:has-text('验证')",
                             ".verify-btn", "[class*=verify-btn]"]:
                    try:
                        vb = page.query_selector(vsel)
                        if vb and vb.is_visible():
                            vb.click(); bb.log("已点验证按钮,请完成滑块/点选"); page.wait_for_timeout(2000); break
                    except: pass
                for sel in [".header-login a","a:has-text('登录')","button:has-text('登录')",
                             "a:has-text('扫码登录')",".btn-login"]:
                    try:
                        b = page.query_selector(sel)
                        if b and b.is_visible():
                            b.click(); bb.log("已点登录按钮"); break
                    except: pass
            # 等二维码
            for _ in range(10):
                if page.query_selector("canvas, img[src*=qr], [class*=qr-code]"): break
                time.sleep(1)
            page.wait_for_timeout(1500)
            bb.log("登录窗口就绪。>>> 请完成验证+扫码登录, 脚本每5秒自动检测 <<<")
            probe = bb.search_url("AI 产品经理", "北京")
            for i in range(60):  # 5分钟
                time.sleep(5)
                try:
                    page.goto(probe, timeout=25000, wait_until="domcontentloaded")
                    page.wait_for_timeout(2000)
                    if bb.is_logged_in(page):
                        bb.log("检测到登录成功!")
                        bb.save_state(ctx)
                        page.screenshot(path=os.path.join(bb.DATA, "_after_login.png"))
                        bb.log("截图+state已保存, 退出")
                        return
                except Exception as e:
                    pass
                if i % 12 == 0:
                    bb.log(f"  等待中... {i*5}s")
            bb.log("5分钟超时, 未检测到登录")
        finally:
            browser.close()
            pw.stop()

if __name__ == "__main__":
    main()
