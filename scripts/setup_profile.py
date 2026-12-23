#!/usr/bin/env python3
"""新建人员向导：问答式收集资料 → 生成 profiles/<slug>/{profile,resume}.json

两种用法：

  1) 从零问答（推荐第一次用）
       python setup_profile.py

  2) 克隆一个已有人员再改（同行业换人最快）
       python setup_profile.py --clone <slug> --slug zhangsan

  3) 只建目录骨架，后面手改 JSON
       python setup_profile.py --slug zhangsan --blank

跑完后：
  ./run.sh people                        # 确认能看到这个人
  ./run.sh dry --profile zhangsan        # 先只看匹配，不投递
  ./run.sh auto 10 --profile zhangsan    # 正式跑

注意：每个人必须用**独立的 Chrome 用户数据目录**，否则两个账号会互相踢下线。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys

import profile_loader as PL
from filters import COMPANY_BLOCK

ROOT = PL.ROOT


# ---------------- 问答小工具 ----------------
class NoInput(Exception):
    """stdin 关了（管道/自动化调用），别再傻等"""


_CREATED = {"dir": None}      # 中途放弃时要清掉的半成品目录


_EOF = {"n": 0}


def ask(q, default="", required=False, hint=""):
    """单行输入。required 时空输入会重问；stdin 关闭则抛 NoInput。"""
    tip = f"（{hint}）" if hint else ""
    dft = f" [{default}]" if default not in ("", None) else ""
    while True:
        try:
            v = input(f"  {q}{tip}{dft}: ").strip()
            _EOF["n"] = 0
        except EOFError:
            _EOF["n"] += 1
            if _EOF["n"] >= 2 or not required:
                v = ""
            else:
                raise NoInput(f"「{q}」没有输入，先补上再跑")
        if not v:
            v = str(default)
        if v or not required:
            return v
        print("    ⚠️  这一项必填")


def ask_int(q, default):
    while True:
        v = ask(q, default)
        try:
            return int(v)
        except ValueError:
            print("    ⚠️  要填数字")


def ask_list(q, default=None, sep=","):
    """逗号/顿号分隔 → list"""
    d = sep.join(default or [])
    v = ask(q, d, hint=f"{sep} 分隔")
    parts = re.split(r"[,，、;；]", v)
    return [p.strip() for p in parts if p.strip()]


def ask_multi(q, hint="每行一条，空行结束"):
    """多行输入 → list"""
    print(f"  {q}（{hint}，直接回车跳过）:")
    out = []
    while True:
        try:
            line = input("    - ").strip()
        except EOFError:
            break
        if not line:
            break
        out.append(line)
    return out


def ask_yes(q, default=True):
    d = "Y/n" if default else "y/N"
    v = ask(f"{q} [{d}]", "").lower()
    if not v:
        return default
    return v.startswith("y")


def slugify(name):
    """中文名 → 拼音风格 slug 不好做，退化成用户自己填；这里只做清洗"""
    s = re.sub(r"[^0-9a-zA-Z_-]+", "", name or "").lower()
    return s or "user"


# ---------------- 端口 / 目录 ----------------
def _port_in_use(port):
    import socket
    s = socket.socket()
    try:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def pick_port(preferred=9222):
    """挑一个没被占、也没被其他 profile 用的端口"""
    used = set()
    for slug in PL.list_profiles():
        try:
            used.add(PL.load(slug).cdp_port)
        except Exception:
            pass
    p = preferred
    while p < preferred + 40:
        if p not in used and not _port_in_use(p):
            return p
        p += 1
    return preferred


def chrome_cmd(profile_dir, port):
    return (f'"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \\\n'
            f'  --remote-debugging-port={port} \\\n'
            f'  --user-data-dir="{profile_dir}" \\\n'
            f'  --profile-directory=Default \\\n'
            f'  --no-first-run --no-default-browser-check \\\n'
            f'  --disable-blink-features=AutomationControlled \\\n'
            f'  --remote-allow-origins=* \\\n'
            f'  https://www.zhipin.com/web/user/?ka=header-login')


# ---------------- 主流程 ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slug", default="", help="英文短名，作为目录名，例如 zhangsan")
    ap.add_argument("--clone", default="", help="复制一个已有人员的配置作为底稿")
    ap.add_argument("--blank", action="store_true", help="只建模板骨架，不问答")
    ap.add_argument("--yes", action="store_true", help="全部用默认值（配合 --clone 做快速复制）")
    args = ap.parse_args()

    print("=" * 66)
    print(" 新建人员配置")
    print("=" * 66)

    existing = PL.list_profiles()
    if existing:
        print(f"现有人员：{', '.join(existing)}\n")

    # 1. slug
    slug = args.slug.strip()
    if not slug:
        slug = ask("目录短名（英文/拼音，例如 zhangsan）", required=True)
    slug = slugify(slug)
    if os.path.exists(os.path.join(PL.PROFILES_DIR, slug)):
        print(f"❌ profiles/{slug} 已存在。换个名字，或直接改那边的 JSON。")
        return 1

    # 2. 底稿来源
    if args.blank:
        base = PL.new_profile(slug, "template")
        print(f"\n✅ 已从模板生成骨架：profiles/{slug}/")
        print("   接下来手动填 profile.json 和 resume.json，然后 ./run.sh people 检查。")
        return 0

    if args.clone:
        src = os.path.join(PL.PROFILES_DIR, args.clone)
        if not os.path.isdir(src):
            print(f"❌ 没有 profiles/{args.clone}")
            return 1
        base = os.path.join(PL.PROFILES_DIR, slug)
        shutil.copytree(src, base)
        _CREATED["dir"] = base          # 中途放弃时删掉这份半成品
        print(f"\n已复制 profiles/{args.clone} → profiles/{slug}，下面逐项确认（回车=沿用）")
        data = json.load(open(os.path.join(base, "profile.json"), encoding="utf-8"))
        resume = json.load(open(os.path.join(base, "resume.json"), encoding="utf-8"))
    else:
        base = PL.new_profile(slug, "template")
        _CREATED["dir"] = base
        print(f"\n已从模板生成 profiles/{slug}/")
        data = json.load(open(os.path.join(base, "profile.json"), encoding="utf-8"))
        resume = json.load(open(os.path.join(base, "resume.json"), encoding="utf-8"))

    quick = args.yes or args.clone and args.yes

    def section(t):
        print(f"\n── {t} " + "─" * max(0, 60 - len(t)))

    # ---- 基本资料 ----
    section("1/6 基本资料")
    b = data.setdefault("basic", {})
    if not quick:
        b["name"] = ask("姓名", b.get("name", "").replace("__", "").strip("_") or "", required=True)
        b["title"] = ask("目标岗位（简历标题）", b.get("title") or "产品经理")
        b["city"] = ask("城市", b.get("city") or "北京")
        b["phone"] = ask("手机号", b.get("phone") or "")
        b["email"] = ask("邮箱", b.get("email") or "")
        b["job_intention"] = ask("求职意向一句话", b.get("job_intention") or f'{b["title"]}（{b["city"]}）')
    data["slug"] = slug

    # ---- 求职偏好 ----
    section("2/6 投什么岗位")
    j = data.setdefault("job", {})
    j["city"] = data["basic"]["city"]
    if not quick:
        j["keywords"] = ask_list("Boss 搜索关键词（就是搜索框里打的词）",
                                 j.get("keywords") or ["产品经理"])
        j["apply_per_round"] = ask_int("每轮投几个", j.get("apply_per_round") or 30)
        j["pages_per_keyword"] = ask_int("每个关键词翻几页（4 页以上易触发风控）",
                                         j.get("pages_per_keyword") or 4)
        j["title_good"] = ask_list("岗位标题必须含其一", j.get("title_good") or ["产品经理", "项目经理"])
        j["title_bad"] = ask_list("岗位标题含这些就排除", j.get("title_bad") or ["销售", "实习", "兼职"])

        print(f"\n  黑名单当前 {len(j.get('company_block') or [])} 条。")
        if ask_yes("沿用内置的大厂黑名单（BAT/字节/快手/美团…）", True):
            j["company_block"] = list(COMPANY_BLOCK)
        extra = ask_list("再补充几个要排除的公司（可留空）", [])
        if extra:
            j["company_block"] = list(dict.fromkeys((j.get("company_block") or []) + extra))
        j["block_anonymous_big_tech"] = ask_yes(
            "匿名大厂（「某大型互联网公司」）也一起排除", True)
    else:
        j.setdefault("company_block", list(COMPANY_BLOCK))
        j["company_block"] = list(COMPANY_BLOCK)

    # ---- 账号 ----
    section("3/6 账号（Chrome 独立目录）")
    a = data.setdefault("account", {})
    # 克隆时绝不能沿用被克隆人的 Chrome 目录 —— 两个账号共用一个目录会互相踢下线，
    # 所以这里的默认值一律按新 slug 生成
    inherited = (a.get("chrome_profile_dir") or "")
    if args.clone or inherited.startswith("__") or not inherited:
        default_dir = f".boss_profile_{slug}"
    else:
        default_dir = inherited
    port = pick_port(int(a.get("cdp_port") or 9222))
    if not quick:
        a["chrome_profile_dir"] = ask("Chrome 用户数据目录（相对项目根或绝对路径）", default_dir)
        port = ask_int("CDP 调试端口（每个人要错开）", port)
    else:
        a["chrome_profile_dir"] = default_dir
    a["cdp_port"] = port
    a.pop("note", None)
    abs_dir = a["chrome_profile_dir"] if os.path.isabs(a["chrome_profile_dir"]) \
        else os.path.join(ROOT, a["chrome_profile_dir"])

    # ---- 打招呼语 ----
    section("4/6 打招呼语")
    g = data.setdefault("greeting", {})
    if not quick:
        g["template"] = g.get("template") or (
            "您好，我是{name}，{years}年+{domain}经验，持{cert}。做过{hook}。"
            "看贵司「{title}」的职责和我经历挺对口，方便聊 10 分钟吗？")
        g["years"] = ask_int("工作年限（数字）", int(g.get("years") or 5))
        g["domain"] = ask("行业/方向，填进「N年+__经验」", g.get("domain") or "产品")
        g["cert"] = ask("持有的证书（没有就留空）", g.get("cert") or "")
        g["max_len"] = int(g.get("max_len") or 150)

        hooks = [h for h in (g.get("hooks") or []) if "__" not in (h.get("text") or "")]
        print(f"\n  已有关键成果 {len(hooks)} 条（{'{hook}'} 会按 JD 关键词命中数挑一条填进去）")
        while ask_yes(f"再加一条关键成果（当前 {len(hooks)} 条）", len(hooks) == 0):
            text = ask("  成果一句话（带数字，例如：XX平台从0到1，效率+40%）", required=True)
            keys = ask_list("  这条能对上 JD 的哪些词", [])
            hooks.append({"text": text, "keys": keys})
        g["hooks"] = hooks

    # ---- 自动回复固定信息 ----
    section("5/6 自动回复用的固定信息")
    r = data.setdefault("reply", {})
    if not quick:
        r["salary"] = ask("期望薪资（建议区间+可谈）", r.get("salary") or "面议")
        r["notice_period"] = ask("到岗时间", r.get("notice_period") or "在职看机会，2-4 周可到岗")
        r["phone"] = ask("联系电话（HR 要联系方式时用）", data["basic"]["phone"])
        r["available_slots_hint"] = ask("可面试时间段", r.get("available_slots_hint") or
                                        "工作日 10:00-12:00 / 14:00-18:00 都方便")
    else:
        r["phone"] = data["basic"].get("phone", "")

    # ---- 简历素材 ----
    section("6/6 简历素材")
    rb = resume.setdefault("basic", {})
    rb.update({k: data["basic"].get(k, "") for k in ("name", "title", "city", "phone", "email", "gender")})

    if not quick:
        data["summary"] = ask("个人简介一句话（150 字内，回车沿用）",
                              (data.get("summary") or "").replace("__", "").strip("_"))
        skills = ask_list("技能标签（逗号分隔）",
                          [s for s in (data.get("skills") or []) if "__" not in s])
        if skills:
            data["skills"] = skills
        hl = ask_multi("亮点（带数字的最好）", "每行一条")
        if hl:
            data["highlights"] = hl

        print("\n  教育经历：")
        edu = data.get("education") or [{}]
        e = edu[0]
        e["school"] = ask("  学校", e.get("school", "").replace("__", "").strip("_"))
        e["degree"] = ask("  学历", e.get("degree", "").replace("__", "").strip("_"))
        e["major"] = ask("  专业", e.get("major", "").replace("__", "").strip("_"))
        e["duration"] = ask("  起止年份", e.get("duration", "").replace("__", "").strip("_"))
        data["education"] = [e]

        certs = ask_list("证书（可留空）",
                         [c for c in (data.get("certifications") or []) if "__" not in c])
        data["certifications"] = certs

        # 匹配点 / 优势 / 项目
        mp = [m for m in (resume.get("match_pool") or []) if "__" not in (m.get("title") or "")]
        print(f"\n  简历「与岗位的匹配点」当前 {len(mp)} 条")
        while ask_yes(f"再加一条匹配点（当前 {len(mp)} 条）", len(mp) == 0):
            t = ask("    能力名（4-8 字）", required=True)
            f_ = ask("    支撑事实（带数字最好）", required=True)
            k = ask_list("    能对上的 JD 关键词", [])
            mp.append({"title": t, "fact": f_, "keys": k})
        resume["match_pool"] = mp

        sp = [s for s in (resume.get("strength_pool") or []) if "__" not in (s.get("text") or "")]
        print(f"\n  简历「个人优势」当前 {len(sp)} 条")
        while ask_yes(f"再加一条优势（当前 {len(sp)} 条）", len(sp) == 0):
            t = ask("    一句话优势", required=True)
            k = ask_list("    关键词", [])
            sp.append({"text": t, "keys": k})
        resume["strength_pool"] = sp

        pj = [p for p in (resume.get("projects") or []) if "__" not in (p.get("name") or "")]
        print(f"\n  项目经验当前 {len(pj)} 个")
        while ask_yes(f"再加一个项目（当前 {len(pj)} 个）", len(pj) == 0):
            name = ask("    项目名", required=True)
            role = ask("    你的角色", "产品负责人")
            items = ask_multi("    做了什么 + 结果", "每行一条")
            keys = ask_list("    关键词", [])
            pj.append({"name": name, "role": role, "items": items, "keys": keys})
        resume["projects"] = pj

        ex = [x for x in (resume.get("experiences") or []) if "__" not in (x.get("company") or "")]
        print(f"\n  工作经历当前 {len(ex)} 段")
        while ask_yes(f"再加一段工作经历（当前 {len(ex)} 段）", len(ex) == 0):
            ex.append({
                "company": ask("    公司名", required=True),
                "title": ask("    职位", required=True),
                "period": ask("    起止（例如 2021.03 - 至今）", ""),
                "desc": ask("    职责与成果两三句", ""),
            })
        resume["experiences"] = ex

    # ---- 落盘 ----
    for obj, name in ((data, "profile"), (resume, "resume")):
        obj.pop("_how_to", None)
        obj.pop("_comment", None)
        with open(os.path.join(base, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
    _CREATED["dir"] = None          # 写成功了，别删

    # ---- 收尾提示 ----
    print("\n" + "=" * 66)
    print(f"✅ 已生成 profiles/{slug}/profile.json 和 resume.json")
    print("=" * 66)

    missing = []
    if "__" in json.dumps(data, ensure_ascii=False) or "__" in json.dumps(resume, ensure_ascii=False):
        missing.append("还有 __占位符__ 没填完（可以之后再改 JSON）")
    if not (resume.get("match_pool") and resume.get("projects")):
        missing.append("简历素材（match_pool / projects）为空，生成的 PDF 会很空")
    for m in missing:
        print(f"  ⚠️  {m}")

    os.makedirs(abs_dir, exist_ok=True)
    print(f"\n下一步 —— 先登录这个人的 Boss 账号（会开一个独立 Chrome）：\n")
    print("  " + chrome_cmd(abs_dir, port).replace("\n", "\n  "))
    print("\n登录完成后：")
    print(f"  ./run.sh people                     # 确认能看到 {slug}")
    print(f"  ./run.sh dry --profile {slug}       # 只看匹配，不投递")
    print(f"  ./run.sh auto 10 --profile {slug}   # 正式投 10 个")
    print(f"\n  Chrome 目录：{abs_dir}")
    print(f"  CDP 端口  ：{port}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except NoInput as e:
        if _CREATED["dir"] and os.path.isdir(_CREATED["dir"]):
            shutil.rmtree(_CREATED["dir"], ignore_errors=True)
            print(f"\n（已清理半成品目录 {os.path.basename(_CREATED['dir'])}）")
        print(f"\n⚠️  {e}")
        print("   想在无交互环境建人，用：python setup_profile.py --clone <已有slug> --slug <新slug> --yes")
        print("   或只建骨架：python setup_profile.py --slug <新slug> --blank")
        sys.exit(1)
