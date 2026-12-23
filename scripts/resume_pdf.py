"""按岗位 JD 生成定制 PDF 简历（HTML → PDF）

**这个文件不含任何个人信息** —— 素材全部来自 profiles/<slug>/resume.json，
换人只要换配置，不用改代码。

PDF 渲染：优先用本机 Chrome（CDP 9222）的 printToPDF（与 Boss 登录同一个
浏览器实例，字体效果最接近真实投递）；Chrome 没开时自动回退到
Playwright 自带的 headless Chromium（bossbot venv 已装，无需任何系统依赖）。

用法（独立使用，不依赖 Boss 会话）：
  # 1) JD 纯文本（命令行）
  python resume_pdf.py --text "岗位职责……任职要求……" \
      --title "AI产品经理" --company "某公司" --profile <slug>
  # 2) JD 纯文本（管道）
  cat jd.txt | python resume_pdf.py --profile <slug>
  # 3) JD JSON（字段：title/company/salary/jd_desc/skills/…）
  python resume_pdf.py job.json --profile <slug>
  # 4) 缓存岗位 / 只要 HTML
  python resume_pdf.py cmft
  python resume_pdf.py --text "..." --out-html 预览.html
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import time

import cdp
import boss_cdp as B
import profile_loader as PL

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
PORT = 9222


# ---------------- 配置装载 ----------------
def content(profile=None):
    """把 resume.json 转成渲染用的结构，缺失字段给空值兜底"""
    p = profile or PL.load()
    r = p.resume or {}

    def pool(key):
        out = []
        for x in r.get(key) or []:
            if isinstance(x, dict):
                out.append(x)
        return out

    strength_pool = [(x.get("text", ""), list(x.get("keys") or []))
                     for x in pool("strength_pool")]
    experiences = [(e.get("company", ""), e.get("title", ""),
                    e.get("period", ""), e.get("desc", ""))
                   for e in pool("experiences")]
    projects = [(pj.get("name", ""), pj.get("role", ""),
                 [(it.get("k", ""), it.get("v", "")) for it in (pj.get("items") or [])],
                 list(pj.get("keys") or []))
                for pj in pool("projects")]
    skills = [(s.get("k", ""), s.get("v", "")) for s in pool("skills_rows")]

    titles = r.get("section_titles") or {}
    return {
        "basic": p.resume_basic(),
        "strength_pool": strength_pool,
        "experiences": experiences,
        "projects": projects,
        "skills": skills,
        "fin_keywords": r.get("fin_keywords") or ["金融", "银行", "金控", "保险", "证券"],
        "fin_force_row": r.get("fin_force_row") or "",
        "target_suffix": r.get("target_suffix") or "",
        "titles": {
            "match": titles.get("match", "与岗位的匹配点"),
            "strength": titles.get("strength", "个人优势"),
            "experience": titles.get("experience", "工作经历"),
            "project": titles.get("project", "项目经验"),
            "skill": titles.get("skill", "专业技能"),
            "extra": titles.get("extra", "证书与教育"),
        },
        "certs": p.data.get("certifications") or [],
        "edu": p.data.get("education") or [],
        "profile": p,
    }


# ---------------- 打分排序 ----------------
def _hits(keys, text):
    """命中数 + 长词加权（避免「数据」这种 2 字泛词压过「数据治理」）"""
    n = 0.0
    for k in keys:
        if k and k in text:
            w = 1.0 + min(len(k), 5) * 0.12
            if len(k) <= 2:          # 泛词降权：数据 / 模型 / 平台 / 客户
                w *= 0.55
            n += w
    return n


def _rank(pool, jd, hr="", keep=None, tie=0.0):
    """按 JD 命中排序；HR 原话里的词加权（HR 说出口 = 真需求）"""
    scored = []
    for i, item in enumerate(pool):
        keys = item[-1]
        s = _hits(keys, jd) + _hits(keys, hr) * 1.6 + (len(pool) - i) * tie
        scored.append((s, i, item))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if keep:
        scored = scored[:keep]
    return [it for _, _, it in scored]


def compose(job, hr_texts=None, profile=None, C=None):
    """按 JD（+ HR 原话）组装这一版简历的内容

    返回 {strengths, projects, exp_order, order}
    「与岗位的匹配点」独立章节已移除，JD 适配只体现在：
      - 工作经历：按 JD 相关度重排（exp_order）
      - 项目经验：按 JD 相关度重排（projects / order）
      - 个人优势：按 JD 选用（strengths）
    """
    C = C or content(profile)
    jd = ((job.get("title") or "") + " " +
          (job.get("jd_desc") or "") + " " +
          " ".join(job.get("skills") or [])).lower()
    hr = " ".join(hr_texts or []).lower()
    hr = (hr + " " + hr) if hr else ""

    strengths = [s for s, _ in _rank(C["strength_pool"], jd, hr, keep=6, tie=0.4)]

    # 工作经历：按 JD / HR 词在经历文本里的命中数打分，相关度高的排前面
    # （经历本身没有 keys，直接拿 JD/HR 的词去经历正文里数命中）
    q_tokens = _query_tokens(jd + " " + hr)
    exp_scored = []
    for i, (c_, t, d, desc) in enumerate(C["experiences"]):
        txt = (c_ + " " + t + " " + d + " " + desc).lower()
        exp_scored.append((_hits(q_tokens, txt), i))
    # 分数相同保持原顺序（近期在前）
    exp_order = sorted(range(len(exp_scored)),
                       key=lambda i: (-exp_scored[i][0], i))

    projs = []
    for name, role, items, keys in C["projects"]:
        projs.append((_hits(keys, jd) + _hits(keys, hr) * 1.6, name, role, items))
    # 全部保留、只按 JD 重排（分数相同则保持「近期项目在前」的原始顺序）
    order = sorted(range(len(projs)), key=lambda i: (-projs[i][0], i))
    projects = [(projs[i][1], projs[i][2], projs[i][3]) for i in order]

    return {"strengths": strengths, "projects": projects,
            "exp_order": exp_order, "order": [projs[i][1] for i in order]}


def _query_tokens(text):
    """把 JD/HR 文本拆成可匹配的 token：ASCII 词（≥2）+ 中文相邻 bigram"""
    text = (text or "").lower()
    toks = []
    for w in re.findall(r"[a-z0-9]+", text):
        if len(w) >= 2:
            toks.append(w)
    for seg in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(seg) == 1:
            toks.append(seg)
        else:
            for i in range(len(seg) - 1):
                toks.append(seg[i:i + 2])
    return toks


def build_html(job, hr_texts=None, profile=None):
    C = content(profile)
    basic = C["basic"]
    c = compose(job, hr_texts, C=C)
    strengths, projects, exp_order = c["strengths"], c["projects"], c["exp_order"]
    target = job.get("title") or basic.get("title") or "产品经理"
    company = job.get("company") or ""
    T = C["titles"]

    def esc(s):
        return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    strength_html = "".join(f"<li>{esc(s)}</li>" for s in strengths)

    exp_html = ""
    for i in exp_order:
        c_, t, d, desc = C["experiences"][i]
        exp_html += (f"<div class='exp'><div class='exp-h'><b>{esc(c_)}</b><span>{esc(t)}</span>"
                     f"<em>{esc(d)}</em></div><p>{esc(desc)}</p></div>")

    proj_html = ""
    for name, role, items in projects:
        proj_html += (f"<div class='proj'><div class='proj-h'><b>{esc(name)}</b>"
                      f"<span>{esc(role)}</span></div>")
        for k, v in items:
            proj_html += f"<p><b>{esc(k)}：</b>{esc(v)}</p>"
        proj_html += "</div>"

    skill_html = "".join(
        f"<tr><td class='k'>{esc(k)}</td><td>{esc(v)}</td></tr>" for k, v in C["skills"])

    # 证书 + 教育：从 profile 拼，不再写死
    extra_lines = [esc(x) for x in C["certs"]]
    for e in C["edu"]:
        parts = [e.get("school", ""), e.get("major", ""), e.get("degree", ""),
                 e.get("duration", "")]
        extra_lines.append(esc("　".join(p for p in parts if p)))
    extra_html = "<br>\n".join(x for x in extra_lines if x) or "—"

    contact = "　·　".join(esc(basic.get(k, "")) for k in ("city", "phone", "email", "gender")
                          if basic.get(k))
    suffix = f"　|　{esc(C['target_suffix'])}" if C["target_suffix"] else ""

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{esc(basic.get('name', ''))}-{esc(target)}-简历</title>
<style>
  @page {{ size: A4; margin: 10mm 12mm 9mm 12mm; }}
  * {{ box-sizing: border-box; }}
  body {{ font-family: -apple-system, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
         color: #1a1a1a; font-size: 9.1pt; line-height: 1.42; margin: 0; }}
  .name {{ font-size: 18pt; font-weight: 700; letter-spacing: 1px; }}
  .role {{ font-size: 11pt; color: #0b6bcb; font-weight: 600; margin-left: 8px; }}
  .contact {{ color: #555; font-size: 9.4pt; margin-top: 4px; }}
  .target {{ margin-top: 6px; font-size: 9.8pt; color: #0b6bcb;
            background: #f0f6ff; border-left: 3px solid #0b6bcb; padding: 4px 8px; }}
  h2 {{ font-size: 10.2pt; margin: 6px 0 3px; padding-bottom: 2px;
       border-bottom: 1.4px solid #0b6bcb; color: #0b3f7a;
       page-break-after: avoid; break-after: avoid; }}
  table {{ width: 100%; border-collapse: collapse; }}
  table td {{ vertical-align: top; padding: 1.5px 6px 1.5px 0; font-size: 8.8pt; }}
  td.k {{ width: 30%; color: #0b3f7a; font-weight: 600; padding-right: 8px; }}
  tr + tr td {{ border-top: 1px solid #eef1f5; }}
  ul {{ margin: 4px 0 0; padding-left: 17px; }}
  li {{ margin-bottom: 1.5px; font-size: 8.8pt; }}
  .exp {{ margin-bottom: 5px; }}
  .exp-h {{ display: flex; align-items: baseline; gap: 8px; }}
  .exp-h b {{ font-size: 10.2pt; }}
  .exp-h span {{ color: #444; }}
  .exp-h em {{ margin-left: auto; color: #666; font-style: normal; font-size: 9.4pt; }}
  .exp p {{ margin: 0.5px 0 0; color: #333; font-size: 8.8pt; }}
  .proj {{ margin-bottom: 4px; page-break-inside: avoid; }}
  .proj-h {{ margin-bottom: 1px; }}
  .proj-h b {{ font-size: 10.2pt; }}
  .proj-h span {{ color: #666; font-size: 9.2pt; margin-left: 8px; }}
  .proj p {{ margin: 0; font-size: 8.5pt; line-height: 1.36; color: #2b2b2b; }}
  .proj p b {{ color: #0b3f7a; }}
  .foot {{ margin-top: 8px; font-size: 9.4pt; color: #333; }}
</style></head><body>

<div class="name">{esc(basic.get('name', ''))}<span class="role">{esc(basic.get('title', ''))}</span></div>
<div class="contact">{contact}</div>
<div class="target">求职意向：{esc(target)}{('（' + esc(company) + '）') if company else ''}{suffix}</div>

<h2>{esc(T['strength'])}</h2>
<ul>{strength_html}</ul>

<h2>{esc(T['experience'])}</h2>
{exp_html}

<h2>{esc(T['project'])}</h2>
{proj_html}

<h2>{esc(T['skill'])}</h2>
<table>{skill_html}</table>

<h2>{esc(T['extra'])}</h2>
<div class="foot">
{extra_html}
</div>

</body></html>"""


def render_pdf(html, pdf_path, title="resume", profile=None):
    """HTML → PDF。优先 CDP（Chrome 9222），连不上自动回退 Playwright 无头 Chromium。

    返回 (pdf_path, renderer)，renderer 为 "cdp" 或 "playwright"。
    """
    p = profile or PL.load()
    os.makedirs(os.path.dirname(pdf_path), exist_ok=True)
    tmp_dir = p.out_dir("_tmp")
    tmp_html = os.path.join(tmp_dir, f"_resume_{title}.html")
    with open(tmp_html, "w", encoding="utf-8") as f:
        f.write(html)

    try:
        t = cdp.open_page("file://" + tmp_html, p.cdp_port)
        pg = cdp.attach(t, network=False)
    except Exception:
        t = pg = None      # Chrome 没开（或开标签失败）→ 走 Playwright

    if pg is not None:
        try:
            for _ in range(20):
                if pg.evaluate("document.readyState") == "complete":
                    break
                time.sleep(0.3)
            time.sleep(0.8)
            r = pg.send("Page.printToPDF", {
                "printBackground": True,
                "preferCSSPageSize": True,
                "marginTop": 0, "marginBottom": 0, "marginLeft": 0, "marginRight": 0,
            })
            data = base64.b64decode(r["data"])
            with open(pdf_path, "wb") as f:
                f.write(data)
            return pdf_path, "cdp"
        finally:
            pg.close()
            B.close_all_pages()

    # 回退：Playwright headless Chromium（独立实例，不碰 Boss 那个 Chrome）
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        try:
            pg2 = b.new_page()
            pg2.goto("file://" + tmp_html, wait_until="load")
            pg2.wait_for_timeout(400)
            pg2.pdf(path=pdf_path, print_background=True,
                    margin={"top": 0, "bottom": 0, "left": 0, "right": 0})
        finally:
            b.close()
    return pdf_path, "playwright"


def make(job, tag=None, hr_texts=None, profile=None):
    p = profile or PL.load()
    html = build_html(job, hr_texts, profile=p)
    safe = "".join(ch for ch in f"{p.name}-{(job.get('title') or '简历')}"
                   if ch.isalnum() or ch in "-_（）()")
    tag = tag or safe
    pdf = os.path.join(p.out_dir("resumes"), f"{tag}.pdf")
    path, renderer = render_pdf(html, pdf, title=tag[:40], profile=p)
    if renderer == "playwright":
        print("      （CDP 不可用，已用 Playwright 无头 Chromium 渲染）")
    return path


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(
        description="按岗位 JD 定制简历（素材来自 profiles/<slug>/，代码零个人信息）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
               "  python resume_pdf.py --text '岗位职责…任职要求…' --title AI产品经理 --profile <slug>\n"
               "  cat jd.txt | python resume_pdf.py --profile <slug>\n"
               "  python resume_pdf.py job.json --profile <slug> --tag 我的标签\n"
               "  python resume_pdf.py cmft          # 用缓存的招商金科岗位试跑")
    ap.add_argument("job", nargs="?",
                    help="JD JSON 文件；或关键字 cmft（用 data/job_cmft.json 试跑）；缺省时读 --text 或管道")
    ap.add_argument("--text", help="JD 纯文本（直接给一段岗位描述）")
    ap.add_argument("--title", help="岗位名称（--text 时建议给；不给则用简历求职意向兜底）")
    ap.add_argument("--company", default="", help="公司名（可选）")
    ap.add_argument("--salary", default="", help="薪资（可选，如 30-45K）")
    ap.add_argument("--tag", help="PDF 文件名标签（默认 姓名-岗位-日期）")
    ap.add_argument("--out-html", help="同时把排好版的 HTML 存到该路径")
    ap.add_argument("--profile", help="人员 slug（默认按 BOSS_PROFILE 或唯一 profile）")
    a = ap.parse_args()

    p = PL.load(a.profile)
    print(f"人员：{p.name}（{p.slug}）")

    job = None
    if a.job:
        src = (os.path.join(DATA, "job_cmft.json") if a.job == "cmft" else a.job)
        job = json.load(open(src, encoding="utf-8"))
    else:
        text = a.text
        if text is None and not sys.stdin.isatty():
            text = sys.stdin.read()
        if not (text or "").strip():
            ap.error("需要 JD：给 --text、管道输入，或一个 JD JSON 文件")
        job = {"jd_desc": text.strip(), "title": a.title or "",
               "company": a.company or "", "salary": a.salary or ""}
        if not job["title"]:
            job["title"] = p.title
            print("      （未给 --title，用求职意向兜底）")

    tag = a.tag or f"{p.name}-{(job.get('title') or '定制简历')}-{time.strftime('%Y%m%d')}"
    c = compose(job, profile=p)
    print("项目顺序:", " → ".join(c["order"][:4]), "…")

    if a.out_html:
        os.makedirs(os.path.dirname(os.path.abspath(a.out_html)), exist_ok=True)
        with open(a.out_html, "w", encoding="utf-8") as f:
            f.write(build_html(job, profile=p))
        print("HTML:", a.out_html)

    path, renderer = render_pdf(build_html(job, profile=p),
                                os.path.join(p.out_dir("resumes"), f"{tag}.pdf"),
                                title=tag[:40], profile=p)
    print("生成:", path, os.path.getsize(path), "bytes", f"({renderer})")
