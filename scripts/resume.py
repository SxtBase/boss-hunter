"""
简历定制引擎 —— 根据 JD 关键词对候选人画像做重排与改写。

输入: profile dict, job dict(含 jd_desc)
输出: 定制后的纯文本简历(str)，可直接粘贴到 Boss 简历/对话附件。

匹配算法(无外部依赖):
  1. 从 JD 抽取关键词(技术/产品/行业词，按权重)
  2. 给 profile 每个经历/技能/亮点打分(命中关键词数 x 权重)
  3. 摘要按 JD 重组: 命中词优先 + 通用强项
  4. 经历/项目按相关性降序排列
  5. 渲染成结构化简历文本
"""
from __future__ import annotations
import re, json

# 关键词权重库：命中的 JD 词越"硬"权重越高
WEIGHTS = {
    # 大模型/AI
    "llm":3,"gpt":3,"chatgpt":3,"大模型":3,"生成式":3,"aigc":3,"transformer":3,
    "rag":2.5,"检索增强":2.5,"向量":2.5,"embedding":2.5,"向量库":2.5,
    "智能问数":2.5,"数据问答":2,"nl2sql":2,"本体":2,"ontology":2,"私有化":1.5,"信创":1.5,
    "agent":2.5,"智能体":2.5,"多模态":2.5,"mcp":2,"prompt":2,"提示词":2,
    "微调":2,"finetune":2,"sft":2,"强化学习":2,"rl":2,
    "机器学习":1.5,"深度学习":1.5,"nlp":1.5,"自然语言":1.5,"计算机视觉":1.5,
    "推荐":1.5,"搜索":1.5,"算法":1.5,"模型":1.5,"评估":1.5,
    # 产品
    "产品经理":2.5,"pm":2.5,"产品规划":2,"产品策略":2,"需求分析":2,"需求":1.5,
    "原型":1.5,"axure":1.5,"figma":1.5,"交互":1.5,"用户研究":1.5,"用研":1.5,
    "用户体验":1.5,"增长":1.5,"增长策略":1.5,"商业化":1.5,"变现":1.5,
    "okk":2,"okr":2,"路线图":1.5,"产品路线图":1.5,"立项":1.5,"0-1":1.5,"从0到1":1.5,
    # 项目
    "项目经理":2.5,"项目管理":2,"pmo":2,"敏捷":1.5,"agile":1.5,"scrum":1.5,
    "里程碑":1.5,"排期":1.5,"交付":1.5,"跨部门":1.5,"协调":1.5,"统筹":1.5,
    "风险":1.5,"甘特":1.5,
    # 行业/职能
    "金融":1.5,"银行":1.5,"互联网":1,"SaaS":1.5,"B端":1.5,"B2B":1.5,
    "C端":1.5,"B2C":1.5,"企业服务":1.5,"消费":1,"电商":1,"toB":1.5,"toC":1.5,
    # 通用能力
    "数据":1.5,"分析":1.5,"SQL":1.5,"python":1.5,"ab测试":1.5,"实验":1.5,
    "沟通":1,"领导":1.5,"团队":1,"管理":1.5,"领导力":1.5,"领导":1.5,
    "英语":1,"商务":1.5,"谈判":1.5,"销售":1,
}

def extract_keywords(jd_text: str) -> dict:
    """从 JD 文本中抽取关键词及其权重"""
    if not jd_text: return {}
    t = jd_text.lower()
    found = {}
    for kw, w in WEIGHTS.items():
        if kw in t:
            found[kw] = w
    # 也抓 JD 里的引号/反引号里的词(可能是具体技术栈)
    for m in re.findall(r'["“”\']([^"“”\']{2,20})["“”\']', jd_text):
        m2 = m.strip()
        if len(m2) >= 2 and m2 not in found:
            found[m2] = 1.0
    return found

def _score(text: str, kws: dict) -> float:
    if not text: return 0.0
    t = text.lower()
    s = 0.0
    for kw, w in kws.items():
        if kw in t:
            s += w
    return s

def customize(profile: dict, job: dict) -> str:
    jd = job.get("jd_desc") or ""
    kws = extract_keywords(jd)

    # 1. 给各经历/项目/亮点打分排序
    def sort_by_relevance(items):
        return sorted(items, key=lambda x: -_score(
            " ".join([str(x.get("company","")), str(x.get("name","")),
                      " ".join(x.get("highlights",[]) if isinstance(x.get("highlights"),list) else []),
                      " ".join(x.get("achievements",[]) if isinstance(x.get("achievements"),list) else [])]),
            kws))
    exps = sort_by_relevance(profile.get("experiences", []))
    projs = sort_by_relevance(profile.get("projects", []))

    # 2. 技能: 命中的放前面
    skills = list(profile.get("skills", []))
    hit_skills = [s for s in skills if _score(s, kws) > 0]
    other_skills = [s for s in skills if s not in hit_skills]
    skills_ordered = hit_skills + other_skills

    # 3. 高亮亮点: 命中的放前面
    hits = [h for h in profile.get("highlights", []) if _score(h, kws) > 0]
    others = [h for h in profile.get("highlights", []) if h not in hits]
    highlights = (hits + others)[:5]

    # 4. 摘要: 基于 JD 重组
    summary = _build_summary(profile, job, kws)

    return render(profile, job, summary, skills_ordered, exps, projs, highlights)

def _build_summary(profile, job, kws):
    """重写个人摘要，使 JD 命中词自然融入"""
    b = profile.get("basic", {})
    base = profile.get("summary") or b.get("title","")
    # 从 profile 里选跟 JD 最相关的 2 条亮点拼进摘要
    hits = [h for h in profile.get("highlights", []) if _score(h, kws) > 0][:2]
    if not hits and profile.get("highlights"):
        hits = profile["highlights"][:2]
    parts = [base]
    if job.get("company"):
        parts.insert(0, f"应聘【{job.get('company')}】{job.get('title') or ''}".strip())
    if hits:
        parts.append("近期代表成果: " + "；".join(h[:60] for h in hits))
    return "\n\n".join(p.strip() for p in parts if p)

def render(profile, job, summary, skills, exps, projs, highlights):
    b = profile.get("basic", {})
    out = []
    out.append(f"{b.get('name','')}  |  {b.get('title','')}  |  {b.get('city','')}")
    out.append(f"电话: {b.get('phone','')}   邮箱: {b.get('email','')}   微信: {b.get('wechat','')}")
    if b.get("job_intention"):
        out.append(f"求职意向: {b.get('job_intention')}")
    out.append("")
    out.append("【个人摘要】")
    out.append(summary)
    if highlights:
        out.append("")
        out.append("【核心亮点】")
        out.extend(f"· {h}" for h in highlights)
    if skills:
        out.append("")
        out.append("【核心技能】")
        out.append("、".join(skills))
    if exps:
        out.append("")
        out.append("【工作经历】")
        for e in exps:
            out.append(f"{e.get('company','')}  {e.get('title','')}  ({e.get('duration','')})")
            for h in e.get("highlights", []):
                out.append(f"   · {h}")
    if projs:
        out.append("")
        out.append("【项目经验】")
        for p in projs:
            out.append(f"{p.get('name','')}  {p.get('role','')}")
            for a in p.get("achievements", []):
                out.append(f"   · {a}")
    edu = profile.get("education", [])
    if edu:
        out.append("")
        out.append("【教育背景】")
        for ed in edu:
            out.append(f"{ed.get('school','')}  {ed.get('degree','')}  {ed.get('major','')}  ({ed.get('duration','')})")
    cert = profile.get("certifications", [])
    if cert:
        out.append("")
        out.append(f"【证书】{'、'.join(cert)}")
    return "\n".join(out)
