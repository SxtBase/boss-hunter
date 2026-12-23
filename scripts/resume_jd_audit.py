#!/usr/bin/env python3
"""简历 × JD 逐岗核对（只读分析，不改 Boss 上任何东西）

做三件事：
  1. 从已生成的定制 PDF 里抽正文（pypdf + NFKC 归一，Kangxi 部首→标准汉字）
  2. 用能力词典把 JD 拆成「要求项」，逐项在简历正文里找证据 → 命中 / 缺失
  3. 输出机器可读 JSON（供 HTML 报告和人工复核用）

用法：
  python resume_jd_audit.py --profile <slug>
  → data/<slug>/resume_jd_audit.json
"""
from __future__ import annotations

import json
import os
import re
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")

from pypdf import PdfReader

# ---------------- 能力词典 ----------------
# key = 概念名；val = 在文本里出现的任一写法（小写匹配）
CONCEPTS = {
    "大模型/LLM": ["大模型", "llm", "基础模型", "语言模型"],
    "智能体/Agent": ["智能体", "agent", "multi-agent", "子agent", "主agent"],
    "RAG/检索增强": ["rag", "检索增强", "知识库问答", "召回"],
    "Prompt/提示工程": ["prompt", "提示词", "提示工程"],
    "上下文工程": ["上下文工程", "context engineering", "上下文管理", "记忆体系", "记忆模块", "memory"],
    "工具链/Function Calling": ["工具链", "function calling", "tool use", "工具调用", "toolcall"],
    "Eval/评测体系": ["eval", "评测", "测评", "评估基准", "harness", "测试集", "badcase", "bad case"],
    "自校验/对齐": ["自校验", "自修复", "对齐", "多轮对齐"],
    "人机协同/HITL": ["hitl", "人机协同", "人机协作"],
    "微调/模型训练": ["微调", "fine-tune", "finetune", "sft", "训练模型", "lora"],
    "多模态": ["多模态", "文生图", "文生视频", "图文", "语音", "音视频", "视频生成"],
    "生成式AI/AIGC": ["生成式", "aigc", "genai", "文生"],
    "工作流编排": ["工作流", "workflow", "编排", "调度"],
    "内容创作/创意工具": ["内容创作", "创作", "创意", "编辑", "画布", "素材"],
    "数据分析": ["数据分析", "数据驱动", "指标体系", "ab test", "abtest", "埋点", "数据飞轮"],
    "数据治理": ["数据治理", "数据标准", "元数据", "数据资产", "数据质量"],
    "产品规划": ["产品规划", "路线图", "roadmap", "产品策略", "产品架构", "产品体系"],
    "需求分析/PRD": ["需求分析", "prd", "需求文档", "需求梳理", "用户研究", "用户洞察"],
    "项目管理": ["项目管理", "项目推进", "跨部门", "敏捷", "排期", "交付管理", "规模化交付"],
    "ToB/企业服务": ["tob", "to b", "企业服务", "b端", "政企", "客户现场", "大客户", "行业落地"],
    "ToC/用户产品": ["toc", "to c", "c端", "用户增长", "用户体验", "移动端", "app", "交互设计"],
    "商业化/变现": ["商业化", "变现", "营收", "付费", "商业模式", "roi"],
    "私有化/合规": ["私有化", "信创", "合规", "等保", "国产化"],
    "金融行业": ["金融", "银行", "证券", "保险", "财富", "资管", "风控"],
    "工业/制造": ["工业", "制造", "生产", "能源", "电力", "设备", "现场"],
    "医疗/生命科学": ["医疗", "医药", "临床", "生命科学"],
    "教育行业": ["教育", "学习", "课程", "题库"],
    "电商/零售": ["电商", "电子商务", "零售", "商家", "商城"],
    "硬件/算力": ["服务器", "算力", "gpu", "硬件", "芯片", "一体机"],
    "供应链/硬件选型": ["供应链", "npi", "evt", "dvt", "pvt", "试产", "量产",
                        "光模块", "网卡", "ssd", "部件参数", "整机", "供应商",
                        "部件选型", "硬件选型", "整机选型"],
    "API产品化": ["api", "开放平台", "接口规范", "计费", "配额", "能力包"],
    "解决方案/售前": ["解决方案", "售前", "poc", "方案输出", "标杆项目"],
    "出海/海外市场": ["出海", "海外", "欧美", "国际化", "海外市场"],
    "娱乐/社交内容": ["娱乐", "社交", "游戏", "短剧", "动画", "影视"],
    "3D/具身": ["3d", "具身", "机器人", "动作捕捉", "重建", "空间计算", "物理世界"],
    "团队管理": ["团队管理", "带团队", "管理团队", "组建团队", "10人", "带过"],
    "英语能力": ["英语", "english", "英文"],
    "技术背景": ["研发", "开发经验", "技术背景", "代码", "编程", "计算机"],
    "SQL/取数": ["sql", "取数", "查询"],
}

# JD 里出现这些词说明「要有相关经验/做过」，用来判断是否属于硬要求
HARD_HINT = ("要求", "必须", "熟悉", "精通", "具备", "年以上", "至少", "优先")


def norm(s):
    """Kangxi 部首等兼容字符 → 标准汉字；全角 → 半角"""
    return unicodedata.normalize("NFKC", s or "")


def pdf_text(path):
    """抽 PDF 正文。返回 (正文, 是否可读)

    ⚠️ 必须剔掉简历头部的「求职意向：<岗位>（<公司>）」那一行 ——
    那行是渲染时按 JD 填进去的，如果参与匹配，岗位标题里的词（服务器/芯片/3D…）
    会 100% 假命中，把匹配分刷高。这是本脚本最容易骗过自己的一处。
    """
    try:
        r = PdfReader(path)
        raw = norm("\n".join((p.extract_text() or "") for p in r.pages))
    except Exception as e:
        return f"[PDF 读取失败: {e}]", False
    lines = []
    for ln in raw.split("\n"):
        if ln.strip().startswith("求职意向"):
            continue
        lines.append(ln)
    return "\n".join(lines), True


def concept_hits(text):
    """返回 {概念: 命中次数}"""
    t = (text or "").lower()
    out = {}
    for name, variants in CONCEPTS.items():
        n = sum(t.count(v) for v in variants)
        if n:
            out[name] = n
    return out


def jd_sentences(jd):
    """JD 拆句（去空行、编号）"""
    jd = norm(jd)
    parts = re.split(r"[\n。；;]+", jd)
    out = []
    for p in parts:
        p = re.sub(r"^\s*\d+[\.、）)]\s*", "", p).strip()
        p = re.sub(r"^[【\[]?[^】\]]{0,10}[】\]]?\s*", "", p) if len(p) < 8 else p
        if len(p) >= 8:
            out.append(p)
    return out


def exp_requirement(jd):
    """从 JD 里抠经验年限要求：'5年以上' '3-5年' '8年+'"""
    jd = norm(jd)
    m = re.search(r"(\d+)\s*[-~至]\s*(\d+)\s*年", jd)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+)\s*年(?:以上|\+|及以上)", jd)
    if m:
        return int(m.group(1)), None
    return None, None


def audit_one(entry, pdf_path, resume_years=12):
    jd = " ".join(filter(None, [
        entry.get("title") or "", entry.get("jd_desc") or "",
        " ".join(entry.get("jd_tags") or []),
    ]))
    rt = ""
    pdf_ok = False
    if os.path.exists(pdf_path):
        rt, pdf_ok = pdf_text(pdf_path)
    jd_c = concept_hits(jd)
    cv_c = concept_hits(rt)

    matched = sorted([k for k in jd_c if k in cv_c], key=lambda k: -jd_c[k])
    missing = sorted([k for k in jd_c if k not in cv_c], key=lambda k: -jd_c[k])
    # 简历里有、JD 没提（可能没被用上，属于"白写"或差异化点）
    extra = sorted([k for k in cv_c if k not in jd_c], key=lambda k: -cv_c[k])

    lo, hi = exp_requirement(jd)
    exp_note = None
    if lo:
        ok = resume_years >= lo
        exp_note = {"jd_min": lo, "jd_max": hi, "resume_years": resume_years, "ok": ok}

    # 置信度：JD 里能识别出的能力维度太少 → 关键词核对不可靠，只给参考
    n_jd = len(jd_c)
    if n_jd < 3:
        confidence = "低"
        score = None
    elif n_jd < 6:
        confidence = "中"
        score = round(len(matched) / n_jd * 100)
    else:
        confidence = "高"
        score = round(len(matched) / n_jd * 100)

    return {
        "id": entry["id"],
        "company": entry.get("company"),
        "title": entry.get("title"),
        "salary": entry.get("salary"),
        "url": entry.get("url"),
        "pdf": os.path.basename(pdf_path) if os.path.exists(pdf_path) else None,
        "pdf_chars": len(rt),
        "jd_chars": len(entry.get("jd_desc") or ""),
        "jd_dimensions": n_jd,
        "confidence": confidence,
        "score": score,
        "matched": matched,
        "missing": missing,
        "extra": extra,
        "exp": exp_note,
        "jd_points": entry.get("jd_points") or [],
        "jd_desc": entry.get("jd_desc") or "",
        "jd_sentences": jd_sentences(entry.get("jd_desc") or "")[:14],
    }


def career_years(P):
    """从 experiences 的 period 算总工龄（最早起始年 → 今年）"""
    years = []
    for e in (P.resume or {}).get("experiences") or []:
        m = re.match(r"\s*(\d{4})[.\-/年]", e.get("period") or "")
        if m:
            years.append(int(m.group(1)))
    if not years:
        return 12
    import time as _t
    return max(1, _t.localtime().tm_year - min(years))


def main():
    import profile_loader as PL
    argv = sys.argv[1:]
    slug = None
    if "--profile" in argv:
        i = argv.index("--profile")
        if i + 1 < len(argv):
            slug = argv[i + 1]
    P = PL.load(slug)
    yrs = career_years(P)

    led_path = os.path.join(DATA, P.slug, "collected_jobs.json")
    led = json.load(open(led_path, encoding="utf-8"))
    rdir = P.out_dir("resumes")

    rows = []
    for jid, e in led.items():
        base = f"{e.get('company') or ''}_{e.get('title') or ''}"
        safe = re.sub(r"[^\w\u4e00-\u9fff\-_（）()]", "_", base).strip("_")
        pdf = os.path.join(rdir, f"{safe}定制简历"[:30] + ".pdf")
        rows.append(audit_one(e, pdf, resume_years=yrs))

    rows.sort(key=lambda r: (-(r["score"] if r["score"] is not None else -1), -r["jd_dimensions"]))
    out = {"profile": P.slug, "count": len(rows), "career_years": yrs, "rows": rows}
    path = os.path.join(DATA, P.slug, "resume_jd_audit.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    print(f"人员 {P.name}（{P.slug}）　工龄 {yrs} 年　核对 {len(rows)} 岗")
    for r in rows:
        sc = f"{r['score']:3d}%" if r["score"] is not None else " n/a "
        print(f"  {sc} [{r['confidence']}] {(r['company'] or '')[:14]:16} {(r['title'] or '')[:24]:26} "
              f"命中{len(r['matched']):2d} 缺{len(r['missing']):2d} 缺项={','.join(r['missing'][:4])}")
    print("写入:", path)


if __name__ == "__main__":
    main()
