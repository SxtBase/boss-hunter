"""会话 ↔ 岗位 匹配（redo_resume / ledger 共用）

坑：公司名可能是两个字（快手 / 百度 / 腾讯 / 美团 / 牵手），
用 `in` 匹配两字名容易误伤，直接排除又会漏掉一半会话。
所以改成打分：HR 姓名权重最高（"陆女士"唯一性远高于公司名），
两字公司名只给低分，多信号叠加才算命中。
"""
from __future__ import annotations

# 常见猎头/中介关键词：这类会话本来就对不上具体公司
AGENCY_KW = ["猎头", "人力资源服务", "企业管理", "招聘顾问", "人才"]


def conv_text(conv):
    return ((conv.get("peer") or "") + " " + (conv.get("list_text") or ""))


def is_agency(conv):
    t = conv_text(conv)
    return any(k in t for k in AGENCY_KW)


def hr_name(job):
    return ((job.get("boss") or "").split("\n")[0] or "").strip()


def score(conv, job):
    """给一对 (会话, 岗位) 打分，>=4 认为是同一个岗位"""
    t = conv_text(conv)
    s = 0.0

    comp = (job.get("company") or "").strip()
    if comp:
        if len(comp) >= 3 and comp in t:
            s += 3.0
        elif len(comp) == 2 and comp in t:
            s += 1.0

    b = hr_name(job)
    if b and len(b) >= 2 and b in t:
        # "王先生"/"李女士" 这类泛称容易撞车（猎头顾问也这么叫），只给半分权重
        s += 2.0 if b.endswith(("先生", "女士", "小姐")) else 4.0
    elif b and b[0] in t:
        s += 0.5

    title = (job.get("title") or "").strip()
    if title and len(title) >= 5 and title in t:
        s += 2.0
    return s


def assign(convs, jobs, threshold=3.0):
    """全局一对一分配：分数高的先配，避免多个会话抢同一个岗位

    返回 {conv_index: job_index}
    """
    pairs = []
    for ci, c in enumerate(convs):
        for ji, j in enumerate(jobs):
            s = score(c, j)
            if s >= threshold:
                pairs.append((s, ci, ji))
    pairs.sort(key=lambda x: -x[0])
    used_c, used_j, out = set(), set(), {}
    for s, ci, ji in pairs:
        if ci in used_c or ji in used_j:
            continue
        out[ci] = ji
        used_c.add(ci)
        used_j.add(ji)
    return out


def assign_full(convs, jobs, threshold=3.0):
    """一对一分配 + 匿名岗位兜底

    匿名岗位（"某大型互联网公司"）的公司名不会出现在会话列表里 ——
    Boss 对这类岗位显示的是**猎头/代招公司**的名字。
    所以剩下的匿名岗位按顺序兜给剩下的猎头会话，并标记 guessed。

    返回 (conv_of_job: {job_index: conv}, guessed: set(job_index))
    """
    m = assign(convs, jobs, threshold)
    conv_of_job = {ji: convs[ci] for ci, ji in m.items()}
    guessed = set()

    orphan_jobs = [i for i in range(len(jobs)) if i not in conv_of_job]
    orphan_convs = [c for ci, c in enumerate(convs)
                    if ci not in m and is_agency(c)]
    for ji in orphan_jobs:
        if "某" not in (jobs[ji].get("company") or ""):
            continue
        if not orphan_convs:
            break
        conv_of_job[ji] = orphan_convs.pop(0)
        guessed.add(ji)
    return conv_of_job, guessed


def best_job(conv, jobs, threshold=3.0):
    """返回 (job, score) 或 (None, 0)"""
    best, best_s = None, 0.0
    for j in jobs:
        s = score(conv, j)
        if s > best_s:
            best, best_s = j, s
    if best_s < threshold:
        return None, best_s
    return best, best_s


def best_conv(job, convs, threshold=4.0):
    best, best_s = None, 0.0
    for c in convs:
        s = score(c, job)
        if s > best_s:
            best, best_s = c, s
    if best_s < threshold:
        return None, best_s
    return best, best_s
