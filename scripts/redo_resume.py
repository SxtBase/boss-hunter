"""按「HR 明确正向回复」重做简历

规则（用户口径）：
  - 只做 status == positive 的会话；reject / no_reply / hold / neutral 一律不做
  - 每份简历按该岗位 JD + HR 原话重新排序内容，文件名带公司 + 版本号
  - 每份生成都落一条记录到 data/<slug>/resume_versions.json

用法：
  python redo_resume.py                 # 列出要做的 positive 岗位 + 生成 PDF
  python redo_resume.py --dry           # 只列不生成
  python redo_resume.py --upload        # 生成后同时传到 Boss 附件简历
  python redo_resume.py --all           # 连 hold / neutral 也做（默认只 positive）
  python redo_resume.py --profile xxx   # 指定人员（默认按 BOSS_PROFILE / 唯一 profile）
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time

import profile_loader as PL
import resume_pdf as R

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

POSITIVE_ONLY = {"positive"}

# 当前人员，main() 里初始化；被 import 时惰性加载
PROF = None


def prof(cli_slug=None):
    global PROF
    if PROF is None or cli_slug:
        PROF = PL.load_or_die(cli_slug)
        try:
            import boss_cdp as B
            B.set_profile(PROF)      # --upload 时要用这个人的 Chrome
        except Exception:
            pass
    return PROF


def paths():
    """当前人员的全部路径。每次现算，避免 import 时机太早拿不到 profile。"""
    p = prof()
    out = p.out_dir("resumes")
    return {
        "data": p.data_dir(),                       # data/<slug>/
        "out": out,
        "archive": os.path.join(out, "archive"),
        "shared": os.path.join(ROOT, "data"),       # data/ 根，放共享 JD 池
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


def jobs_index():
    """applied.json → 去重后的岗位列表（同一 id 只留最新一条）"""
    seen = {}
    for a in load(os.path.join(paths()["data"], "applied.json"), []):
        j = a.get("job") or {}
        if not a.get("ok") or not j.get("id"):
            continue
        seen[j["id"]] = j
    return list(seen.values())


# ---------- JD 补齐：投递时可能没抓到 JD（手动投的），要补全才能按 JD 重排 ----------
def _jd_sources():
    """所有可能存有完整 JD 的地方（共享 JD 池 + 个人目录）"""
    srcs = []
    for d in (paths()["shared"], paths()["data"]):
        if not os.path.isdir(d):
            continue
        for name in ("jobs.jsonl", "scored.jsonl", "jobs_test.jsonl"):
            p = os.path.join(d, name)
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
                j = o.get("job") if isinstance(o.get("job"), dict) else o
                if isinstance(j, dict) and j.get("id") and j.get("jd_desc"):
                    srcs.append(j)
        for name in os.listdir(d):
            if name.startswith("job_") and name.endswith(".json"):
                try:
                    j = json.load(open(os.path.join(d, name), encoding="utf-8"))
                    if isinstance(j, dict) and j.get("jd_desc"):
                        srcs.append(j)
                except Exception:
                    pass
    return srcs


def enrich_job(job, allow_fetch=True):
    """把 jd_desc 补全。顺序：已有 → 本地缓存文件 → 实时抓"""
    if (job.get("jd_desc") or "").strip():
        return job
    comp, title = job.get("company"), job.get("title")
    cands = [s for s in _jd_sources()
             if s.get("id") == job.get("id")
             or (comp and s.get("company") == comp and title and s.get("title") == title)]
    if cands:
        best = max(cands, key=lambda s: len(s.get("jd_desc") or ""))
        out = dict(job)
        out["jd_desc"] = best["jd_desc"]
        out["jd_sections"] = best.get("jd_sections")
        print(f"      JD 从本地补齐（{len(out['jd_desc'])} 字）")
        return out
    if allow_fetch:
        try:
            import boss_cdp as B
            print("      JD 缺失，实时抓取 ...")
            out = B.job_detail(job)
            if (out.get("jd_desc") or "").strip():
                return out
        except Exception as e:
            print(f"      抓 JD 失败：{str(e)[:60]}")
    print("      ⚠️  没有 JD，只能按岗位标题排序")
    return job


def match_job(conv, jobs):
    """会话 → 岗位（交给 matchlib 打分：HR 姓名 > 公司名 > 岗位标题）"""
    import matchlib as M
    j, s = M.best_job(conv, jobs)
    return j


def next_version(company, title, versions):
    n = 1
    for v in versions:
        if v.get("company") == company and v.get("title") == title:
            n = max(n, int(v.get("version") or 1) + 1)
    return n


def safe_name(s):
    return "".join(ch for ch in (s or "") if ch.isalnum() or ch in "-_（）()·")


def build_one(job, conv, versions, dry=False, force=False, guessed=False):
    P = prof()
    PTH = paths()
    job = enrich_job(job, allow_fetch=not dry)
    company = job.get("company") or "未知公司"
    title = job.get("title") or P.title
    hr_texts = conv.get("hr_msgs") or []
    try:
        from outcomes import is_system
        hr_texts = [t for t in hr_texts if t and not is_system(t)]
    except Exception:
        pass

    # 内容指纹：HTML 一样就不该涨版本号（同一份 JD 反复跑会白涨）
    html = R.build_html(job, hr_texts, profile=P)
    fp = hashlib.sha1(html.encode("utf-8")).hexdigest()[:12]
    prev = [v for v in versions
            if v.get("company") == company and v.get("title") == title]
    if prev and prev[-1].get("fingerprint") == fp and not force:
        p = prev[-1]
        print(f"  ↺ {company} · {title} 内容与 v{p['version']} 一致，跳过"
              f"（要强制重做加 --force）")
        return p, (p.get("pdf") if not dry else None), True

    ver = next_version(company, title, versions)
    day = time.strftime("%Y%m%d")
    mark = "-推测" if guessed else ""      # 匿名岗位靠猎头会话兜底配的，标一下
    tag = f"{P.name}-{safe_name(title)}-{safe_name(company)}-v{ver}-{day}{mark}"
    pdf = os.path.join(PTH["out"], tag + ".pdf")

    comp = R.compose(job, hr_texts, profile=P)
    plan = {
        "company": company,
        "title": title,
        "salary": job.get("salary"),
        "job_id": job.get("id"),
        "url": job.get("url"),
        "version": ver,
        "pdf": pdf,
        "hr_msgs": hr_texts,
        "fingerprint": fp,
        "guessed": guessed,
        "top_projects": comp["order"][:3],
        "project_order": [n for n, _, _ in comp["projects"]],
        "strength_order": [s[:26] for s in comp["strengths"]],
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if dry:
        return plan, None, False

    # 旧版本归档，避免同名覆盖
    if os.path.exists(pdf):
        os.makedirs(PTH["archive"], exist_ok=True)
        shutil.move(pdf, os.path.join(PTH["archive"], os.path.basename(pdf)))
    path = R.make(job, tag=tag, hr_texts=hr_texts, profile=P)
    plan["pdf"] = path
    plan["bytes"] = os.path.getsize(path)
    with open(path, "rb") as f:
        plan["sha1"] = hashlib.sha1(f.read()).hexdigest()[:12]
    return plan, path, False


def main():
    argv = sys.argv[1:]
    dry = "--dry" in argv
    upload = "--upload" in argv
    force = "--force" in argv
    only_positive = "--all" not in argv

    cli_slug = None
    if "--profile" in argv:
        i = argv.index("--profile")
        if i + 1 < len(argv):
            cli_slug = argv[i + 1]
    P = prof(cli_slug)
    PTH = paths()
    print(f"人员：{P.name}（{P.slug}）")

    convs = load(os.path.join(PTH["data"], "conversation_status.json"), [])
    if not convs:
        print(f"没有 {PTH['data']}/conversation_status.json，先跑: ./run.sh scan")
        return 1
    jobs = jobs_index()
    versions = load(os.path.join(PTH["data"], "resume_versions.json"), [])

    picked = [c for c in convs
              if (not only_positive) or c.get("status") in POSITIVE_ONLY]
    print(f"会话 {len(convs)} 个，其中要重做简历的 {len(picked)} 个"
          f"（{'仅 positive' if only_positive else '含 hold/neutral'}）\n")

    # 会话 ↔ 岗位：和台账用同一套分配（含匿名岗位兜给猎头会话的逻辑），
    # 否则「猎头说方便发份简历」这类正向回复会因为对不上公司名被白白跳过
    import matchlib as M
    conv_of_job, guessed = M.assign_full(convs, jobs)
    job_of_conv = {id(c): jobs[ji] for ji, c in conv_of_job.items()}
    guessed_convs = {id(conv_of_job[g]) for g in guessed}

    done, skipped, skipped_list = [], [], []
    for c in picked:
        j = job_of_conv.get(id(c))
        if not j:
            skipped.append((c.get("peer"), "匹配不到岗位"))
            print(f"  ⚠️  跳过：{c.get('peer')[:40]} → 匹配不到岗位")
            continue
        plan, path, is_dup = build_one(j, c, versions, dry=dry, force=force,
                                       guessed=id(c) in guessed_convs)
        if is_dup:
            skipped_list.append(plan)
            continue
        versions.append(plan)
        done.append(plan)
        print(f"  ✅ {plan['company']} · {plan['title']} → v{plan['version']}")
        print(f"      HR：{' / '.join(plan['hr_msgs'])[:60]}")
        print(f"      JD 首项项目：{plan['top_projects'][0]} ＞ {plan['top_projects'][1]}")
        print(f"      项目首位：{plan['project_order'][0]}")
        if path:
            print(f"      文件：{path}  {plan['bytes']} bytes")
        if upload and path:
            import upload_drag
            r = upload_drag.drag_upload(path, match=os.path.basename(path)[:12])
            print(f"      上传：{r.get('ok')}  {r.get('err', '')}")
            plan["uploaded"] = bool(r.get("ok"))
        print()

    if not dry and done:
        save(os.path.join(PTH["data"], "resume_versions.json"), versions)
        print(f"记录写入 {PTH['data']}/resume_versions.json（累计 {len(versions)} 版）")
    if skipped_list:
        print(f"内容未变跳过 {len(skipped_list)} 个："
              + "、".join(f"{p['company']} v{p['version']}" for p in skipped_list))

    if skipped:
        print("\n未处理：")
        for p, why in skipped:
            print(f"  - {str(p)[:40]} → {why}")

    # 明确不做的那批，给个清单
    others = [c for c in convs if c not in picked]
    if others:
        from collections import Counter
        print("\n按规则不做简历的会话：", dict(Counter(c.get("status") for c in others)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
