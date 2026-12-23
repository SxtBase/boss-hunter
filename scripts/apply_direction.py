#!/usr/bin/env python3
"""把「专科 / 第二专业背景」的投递方向预设合并进某个人员配置。

为什么需要它：
    专升本、双学位、跨专业求职时，只按最高学历的专业搜岗位会漏掉一批
    更对口的机会（例如专科电梯工程技术 → 电梯维保、机电设备维护）。
    这个脚本把方向预设**追加**到 profile.json / resume.json，与原有主方向
    并存，不覆盖任何已有内容；重复执行不会产生重复项，也能一键撤销。

用法（在任意目录执行，路径都基于技能根目录解析）：
    python scripts/apply_direction.py --list
    python scripts/apply_direction.py --show elevator
    python scripts/apply_direction.py --apply elevator --slug sunxiaotong
    python scripts/apply_direction.py --apply elevator --slug sunxiaotong --with-template
    python scripts/apply_direction.py --remove elevator --slug sunxiaotong

--with-template 才会替换 greeting.template（用预设里的含 {intro} 模板），
默认只合并数据，不动用户自己写的话术。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PRESET_FILE = os.path.join(ROOT, "templates", "direction_presets.json")
ADDED_KEY = "_direction_added"


def _read(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _list_merge(cur, add, key=None):
    """按 key（或值本身）去重地合并列表，返回 (新列表, 实际新增项)"""
    out = list(cur or [])
    seen = set()
    for x in out:
        try:
            seen.add(x.get(key) if key else x)
        except Exception:
            seen.add(str(x))
    added = []
    for x in add or []:
        k = x.get(key) if key else x
        if k in seen:
            continue
        seen.add(k)
        out.append(x)
        added.append(k)
    return out, added


def _append_text(cur, text, sep="；"):
    if not text:
        return cur
    cur = cur or ""
    if text in cur:
        return cur
    cur = cur.rstrip("；; ")
    # 原文以句号结尾时直接接下一句，避免出现「。；」这种双标点；
    # 同时保留原句号，撤销预设后才能逐字还原。
    return cur + ("" if cur.endswith("。") else sep) + text if cur else text


def _merge_rec(old, new):
    """合并「本次新增项」与历史记录。

    重复执行 --apply 时新增项是空的，绝不能用它覆盖历史记录，
    否则 --remove 会以为什么都没加过、无法撤销。
    """
    out = dict(old or {})
    for k, v in (new or {}).items():
        if k == "_resume":
            r = dict(out.get("_resume") or {})
            for rk, rv in v.items():
                r[rk] = list(dict.fromkeys((r.get(rk) or []) + rv))
            out["_resume"] = r
        else:
            out[k] = list(dict.fromkeys((out.get(k) or []) + v))
    return out


def _slug_of(slug):
    if slug:
        return slug
    try:
        import profile_loader as PL
        return PL.load().slug
    except Exception:
        return None


def apply(slug, name, with_template=False):
    db = _read(PRESET_FILE)
    presets = db.get("presets") or {}
    if name not in presets:
        return False, f"未知预设 {name}，可用：{', '.join(presets)}"
    p = presets[name]
    slug = _slug_of(slug)
    if not slug:
        return False, "请用 --slug 指定人员，或在 profiles/ 下只放一个人员"
    ppath = os.path.join(ROOT, "profiles", slug, "profile.json")
    prof = _read(ppath)
    if not prof:
        return False, f"人员配置不存在：{ppath}"

    added = {"_profile": {}, "_resume": {}}
    job = prof.setdefault("job", {})
    for fld in ("keywords", "title_good", "title_bad"):
        job[fld], got = _list_merge(job.get(fld), p.get(fld))
        added["_profile"]["job." + fld] = got

    g = prof.setdefault("greeting", {})
    g["hooks"], got = _list_merge(g.get("hooks"), p.get("hooks"), key="text")
    added["_profile"]["greeting.hooks"] = got

    if p.get("domain_add") and p["domain_add"] not in (g.get("domain") or ""):
        g["domain"] = ((g.get("domain") or "") + " / " + p["domain_add"]).strip(" /")
        added["_profile"]["greeting.domain_add"] = [p["domain_add"]]

    if with_template and p.get("template"):
        # 只记第一次替换前的模板，撤销时能还原用户原本写的话术
        old_rec = (prof.get(ADDED_KEY) or {}).get(name) or {}
        if "greeting.template_prev" not in old_rec:
            added["_profile"]["greeting.template_prev"] = [g.get("template") or ""]
            added["_profile"]["greeting.intro_prev"] = [g.get("intro") or ""]
        g["template"] = p["template"]
        if p.get("greeting_intro"):
            g["intro"] = p["greeting_intro"]
        added["_profile"]["greeting.template"] = [p["template"]]

    if p.get("summary_add"):
        before = prof.get("summary")
        prof["summary"] = _append_text(before, p["summary_add"])
        if prof["summary"] != before:
            added["_profile"]["summary"] = [p["summary_add"]]
    for fld, src in (("skills", "skills_add"), ("highlights", "highlights_add")):
        prof[fld], got = _list_merge(prof.get(fld), p.get(src))
        added["_profile"][fld] = got

    # 记录新增项，供 --remove 精确撤销，不误删用户原有内容
    rec = prof.setdefault(ADDED_KEY, {})
    rec[name] = _merge_rec(rec.get(name), added["_profile"])

    # resume.json 是可选的（只做定制简历时才有），缺了不影响投递
    rpath = os.path.join(ROOT, "profiles", slug, "resume.json")
    if os.path.exists(rpath):
        r = _read(rpath)
        if p.get("strength_pool_add"):
            r["strength_pool"], got = _list_merge(r.get("strength_pool"),
                                                  p["strength_pool_add"], key="text")
            added["_resume"]["strength_pool"] = got
        if p.get("skills_rows_add"):
            def k_of(x):
                return (x.get("k"), x.get("v")) if isinstance(x, dict) else x
            cur = r.get("skills_rows") or []
            seen = {k_of(x) for x in cur}
            got = []
            for x in p["skills_rows_add"]:
                if k_of(x) in seen:
                    continue
                seen.add(k_of(x))
                cur.append(x)
                got.append(f"{x.get('k')}||{x.get('v')}")
            r["skills_rows"] = cur
            added["_resume"]["skills_rows"] = got
        rec[name]["_resume"] = _merge_rec(rec[name].get("_resume"), added["_resume"])
        _write(rpath, r)

    _write(ppath, prof)
    kw = added["_profile"].get("job.keywords") or []
    tpl = "（招呼语模板已切换为含 {intro} 的双背景版本）" if with_template else ""
    return True, (f"已为 {slug} 启用「{p.get('name') or name}」："
                  f"新增搜索词 {len(kw)} 个、标题词 "
                  f"{len(added['_profile'].get('job.title_good') or [])} 个、"
                  f"招呼语素材 {len(added['_profile'].get('greeting.hooks') or [])} 条{tpl}")


def remove(slug, name):
    slug = _slug_of(slug)
    ppath = os.path.join(ROOT, "profiles", slug, "profile.json")
    prof = _read(ppath)
    rec = (prof.get(ADDED_KEY) or {}).get(name)
    if not rec:
        return False, f"{slug} 未启用过预设 {name}"
    job = prof.get("job") or {}
    for fld in ("keywords", "title_good", "title_bad"):
        rm = set(rec.get("job." + fld) or [])
        job[fld] = [x for x in (job.get(fld) or []) if x not in rm]
    g = prof.get("greeting") or {}
    rm = set(rec.get("greeting.hooks") or [])
    g["hooks"] = [x for x in (g.get("hooks") or []) if x.get("text") not in rm]
    for add in rec.get("greeting.domain_add") or []:
        g["domain"] = (g.get("domain") or "").replace(" / " + add, "").replace(add, "").strip(" /")
    if rec.get("greeting.template_prev"):
        g["template"] = rec["greeting.template_prev"][0]
        prev_intro = (rec.get("greeting.intro_prev") or [""])[0]
        if prev_intro:
            g["intro"] = prev_intro
        else:
            g.pop("intro", None)
    if rec.get("summary"):
        for s in rec["summary"]:
            prof["summary"] = (prof.get("summary") or "").replace("；" + s, "").replace(s, "")
    for fld in ("skills", "highlights"):
        rm = set(rec.get(fld) or [])
        prof[fld] = [x for x in (prof.get(fld) or []) if x not in rm]
    recs = prof.get(ADDED_KEY, {})
    recs.pop(name, None)
    if not recs:
        prof.pop(ADDED_KEY, None)
    _write(ppath, prof)

    rrec = rec.get("_resume") or {}
    rpath = os.path.join(ROOT, "profiles", slug, "resume.json")
    if os.path.exists(rpath) and rrec:
        r = _read(rpath)
        rm = set(rrec.get("strength_pool") or [])
        r["strength_pool"] = [x for x in (r.get("strength_pool") or [])
                              if x.get("text") not in rm]
        rm2 = set(rrec.get("skills_rows") or [])
        r["skills_rows"] = [x for x in (r.get("skills_rows") or [])
                            if f"{x.get('k')}||{x.get('v')}" not in rm2]
        _write(rpath, r)
    return True, f"已撤销预设 {name}（仅移除它新增的内容，主方向配置保持不变）"


def main():
    ap = argparse.ArgumentParser(description="专科 / 第二专业投递方向预设")
    ap.add_argument("--list", action="store_true", help="列出可用预设")
    ap.add_argument("--show", help="查看某个预设详情")
    ap.add_argument("--apply", help="应用预设")
    ap.add_argument("--remove", help="撤销预设")
    ap.add_argument("--slug", help="人员 slug，省略则自动探测")
    ap.add_argument("--with-template", action="store_true",
                    help="同时把 greeting.template 换成含 {intro} 的双背景模板")
    a = ap.parse_args()
    db = _read(PRESET_FILE)
    presets = db.get("presets") or {}
    if a.list or not (a.show or a.apply or a.remove):
        print("可用方向预设：")
        for k, v in presets.items():
            print(f"  {k:14s} {v.get('name')}")
            print(f"    关键词：{', '.join(v.get('keywords') or [])}")
        print("\n用法见 --help 或 templates/direction_presets.json 的 _usage")
        return 0
    if a.show:
        print(json.dumps(presets.get(a.show), ensure_ascii=False, indent=1))
        return 0
    ok, msg = (apply(a.slug, a.apply, a.with_template) if a.apply
               else remove(a.slug, a.remove))
    print(("✓ " if ok else "✗ ") + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
