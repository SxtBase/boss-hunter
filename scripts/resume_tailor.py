"""针对高分岗位「改写简历」→ 生成 v2 定制 PDF

和 resume_pdf.make 的区别：
  resume_pdf.make 只做「重排 + 选优势」（不新增内容）；
  本脚本额外在求职意向下方插一段「与岗位的对齐要点」——
  每一条都从简历已有的项目/优势原文里取证据，**不编造经历**，
  只把 JD 关心、但原文没突出写的维度显式点出来（解决"做过但没写"的假缺失）。

用法：
  python resume_tailor.py --profile <slug> --ids <id1,id2,...>
  python resume_tailor.py --profile <slug> --top 70      # 匹配度 >= 70 的全部改写
"""
from __future__ import annotations

import json
import os
import re
import sys

import resume_jd_audit as A
import resume_pdf as R
import profile_loader as PL

ROOT = R.ROOT
DATA = R.DATA


def _flat_corpus(C):
    """简历里所有可用作证据的原文片段：[(来源标签, 文本)]"""
    out = []
    for s, _keys in C["strength_pool"]:
        if s:
            out.append(("优势", s))
    for name, role, items, keys in C["projects"]:
        for k, v in items:
            out.append((f"{name}", f"{k}：{v}"))
    for c_, t, d, desc in C["experiences"]:
        if desc:
            out.append((f"{c_}", desc))
    return out


def _evidence(dim, corpus, used):
    """在简历原文里找该维度证据最强的片段（项目条目优先于泛泛的优势句）"""
    syns = [s.lower() for s in A.CONCEPTS.get(dim, [])]
    best = (0, None, None)
    for tag, text in corpus:
        if text in used:          # 同一句不要复用，否则每条要点看起来都一样
            continue
        low = text.lower()
        n = sum(1 for s in syns if s in low)
        if not n:
            continue
        w = n * (2.0 if tag != "优势" else 1.0)
        if w > best[0]:
            best = (w, tag, text)
    return best if best[0] else None


def _clip(text, n=56):
    """截到句读处，避免出现「能判断什么场景适合用」这种半句"""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= n:
        return text.rstrip("，；、 ")
    cut = max(text.rfind(p, 0, n) for p in "。；;、，,")
    if cut >= 18:
        return text[:cut].rstrip("，；、 ")
    return text[:n] + "…"


def align_points(row, C, limit=3):
    """从「JD 要求 ∩ 简历有证据」里挑最值得前置的几条"""
    corpus = _flat_corpus(C)
    dims = list(row.get("matched") or [])
    # 硬能力维度优先，行业/语言类维度放后面
    soft = ("金融行业", "工业/制造", "教育行业", "电商/零售", "医疗/生命科学",
            "娱乐/社交内容", "出海/海外市场", "英语能力", "技术背景")
    dims.sort(key=lambda d: (d in soft, -len(d)))
    out, used = [], set()
    for d in dims:
        ev = _evidence(d, corpus, used)
        if not ev:
            continue
        _, tag, text = ev
        used.add(text)
        out.append({"dim": d, "from": tag, "text": _clip(text)})
        if len(out) >= limit:
            break
    return out


def build(job, row, profile):
    C = R.content(profile)
    html = R.build_html(job, None, profile=profile)
    pts = align_points(row, C)
    if pts:
        items = "".join(
            f"<li><b>{p['dim']}</b>　{p['text']}</li>" for p in pts)
        block = (f'<div class="align"><div class="align-t">与本岗位的对齐要点</div>'
                 f'<ul>{items}</ul></div>')
        # 插在「求职意向」条之后，让 HR 第一眼就看到
        m = re.search(r'(<div class="target">.*?</div>)', html, re.S)
        if m:
            html = html.replace(m.group(1), m.group(1) + block, 1)
        html = html.replace(
            "</style>",
            ".align{margin-top:5px;background:#fbfcfe;border:1px solid #e3ecf9;"
            "border-radius:3px;padding:4px 8px}\n"
            ".align-t{font-size:9.2pt;font-weight:700;color:#0b3f7a;margin-bottom:1px}\n"
            ".align ul{margin:2px 0 0;padding-left:16px}\n"
            ".align li{font-size:8.6pt;margin-bottom:1px}\n"
            ".align li b{color:#0b6bcb}\n</style>", 1)
    return html, pts


def main():
    argv = sys.argv[1:]
    slug = None
    if "--profile" in argv:
        slug = argv[argv.index("--profile") + 1]
    P = PL.load(slug)

    audit_path = os.path.join(DATA, P.slug, "resume_jd_audit.json")
    led_path = os.path.join(DATA, P.slug, "collected_jobs.json")
    audit = json.load(open(audit_path, encoding="utf-8"))
    led = json.load(open(led_path, encoding="utf-8"))

    rows = audit["rows"]
    if "--ids" in argv:
        want = set(argv[argv.index("--ids") + 1].split(","))
        rows = [r for r in rows if r["id"] in want]
    elif "--top" in argv:
        th = float(argv[argv.index("--top") + 1])
        rows = [r for r in rows if (r.get("score") or 0) >= th]

    out = []
    for r in rows:
        e = led.get(r["id"])
        if not e:
            print("  跳过（台账无此岗）:", r.get("company"))
            continue
        job = dict(e)
        job.setdefault("tags", e.get("jd_tags") or [])
        html, pts = build(job, r, P)
        base = f"{job.get('company') or ''}_{job.get('title') or ''}"
        safe = re.sub(r"[^\w\u4e00-\u9fff\-_（）()]", "_", base).strip("_")
        tag = (safe[:24] + "定制简历v2")[:32]
        pdf = os.path.join(P.out_dir("resumes"), tag + ".pdf")
        R.render_pdf(html, pdf, title=tag[:40], profile=P)
        out.append({"id": r["id"], "company": job.get("company"), "title": job.get("title"),
                    "score": r.get("score"), "pdf": pdf, "align": pts,
                    "url": job.get("url"), "salary": job.get("salary")})
        print(f"  v2 {r.get('score')}% {job.get('company','')[:14]} · {job.get('title','')[:18]}")
        for p in pts:
            print(f"      · {p['dim']} ← {p['text'][:44]}")

    path = os.path.join(DATA, P.slug, "tailored_v2.json")
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("写入:", path, "共", len(out), "份")


if __name__ == "__main__":
    main()
