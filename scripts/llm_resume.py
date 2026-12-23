#!/usr/bin/env python3
"""
LLM 个性化简历生成器

解决"模板简历千篇一律"问题: 调用 LLM(当前会话模型/本地模型)
根据 JD 改写候选人画像里的摘要与经历措辞, 让每份简历针对性强。

两种模式:
  1. llm 模式(默认): 调用 /v1/chat/completions (OpenAI 兼容)。
     环境变量 BOSS_LLM_BASE 指向模型服务(默认本机 oMLX/llama.cpp)。
  2. template 模式: 不调 LLM, 直接用 resume.py 的关键词重排(离线可用)。

用法:
  python llm_resume.py --job-id XXX [--model qwen38] [--mode llm|template]
  python llm_resume.py --job-id XXX --profile-text ... --jd ... --out file
"""
import argparse, json, os, sys, urllib.request, urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resume, boss_bot as bb

DEFAULT_BASE = os.environ.get("BOSS_LLM_BASE", "http://127.0.0.1:8080/v1")
DEFAULT_MODEL = os.environ.get("BOSS_LLM_MODEL", "Qwen3.8-27B-Uncensored")

PROMPT = """你是资深简历顾问。下面是候选人的背景资料和一份目标岗位的 JD。
请为这个岗位定制一份中文简历, 要求:
1. 重点突出与 JD 直接匹配的经历和技能, 无关内容精简或删除
2. 摘要部分用 2-3 句话, 体现与岗位需求的契合点
3. 保留真实数据(数量/百分比), 不要编造候选人没有的成果
4. 输出纯文本, 结构清晰(标题/摘要/亮点/技能/经历/教育), 可直接粘贴到 Boss 简历

候选人资料:
{profile}

目标岗位:
{job}

JD:
{jd}

请输出定制后的简历:"""

def llm_complete(profile_text, job, jd):
    base = DEFAULT_BASE
    model = DEFAULT_MODEL
    url = f"{base.rstrip('/')}/chat/completions"
    body = {
        "model": model,
        "messages": [{"role":"user","content": PROMPT.format(profile=profile_text, job=job, jd=jd)}],
        "temperature": 0.4,
        "max_tokens": 1500,
    }
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
        headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=90) as r:
        data = json.loads(r.read())
    return data["choices"][0]["message"]["content"].strip()

def build_profile_text(prof):
    """把 profile dict 压成简洁文本供 LLM 参考"""
    lines = [f"姓名: {prof.get('basic',{}).get('name','')} 意向: {prof.get('basic',{}).get('job_intention','')}"]
    lines.append(f"摘要: {prof.get('summary','')}")
    lines.append("技能: " + "、".join(prof.get("skills", [])))
    lines.append("亮点: " + "；".join(prof.get("highlights", [])))
    for e in prof.get("experiences", []):
        lines.append(f"\n[{e.get('company','')}] {e.get('title','')} ({e.get('duration','')})")
        for h in e.get("highlights", []):
            lines.append("  - " + h)
    for p in prof.get("projects", []):
        lines.append(f"\n项目[{p.get('name','')}]: " + "；".join(p.get("achievements", [])))
    return "\n".join(lines)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--job-id", default=None)
    p.add_argument("--profile-text", default=None, help="直接传 profile 文本(覆盖 profile.json)")
    p.add_argument("--jd", default=None, help="直接传 JD 文本(覆盖 job.jd_desc)")
    p.add_argument("--mode", default="llm", choices=["llm","template"])
    p.add_argument("--out", default=None)
    args = p.parse_args()

    prof = bb.load_profile()
    jobs = bb.load_jobs()
    if args.job_id:
        jobs = [j for j in jobs if j.get("id")==args.job_id]
    else:
        jobs = [j for j in jobs if j.get("jd_desc")]
    if not jobs:
        print("没有可处理的岗位"); return
    for j in jobs:
        profile_text = args.profile_text or build_profile_text(prof)
        job_line = f"{j.get('company','')} - {j.get('title','')} ({j.get('salary','')}, {j.get('location','')})"
        jd = args.jd or j.get("jd_desc","")
        if args.mode == "llm":
            try:
                text = llm_complete(profile_text, job_line, jd)
                src = "llm"
            except urllib.error.HTTPError as e:
                print(f"LLM 调用失败({e.code}), 降级模板模式")
                text = resume.customize(prof, j); src="template-fallback"
            except Exception as e:
                print(f"LLM 异常({e}), 降级模板模式")
                text = resume.customize(prof, j); src="template-fallback"
        else:
            text = resume.customize(prof, j); src="template"
        j["resume_text"]=text; j["resume_src"]=src
        bb.upsert_job(j)
        print(f"[{src}] 简历已生成: {j.get('company')}-{j.get('title')} ({len(text)}字)")
        if args.out:
            with open(args.out,"w",encoding="utf-8") as f: f.write(text)
            print("  已写入", args.out)

if __name__ == "__main__":
    main()
