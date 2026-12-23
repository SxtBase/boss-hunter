"""
面试排期表 + 冲突检测

数据: data/interviews.json
  [ {id, company, title, location, datetime, duration, status, source_job_id, notes} ]

状态机:
  proposed  -> 招聘方已提议时间(待确认)
  confirmed -> 已双方确认
  completed -> 已完成
  cancelled -> 已取消

冲突检测:
  - 同一时间区间内两个 confirmed 面试 -> 冲突
  - 面试前后 30 分钟缓冲(通勤)，相邻面试间隔 < 缓冲 -> 软冲突(警告)
"""
from __future__ import annotations
import json, os, datetime as dt

INTERVIEWS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "interviews.json")
BUFFER_MIN = 30  # 通勤缓冲(分钟)

def load():
    if os.path.exists(INTERVIEWS):
        return json.load(open(INTERVIEWS, encoding="utf-8"))
    return []

def save(items):
    with open(INTERVIEWS, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)

def _parse(s):
    if not s: return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M"):
        try: return dt.datetime.strptime(s, fmt)
        except: pass
    try: return dt.datetime.fromisoformat(s)
    except: return None

def upsert(iv):
    items = load()
    iv = dict(iv)
    iv["updated_at"] = dt.datetime.now().isoformat()
    for i, x in enumerate(items):
        if x.get("id") == iv.get("id"):
            items[i] = {**x, **iv}; break
    else:
        items.append(iv)
    save(items)
    return iv

def conflict_check(new_dt: str, new_duration=60, new_id=None):
    """返回 (conflicts[], warnings[])"""
    items = load()
    t = _parse(new_dt)
    if not t: return [], []
    end = t + dt.timedelta(minutes=new_duration)
    conflicts, warnings = [], []
    for iv in items:
        if iv.get("id") == new_id: continue
        if iv.get("status") not in ("confirmed", "proposed"): continue
        s = _parse(iv.get("datetime"))
        if not s: continue
        e = s + dt.timedelta(minutes=iv.get("duration", 60))
        # 重叠
        if not (end <= s or t >= e):
            conflicts.append(iv)
        else:
            gap = min((t - e).total_seconds(), (s - end).total_seconds())
            if 0 < gap < BUFFER_MIN * 60:
                warnings.append(iv)
    return conflicts, warnings

def render_markdown():
    """渲染面试日期表(Markdown)。按时间排序，标出冲突。"""
    items = sorted(load(), key=lambda x: x.get("datetime") or "")
    if not items:
        return "_暂无面试安排。_"
    # 标冲突
    flagged = {}
    for iv in items:
        if iv.get("status") in ("confirmed", "proposed"):
            c, w = conflict_check(iv.get("datetime", ""), iv.get("duration", 60), iv.get("id"))
            if c: flagged[iv["id"]] = "⚠️ 冲突"
            elif w: flagged[iv["id"]] = "⚠️ 紧"
    status_zh = {"confirmed": "✅ 已确认", "proposed": "📝 待确认",
                 "completed": "🏁 已完成", "cancelled": "❌ 已取消"}
    lines = ["| 日期 | 时间 | 公司 | 岗位 | 地点 | 状态 | 备注 |",
             "|------|------|------|------|------|------|------|"]
    for iv in items:
        d, t = "—", "—"
        if iv.get("datetime"):
            dtv = _parse(iv.get("datetime"))
            if dtv:
                d = dtv.strftime("%Y-%m-%d") + f"(周{'一二三四五六日'[dtv.weekday()]})"
                t = dtv.strftime("%H:%M")
        st = status_zh.get(iv.get("status"), iv.get("status"))
        if iv.get("id") in flagged:
            st = f"{st} {flagged[iv['id']]}"
        notes = (iv.get("notes") or "").replace("|", "/")
        lines.append(f"| {d} | {t} | {iv.get('company','')} | {iv.get('title','')} | "
                     f"{iv.get('location','')} | {st} | {notes} |")
    return "\n".join(lines)


def available_slots(days=7, start_hour=10, end_hour=18, slot_min=60, lunch=(12, 14)):
    """算出未来 N 天里没有冲突的可约时间窗（工作日 10:00-18:00，跳过午休）。

    返回 [{'date': 'YYYY-MM-DD(周X)', 'slots': ['10:00','11:00',...]}, ...]
    用途：HR 提时间时，能立刻给出一个不冲突的备选时间。
    """
    items = [iv for iv in load() if iv.get("status") in ("confirmed", "proposed")]
    busy = []
    for iv in items:
        s = _parse(iv.get("datetime"))
        if not s:
            continue
        busy.append((s, s + dt.timedelta(minutes=iv.get("duration", 60))))

    out = []
    today = dt.date.today()
    for i in range(days):
        d = today + dt.timedelta(days=i + 1)
        if d.weekday() >= 5:          # 跳过周末（可改）
            continue
        slots = []
        for h in range(start_hour, end_hour):
            if lunch[0] <= h < lunch[1]:
                continue
            t0 = dt.datetime.combine(d, dt.time(h, 0))
            t1 = t0 + dt.timedelta(minutes=slot_min)
            # 与已占用时间重叠 或 缓冲不足 都算不可约
            ok = True
            for bs, be in busy:
                if not (t1 <= bs or t0 >= be):
                    ok = False
                    break
                gap = min(abs((t0 - be).total_seconds()), abs((bs - t1).total_seconds()))
                if gap < BUFFER_MIN * 60:
                    ok = False
                    break
            if ok:
                slots.append(t0.strftime("%H:%M"))
        if slots:
            wd = "一二三四五六日"[d.weekday()]
            out.append({"date": d.strftime("%Y-%m-%d") + f"(周{wd})", "slots": slots})
    return out


def render_slots_markdown(days=7):
    """把可约时间窗渲染成 Markdown"""
    slots = available_slots(days)
    if not slots:
        return "_近期没有空档（可能都排满了）。_"
    lines = ["| 日期 | 可约时段 |", "|------|----------|"]
    for s in slots:
        lines.append(f"| {s['date']} | {' / '.join(s['slots'])} |")
    return "\n".join(lines)
