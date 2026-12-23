#!/usr/bin/env python3
"""Boss 直聘自动寻职主流程（CDP 版）。

流程：
  1. 多关键词搜索北京 AI 产品/项目岗
  2. 标题粗筛 + JD 精筛（关键词加权打分）
  3. 逐个抓 JD → 按 JD 定制简历（存 outputs/resumes/）
  4. 自动投递（点"立即沟通"）
  5. 读会话，识别 HR 的时间提议 → 写入面试排期表（自动检测冲突）
  6. 输出投递记录 + 面试排期表

用法：
  python3 run_flow.py                 # 默认：搜4个词，投6个
  python3 run_flow.py --apply 3       # 只投3个
  python3 run_flow.py --dry-run       # 只看匹配不投递
  python3 run_flow.py --chats         # 只读会话+刷新排期表
"""
import argparse
import json
import os
import re
import socket
import time
from datetime import datetime

import boss_cdp as B

# ---------------- 单例保护 ----------------
# Windows 下重复后台启动过多个投递实例，它们并发抢同一个 Chrome/CDP、
# 互相关闭标签页并反复重启浏览器，导致投递全部失败。用本地端口锁
# 保证同一时刻只有一个 run_flow 实例运行；socket 全局持有到进程退出。
_SINGLETON_SOCK = None


def acquire_singleton(port=9233):
    global _SINGLETON_SOCK
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
        _SINGLETON_SOCK = s
        return True
    except OSError:
        s.close()
        return False
import profile_loader as PL
import resume
import resume_deliver as RD
import schedule
from filters import block_reason, is_blocked_company

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")      # 共享缓存（JD 池）
# 个人产出走 PROF.out_dir()，不要用固定的 outputs/

DEFAULT_KEYWORDS = ["AI产品经理", "AI项目经理", "大模型产品经理", "智能体产品经理"]

# 当前人员：main() 里根据 --profile / BOSS_PROFILE 初始化
PROF = None


def prof():
    """拿当前 profile，没初始化就惰性加载"""
    global PROF
    if PROF is None:
        PROF = PL.load()
        B.set_profile(PROF)
    return PROF

# 岗位标题筛选用词由 profile 提供（profiles/<slug>/profile.json → job.title_good / title_bad），
# 这里只留一套「任何产品类岗位都说得过去」的兜底
TITLE_GOOD = ["AI", "人工智能", "大模型", "智能体", "Agent", "LLM", "AIGC", "算法产品", "产品经理", "项目经理"]
TITLE_BAD = ["销售", "实习", "兼职", "客服", "运营专员", "主播", "猎头", "招聘专员"]


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


# ---------------- 打分 ----------------
def pre_score(job):
    """只看标题/薪资/规模的粗排。

    注意：进入本函数的岗位已通过 profile 的 title_good/title_bad 筛选，
    因此给一个通用的基础分。原实现只给 AI/产品经理岗加分，导致电子、
    通信、技术支持等非 AI 方向岗位基础分为 0、被 <20 门槛一刀切掉。
    """
    s = 25.0  # 已过标题正/负向筛选，给通用基础分（适配任意求职方向）
    t = (job.get("title") or "").lower()
    if "ai" in t or "人工智能" in t or "大模型" in t or "智能体" in t:
        s += 15
    if "产品经理" in t:
        s += 10
    if "项目经理" in t:
        s += 8
    if any(b in t for b in TITLE_BAD):
        s -= 100
    # 薪资
    sal = job.get("salary") or ""
    m = re.match(r"(\d+)-(\d+)K", sal)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo >= 20:
            s += 10
        if lo >= 30:
            s += 5
    elif "元/天" in sal:
        s -= 30          # 日结/兼职类
    # 公司规模（太小或外包扣分）—— 应届生对小公司容错更高，扣 5 即可
    scale = job.get("scale") or ""
    if "0-20" in scale:
        s -= 5
    if job.get("boss_online"):
        s += 5           # 在线 HR 回复快
    return s


def jd_score(job, cand):
    """按 JD 关键词与画像的重合度打分（0~100）"""
    kws = resume.extract_keywords(job.get("jd_desc") or "")
    if not kws:
        return 0.0
    prof_text = json.dumps(cand, ensure_ascii=False)
    hit, total = 0, 0
    for kw, weight in kws.items():
        total += weight
        if kw.lower() in prof_text.lower():
            hit += weight
    base = (hit / total * 100) if total else 0
    return round(base, 1)


# ---------------- 投递 ----------------
def greeting_for(job, prof):
    """生成一句自然、贴 JD 的打招呼语

    思路：一句自我介绍 + 一个带数字的硬成果（和 JD 方向对上）+ 一句低门槛邀约。
    模板和成果池都在 profile.json 的 greeting 段，这里不含任何个人硬编码。
    """
    g = prof.greeting or {}
    jd = ((job.get("jd_desc") or "") + " " + " ".join(job.get("tags") or [])
          + " " + (job.get("title") or "")).lower()

    # 按 JD 命中数挑最贴的那条成果
    hooks = g.get("hooks") or []
    hook, best = "", 0
    for h in hooks:
        keys = [k for k in (h.get("keys") or []) if k]
        score = sum(1 for k in keys if k.lower() in jd)
        if score > best:
            best, hook = score, h.get("text", "")
    if not hook and hooks:
        hook = hooks[0].get("text", "")

    title = (job.get("title") or "").strip()
    tmpl = g.get("template") or (
        "您好，我是{name}，{years}年+{domain}经验。做过{hook}。"
        "看贵司「{title}」的职责和我经历挺对口，方便聊 10 分钟吗？")
    text = tmpl.format(
        name=prof.name,
        years=g.get("years", 5),
        domain=g.get("domain", "产品"),
        cert=g.get("cert", ""),
        # {intro} 用于「专科 X + 本科 Y」这类多专业背景（见 direction_presets.json）
        intro=g.get("intro") or f"{g.get('years', 5)}年+{g.get('domain', '产品')}经验",
        hook=hook,
        title=title or "这个岗位",
    )
    # 没配 cert 时模板里会留下「持 。」这类残句（有 cert 就原样保留「持 PMP」）
    if not (g.get("cert") or "").strip():
        for bad in ("，持 。", "持 。", "持。", "，持", "持 "):
            text = text.replace(bad, "，")
        text = text.replace("，，", "，").replace("，。", "。")
    return text[: int(g.get("max_len") or 150)]


# ---------------- 会话 → 面试 ----------------
TIME_PATTERNS = [
    # 10月24日 14:00 / 10/24 14:00 / 明天下午3点
    (r"(\d{1,2})月(\d{1,2})[日号]?\s*(\d{1,2})[:：](\d{2})", "md_hm"),
    (r"(\d{1,2})[/-](\d{1,2})\s+(\d{1,2})[:：](\d{2})", "md_hm"),
    (r"(今天|明天|后天)\s*(上午|下午|晚上)?\s*(\d{1,2})[:：点](\d{2})?", "rel_hm"),
    (r"(\d{1,2})月(\d{1,2})[日号]", "md"),
]
INTERVIEW_HINTS = ["面试", "面聊", "线下面", "到面", "约个时间", "方便过来", "面谈", "复试", "初试", "沟通一下"]
# HR 常把时间夹在一句"明天下午3点方便吗"里，不一定出现"面试"二字
SOFT_HINTS = ["方便", "可以吗", "行吗", "怎么样", "过来", "到公司", "来公司", "见个面", "聊聊"]


def parse_interview_time(text, now=None):
    """从文本里解析面试时间，返回 'YYYY-MM-DD HH:MM' 或 None"""
    now = now or datetime.now()
    hard = any(h in text for h in INTERVIEW_HINTS)
    soft = any(h in text for h in SOFT_HINTS)
    if not hard and not soft:
        return None
    for pat, kind in TIME_PATTERNS:
        m = re.search(pat, text)
        if not m:
            continue
        try:
            if kind == "md_hm":
                mo, d, h, mi = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
                y = now.year if mo >= now.month else now.year + 1
                return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}"
            if kind == "rel_hm":
                rel = {"今天": 0, "明天": 1, "后天": 2}[m.group(1)]
                hh = int(m.group(3))
                mm = int(m.group(4) or 0)
                if m.group(2) == "下午" and hh < 12:
                    hh += 12
                if m.group(2) == "晚上" and hh < 12:
                    hh += 12
                from datetime import timedelta
                d = now + timedelta(days=rel)
                return f"{d.year:04d}-{d.month:02d}-{d.day:02d} {hh:02d}:{mm:02d}"
        except Exception:
            continue
    return None


def sync_interviews():
    """读所有会话，把 HR 提到的时间写进面试排期表。WebSocket 断连时自动重连。"""
    pg, _ = B.open_and_attach(B.CHAT_URL, network=False, settle=6)
    found = []

    def _reconnect():
        try:
            pg.close()
        except Exception:
            pass
        B.close_all_pages()
        time.sleep(2)
        new_pg, _ = B.open_and_attach(B.CHAT_URL, network=False, settle=8)
        return new_pg

    try:
        convs = B.list_conversations(pg) or []
        log(f"会话数: {len(convs)}")
        for c in convs:
            try:
                peer = B.open_conversation(c["idx"], pg)
            except Exception as e:
                if "socket" in str(e).lower() or "closed" in str(e).lower():
                    log(f"  [重连] WebSocket 断了，重新打开页面 ...")
                    pg = _reconnect()
                    time.sleep(2)
                    try:
                        peer = B.open_conversation(c["idx"], pg)
                    except Exception:
                        continue
                else:
                    continue
            if not peer:
                continue
            try:
                chat = B.read_current_chat(pg)
            except Exception as e:
                if "socket" in str(e).lower() or "closed" in str(e).lower():
                    log(f"  [重连] 读消息时 WebSocket 断了，重新打开 ...")
                    pg = _reconnect()
                    time.sleep(2)
                    try:
                        B.open_conversation(c["idx"], pg)
                        time.sleep(1)
                        chat = B.read_current_chat(pg)
                    except Exception:
                        continue
                else:
                    continue
            msgs = chat.get("messages") or []
            hr_texts = [m["text"] for m in msgs if not m["mine"]]
            # 过滤 Boss 系统卡片（PK情况/竞争力分析等），只留真人文本
            real = []
            for t in hr_texts:
                if any(k in t for k in ("竞争者PK", "查看详细分析", "优秀竞争者", "投递，你超过")):
                    continue
                real.append(t)
            joined = "\n".join(real)
            dt = parse_interview_time(joined)
            mm = re.search(r"\d{1,2}:\d{2}\s*(.+?)(HR|招聘|人事|Recruiter|经理|负责人|部门)", peer or "")
            company = mm.group(1).strip() if mm else ""
            if not company:
                company = re.sub(r"^\d{1,2}:\d{2}\s*", "", peer or "").split("[")[0].strip()
            found.append({
                "peer": peer,
                "company": company or peer,
                "messages": msgs,
                "interview_time": dt,
                "hr_said": joined[:500],
                "replied": bool(real),
            })
            if dt:
                log(f"  ★ {company or peer} 提到时间: {dt}")
                schedule.upsert({
                    "id": f"iv-{abs(hash(company or peer)) % 100000}",
                    "company": company or peer,
                    "title": "AI 产品经理",
                    "datetime": dt,
                    "duration": 60,
                    "status": "proposed",
                    "location": "待确认",
                    "notes": (joined[:80].replace("\n", " ") if joined else ""),
                })
            elif real:
                log(f"  ✉ {company or peer}: HR 已回复 → {real[0][:50]}")
            else:
                log(f"  - {company or peer}: 仅系统卡片，等 HR 回复")
    finally:
        try:
            pg.close()
        except Exception:
            pass
        B.close_all_pages()
    save_json(prof().pdata("chats.json"), found)
    return found


# ---------------- 自动回复 ----------------
ASK_TIME = ["面试", "面聊", "到面", "线下面", "约个时间", "什么时候", "方便过来", "面谈", "沟通一下", "来公司", "到公司", "见个面"]
ASK_RESUME = ["简历", "作品", "案例", "发一份", "发我"]
ASK_EXP = ["经历", "做过什么", "介绍一下", "背景", "经验"]
ASK_SALARY = ["薪资", "期望", "待遇", "多少钱", "package"]
ASK_PHONE = ["电话", "微信", "手机号", "联系方式", "通话", "语音", "加个"]
ASK_STATUS = ["看机会", "在职", "离职", "到岗", "入职时间", "多久能到", "跳槽", "离职状态"]
ASK_LOCATION = ["地址", "哪里", "在哪", "地铁", "位置", "办公地点", "公司在", "公司在哪", "园区"]
REJECT = ["不合适", "不太合适", "不匹配", "不太匹配", "暂不考虑", "抱歉", "遗憾",
          "已经招到", "招满了", "不符合", "暂时不需要", "已招满"]
HOLD = ["已收到", "评估", "内部看", "稍后回复", "简历收到", "合适会联系"]
GENERIC_HINTS = ["你好", "您好", "在吗", "hi", "hello", "请问", "?", "？", "方便"]


def _fmt_dt(dt):
    """'2026-10-24 15:00' -> '10月24日 15:00'"""
    try:
        d, hm = dt.split(" ")
        _, m, dd = d.split("-")
        return f"{int(m)}月{int(dd)}日 {hm}"
    except Exception:
        return dt


def _fmt_slots(slots, n=2):
    """从可约窗口里挑 n 个，拼成一句自然的话"""
    picks = []
    for d in slots:
        raw = d["date"]                     # 2026-10-26(周一)
        date_part, _, wd = raw.partition("(")
        _, m, dd = date_part.split("-")
        wd = wd.rstrip(")")
        for t in d["slots"][:1]:
            picks.append(f"{int(m)}月{int(dd)}日（{wd}）{t}")
        if len(picks) >= n:
            break
    return "、".join(picks[:n])


def _reply_ctx(prof):
    """把 profile 里的话术素材整理成占位符字典，缺什么给通用兜底

    兜底一律用 profile 的 highlights / greeting，**不写死任何个人数字**，
    所以换人之后即使 reply 段没配也能生成合理的话。
    """
    r = prof.reply or {}
    g = prof.greeting or {}
    years = g.get("years") or 5
    domain = g.get("domain") or "产品"
    highlights = [h for h in (prof.data.get("highlights") or []) if h]
    bullets = r.get("intro_bullets") or highlights[:3]
    return {
        "name": prof.name,
        "phone": r.get("phone") or prof.basic.get("phone") or "",
        "city": prof.city_label,
        "salary": r.get("salary") or "面议",
        "notice": r.get("notice_period") or "一个月内可到岗",
        "intro": r.get("intro_short") or f"{years} 年+ {domain} 经验",
        "bullets": bullets,
        "slot_hint": r.get("available_slots_hint") or "",
    }


def _bullets_text(bullets, limit=3):
    marks = "①②③④⑤"
    items = [b for b in (bullets or []) if b][:limit]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return "；".join(f"{marks[i]}{b}" for i, b in enumerate(items))


def compose_reply(hr_text, job_hint, prof):
    """根据 HR 的话生成回复。返回 (text, action)；text 为 None 表示本轮不回复"""
    ctx = _reply_ctx(prof)
    city = ctx["city"]
    t = hr_text or ""
    dt = parse_interview_time(t)

    # 1) 已经明确给了时间 —— 先查冲突
    if dt:
        conflicts, warns = schedule.conflict_check(dt, 60)
        if conflicts or warns:
            alt = _fmt_slots(schedule.available_slots(7), 2)
            other = (conflicts or warns)[0].get("company", "另一个面试")
            return (f"不好意思，{_fmt_dt(dt)} 那个时段我已经有安排（{other}），"
                    f"方便改到 {alt} 吗？这两个时间我都可以。", "reschedule")
        return (f"好的，{_fmt_dt(dt)} 我可以，准时到。麻烦发下详细地址和联系人，谢谢！", "confirm")

    # 2) 明确不合适 —— 体面收尾，别纠缠
    if any(k in t for k in REJECT):
        return ((prof.reply or {}).get("reject_reply")
                or "好的，谢谢您的回复！如果后续有更匹配的岗位，随时欢迎联系。", "reject")

    # 3) 说"已收到/在评估" —— 不追问，保持干净
    if any(k in t for k in HOLD):
        return None, "hold"

    # 4) 问地址 / 位置（顺带把可约时间递过去）
    if any(k in t for k in ASK_LOCATION):
        alt = _fmt_slots(schedule.available_slots(7), 2)
        return (f"我在{city}，通勤不限区域。{alt} 我都可以过去，您看哪个时间合适？"
                f"把地址发我，我按时间到。", "location")

    # 5) 约时间
    if any(k in t for k in ASK_TIME):
        alt = _fmt_slots(schedule.available_slots(7), 2)
        return (f"可以的，我这边 {alt} 都方便，您看哪个合适？"
                f"（我目前就在{city}，线下面试随时可安排）", "propose")

    # 6) 要简历
    if any(k in t for k in ASK_RESUME):
        pitch = (prof.reply or {}).get("resume_pitch")
        if not pitch:
            body = _bullets_text(ctx["bullets"])
            pitch = ("简历已在线更新，也可以直接发您 PDF 版。"
                     f"核心是{ctx['intro']}" + (f"：{body}。" if body else "。")
                     + "方便的话我发您详细版？")
        return pitch, "resume"

    # 7) 问经历
    if any(k in t for k in ASK_EXP):
        intro = (prof.reply or {}).get("experience_pitch")
        if not intro:
            body = _bullets_text(ctx["bullets"])
            intro = (f"简单说：{ctx['intro']}。" + (f"{body}。" if body else "")
                     + (f"持 {prof.greeting.get('cert')}。" if prof.greeting.get("cert") else ""))
        return intro, "intro"

    # 8) 问薪资 —— 不自动回复，留给自己聊
    if any(k in t for k in ASK_SALARY):
        return None, "salary"

    # 9) 要联系方式 / 想电话
    if any(k in t for k in ASK_PHONE):
        hint = f"{ctx['slot_hint']}都方便接电话。" if ctx["slot_hint"] else "工作日都方便接电话。"
        return (f"可以的，我手机/微信同号 {ctx['phone']}，{hint}"
                f"您方便的话也可以直接约线下面聊，我在{city}。", "phone")

    # 10) 问在职状态 / 到岗时间
    if any(k in t for k in ASK_STATUS):
        return (f"目前{ctx['notice']}。如果双方合适，时间上我可以配合。", "status")

    # 11) 泛泛的一句招呼/提问 —— 用最短的自我介绍把话头递回给 HR
    if any(k in t for k in GENERIC_HINTS) and len(t) <= 60:
        generic = (prof.reply or {}).get("generic_pitch")
        if not generic:
            generic = (f"您好，我是{ctx['name']}，{ctx['intro']}，"
                       f"做过{_bullets_text(ctx['bullets'], 2) or '多个 0→1 项目'}。"
                       "看岗位方向和我的经历比较对口，方便约 10 分钟电话或线下面聊吗？")
        return generic, "generic"

    return None, "none"


def auto_reply(dry_run=False, max_replies=5):
    """对 HR 已回复的会话自动回一条（每会话本轮最多 1 条）

    顺序：先看有没有"要附件简历"的请求（有就点同意）→ 再按 HR 的话回文本。
    WebSocket 断连时自动重开页面继续。
    """
    P = prof()
    # network=True 才能看到 exchange/testAccept 的响应码
    pg, _ = B.open_and_attach(B.CHAT_URL, network=True, settle=6)
    done = []

    def _reconnect():
        """关旧页面开新页面，返回新 pg"""
        try:
            pg.close()
        except Exception:
            pass
        B.close_all_pages()
        time.sleep(2)
        new_pg, _ = B.open_and_attach(B.CHAT_URL, network=True, settle=8)
        return new_pg

    try:
        convs = B.list_conversations(pg) or []
        log(f"待检查会话: {len(convs)}")
        for c in convs:
            if len(done) >= max_replies:
                break
            # open_conversation 可能因 WebSocket 断连而失败 —— 重连后继续
            try:
                peer = B.open_conversation(c["idx"], pg)
            except Exception as e:
                if "socket" in str(e).lower() or "closed" in str(e).lower():
                    log(f"  [重连] WebSocket 断了，重新打开页面 ...")
                    pg = _reconnect()
                    time.sleep(2)
                    try:
                        peer = B.open_conversation(c["idx"], pg)
                    except Exception:
                        continue
                else:
                    continue
            if not peer:
                continue
            time.sleep(1.0)

            # 先处理"HR 主动要附件简历"—— 这条必须第一时间点同意，否则 HR 拿不到简历
            try:
                rr = B.accept_resume_request(pg)
            except Exception:
                rr = {"found": False, "ok": False}
            if rr.get("found"):
                log(f"  {'📎' if rr.get('ok') else '⚠️'} {peer[:24]} 请求附件简历 → "
                    f"{'已同意' if rr.get('ok') else '处理失败'}（code={rr.get('code')}）")
                if rr.get("ok"):
                    done.append({"peer": peer, "action": "resume-accept",
                                 "text": rr.get("note", ""), "sent": True})
                    time.sleep(3)

            try:
                chat = B.read_current_chat(pg)
            except Exception as e:
                if "socket" in str(e).lower() or "closed" in str(e).lower():
                    log(f"  [重连] 读消息时 WebSocket 断了，重新打开 ...")
                    pg = _reconnect()
                    time.sleep(2)
                    try:
                        B.open_conversation(c["idx"], pg)
                        time.sleep(1)
                        chat = B.read_current_chat(pg)
                    except Exception:
                        continue
                else:
                    continue
            msgs = chat.get("messages") or []
            if not msgs:
                continue
            # 最后一条是我发的 → 不用回
            if msgs[-1]["mine"]:
                continue
            # 取最后一条真人 HR 消息（跳过系统卡片）
            hr_text = ""
            for m in reversed(msgs):
                if m["mine"]:
                    continue
                if any(k in m["text"] for k in ("竞争者PK", "查看详细分析", "优秀竞争者")):
                    continue
                hr_text = m["text"]
                break
            if not hr_text:
                continue
            text, action = compose_reply(hr_text, None, P)
            if not text:
                log(f"  - {peer[:30]}: 无可自动回复内容")
                continue
            if dry_run:
                log(f"  [dry] {peer[:24]} → {text[:60]}")
                done.append({"peer": peer, "action": action, "text": text, "sent": False})
                continue
            r = B.send_message(text, pg)
            ok = bool(r.get("ok"))
            log(f"  {'✉' if ok else '❌'} {peer[:24]} [{action}] → {text[:50]}")
            if not ok:
                log(f"     发送失败: {r.get('err')} typed={r.get('typed','')[:30]}")
            done.append({"peer": peer, "action": action, "text": text, "sent": ok})
            time.sleep(4)
    finally:
        try:
            pg.close()
        except Exception:
            pass
        B.close_all_pages()
    save_json(prof().pdata("replies.json"), done)
    return done


def scan_resume_requests(auto=True):
    """扫一遍所有会话，把「HR 要附件简历」的请求全部处理掉（默认点同意）"""
    pg, _ = B.open_and_attach(B.CHAT_URL, network=True, settle=6)
    found = []
    try:
        convs = B.list_conversations(pg) or []
        log(f"扫描 {len(convs)} 个会话的简历请求 ...")
        for c in convs:
            peer = B.open_conversation(c["idx"], pg)
            if not peer:
                continue
            time.sleep(0.9)
            if auto:
                r = B.accept_resume_request(pg)
                if r.get("found"):
                    log(f"  {'📎' if r.get('ok') else '⚠️'} {peer[:24]} → "
                        f"{'已同意' if r.get('ok') else '失败'}"
                        f"{'（之前已处理）' if r.get('already') else ''}")
                    found.append({"peer": peer, **r})
            else:
                info = pg.evaluate(B.RESUME_REQ_JS) or {}
                if info.get("found"):
                    state = "待处理" if info.get("btn") else "已处理过"
                    log(f"  · {peer[:24]} 简历请求：{state}")
                    found.append({"peer": peer, **info})
    finally:
        pg.close()
        B.close_all_pages()
    log(f"简历请求：{len(found)} 个")
    return found


# ---------------- 输出 ----------------
def render_report(applied, skipped, chats, hist=None):
    os.makedirs(PROF.out_dir(), exist_ok=True)
    ok_now = [a for a in applied if a.get("ok")]
    all_ok = [a for a in (hist if hist is not None else applied) if a.get("ok")]
    lines = ["# Boss 直聘投递记录", ""]
    lines.append(f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　|　目标：AI 产品经理 / 项目经理 · 北京")
    lines.append("")
    lines.append(f"**累计投递 {len(all_ok)} 个**（本轮 {len(ok_now)} 个），"
                 f"本轮失败 {len([a for a in applied if not a.get('ok')])} 个，"
                 f"候选池还剩 {len(skipped)} 个未投。")
    lines.append("")
    lines.append("## 已投递（累计）")
    lines.append("")
    lines.append("| # | 公司 | 岗位 | 薪资 | 地点 | 匹配分 | 时间 |")
    lines.append("|---|------|------|------|------|--------|------|")
    for i, a in enumerate(all_ok, 1):
        j = a["job"]
        at = (a.get("at") or "")[5:16].replace("T", " ")
        lines.append(f"| {i} | {j.get('company','')} | {j.get('title','')} | {j.get('salary','')} | "
                     f"{(j.get('district') or '')+(j.get('business') or '')} | {a.get('score','')} | {at} |")
    fails = [x for x in applied if not x.get("ok")]
    if fails:
        lines.append("")
        lines.append("## 本轮投递失败")
        lines.append("")
        for a in fails:
            j = a["job"]
            lines.append(f"- {j.get('company','')} · {j.get('title','')} —— {a.get('info','')}")
    greet = [a for a in applied if a.get("greeting")]
    if greet:
        lines.append("")
        lines.append("## 本轮定制打招呼语")
        lines.append("")
        for a in greet:
            j = a["job"]
            flag = "✉ 已发" if a.get("greeting_ok") else "❌ 未发"
            lines.append(f"- **{j.get('company','')}** · {j.get('title','')} —— {flag}")
            lines.append(f"  > {a.get('greeting','')}")
    lines.append("")
    lines.append("## 未投递候选（按匹配分排序）")
    lines.append("")
    lines.append("| 公司 | 岗位 | 薪资 | 匹配分 | 原因 |")
    lines.append("|------|------|------|--------|------|")
    for s in skipped[:25]:
        j = s["job"]
        lines.append(f"| {j.get('company','')} | {j.get('title','')} | {j.get('salary','')} | {s.get('score','')} | {s.get('reason','')} |")
    if chats:
        lines.append("")
        lines.append("## 招聘者对话")
        lines.append("")
        for c in chats:
            lines.append(f"### {c.get('company') or c.get('peer')}")
            if c.get("interview_time"):
                lines.append(f"- **约面时间**：{c['interview_time']}")
            for m in (c.get("messages") or [])[-6:]:
                who = "我" if m["mine"] else "HR"
                lines.append(f"- {who}：{m['text'][:160]}")
            lines.append("")
    path = os.path.join(PROF.out_dir(), "投递记录.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    log(f"投递记录 -> {path}")
    return path


def render_schedule():
    os.makedirs(PROF.out_dir(), exist_ok=True)
    md = schedule.render_markdown()
    slots = schedule.render_slots_markdown(7)
    header = (f"# 面试排期表\n\n> 更新时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"
              f"　|　冲突检测：时间重叠=⚠️冲突，间隔<30分钟=⏰紧\n\n")
    body = (header
            + "## 已排面试\n\n" + md + "\n\n"
            + "## 未来 7 天可约时间窗\n\n"
            + "> 自动避开已排面试 + 30 分钟通勤缓冲，HR 提时间冲突时可从这里给备选。\n\n"
            + slots + "\n")
    path = os.path.join(PROF.out_dir(), "面试排期表.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    log(f"面试排期表 -> {path}")
    return path


# ---------------- 主流程 ----------------
def deliver_resumes(dry=False, limit=None):
    """把按 JD 定制的附件简历上传并发给 HR

    Boss 附件池只有 3 格，所以这里只维护一个"定制位"：
    发下一份前会删掉上一份自己传的，用户原有简历不动（见 profile 的 delivery.pool_policy）。
    """
    try:
        res = RD.deliver_pending(slug=PROF.slug, dry=dry, limit=limit)
    except Exception as e:
        log("定制简历投递失败:", str(e)[:100])
        return []
    for r in res:
        if not r.get("ok"):
            log(f"  ❌ {r.get('company', '?')}: {r.get('err') or r.get('stage')}")
    log(f"定制简历：成功 {len([r for r in res if r.get('ok')])} / {len(res)}")
    return res


def main():
    if not acquire_singleton():
        raise SystemExit(
            "[错误] 已有投递任务在运行（单例锁 127.0.0.1:9233 被占用），"
            "本次启动已取消，避免多实例并发抢 Chrome。"
        )
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", type=int, default=0, help="最多投递几个岗位，0=用 profile 里配的")
    ap.add_argument("--jd", type=int, default=0, help="抓多少个 JD 用于精筛，0=按投递数自动算")
    ap.add_argument("--pages", type=int, default=4, help="每个关键词翻几页（每页 15 条，超过 4 页易触发风控）")
    ap.add_argument("--profile", default=None, help="用哪个人员配置（profiles/<slug>）")
    ap.add_argument("--keywords", default="")
    ap.add_argument("--city", default="", help="城市，默认用 profile 里配的")
    ap.add_argument("--dry-run", action="store_true", help="只看匹配，不投递")
    ap.add_argument("--chats", action="store_true", help="只同步会话+刷新排期表")
    ap.add_argument("--reply", action="store_true", help="只自动回复 HR 消息（推进到约面）")
    ap.add_argument("--reply-dry", action="store_true", help="自动回复 dry-run，不真发")
    ap.add_argument("--resume-scan", action="store_true", help="只扫并同意 HR 的附件简历请求")
    ap.add_argument("--resume-scan-dry", action="store_true", help="只列出简历请求，不点同意")
    ap.add_argument("--max-replies", type=int, default=5, help="本轮最多回几条")
    ap.add_argument("--deliver-resumes", action="store_true",
                    help="把按 JD 定制的附件简历上传并主动发给 HR")
    ap.add_argument("--deliver-dry", action="store_true", help="定制简历投递 dry-run，不真传不真发")
    ap.add_argument("--deliver-limit", type=int, default=0, help="本轮最多发几份，0=用 profile 配置")
    args = ap.parse_args()

    # 必须先定人员再开浏览器：Chrome 的 user-data-dir 和 CDP 端口都挂在 profile 上，
    # 顺序错了会去开上一个人的账号（甚至把别人的浏览器当成自己的）
    global PROF
    try:
        PROF = PL.load(args.profile)
    except PL.ProfileError as e:
        log(str(e))
        return
    B.set_profile(PROF)
    log(f"人员：{PROF.name}（{PROF.slug}）｜账号目录 {PROF.chrome_profile_dir}｜CDP :{PROF.cdp_port}")

    if not B.launch():
        log("Chrome 启动失败")
        return

    # 简历请求要先处理：HR 点了「求简历」不点同意，对方拿不到任何简历
    if args.resume_scan or args.resume_scan_dry:
        scan_resume_requests(auto=args.resume_scan)
        render_schedule()
        if not (args.reply or args.reply_dry):
            return

    if args.reply or args.reply_dry:
        reps = auto_reply(dry_run=args.reply_dry, max_replies=args.max_replies)
        chats = sync_interviews()
        render_schedule()
        log(f"自动回复 {len([r for r in reps if r.get('sent')])} 条，会话 {len(chats)} 个")
        # HR 有回复/要过简历的，把对应 JD 的定制附件简历发过去
        if not args.reply_dry:
            deliver_resumes()
        return

    if args.deliver_resumes or args.deliver_dry:
        deliver_resumes(dry=args.deliver_dry, limit=args.deliver_limit or None)
        return

    if args.chats:
        chats = sync_interviews()
        render_schedule()
        return

    cand = PROF.data          # 老引擎（resume.customize / jd_score）要的是 dict

    # 投递数量 / JD 抓取量：命令行没给就用 profile 里的，再兜底 6 / 24
    n_apply = args.apply or int(PROF.job.get("apply_per_round") or 6)
    n_jd = args.jd or (n_apply + 15)
    log(f"本轮目标：投 {n_apply} 个，抓 {n_jd} 个 JD")

    applied_hist = load_json(PROF.pdata("applied.json"), [])
    applied_ids = {a["job"]["id"] for a in applied_hist if a.get("ok")}

    OUT_DIR = PROF.out_dir()      # outputs/<slug>/
    os.makedirs(os.path.join(OUT_DIR, "resumes"), exist_ok=True)

    # 1. 搜索
    kw_arg = args.keywords or ",".join(PROF.keywords or DEFAULT_KEYWORDS)
    kws = [k.strip() for k in kw_arg.split(",") if k.strip()]
    city = args.city or PROF.city
    regions = B.parse_regions(PROF.regions) if not args.city else []
    log(f"搜索关键词: {kws} @ {city}" + (f" · 仅{'/'.join(regions)}" if regions else ""))
    jobs = B.search(kws, city=city, pages=args.pages, regions=regions)
    B.save_jobs(jobs)
    log(f"搜索到 {len(jobs)} 个去重岗位")

    # 2. 粗筛（标题正/负向词、黑名单、薪资下限都由 profile 决定，换人不用改代码）
    good = PROF.title_good or TITLE_GOOD
    bad = PROF.title_bad or TITLE_BAD
    salary_min = PROF.job.get("salary_min") or 0
    cands = []
    blocked = []
    skipped_salary = []
    for j in jobs:
        if regions and not B.in_regions(j.get("city"), regions):
            continue
        if j["id"] in applied_ids:
            continue
        if is_blocked_company(j.get("company"), PROF.company_block,
                              PROF.job.get("block_anonymous_big_tech", True)):
            blocked.append(j)
            continue
        t = j.get("title") or ""
        if any(b in t for b in bad):
            continue
        if not any(g.lower() in t.lower() for g in good):
            continue
        # 薪资下限过滤：salary_min=28 表示薪资低于 28K 的直接跳过
        sal = j.get("salary") or ""
        m_sal = re.match(r"(\d+)-(\d+)K", sal)
        if salary_min and m_sal:
            lo = int(m_sal.group(1))
            if lo < salary_min:
                skipped_salary.append(j)
                continue
        j["pre"] = pre_score(j)
        if j["pre"] < 20:
            continue
        cands.append(j)
    cands.sort(key=lambda x: -x["pre"])
    if blocked:
        detail = "、".join(
            f"{b.get('company')}({block_reason(b.get('company'), PROF.company_block)})"
            for b in blocked[:6])
        log(f"排除大厂 {len(blocked)} 个：{detail}" + (" ..." if len(blocked) > 6 else ""))
    if skipped_salary:
        log(f"薪资低于 {salary_min}K 过滤掉 {len(skipped_salary)} 个")
    log(f"粗筛后 {len(cands)} 个候选")

    # 3. 抓 JD + 精筛（JD 有缓存，第二次跑不用重抓）
    to_jd = cands[:n_jd]
    cache_path = os.path.join(DATA, "scored.jsonl")
    cache = {}
    if os.path.exists(cache_path):
        for line in open(cache_path, encoding="utf-8"):
            line = line.strip()
            if line:
                try:
                    c = json.loads(line)
                    if c.get("jd_done"):
                        cache[c["id"]] = c
                except Exception:
                    pass
    log(f"抓取 {len(to_jd)} 个岗位 JD ...（缓存命中 {len([j for j in to_jd if j['id'] in cache])} 个）")
    scored = []
    for i, j in enumerate(to_jd, 1):
        if j["id"] in cache:
            r = dict(cache[j["id"]])
            r["score"] = jd_score(r, cand)
        else:
            r = B.job_detail(j)
            if r.get("jd_done"):
                r["score"] = jd_score(r, cand)
                cache[r["id"]] = r
            time.sleep(1.5)
        if r.get("jd_done"):
            scored.append(r)
            log(f"  ({i}/{len(to_jd)}) {r.get('company','')[:12]} · {r.get('title','')[:16]} | "
                f"JD {len(r['jd_desc'])}字 | 匹配 {r['score']}")
        else:
            log(f"  ({i}/{len(to_jd)}) {j.get('company','')[:12]} · {j.get('title','')[:16]} | JD 抓取失败")

    # 回写 JD 缓存
    if not args.dry_run:
        with open(cache_path, "w", encoding="utf-8") as f:
            for c in cache.values():
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        time.sleep(1.5)

    scored.sort(key=lambda x: -x.get("score", 0))

    # 4. 投递
    os.makedirs(os.path.join(PROF.out_dir(), "resumes"), exist_ok=True)
    applied = []
    if args.dry_run:
        log("dry-run：不投递")
        for s in scored:
            applied.append({"job": s, "score": s.get("score"), "ok": False, "info": "dry-run"})
    else:
        # 最低匹配分门槛：低于 min_score 的硬投性价比低（复盘：<40 的基本不回复）
        min_score = float(PROF.job.get("min_score") or 0)
        if min_score:
            below = [s for s in scored if (s.get("score") or 0) < min_score]
            pool = [s for s in scored if (s.get("score") or 0) >= min_score]
            if below:
                log(f"匹配分 < {int(min_score)} 门槛，不投 {len(below)} 个（只投高分岗）")
        else:
            pool = list(scored)
        streak_fail = 0
        for s in pool[:n_apply]:
            # 先写定制简历
            try:
                text = resume.customize(cand, s)
                fn = re.sub(r"[^\w\u4e00-\u9fa5]+", "_", f"{s.get('company','')}_{s.get('title','')}")[:60]
                with open(os.path.join(PROF.out_dir(), "resumes", fn + ".md"), "w", encoding="utf-8") as f:
                    f.write(text)
            except Exception as e:
                log(f"  简历生成失败: {e}")
            ok, info = B.greet(s)
            log(f"  {'✅' if ok else '❌'} {s.get('company','')[:12]} · {s.get('title','')[:16]} | {info}")
            applied.append({"job": s, "score": s.get("score"), "ok": ok, "info": info,
                            "at": datetime.now().isoformat(timespec="seconds")})
            # 熔断：连续失败多半是「今日沟通次数已达上限」或风控，继续投只会加重处罚
            if ok:
                streak_fail = 0
            else:
                streak_fail += 1
                if any(k in str(info) for k in ("上限", "限制", "频繁", "异常", "登录", "验证")):
                    log(f"  ⛔ 检测到账号级限制（{str(info)[:40]}），停止本轮投递")
                    break
                if streak_fail >= 5:
                    log("  ⛔ 连续 5 次投递失败，停止本轮（可能是上限或风控）")
                    break
            time.sleep(6)

        # 4b. 每投必发一条定制打招呼语（Boss 默认话术太泛，HR 基本不看）
        # 幂等用 job_id：用 company 去重会漏发——匿名/猎头岗 company 常为空或同名（"某XX公司"），
        # 会被误判成"已经发过"而跳过，这正是之前 49% 漏发的根因。
        greeted_ids = {a["job"].get("id") for a in applied_hist if a.get("greeting_ok")}
        todo = [a for a in applied if a.get("ok") and a["job"].get("id") not in greeted_ids]
        if todo:
            log(f"给 {len(todo)} 个新会话补定制打招呼语（每投必发）...")
            for a in todo:
                s = a["job"]
                msg = greeting_for(s, PROF)
                title = (s.get("title") or "").strip()
                company = (s.get("company") or "").strip()
                # 先按岗位标题定位会话（更唯一），定位不到再退回公司名，两个都试提高命中率
                r = B.chat_send_to(title, msg) if title else {"ok": False, "err": "无标题"}
                if not r.get("ok") and company and company != title \
                        and "no conversation" in r.get("err", ""):
                    r = B.chat_send_to(company, msg)
                a["greeting"] = msg
                a["greeting_ok"] = bool(r.get("ok"))
                log(f"  {'✉' if r.get('ok') else '❌'} {s.get('title','')[:12]} | {msg[:44]}"
                    + ("" if r.get("ok") else f"  ({r.get('err')})"))
                time.sleep(4)

    # 5. 记录（dry-run 不落盘，否则 applied.json 会堆一堆 ok=False 的垃圾）
    if args.dry_run:
        hist = applied_hist
    else:
        hist = applied_hist + applied
        save_json(PROF.pdata("applied.json"), hist)

    applied_set = {a["job"]["id"] for a in applied}
    skipped = [{"job": s, "score": s.get("score"),
                "reason": "已投过" if s["id"] in applied_ids else "未进入投递名额"}
               for s in scored if s["id"] not in applied_set]

    # 6. 会话 + 自动回复 + 排期
    chats = []
    reps = []
    try:
        chats = sync_interviews()
        if not args.dry_run:
            reps = auto_reply(max_replies=args.max_replies)
            if reps:
                chats = sync_interviews()
    except Exception as e:
        log("同步会话/回复失败:", str(e)[:80])

    # 6b. HR 回复过 / 要过简历的，把对应 JD 的定制附件简历发过去
    if not args.dry_run:
        deliver_resumes()

    render_report(applied, skipped, chats, hist=hist)
    render_schedule()

    okn = len([a for a in applied if a.get("ok")])
    log(f"完成：投递 {okn} 个，自动回复 {len([r for r in reps if r.get('sent')])} 条，会话 {len(chats)} 个")


if __name__ == "__main__":
    main()
