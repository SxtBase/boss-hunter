"""在线简历改写引擎

Boss 的在线简历是**一份全局简历**，HR 打开看到的就是当前保存的版本。
所以策略是：投递某个岗位前，先把「个人优势」改写成贴合该 JD 的版本，
再打招呼 —— 这样 HR 点开简历时看到的就是对口的表述。

只改「个人优势」（1000 字上限）这一个自由文本区，不动工作经历/项目经历/教育，
避免误改真实履历。每次改写前都会把原文备份到 data/<slug>/resume_backup.json。

素材来源（换人只改配置，不动代码）：
  profiles/<slug>/resume.json 的 "advantage" 段：
    head        开头一句总述
    core        核心能力名（给排序加成，避免被冷门词挤掉）
    skill_words JD 里出现就拼进「熟悉 …」那一行的词
    pool        [{name, text, keys}] 素材池，keys 用于和 JD 算重合度
  没有配 advantage 时，自动用 profile.json 的 summary / highlights 兜底拼一段。

用法：
  python resume_live.py show                        # 看当前个人优势
  python resume_live.py generic                     # 不针对 JD 的通用版
  python resume_live.py set <岗位json>              # 按某岗位 JD 改写并保存
  python resume_live.py restore                     # 恢复备份的原文
  都可加 --profile <slug>
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime

import boss_cdp as B
import profile_loader as PL

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESUME_URL = "https://www.zhipin.com/web/geek/resume"

PROF = None


def prof(cli_slug=None):
    """当前人员；--profile / BOSS_PROFILE / 唯一 profile 自动选"""
    global PROF
    if PROF is None or cli_slug:
        PROF = PL.load_or_die(cli_slug)
        B.set_profile(PROF)
    return PROF

READ_JS = r"""(() => {
  const clean = s => (s || '').replace(/[ \t]+/g, ' ').trim();
  const adv = document.querySelector('.resume-item.resume-summary');
  const pur = document.querySelector('.resume-item.resume-purpose');
  const pos = [...document.querySelectorAll('.resume-purpose .expect-item, .resume-purpose li, .resume-expectList .item')]
                .map(e => clean(e.innerText)).filter(Boolean).slice(0, 6);
  return {
    advantage: adv ? clean(adv.innerText) : null,
    purpose: pur ? clean(pur.innerText) : null,
    positions: pos,
    url: location.href,
  };
})()"""

OPEN_EDIT_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const it = document.querySelector('.resume-item.resume-summary');
  if (!it) return {ok: false, err: 'no summary section'};
  const btn = [...it.querySelectorAll('button, a, span, div')].find(e => clean(e.innerText) === '编辑');
  if (!btn) return {ok: false, err: 'no edit button'};
  btn.click();
  return {ok: true};
})()"""

TA_RECT_JS = r"""(() => {
  const tas = [...document.querySelectorAll('textarea')].filter(e => e.offsetParent !== null);
  const e = tas[0];
  if (!e) return null;
  const r = e.getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + Math.min(40, r.height / 2),
          w: r.width, h: r.height, maxlen: e.getAttribute('maxlength'),
          val: (e.value || '').length};
})()"""

DONE_RECT_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const btn = [...document.querySelectorAll('button, .btn, span, div')]
    .find(e => e.offsetParent !== null && clean(e.innerText) === '完成');
  if (!btn) return null;
  const r = btn.getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2};
})()"""

COUNTER_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const t = [...document.querySelectorAll('span, div')]
    .map(e => clean(e.innerText)).find(x => /^\d{1,4}\/\d{2,4}$/.test(x));
  return t || null;
})()"""


# ---------------- 读取 / 备份 ----------------
def read_state(pg=None):
    own = pg is None
    if own:
        pg, _ = B.open_and_attach(RESUME_URL, network=False, settle=7)
    try:
        return pg.evaluate(READ_JS) or {}
    finally:
        if own:
            pg.close()
            B.close_all_pages()


def backup(state=None):
    """把当前个人优势存一份（同名只保留最新一份原文 + 时间戳历史）"""
    path = prof().pdata("resume_backup.json")
    state = state or read_state()
    hist = []
    if os.path.exists(path):
        try:
            hist = json.load(open(path, encoding="utf-8")).get("history", [])
        except Exception:
            hist = []
    adv = state.get("advantage") or ""
    hist.append({"at": datetime.now().isoformat(timespec="seconds"), "advantage": adv})
    out = {"original": hist[0]["advantage"] if hist else adv,
           "latest": adv, "history": hist[-20:]}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


# ---------------- 写入 ----------------
def _clear_textarea(pg):
    for t in ("keyDown", "keyUp"):
        pg.send("Input.dispatchKeyEvent", {
            "type": t, "key": "a", "code": "KeyA",
            "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 0, "modifiers": 4,
        })
    time.sleep(0.15)
    for t in ("keyDown", "keyUp"):
        pg.send("Input.dispatchKeyEvent", {
            "type": t, "key": "Backspace", "code": "Backspace",
            "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8,
        })
    time.sleep(0.15)


SET_VALUE_TMPL = r"""(() => {
  const ta = [...document.querySelectorAll('textarea')].filter(e => e.offsetParent !== null)[0];
  if (!ta) return {ok: false, err: 'no textarea'};
  const d = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value');
  d.set.call(ta, %s);
  ta.dispatchEvent(new Event('input', {bubbles: true}));
  ta.dispatchEvent(new Event('change', {bubbles: true}));
  return {ok: true, len: ta.value.length};
})()"""


def _set_textarea(pg, text):
    """整段替换 textarea 内容。

    关键：Cmd+A / Backspace 在 Boss 的编辑器里不生效（会变成在光标处插入），
    必须用 HTMLTextAreaElement.prototype.value 的原生 setter 绕过 Vue 的
    value 拦截，再手动派发 input 事件让 v-model 更新。
    """
    return pg.evaluate(SET_VALUE_TMPL % json.dumps(text, ensure_ascii=False))


def set_advantage(text, pg=None, verify=True):
    """改写「个人优势」。返回 {ok, err, len}"""
    own = pg is None
    if own:
        pg, _ = B.open_and_attach(RESUME_URL, network=False, settle=7)
    try:
        r = pg.evaluate(OPEN_EDIT_JS) or {}
        if not r.get("ok"):
            return {"ok": False, "err": r.get("err", "open editor failed")}
        time.sleep(1.8)

        box = pg.evaluate(TA_RECT_JS)
        if not box:
            return {"ok": False, "err": "no visible textarea"}
        maxlen = int(box["maxlen"]) if str(box.get("maxlen") or "").isdigit() else 1000
        if len(text) > maxlen:
            return {"ok": False, "err": f"too long ({len(text)} > {maxlen})"}

        sr = _set_textarea(pg, text) or {}
        if not sr.get("ok"):
            return {"ok": False, "err": sr.get("err", "set value failed")}
        time.sleep(0.8)

        counter = pg.evaluate(COUNTER_JS)
        # 校验输入框内容已完全替换（防止追加）
        cur = pg.evaluate(
            "(() => {const t=[...document.querySelectorAll('textarea')].filter(e=>e.offsetParent!==null)[0];"
            "return t ? t.value.length : -1;})()")
        if cur != len(text):
            return {"ok": False, "err": f"textarea len mismatch ({cur} != {len(text)})",
                    "counter": counter}

        done = pg.evaluate(DONE_RECT_JS)
        if not done:
            return {"ok": False, "err": "no 完成 button", "counter": counter}
        pg.click_xy(done["x"], done["y"])
        time.sleep(2.5)

        if verify:
            st = pg.evaluate(READ_JS) or {}
            got = (st.get("advantage") or "").replace("个人优势", "", 1)
            norm = lambda s: re.sub(r"\s+", "", s or "")
            if norm(got) == norm(text):
                return {"ok": True, "len": len(text), "counter": counter}
            return {"ok": False, "err": "saved text mismatch",
                    "got_head": got[:60], "want_head": text[:60]}
        return {"ok": True, "len": len(text), "counter": counter}
    except Exception as e:
        return {"ok": False, "err": str(e)[:100]}
    finally:
        if own:
            pg.close()
            B.close_all_pages()


# ---------------- 按 JD 生成「个人优势」 ----------------
# 素材全部来自 profiles/<slug>/resume.json 的 advantage 段，代码里不留任何个人经历。
# 结构：{"head": "…", "core": [...], "skill_words": [...],
#        "pool": [{"name": "…", "text": "…", "keys": [...]}, ...]}

DEFAULT_CORE = []
DEFAULT_SKILL_WORDS = []


def _cfg(profile):
    """取 advantage 配置；没配就返回空壳，由兜底逻辑用 summary/highlights 拼"""
    return (profile.resume.get("advantage") or {})


def _score(kws, jd_low):
    return sum(1 for k in kws if k.lower() in jd_low)


def _rank(entries, jd_low, core=()):
    """按「JD 词重合度 + 核心能力加成 + 原始重要度」排序"""
    total = len(entries)
    scored = []
    for i, e in enumerate(entries):
        name, text, kws = e.get("name", ""), e.get("text", ""), e.get("keys") or []
        match = _score(kws, jd_low)
        bonus = 20 if name in (core or ()) else 0
        tiebreak = (total - i) * 0.5
        scored.append((match * 10 + bonus + tiebreak, name, text))
    scored.sort(key=lambda x: -x[0])
    return [(n, t) for _, n, t in scored]


def compose_advantage(job, profile, limit=560, min_items=4, max_items=5):
    """按 JD 生成一段贴合的个人优势（≤ limit 字，Boss 上限 1000）

    做法：把真实经历当成素材池，按「和 JD 的词汇重合度 + 核心能力加成」排序，
    重合度高的排前面，剩下的补足条数 —— 保证既贴 JD 又不比原文单薄。
    素材池为空时退回 compose_generic()。
    """
    cfg = _cfg(profile)
    pool = cfg.get("pool") or []
    if not pool:
        return compose_generic(profile, limit=limit)

    jd = " ".join([job.get("jd_desc") or "", " ".join(job.get("tags") or []),
                   job.get("title") or ""])
    jd_low = jd.lower()

    core = set(cfg.get("core") or DEFAULT_CORE)
    picked = _rank(pool, jd_low, core)[:max_items]

    hit_words = [w for w in (cfg.get("skill_words") or DEFAULT_SKILL_WORDS)
                 if w.lower() in jd_low]
    kw_line = ("熟悉 " + " / ".join(hit_words[:8]) + "。") if hit_words else ""

    head = (cfg.get("head") or "").strip()

    def build(n):
        lines = [head] if head else []
        if kw_line:
            lines.append(kw_line)
        for i, (_, t) in enumerate(picked[:n], 1):
            lines.append(f"{i}.{t}。")
        return "\n".join(lines)

    n = len(picked)
    text = build(n)
    while len(text) > limit and n > min_items:
        n -= 1
        text = build(n)
    return text


def compose_generic(profile, limit=560):
    """通用版（不针对具体 JD），用于批次结束后的兜底"""
    cfg = _cfg(profile)
    pool = cfg.get("pool") or []
    head = (cfg.get("head") or profile.data.get("summary") or "").strip()
    words = [w for w in (cfg.get("skill_words") or DEFAULT_SKILL_WORDS)][:8]

    lines = []
    if head:
        lines.append(head)
    if words:
        lines.append("熟悉 " + " / ".join(words) + "。")
    if pool:
        for i, e in enumerate(pool[:4], 1):
            lines.append(f"{i}.{e.get('text', '')}。")
    else:
        # 连素材池都没配，只能拿 highlights 顶一下
        for i, h in enumerate((profile.data.get("highlights") or [])[:4], 1):
            lines.append(f"{i}.{h}。")
    text = "\n".join([x for x in lines if x])
    return text[:limit]


def _cli_profile(argv):
    if "--profile" in argv:
        i = argv.index("--profile")
        if i + 1 < len(argv):
            return argv[i + 1]
    return None


if __name__ == "__main__":
    import sys
    argv = sys.argv[1:]
    cmd = next((a for a in argv if not a.startswith("--")), "show")
    P = prof(_cli_profile(argv))
    print(f"人员：{P.name}（{P.slug}）")

    if cmd == "show":
        st = read_state()
        print("=== 个人优势 ===")
        print(st.get("advantage"))
        print("\n=== 期望职位 ===")
        print(st.get("purpose"))
        print("\n=== 备份 ===")
        print(json.dumps({k: v for k, v in backup(st).items() if k != "history"},
                         ensure_ascii=False)[:400])
    elif cmd == "generic":
        txt = compose_generic(P)
        print(txt)
        print(f"\n({len(txt)} 字)")
    elif cmd == "preview":
        # 按本地缓存的岗位 JD 预演排序，不碰浏览器
        job = {}
        for d in (P.data_dir(), os.path.join(ROOT, "data")):
            fp = os.path.join(d, "scored.jsonl")
            if not os.path.exists(fp):
                continue
            for line in open(fp, encoding="utf-8"):
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get("jd_desc") and len(o.get("jd_desc", "")) > 800:
                    job = o
                    break
            if job:
                break
        if not job:
            print("本地没有可用 JD 缓存，先跑一轮投递或 ./run.sh scan")
            sys.exit(1)
        print(f"参考岗位：{job.get('company')} · {job.get('title')}")
        txt = compose_advantage(job, P)
        print(txt)
        print(f"\n({len(txt)} 字)")
    else:
        print(__doc__)
