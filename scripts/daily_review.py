#!/usr/bin/env python3
"""每日投递复盘 —— 从简历和 JD 两个角度回答「为什么没回复」，并给出持续改进建议

定位：
  每轮定时任务（cron_run.sh）结束后自动跑。读 台账 + JD 池 + 简历素材 + 投递记录，
  用**纯数据统计（不依赖 LLM）**算出：
    1. 回复漏斗（投了多少 → 建会话 → HR 真人回复 → 正向）
    2. 为什么没回复（按 匹配分 / 是否发出打招呼语 / 猎头vs直招 / 薪资 / 申请时长 归因）
    3. 简历缺口（JD 高频硬词 vs 简历：完全没体现的、核心能力词没覆盖的）
    4. 正向 vs 未回 对照（赢在哪、输在哪）
  再产出可执行的改进项：
    5. 简历改进建议（具体到 resume.json / profile.json 的字段与措辞）
    6. 投递策略改进建议（关键词 / 最低分门槛 / 薪资下限 / 公司类型 / 打招呼语）
    7. 明日动作清单

  LLM 可用时（BOSS_LLM_BASE，默认 127.0.0.1:8080）额外加一段「复盘结论」；
  不可用时用模板兜底，报告照常生成，不中断。

产出：
  outputs/<slug>/复盘/<日期>_<时分>-复盘.md   人看的
  data/<slug>/review_history.json             跨轮次累积（追踪改进是否真的提高了回复率）
  data/<slug>/review_latest.json              机器可读的最新一版复盘

用法：
  python daily_review.py --profile <slug>
  python daily_review.py --profile <slug> --print      # 终端打印
  python daily_review.py --profile <slug> --no-llm     # 强制不用 LLM
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile_loader as PL
from resume import WEIGHTS, extract_keywords

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 只把"有真人回复"算作有效回复
REPLIED = ("positive", "reject", "hold", "neutral")
# 视为"没回复"的（无会话 / 只有系统卡片）
NO_REPLY = ("no_reply", "unknown")
# JD 词权重 >= 该值算"硬词"（核心 AI/产品能力要求）
HARD_W = 2.5

LLM_BASE = os.environ.get("BOSS_LLM_BASE", "http://127.0.0.1:8080/v1")
LLM_MODEL = os.environ.get("BOSS_LLM_MODEL", "Qwen3.8-27B-Uncensored")


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


# ---------------- 数据读取 ----------------
def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def load_jd_pool():
    """共享 JD 池 → {id: jd}（优先 scored.jsonl，兜底 jobs.jsonl）"""
    pool = {}
    for name in ("scored.jsonl", "jobs.jsonl"):
        p = os.path.join(ROOT, "data", name)
        if not os.path.exists(p):
            continue
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            if o.get("id") and o.get("jd_desc") and o["id"] not in pool:
                pool[o["id"]] = o
        if pool:
            break
    return pool


def resume_corpus(profile_data, resume_data):
    """把 profile + resume 素材里所有文本压成一个语料，用来判断 JD 词简历有没有覆盖。"""
    parts = [
        profile_data.get("summary", ""),
        profile_data.get("job_intention", ""),
        (profile_data.get("basic") or {}).get("job_intention", ""),
        json.dumps(profile_data.get("skills", []), ensure_ascii=False),
        json.dumps(profile_data.get("highlights", []), ensure_ascii=False),
        json.dumps(resume_data, ensure_ascii=False),
    ]
    return " ".join(parts).lower()


# ---------------- 统计 ----------------
def compute_funnel(ledger):
    by = Counter(r.get("status", "unknown") for r in ledger)
    total = len(ledger)
    unknown = by.get("unknown", 0)
    engaged = total - unknown                       # 有会话
    replied = sum(by.get(s, 0) for s in REPLIED)    # HR 真人回了
    positive = by.get("positive", 0)
    return {
        "total": total,
        "by_status": dict(by),
        "engaged": engaged,
        "replied": replied,
        "positive": positive,
        "engage_rate": round(engaged / total, 3) if total else 0,
        "reply_rate": round(replied / total, 3) if total else 0,
        "positive_rate": round(positive / total, 3) if total else 0,
    }


def _age_hours(at, now):
    if not at:
        return None
    for s, fmt in ((at[:19], "%Y-%m-%dT%H:%M:%S"), (at[:16], "%Y-%m-%d %H:%M")):
        try:
            return (now - time.mktime(time.strptime(s, fmt))) / 3600.0
        except Exception:
            continue
    return None


def is_headhunter(r):
    t = (r.get("hr_name") or "") + " " + (r.get("hr_title") or "") + " " + (r.get("company") or "")
    return any(k in t for k in ("猎头", "人才", "人力", "企业顾问", "仕和", "洛全", "科锐", "招聘顾问"))


def _salary_min(s):
    """从 '30-50K·15薪' / '25-35K' / '面议' 里取薪资下限（K），取不到返回 None"""
    if not s:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~—]\s*(\d+)", s)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*K", s, re.I)
    if m:
        return float(m.group(1))
    return None


# ---------------- 归因：为什么没回复 ----------------
def attribute_no_reply(ledger, jd_pool):
    """把'没回复'的岗位按几个可解释维度归因，返回各维度计数 + 关键汇总。"""
    now = time.time()
    rows = [r for r in ledger if r.get("status") in NO_REPLY]
    n = len(rows)

    c_score = Counter()
    c_greet = Counter()
    c_chan = Counter()
    c_sal = Counter()
    c_age = Counter()
    no_jd = 0
    for r in rows:
        s = r.get("score")
        if s is None:
            c_score["无JD打分"] += 1
        elif s < 40:
            c_score["<40 偏低"] += 1
        elif s < 60:
            c_score["40-59 中等"] += 1
        elif s < 80:
            c_score["60-79 较好"] += 1
        else:
            c_score["80+ 高"] += 1

        c_greet["已发打招呼" if r.get("greeting_ok") else "未发打招呼"] += 1
        c_chan["猎头" if is_headhunter(r) else "企业直招"] += 1

        jd = jd_pool.get(r.get("job_id"))
        if not jd:
            no_jd += 1

        sm = _salary_min(r.get("salary") or (jd or {}).get("salary"))
        if sm is None:
            c_sal["面议/未知"] += 1
        elif sm < 28:
            c_sal["<28K 低于底线"] += 1
        elif sm < 35:
            c_sal["28-34K"] += 1
        else:
            c_sal["35K+"] += 1

        a = _age_hours(r.get("applied_at"), now)
        if a is None:
            c_age["未知时间"] += 1
        elif a < 24:
            c_age["<24h（太新）"] += 1
        elif a < 72:
            c_age["24-72h"] += 1
        else:
            c_age[">72h（基本凉了）"] += 1

    return {
        "total_no_reply": n,
        "no_jd": no_jd,
        "score": dict(c_score),
        "greeting": dict(c_greet),
        "channel": dict(c_chan),
        "salary": dict(c_sal),
        "age": dict(c_age),
        "greeting_not_sent": c_greet.get("未发打招呼", 0),
        "headhunter": c_chan.get("猎头", 0),
        "below_floor": c_sal.get("<28K 低于底线", 0),
    }


# ---------------- 简历缺口：JD 硬词 vs 简历 ----------------
def analyze_resume_gap(ledger, jd_pool, corpus):
    """分析'没回复'岗位 JD 里的高权重硬词，简历到底有没有覆盖。
    同时用 WEIGHTS 的高权重核心词做一份独立于具体 JD 的基线清单。"""
    rows = [r for r in ledger if r.get("status") in NO_REPLY]
    jd_missing = Counter()   # 没回复 JD 反复要、但简历没写的硬词
    present_high = Counter()
    total_high = 0
    analyzed = 0
    for r in rows:
        jd = jd_pool.get(r.get("job_id"))
        if not jd:
            continue
        analyzed += 1
        kws = extract_keywords(jd.get("jd_desc", ""))
        for kw, w in kws.items():
            if w < HARD_W:
                continue
            total_high += 1
            if kw.lower() in corpus:
                present_high[kw] += 1
            else:
                jd_missing[kw] += 1

    # 核心能力词基线（WEIGHTS 里权重>=HARD_W 的词，独立于具体 JD）
    core_pairs = [(k, w) for k, w in WEIGHTS.items() if w >= HARD_W]
    core_present = [k for k, w in core_pairs if k.lower() in corpus]
    core_missing = [k for k, w in core_pairs if k.lower() not in corpus]

    return {
        "analyzed_jd": analyzed,
        "total_high": total_high,
        "covered_high": sum(present_high.values()),
        "coverage": round(sum(present_high.values()) / total_high, 3) if total_high else 1.0,
        "missing_top": [[k, c] for k, c in jd_missing.most_common(15)],
        "present_top": [[k, c] for k, c in present_high.most_common(15)],
        "core_all": len(core_pairs),
        "core_present": len(core_present),
        "core_missing": core_missing,
    }


# ---------------- 正向 vs 未回 对照 ----------------
def compare_positive_vs_noreply(ledger):
    pos = [r for r in ledger if r.get("status") == "positive"]
    no = [r for r in ledger if r.get("status") in NO_REPLY]

    def _stat(rows):
        n = len(rows)
        if not n:
            return {"n": 0}
        now = time.time()
        scores = [r["score"] for r in rows if r.get("score") is not None]
        ages = [a for a in (_age_hours(r.get("applied_at"), now) for r in rows) if a is not None]
        return {
            "n": n,
            "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
            "greeting_rate": round(sum(1 for r in rows if r.get("greeting_ok")) / n, 2),
            "headhunter_rate": round(sum(1 for r in rows if is_headhunter(r)) / n, 2),
            "avg_age_h": round(sum(ages) / len(ages), 1) if ages else None,
        }
    return {"positive": _stat(pos), "no_reply": _stat(no)}


# ---------------- 改进建议 ----------------
def build_resume_recommendations(gap):
    recs = []
    miss_top = gap["missing_top"]
    if miss_top:
        names = "、".join(k for k, _ in miss_top[:6])
        cnt = sum(c for _, c in miss_top[:6])
        recs.append(
            f"简历硬缺口：没回复的 JD 反复要求「{names}」等（合计 {cnt} 次），但简历里搜不到这些词。"
            f"→ 改 resume.json：把相关词补进 skills_rows / strength_pool，并在「与岗位的匹配点」里放最前。"
        )
    core = gap.get("core_missing", [])
    if core:
        show = "、".join(core[:8])
        recs.append(
            f"核心能力词覆盖：{gap['core_all']} 个高频 AI/产品核心词里，简历只覆盖了 {gap['core_present']} 个，"
            f"缺「{show}」{' 等' if len(core) > 8 else ''}。挑与你经验真实相符的 3-5 个补进简历（别硬凑），其余忽略。"
        )
    if not recs:
        recs.append("简历对没回复 JD 的硬词覆盖良好，暂无明显缺口。把重心放到投递策略。")
    return recs


def build_strategy_recommendations(attr, funnel, profile):
    recs = []
    kw = (profile.get("job") or {}).get("keywords")

    gns = attr["greeting_not_sent"]
    if gns:
        recs.append(
            f"打招呼语漏发：{gns}/{attr['total_no_reply']} 个没回复的岗位没发出打招呼语（greeting_ok=False）。"
            f"打招呼语是免费的第一曝光，检查 run_flow 里 greeting 的触发条件，确保每投必发。"
        )

    low = attr["score"].get("<40 偏低", 0)
    if low:
        recs.append(
            f"低分硬投：{low} 个没回复岗位匹配分 <40，说明 JD 和你画像不太符。"
            f"建议把 profile.job.keywords 收敛（当前 {kw}），减少低分岗浪费曝光。"
        )

    bf = attr["below_floor"]
    if bf:
        recs.append(
            f"薪资低于底线：{bf} 个没回复岗位期望薪资 <28K，低于你的 28K 下限，本来就不该投。"
            f"建议在搜索/筛选阶段用 salary_min 过滤，别投注定不接的岗。"
        )

    hh = attr["headhunter"]
    if hh:
        recs.append(
            f"猎头占比：{hh} 个没回复岗位来自猎头。猎头号回复慢、转化低，且常多个岗位共用一个会话、难定位。"
            f"可在 profile.job.company_block 里屏蔽纯猎头号，或降低其投递优先级。"
        )

    cooled = attr["age"].get(">72h（基本凉了）", 0)
    if cooled:
        recs.append(
            f"已冷却：{cooled} 个没回复岗位投出去已 >72 小时，基本凉了，不用再花精力跟。"
            f"把精力集中在新投递和 {funnel['positive']} 个正向岗位。"
        )

    if not recs:
        recs.append("没回复的岗位在各维度上没有明显异常，保持当前策略即可。")
    return recs


def build_action_list(attr, funnel, gap, cmp_):
    acts = []
    if funnel["positive"]:
        acts.append(f"优先推进 {funnel['positive']} 个正向岗位（已发定制简历），盯是否转面试。")
    miss = gap["missing_top"][:3]
    if miss:
        acts.append("今天改 resume.json：补 " + "、".join(k for k, _ in miss) + " 到 skills_rows 顶部。")
    if attr["greeting_not_sent"]:
        acts.append("检查 run_flow 的 greeting 触发条件，确认每个投递都会发出打招呼语。")
    if cmp_["positive"].get("n") and cmp_["no_reply"].get("n"):
        acts.append("对照「正向 vs 没回复」表里的差异，把正向岗的共性（匹配度/打招呼）用到新投递上。")
    if not acts:
        acts.append("数据量尚少，先积累几轮再下结论；保持每日投递 + 每投必发打招呼语。")
    return acts


# ---------------- LLM 叙述（可选） ----------------
def _llm_alive():
    try:
        req = urllib.request.Request(LLM_BASE.rstrip("/") + "/models", method="GET")
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def llm_narrative(payload):
    body = json.dumps({
        "model": LLM_MODEL, "temperature": 0.4, "max_tokens": 500,
        "messages": [
            {"role": "system", "content": "你是招聘求职复盘顾问，用中文，直接、有数据、不客套。"},
            {"role": "user", "content": payload},
        ]}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(LLM_BASE.rstrip("/") + "/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))["choices"][0]["message"]["content"].strip()


def template_narrative(funnel, attr, gap, cmp_):
    f = funnel
    p = cmp_.get("positive", {})
    parts = [
        f"本轮共投 {f['total']} 个岗位，建会话 {f['engaged']}（{f['engage_rate']*100:.0f}%），"
        f"HR 真人回复 {f['replied']}（{f['reply_rate']*100:.0f}%），正向 {f['positive']}（{f['positive_rate']*100:.0f}%）。"
    ]
    # 从归因数据里挑"没回复"最扎眼的几个可操作原因（不套模板空话）
    causes = []
    if attr["greeting_not_sent"]:
        causes.append(f"{attr['greeting_not_sent']} 个没发打招呼语")
    if attr["below_floor"]:
        causes.append(f"{attr['below_floor']} 个薪资低于 28K 底线")
    if attr["headhunter"]:
        causes.append(f"{attr['headhunter']} 个来自猎头")
    high = attr["score"].get("60-79 较好", 0) + attr["score"].get("80+ 高", 0)
    if high:
        causes.append(f"{high} 个是 60 分以上的好匹配却石沉大海")
    if causes:
        parts.append(f"没回复的 {attr['total_no_reply']} 个里，主要问题是：{'、'.join(causes)}。")
    miss = gap["missing_top"][:3]
    if miss:
        parts.append("简历缺口：「" + "、".join(k for k, _ in miss)
                     + "」这些词 JD 常要但简历没写，优先补进 skills_rows。")
    if f["positive"] and p.get("avg_score") is not None:
        parts.append(f"正向 {p.get('n')} 个平均匹配分 {p.get('avg_score')}，可参考它们的共性优化新投递。")
    return " ".join(parts)


# ---------------- 渲染 ----------------
def _pct(x):
    return f"{x*100:.1f}%"


def _bucket_lines(counter):
    total = sum(counter.values()) or 1
    lines = []
    for k, v in sorted(counter.items(), key=lambda kv: -kv[1]):
        lines.append(f"  - {k}：**{v}**（{v/total*100:.0f}%）")
    return "\n".join(lines) if lines else "  - （无）"


def render_markdown(data):
    f = data["funnel"]
    attr = data["attr"]
    gap = data["gap"]
    cmp_ = data["cmp"]
    out = []
    out.append(f"# 每日投递复盘 · {data['date']}")
    out.append(f"\n> 人员：**{data['slug']}**　|　数据截至 {data['now']}　|　数据源：台账 + JD 池 + 简历素材")

    # 1 漏斗
    out.append("\n## 1. 回复漏斗\n")
    out.append(f"- 投递总数：**{f['total']}**")
    out.append(f"- 建会话：**{f['engaged']}**（{_pct(f['engage_rate'])}）")
    out.append(f"- HR 真人回复：**{f['replied']}**（{_pct(f['reply_rate'])}）")
    out.append(f"- 正向：**{f['positive']}**（{_pct(f['positive_rate'])}）")
    out.append("\n状态分布：\n" + _bucket_lines(f["by_status"]))

    # 2 为什么没回复
    out.append("\n## 2. 为什么没回复（归因）\n")
    out.append(f"没回复岗位共 **{attr['total_no_reply']}** 个（其中 {attr['no_jd']} 个在 JD 池里查不到原文）。按维度拆解：\n")
    out.append("### 匹配分\n" + _bucket_lines(attr["score"]))
    out.append("\n### 是否发出打招呼语\n" + _bucket_lines(attr["greeting"]))
    out.append("\n### 渠道（猎头 vs 直招）\n" + _bucket_lines(attr["channel"]))
    out.append("\n### 期望薪资\n" + _bucket_lines(attr["salary"]))
    out.append("\n### 投递时长\n" + _bucket_lines(attr["age"]))
    too_new = attr["age"].get("<24h（太新）", 0)
    cooled = attr["age"].get(">72h（基本凉了）", 0)
    if too_new:
        out.append(f"\n> 注：**<24h 的 {too_new} 个还在正常响应窗口内**，不算「石沉大海」；"
                   f"真正需要担心的是 >72h 仍没回的 **{cooled}** 个。下面的回复率要按这个背景理解。")

    # 3 简历缺口
    out.append("\n## 3. 简历缺口（JD 硬词 vs 简历）\n")
    out.append(f"分析了 **{gap['analyzed_jd']}** 个没回复岗位的 JD 原文，高权重硬词覆盖 "
               f"{gap['covered_high']}/{gap['total_high']}（{_pct(gap['coverage'])}）。\n")
    if gap["missing_top"]:
        out.append("**没回复 JD 反复要、但简历没写的硬词：**\n")
        for k, c in gap["missing_top"]:
            out.append(f"  - `{k}`：{c} 次")
    else:
        out.append("没回复 JD 的硬词，简历基本都覆盖了。")
    cm = gap["core_missing"]
    out.append(f"\n**核心能力词覆盖**：{gap['core_all']} 个高频 AI/产品核心词，简历覆盖 {gap['core_present']} 个；"
               f"缺 {len(cm)} 个：" + "、".join(cm[:15]) + (" …" if len(cm) > 15 else ""))

    # 4 正向 vs 未回
    out.append("\n## 4. 正向 vs 没回复 对照\n")
    out.append("| 维度 | 正向 | 没回复 |")
    out.append("|---|---|---|")

    def _c(v):
        return "—" if v is None else v

    out.append(f"| 数量 | {cmp_['positive'].get('n', 0)} | {cmp_['no_reply'].get('n', 0)} |")
    out.append(f"| 平均匹配分 | {_c(cmp_['positive'].get('avg_score'))} | {_c(cmp_['no_reply'].get('avg_score'))} |")
    out.append(f"| 打招呼率 | {(cmp_['positive'].get('greeting_rate') or 0)*100:.0f}% | "
               f"{(cmp_['no_reply'].get('greeting_rate') or 0)*100:.0f}% |")
    out.append(f"| 猎头占比 | {(cmp_['positive'].get('headhunter_rate') or 0)*100:.0f}% | "
               f"{(cmp_['no_reply'].get('headhunter_rate') or 0)*100:.0f}% |")

    # 5 简历改进
    out.append("\n## 5. 简历改进建议\n")
    for i, r in enumerate(data["resume_recs"], 1):
        out.append(f"{i}. {r}")

    # 6 策略改进
    out.append("\n## 6. 投递策略改进建议\n")
    for i, r in enumerate(data["strategy_recs"], 1):
        out.append(f"{i}. {r}")

    # 7 明日动作
    out.append("\n## 7. 明日动作清单\n")
    for a in data["actions"]:
        out.append(f"- [ ] {a}")

    # 8 复盘结论
    out.append("\n## 8. 复盘结论\n")
    out.append(data["narrative"])
    out.append(f"\n_（{'LLM 生成' if data.get('llm_used') else '模板兜底，LLM 未启用'}）_")

    # 9 趋势
    hist = data.get("history", [])
    if len(hist) >= 2:
        out.append("\n## 9. 回复率趋势（跨轮次）\n")
        out.append("| 轮次 | 投递 | 真人回复率 | 正向率 |")
        out.append("|---|---|---|---|")
        for h in hist[-10:]:
            out.append(f"| {h['date']} | {h['total']} | {h['reply_rate']*100:.1f}% | {h['positive_rate']*100:.1f}% |")
        first = hist[0]
        last = hist[-1]
        delta = last["reply_rate"] - first["reply_rate"]
        out.append(f"\n累计 {len(hist)} 轮，真人回复率从 {first['reply_rate']*100:.1f}% → "
                   f"{last['reply_rate']*100:.1f}%（{'+' if delta >= 0 else ''}{delta*100:.1f}pp）。")

    return "\n".join(out) + "\n"


# ---------------- 持久化 ----------------
def _load_history(path):
    return load_json(path, []) or []


def _append_history(path, snap):
    """按轮次 key 去重追加；同一轮重跑则覆盖该轮。"""
    hist = _load_history(path)
    hist = [h for h in hist if h.get("date") != snap["date"]]
    hist.append(snap)
    hist.sort(key=lambda h: h.get("date", ""))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=1)
    return hist


# ---------------- 组装 & 运行 ----------------
def run(slug, use_llm=True, do_print=False):
    now = time.time()
    profile = PL.load(slug)
    prof_data = profile.data
    resume_data = profile.resume_data

    ledger = load_json(profile.pdata("ledger.json"), []) or []
    if not ledger:
        log(f"[{slug}] 台账为空，没有可复盘的投递记录。")
        return None

    jd_pool = load_jd_pool()
    corpus = resume_corpus(prof_data, resume_data)

    funnel = compute_funnel(ledger)
    attr = attribute_no_reply(ledger, jd_pool)
    gap = analyze_resume_gap(ledger, jd_pool, corpus)
    cmp_ = compare_positive_vs_noreply(ledger)

    resume_recs = build_resume_recommendations(gap)
    strategy_recs = build_strategy_recommendations(attr, funnel, prof_data)
    actions = build_action_list(attr, funnel, gap, cmp_)

    # LLM 叙述（可选，快速探测存活，失败兜底模板）
    llm_used = False
    if use_llm and _llm_alive():
        try:
            payload = (
                "下面是我的投递复盘原始数据（JSON）。请用 3-5 句中文给出复盘结论：\n"
                "先说本轮回复漏斗，再点明最关键的 1-2 个为什么没回复的原因，"
                "最后给出最值得马上做的一件事。\n"
                + json.dumps({
                    "漏斗": funnel, "没回复归因": attr,
                    "简历缺口Top": gap["missing_top"][:8], "对照": cmp_,
                }, ensure_ascii=False)
            )
            narrative = llm_narrative(payload)
            llm_used = bool(narrative)
        except Exception as e:
            log(f"LLM 叙述失败，用模板兜底：{e}")
            narrative = template_narrative(funnel, attr, gap, cmp_)
    else:
        narrative = template_narrative(funnel, attr, gap, cmp_)

    date_str = time.strftime("%Y-%m-%d")
    hm = time.strftime("%H%M")
    run_key = f"{date_str}_{hm}"

    # 历史（先落盘再渲染，这样报告里的趋势含本轮）
    snap = {
        "date": run_key,
        "total": funnel["total"],
        "replied": funnel["replied"],
        "positive": funnel["positive"],
        "reply_rate": funnel["reply_rate"],
        "positive_rate": funnel["positive_rate"],
        "greeting_not_sent": attr["greeting_not_sent"],
        "top_missing": [k for k, _ in gap["missing_top"][:5]],
    }
    hist = _append_history(profile.pdata("review_history.json"), snap)

    data = {
        "date": date_str,
        "now": time.strftime("%Y-%m-%d %H:%M"),
        "slug": slug,
        "funnel": funnel,
        "attr": attr,
        "gap": gap,
        "cmp": cmp_,
        "resume_recs": resume_recs,
        "strategy_recs": strategy_recs,
        "actions": actions,
        "narrative": narrative,
        "llm_used": llm_used,
        "history": hist,
    }
    md = render_markdown(data)

    md_path = profile.out_dir("复盘", f"{run_key}-复盘.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)

    latest = dict(data)
    latest["run_key"] = run_key
    latest["md_path"] = md_path
    with open(profile.pdata("review_latest.json"), "w", encoding="utf-8") as f:
        json.dump(latest, f, ensure_ascii=False, indent=1)

    log(f"[{slug}] 复盘完成 → {md_path}")
    log(f"[{slug}] 投 {funnel['total']} / 回复 {funnel['replied']}（{funnel['reply_rate']*100:.1f}%）"
        f" / 正向 {funnel['positive']}（{funnel['positive_rate']*100:.1f}%）"
        f" / 没回复 {attr['total_no_reply']}")
    if do_print:
        print("\n" + md)
    return md_path


def main():
    ap = argparse.ArgumentParser(description="每日投递复盘（从简历和 JD 两个角度诊断为什么没回复）")
    ap.add_argument("--profile", help="人员 slug（如 <slug>）；缺省用 BOSS_PROFILE 或唯一 profile")
    ap.add_argument("--print", action="store_true", help="把报告打印到终端")
    ap.add_argument("--no-llm", action="store_true", help="强制不用 LLM（模板兜底）")
    args = ap.parse_args()
    run(args.profile, use_llm=not args.no_llm, do_print=args.print)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
