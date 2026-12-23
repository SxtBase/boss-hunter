"""
投递 + 对话推进

apply_chat.py:
  - apply(job): 进入岗位页/对话,执行"直接沟通/打招呼"投递,保存对话记录
  - chat(job): 读取与招聘者对话,按状态机回复,推进到"约线下面试"
  - 对话状态机 stage: none -> applied -> chatting -> interview_proposed -> interview_confirmed

面试时间解析: 从招聘者消息里提取时间(如"周四下午3点"、"3月15日上午10点"),
结合 schedule 冲突检测,回复确认或改期。
"""
from __future__ import annotations
import json, re, os, time, random, datetime as dt
import boss_bot as bb
import schedule as sch

def human_delay(lo=1.0, hi=2.5):
    time.sleep(random.uniform(lo, hi))

# ---------- 投递 ----------
def cmd_apply(args):
    jobs = bb.load_jobs()
    if args.job_id:
        jobs = [j for j in jobs if j.get("id") == args.job_id]
    elif args.limit:
        jobs = [j for j in jobs if not j.get("applied")][:args.limit]
    else:
        jobs = [j for j in jobs if not j.get("applied")]
    if not jobs:
        bb.log("没有待投递岗位(或全部已投)。可先 search + jobs + resume。")
        return
    from playwright.sync_api import sync_playwright
    pw, browser, ctx = bb.new_browser(headless=not args.headed)
    page = ctx.new_page()
    try:
        for i, j in enumerate(jobs, 1):
            url = j.get("url")
            if not url:
                continue
            try:
                ok = do_apply(page, j)
                j["applied"] = ok
                j["chat_stage"] = "applied" if ok else j.get("chat_stage", "none")
                bb.upsert_job(j)
                bb.log(f"({i}/{len(jobs)}) 投递{'成功' if ok else '失败'}: {j.get('company')}-{j.get('title')}")
            except Exception as e:
                bb.log(f"({i}/{len(jobs)}) 投递异常 {j.get('title')}: {e}")
            human_delay(3, 6)
    finally:
        browser.close(); pw.stop()
    bb.log(f"投递批次完成: {len(jobs)} 个")

def do_apply(page, job):
    """在岗位详情页点击'立即沟通/直接沟通'。返回 True 表示已发起对话。"""
    page.goto(job["url"], timeout=40000, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    if not bb.is_logged_in(page):
        bb.log("  未登录,无法投递,跳过 (请跑 login)")
        return False
    # Boss 投递按钮常见选择器
    btns = [
        "button[data-attribute*='greet']", "button:has-text('立即沟通')",
        "button:has-text('直接沟通')", "button:has-text('打招呼')",
        ".send-greet", "a:has-text('立即沟通')", "button.resume-new-tip",
        "button:has-text('沟通')",
    ]
    clicked = False
    for sel in btns:
        try:
            b = page.query_selector(sel)
            if b and b.is_visible():
                b.click()
                clicked = True
                break
        except Exception:
            continue
    if not clicked:
        bb.log("  未找到投递按钮(页面结构可能变化或该岗位不可投递)")
        return False
    # 点击后可能出现: 1)直接发送打招呼  2)弹简历选择框(选简历后发送)  3)跳到对话页
    page.wait_for_timeout(2000)
    # 若有简历选择框,尝试选第一份并发送
    for sel in ["button:has-text('发送')", "button.send-btn", ".btn-primary:has-text('发送')"]:
        try:
            b = page.query_selector(sel)
            if b and b.is_visible():
                b.click()
                break
        except Exception:
            pass
    page.wait_for_timeout(2000)
    # 记录对话线索(对话链接/招聘者uid)
    try:
        info = page.content()
        m = re.search(r"/web/chat/geek/index\.htm\?encryption\w*[=:][\w-]+|uid=[\d]+", info)
        if m:
            job["chat_hint"] = m.group(0)
    except Exception:
        pass
    return True

# ---------- 对话推进 ----------
REPLY_TEMPLATES = {
    "greeting": "您好，我对贵司 {title} 很感兴趣，我过往在 {match} 方面有相关经验，期待进一步沟通～",
    "experience": "我 {years} 年 {field} 经验，主导过 {proj}，与贵司岗位需求契合，方便详聊吗？",
    "interview_yes": "好的，{time} 没问题，我准时到，辛苦您了！",
    "interview_reschedule": "不好意思，{time} 我已有安排，{alt} 方便吗？",
    "close": "好的，那我等您通知，期待加入贵团队！",
}

def cmd_chat(args):
    jobs = bb.load_jobs()
    todo = [j for j in jobs if j.get("applied") and not j.get("interview", {}).get("confirmed")]
    if args.job_id:
        todo = [j for j in todo if j.get("id") == args.job_id]
    if args.limit:
        todo = todo[:args.limit]
    if not todo:
        bb.log("没有需要跟进的对话。可先 apply。")
        return
    from playwright.sync_api import sync_playwright
    pw, browser, ctx = bb.new_browser(headless=not args.headed)
    page = ctx.new_page()
    try:
        # 先进消息中心
        page.goto("https://www.zhipin.com/web/chat/reply/index.html", timeout=40000,
                  wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        if not bb.is_logged_in(page):
            bb.log("未登录,无法读取对话,跳过 (请跑 login)")
            return
        # 读取左侧会话列表
        for i, j in enumerate(todo, 1):
            try:
                advance(page, j)
                bb.log(f"({i}/{len(todo)}) 对话已推进: {j.get('company')}-{j.get('title')} -> {j.get('chat_stage')}")
            except Exception as e:
                bb.log(f"({i}/{len(todo)}) 对话异常 {j.get('title')}: {e}")
            human_delay(3, 6)
    finally:
        browser.close(); pw.stop()
    # 收尾: 导出面试表
    export_interviews()

def advance(page, job):
    """读取与某招聘者对话,按 stage 回复,更新 interview 状态。"""
    # 通过 job 的公司/标题在会话列表里找到对应会话
    conv = _find_conversation(page, job)
    if not conv:
        bb.log(f"  未找到与 {job.get('company')} 的会话")
        return
    try:
        conv.click()
    except Exception:
        return
    page.wait_for_timeout(2000)
    msgs = _read_messages(page)
    if not msgs:
        return
    stage = job.get("chat_stage", "applied")
    prof = bb.load_profile()
    last_bot = msgs[-1]  # 最新一条(通常是对方发的)
    last_text = last_bot.get("text", "")

    # 状态机推进
    if stage in ("applied", "chatting") and _looks_like_invitation(last_text):
        t, d = parse_time(last_text)
        if t and d:
            c, w = sch.conflict_check(f"{t} {d}", 60)
            if c:
                reply = REPLY_TEMPLATES["interview_reschedule"].format(time=f"{t} {d}", alt=_suggest_alt(t, d))
            else:
                reply = REPLY_TEMPLATES["interview_yes"].format(time=f"{t} {d}")
            _send(page, reply)
            job["chat_stage"] = "interview_proposed"
            iv = {
                "id": f"iv-{job.get('id')}",
                "company": job.get("company"), "title": job.get("title"),
                "datetime": f"{t} {d}", "duration": 60,
                "status": "confirmed" if not c else "proposed",
                "location": job.get("location", "待确认"),
                "source_job_id": job.get("id"), "notes": last_text[:80],
            }
            sch.upsert(iv)
            job["interview"] = iv
        else:
            reply = REPLY_TEMPLATES["experience"].format(
                years=prof.get("basic", {}).get("years_experience", 5),
                field="产品", proj="多个 AI 产品从 0 到 1")
            _send(page, reply)
            job["chat_stage"] = "chatting"
    elif stage == "interview_proposed":
        if _looks_like_confirm(last_text):
            job["chat_stage"] = "interview_confirmed"
            if job.get("interview"):
                job["interview"]["status"] = "confirmed"
                sch.upsert(job["interview"])
        elif _looks_like_invitation(last_text):
            t, d = parse_time(last_text)
            if t and d:
                reply = REPLY_TEMPLATES["interview_yes"].format(time=f"{t} {d}")
                _send(page, reply)
                if job.get("interview"):
                    job["interview"].update(datetime=f"{t} {d}", status="confirmed")
                    sch.upsert(job["interview"])
    bb.upsert_job(job)

def _find_conversation(page, job):
    """在消息中心会话列表里匹配该 job 对应的会话(按公司/标题)。"""
    cands = page.query_selector_all(".con-cid, .chat-list-item, [class*=session]")
    kw = (job.get("company") or "") + " " + (job.get("title") or "")
    for c in cands:
        try:
            t = (c.inner_text() or "").lower()
            if (job.get("company","")[:4] in t) or ((job.get("title","")[:6]) in t):
                return c
        except Exception:
            continue
    return None

def _read_messages(page):
    msgs = []
    for sel in [".chat-list .message-item", ".message", "[class*=msg-item]"]:
        els = page.query_selector_all(sel)
        if els:
            for e in els:
                try:
                    cls = e.get_attribute("class") or ""
                    side = "bot" if "left" in cls or "boss" in cls else "me"
                    msgs.append({"side": side, "text": (e.inner_text() or "").strip()})
                except Exception:
                    pass
            break
    return msgs

def _send(page, text):
    try:
        box = page.query_selector(".chat-textarea, textarea, [contenteditable=true]")
        if not box: return
        box.click()
        box.fill("")
        box.type(text, delay=30)
        page.wait_for_timeout(300)
        page.keyboard.press("Enter")
        page.wait_for_timeout(1200)
    except Exception as e:
        bb.log(f"  发送失败: {e}")

def _looks_like_invitation(t):
    return bool(re.search(r"面试|约时间|什么时候方便|上午|下午|周[一二三四五六日]|\d+点|(\d{1,2})[:月日号]", t or ""))

def _looks_like_confirm(t):
    return bool(re.search(r"好的|收到|可以|没问题|OK|ok|准时|期待", t or ""))

def parse_time(text):
    """从文本里粗略解析 '周X' 或 'M月D日' + 上/下午N点 -> (date, time)"""
    if not text: return None, None
    today = dt.date.today()
    # 周X
    wk = re.search(r"周([一二三四五六日天])", text)
    weekday_map = {"一":0,"二":1,"三":2,"四":3,"五":4,"六":5,"日":6,"天":6}
    date = None
    if wk:
        target = weekday_map[wk.group(1)]
        delta = (target - today.weekday()) % 7
        if delta == 0: delta = 7  # 默认下一个该星期
        date = (today + dt.timedelta(days=delta)).isoformat()
    else:
        md = re.search(r"(\d{1,2})\s*[月/\-]\s*(\d{1,2})", text)
        if md:
            date = f"{today.year}-{int(md.group(1)):02d}-{int(md.group(2)):02d}"
    # 时间
    timepart = None
    ampm = "上午" if re.search(r"上午|早上|am", text, re.I) else ("下午" if re.search(r"下午|晚上|pm|晚", text, re.I) else None)
    hm = re.search(r"(\d{1,2})\s*[点:时:]\s*(\d{0,2})", text)
    if hm:
        h = int(hm.group(1))
        m = int(hm.group(2) or 0)
        if ampm == "下午" or ampm == "晚上":
            if h < 12: h += 12
        timepart = f"{h:02d}:{m:02d}"
    return date, timepart

def _suggest_alt(date, time):
    """冲突时给个替代时间(顺延一天)。"""
    try:
        d = dt.date.fromisoformat(date)
        nd = (d + dt.timedelta(days=1)).isoformat()
        return f"{nd} 同时段"
    except Exception:
        return "下周同一时间"

def export_interviews():
    md = sch.render_markdown()
    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "outputs", "面试排期表.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(md)
    bb.log(f"面试排期表已导出 -> {out}")
    return out
