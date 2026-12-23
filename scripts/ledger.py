"""投递台账：把「投了什么 / HR 怎么回 / 交了哪版简历 / 下一步做什么」合成一份可查的记录

数据源（都在 data/<slug>/ 下）：
  applied.json             投递记录（含定制话术）
  conversation_status.json HR 回复分类（positive / reject / no_reply / hold / neutral）
  resume_versions.json     按 JD 重做的简历版本
  interviews.json          已约到的面试

产出：
  outputs/<slug>/投递台账.md   人看的表格
  data/<slug>/ledger.json      程序用的全字段记录

用法：
  python ledger.py                   # 生成台账
  python ledger.py --print           # 只在终端打印
  python ledger.py --profile xxx     # 指定人员
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter

import matchlib as M
import profile_loader as PL
from filters import is_blocked_company

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PROF = None


def prof(cli_slug=None):
    global PROF
    if PROF is None or cli_slug:
        PROF = PL.load_or_die(cli_slug)
    return PROF


def paths():
    p = prof()
    return {"data": p.data_dir(), "out": p.out_dir()}

STATUS_CN = {
    "positive": "✅ 正向回复",
    "hold": "⏳ 待评估",
    "neutral": "➖ 中性",
    "reject": "❌ 已婉拒",
    "no_reply": "· 未回复",
    "unknown": "? 未扫描",
}
NEXT_ACTION = {
    "positive": "已按 JD 重做简历 → 跟进约面",
    "hold": "等 HR 反馈，48h 后补一条跟进",
    "neutral": "补一条自我推荐，等回复",
    "reject": "归档，不再跟进",
    "no_reply": "48h 后二次触达一次",
    "unknown": "跑 ./run.sh scan 更新状态",
}


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def match_conv(job, convs):
    """岗位 → 会话。公司名 → HR 姓 → 岗位标题"""
    comp = (job.get("company") or "").strip()
    boss = (job.get("boss") or "").split("\n")[0].strip()
    title = (job.get("title") or "").strip()
    for c in convs:
        peer = (c.get("peer") or "") + " " + (c.get("list_text") or "")
        if comp and len(comp) >= 3 and comp in peer:
            return c
    for c in convs:
        peer = (c.get("peer") or "") + " " + (c.get("list_text") or "")
        if boss and boss in peer:
            return c
    for c in convs:
        peer = (c.get("peer") or "") + " " + (c.get("list_text") or "")
        if title and len(title) >= 5 and title in peer:
            return c
    return None


def match_resume(job, versions):
    comp = job.get("company") or ""
    title = job.get("title") or ""
    hit = [v for v in versions if v.get("company") == comp and v.get("title") == title]
    return hit[-1] if hit else None


def _real_msgs(conv):
    """只留 HR 真人说的话，滤掉「是否同意 拒绝 同意」这类系统提示条"""
    if not conv:
        return []
    try:
        from outcomes import is_system
        return [t for t in (conv.get("hr_msgs") or []) if t and not is_system(t)]
    except Exception:
        return conv.get("hr_msgs") or []


def build():
    PTH = paths()
    applied = load(os.path.join(PTH["data"], "applied.json"), [])
    convs = load(os.path.join(PTH["data"], "conversation_status.json"), [])
    versions = load(os.path.join(PTH["data"], "resume_versions.json"), [])
    interviews = load(os.path.join(PTH["data"], "interviews.json"), [])

    # 同一岗位多次投递只留最后一次成功
    latest = {}
    for a in applied:
        if not a.get("ok"):
            continue
        j = a.get("job") or {}
        if not j.get("id"):
            continue
        prev = latest.get(j["id"])
        if prev is None or (a.get("at") or "") >= (prev.get("at") or ""):
            latest[j["id"]] = a
    jobs = [a["job"] for a in latest.values()]

    # 会话 ↔ 岗位：全局一对一分配 + 匿名岗位兜底（同名逻辑在 matchlib.assign_full）
    conv_of_job, guessed_set = M.assign_full(convs, jobs)

    rows = []
    for ji, j in enumerate(jobs):
        a = latest[j["id"]]
        c = conv_of_job.get(ji)
        guessed = ji in guessed_set
        v = match_resume(j, versions)
        iv = [x for x in interviews
              if (x.get("company") or "") == (j.get("company") or "")]
        rows.append({
            "job_id": j["id"],
            "company": j.get("company"),
            "title": j.get("title"),
            "salary": j.get("salary"),
            "city": (j.get("city") or "") + (j.get("district") or ""),
            "score": a.get("score") or j.get("score"),
            "applied_at": a.get("at") or "",
            "greeting": (a.get("greeting") or "")[:160],
            "greeting_ok": bool(a.get("greeting_ok")),
            "url": j.get("url"),
            "hr_name": M.hr_name(j),
            "hr_title": j.get("boss_title"),
            "status": (c or {}).get("status", "unknown"),
            "hr_reply": " / ".join(_real_msgs(c))[:200],
            "peer": (c or {}).get("peer"),
            "guessed": guessed,
            "blocked": is_blocked_company(j.get("company"), prof().company_block,
                                          prof().job.get("block_anonymous_big_tech", True)),
            "resume_version": v.get("version") if v else None,
            "resume_pdf": v.get("pdf") if v else None,
            "resume_at": v.get("generated_at") if v else None,
            "interview": iv[0] if iv else None,
            "next": NEXT_ACTION.get((c or {}).get("status", "unknown")),
        })

    # 时间倒序（没有时间的排后面）
    rows.sort(key=lambda r: (r["applied_at"] or ""), reverse=True)

    # 有会话但没进投递表的（手动投的 / 早期没记录的）
    matched_convs = set(id(c) for c in conv_of_job.values())
    unlogged = [c for c in convs if id(c) not in matched_convs]
    return rows, unlogged


def render(rows, unlogged=None):
    n = len(rows)
    cnt = Counter(r["status"] for r in rows)
    lines = [
        f"# 投递台账 · {prof().name}",
        "",
        f"更新时间：{time.strftime('%Y-%m-%d %H:%M')}　·　共 **{n}** 个成功投递",
        "",
        "| 状态 | 数量 |",
        "|---|---|",
    ]
    for k in ("positive", "hold", "neutral", "reject", "no_reply", "unknown"):
        if cnt.get(k):
            lines.append(f"| {STATUS_CN[k]} | {cnt[k]} |")
    lines += [
        "",
        "## 明细",
        "",
        "| # | 公司 | 岗位 | 薪资 | 匹配 | 投递时间 | HR | 回复状态 | 简历版本 | 下一步 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(rows, 1):
        ver = f"v{r['resume_version']}" if r["resume_version"] else "默认"
        comp = r["company"]
        if r.get("guessed"):
            comp += "　✳"
        if r.get("blocked"):
            comp += "　⊘"
        lines.append(
            f"| {i} | {comp} | {r['title']} | {r['salary'] or ''} | "
            f"{r['score'] if r['score'] is not None else '—'} | {(r['applied_at'] or '')[:16]} | "
            f"{r['hr_name']} | {STATUS_CN[r['status']]} | {ver} | {r['next']} |")
    if any(r.get("guessed") for r in rows):
        lines += ["", "> ✳ 匿名岗位（如「某大型互联网公司」），会话里显示的是猎头公司名，按顺序推测对应，仅供参考。"]
    if any(r.get("blocked") for r in rows):
        n_blk = len([r for r in rows if r.get("blocked")])
        lines += ["", f"> ⊘ 命中黑名单的公司（{n_blk} 个）。已在配置里排除，**以后不再投这类公司**，"
                      "历史记录保留不删。"]

    pos = [r for r in rows if r["status"] == "positive"]
    if pos:
        lines += ["", "## 正向回复（已按 JD 重做简历）", ""]
        for r in pos:
            lines.append(f"### {r['company']} · {r['title']}")
            lines.append(f"- HR：{r['hr_name']}（{r['hr_title'] or ''}）")
            lines.append(f"- HR 原话：{r['hr_reply'] or '—'}")
            lines.append(f"- 简历：{('v%s · ' % r['resume_version']) if r['resume_version'] else ''}"
                         f"{os.path.basename(r['resume_pdf']) if r['resume_pdf'] else '未生成'}")
            lines.append(f"- 岗位链接：{r['url']}")
            lines.append(f"- 下一步：{r['next']}")
            lines.append("")

    rej = [r for r in rows if r["status"] == "reject"]
    if rej:
        lines += ["## 已婉拒（归档，不再跟进）", ""]
        for r in rej:
            lines.append(f"- {r['company']} · {r['title']}：{r['hr_reply']}")
        lines.append("")

    nr = [r for r in rows if r["status"] in ("no_reply", "unknown")]
    if nr:
        lines += ["## 未回复（48h 后二次触达一次）", ""]
        for r in nr:
            lines.append(f"- {r['company']} · {r['title']}（{(r['applied_at'] or '')[:16]}）")
        lines.append("")

    if unlogged:
        lines += ["## 有会话但没进投递表（手动投 / 早期未记录）", ""]
        for c in unlogged:
            lines.append(f"- {STATUS_CN.get(c.get('status'), c.get('status'))}　"
                         f"{c.get('peer', '')[:44]}　{(c.get('hr_msgs') or [''])[-1][:40]}")
        lines.append("")

    return "\n".join(lines)


def main():
    argv = sys.argv[1:]
    cli_slug = None
    if "--profile" in argv:
        i = argv.index("--profile")
        if i + 1 < len(argv):
            cli_slug = argv[i + 1]
    P = prof(cli_slug)
    PTH = paths()

    rows, unlogged = build()
    md = render(rows, unlogged)
    save(os.path.join(PTH["data"], "ledger.json"), rows)
    path = os.path.join(PTH["out"], "投递台账.md")
    os.makedirs(PTH["out"], exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(md)
    if "--print" in argv:
        print(md)
    else:
        print(f"人员：{P.name}（{P.slug}）")
        print(f"共 {len(rows)} 个投递，状态分布：{dict(Counter(r['status'] for r in rows))}")
        print("写入:", path)
        print("写入:", os.path.join(PTH["data"], "ledger.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
