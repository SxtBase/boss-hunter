"""把按 JD 定制的附件简历上传到 Boss 附件池，并主动发给 HR

Boss 的「发简历」弹窗**只列附件池里的文件**，而附件池上限 3 份。
所以「每个 JD 的定制简历自动发出去」的完整链路是：

    本地 PDF ──① 已在池里？──是──┐
                    │否            │
                    ├─② 腾位置（删最旧的）──┐
                    ├─③ 拖拽上传 ──────────┤
                    └──────────────────────┴─④ 打开会话 → 点「发简历」
                                              → 选中该文件 → 点「发送」

安全约束（重要）：
  · 只删**本程序自己传上去的**文件（记录在 data/<slug>/uploaded_resumes.json）
  · 池子满了又没有自己的文件可删时，**不动用户原有简历**，直接跳过并告警
  · 除非 profile 里显式写 `resume.pool_policy = "oldest"`，否则绝不删别人的文件

CLI：
  python resume_deliver.py list                    # 看池子现状
  python resume_deliver.py ensure <pdf>            # 上传（必要时腾位置）
  python resume_deliver.py send <pdf> --peer 水滴   # 发给指定会话
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

import boss_cdp as B
import cdp
import profile_loader as PL

RESUME_URL = "https://www.zhipin.com/web/geek/resume"
POOL_LIMIT = 3


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


# ---------------- 池子 ----------------
POOL_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const panel = document.querySelector('.resume-attachment');
  if (!panel) return {found: false, items: []};
  const m = clean(panel.innerText).match(/(\d+)\s*\/\s*(\d+)/);
  return {
    found: true,
    used: m ? +m[1] : null,
    limit: m ? +m[2] : null,
    items: [...panel.querySelectorAll('.annex-item')].map((e, i) => ({
      i, text: clean(e.innerText).slice(0, 140),
    })),
  };
})()"""


def pool(pg=None):
    """读附件池现状"""
    own = pg is None
    if own:
        pg, _ = B.open_and_attach(RESUME_URL, network=False, settle=7)
    try:
        return pg.evaluate(POOL_JS) or {"found": False, "items": []}
    finally:
        if own:
            pg.close()
            B.close_all_pages()


def _own_uploads(slug):
    """本程序上传过的文件清单（用于安全删除）"""
    path = PL.load_or_die(slug).pdata("uploaded_resumes.json")
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def _save_own_uploads(slug, items):
    path = PL.load_or_die(slug).pdata("uploaded_resumes.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)


def _short(name):
    """去掉扩展名，作为池内匹配用的标识"""
    return os.path.splitext(os.path.basename(name))[0]


# Boss 对附件简历文件名有长度限制：实测 27 字能传，40 字会静默失败（无任何报错）。
# 所以上传前统一裁成短名：去掉版本号/日期后缀，全角括号换成短横线，压到 26 字以内。
MAX_UPLOAD_NAME = 26


def upload_name(pdf_path):
    """本地 PDF → 上传到 Boss 时用的短文件名"""
    stem = _short(pdf_path)
    s = re.sub(r"[-_]v\d+[-_]?\d{0,8}.*$", "", stem)      # -v2-20261024 / -v1
    s = re.sub(r"[-_]推测$", "", s)
    s = s.replace("（", "-").replace("）", "-").replace("(", "-").replace(")", "-")
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    if len(s) > MAX_UPLOAD_NAME:
        s = s[:MAX_UPLOAD_NAME].rstrip("-")
    return s + ".pdf"


def find_in_pool(pg, pdf_path):
    """池子里有没有这份 PDF（按上传后的短名匹配，Boss 展示可能截断）"""
    key = _short(upload_name(pdf_path))[:14]
    for it in pool(pg).get("items", []):
        if key and key in (it.get("text") or ""):
            return it
    return None


# ---------------- 删除 ----------------
DELETE_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const d = document.querySelector('.resume-attachment .annex-item:nth-child(%d)');
  const del = d ? d.querySelector('.annex-operate-delete') : null;
  if (!del) return 'no delete btn';
  del.click();
  return 'clicked';
})()"""

CONFIRM_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const btns = [...document.querySelectorAll('.dialog-wrap button, .dialog-container button, .boss-popup__wrapper button, .dialog-wrap .btn')]
    .filter(e => e.offsetParent !== null);
  for (const b of btns) {
    if (/^(确定|确认|删除)$/.test(clean(b.innerText))) { b.click(); return clean(b.innerText); }
  }
  return null;
})()"""


def _hover(pg, idx):
    box = pg.evaluate(f"""(() => {{
      const e = document.querySelectorAll('.resume-attachment .annex-item')[{idx}];
      if (!e) return null;
      const r = e.getBoundingClientRect();
      return {{x: r.x + r.width / 2, y: r.y + r.height / 2}};
    }})()""")
    if not box:
        return False
    pg.send("Input.dispatchMouseEvent", {
        "type": "mouseMoved", "x": box["x"], "y": box["y"], "button": "none"})
    time.sleep(0.9)
    return True


def delete_by_index(pg, idx):
    """删池子里第 idx 个文件（调用方负责确认它是不是我们传的）"""
    if not _hover(pg, idx):
        return {"ok": False, "err": "item not found"}
    r = pg.evaluate(DELETE_JS % (idx + 1))
    if r != "clicked":
        return {"ok": False, "err": r}
    time.sleep(1.6)
    conf = pg.evaluate(CONFIRM_JS)
    time.sleep(2.4)
    return {"ok": True, "confirmed": conf}


# ---------------- 上传 ----------------
DROP_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const dlg = [...document.querySelectorAll('.dialog-wrap, .dialog-container')]
    .find(e => e.offsetParent !== null && /拖拽文件/.test(clean(e.innerText)));
  if (!dlg) return null;
  const zone = dlg.querySelector('.upload-resume__old, .dialog-body') || dlg;
  const r = zone.getBoundingClientRect();
  return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};
})()"""


def upload_pdf(pg, pdf_path):
    """在当前简历页上拖拽上传一份 PDF（用规范化短名，避开 Boss 的文件名长度限制）"""
    if not os.path.exists(pdf_path):
        return {"ok": False, "err": "file not found"}
    shown = upload_name(pdf_path)

    # 复制成短名再拖，否则 Boss 会静默失败
    tmp_dir = os.path.join(os.path.dirname(os.path.abspath(pdf_path)), "_upload")
    os.makedirs(tmp_dir, exist_ok=True)
    tmp = os.path.join(tmp_dir, shown)
    if os.path.abspath(tmp) != os.path.abspath(pdf_path):
        import shutil
        shutil.copyfile(pdf_path, tmp)
    drag_file = tmp

    r = pg.evaluate(r"""(() => {
      const clean = s => (s || '').replace(/\s+/g, ' ').trim();
      const a = document.querySelector('.resume-attachment .sider-title-operate');
      if (a) a.click();
      return 'menu';
    })()""")
    time.sleep(1.2)
    pick = pg.evaluate(r"""(() => {
      const clean = s => (s || '').replace(/\s+/g, ' ').trim();
      const it = [...document.querySelectorAll('.resume-attachment .operate-list-item')]
        .find(e => clean(e.innerText) === '上传简历');
      if (!it) return 'no item';
      if ((it.className || '').includes('is-disabled')) return 'disabled';
      it.click(); return 'ok';
    })()""")
    if pick != "ok":
        return {"ok": False, "err": f"上传菜单: {pick}（池子可能已满）"}
    time.sleep(2.2)

    zone = pg.evaluate(DROP_JS)
    if not zone:
        return {"ok": False, "err": "no drop zone"}
    data = {
        "items": [{"mimeType": "application/pdf", "data": "", "title": "", "baseURL": ""}],
        "files": [drag_file],
        "dragOperationsMask": 1,
    }
    for t in ("dragEnter", "dragOver", "drop"):
        pg.send("Input.dispatchDragEvent", {"type": t, "x": zone["x"], "y": zone["y"], "data": data})
        time.sleep(0.7)

    # 等上传完成：出现"确定添加"就点，然后看池子里有没有
    for i in range(14):
        time.sleep(1.5)
        done = pg.evaluate(r"""(() => {
          const clean = s => (s || '').replace(/\s+/g, ' ').trim();
          const dlg = [...document.querySelectorAll('.dialog-wrap, .dialog-container')]
            .find(e => e.offsetParent !== null);
          if (!dlg) return null;
          const b = [...dlg.querySelectorAll('button, .btn, a')].filter(e => e.offsetParent !== null)
            .find(e => /^(确定添加|确定|确认添加|确认|保存|完成|上传)$/.test(clean(e.innerText)));
          if (b) { b.click(); return clean(b.innerText); }
          return null;
        })()""")
        if done:
            log(f"  上传确认: {done}")
            time.sleep(2)
        if find_in_pool(pg, pdf_path):
            return {"ok": True, "name": shown}
    return {"ok": False, "err": f"上传后池子里没找到（{shown}）", "pool": pool(pg)}


# ---------------- 发简历 ----------------
OPEN_DLG_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const el = [...document.querySelectorAll('.message-controls *')]
    .filter(e => e.offsetParent !== null && e.children.length === 0)
    .find(e => clean(e.innerText) === '发简历');
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};
})()"""

DLG_STATE_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const d = document.querySelector('.choose-resume-dialog');
  if (!d) return {found: false};
  const btn = d.querySelector('.footer button, .footer .btn');
  return {
    found: true,
    items: [...d.querySelectorAll('li.list-item')].map((li, i) => ({
      i, text: clean(li.innerText).slice(0, 120),
      selected: /selected|active|checked/.test(li.className || ''),
    })),
    btn: btn ? {text: clean(btn.innerText), disabled: btn.disabled,
                cls: (btn.className || '').slice(0, 60)} : null,
  };
})()"""


def send_attachment(pg, pdf_path, dry=False):
    """在当前会话里点「发简历」→ 选中这份 PDF → 发送"""
    key = _short(upload_name(pdf_path))[:14]
    r = pg.evaluate(OPEN_DLG_JS)
    if not r:
        return {"ok": False, "err": "no 发简历 button"}
    pg.click_xy(r["x"], r["y"])
    time.sleep(2.6)

    st = pg.evaluate(DLG_STATE_JS)
    if not st.get("found"):
        return {"ok": False, "err": "选择简历弹窗没出现"}
    hit = next((it for it in st["items"] if key and key in it["text"]), None)
    if not hit:
        return {"ok": False, "err": "弹窗里没有这份简历",
                "have": [it["text"][:24] for it in st["items"]]}

    # 选中
    box = pg.evaluate(f"""(() => {{
      const li = document.querySelectorAll('.choose-resume-dialog li.list-item')[{hit['i']}];
      if (!li) return null;
      const b = li.getBoundingClientRect();
      return {{x: Math.round(b.x + b.width / 2), y: Math.round(b.y + b.height / 2)}};
    }})()""")
    if not box:
        return {"ok": False, "err": "选中失败"}
    pg.click_xy(box["x"], box["y"])
    time.sleep(1.4)

    st2 = pg.evaluate(DLG_STATE_JS)
    btn = st2.get("btn") or {}
    if btn.get("disabled"):
        return {"ok": False, "err": "发送按钮仍禁用"}
    if dry:
        # 关掉弹窗，不真发
        pg.evaluate("(() => {const c=document.querySelector('.boss-popup__close');if(c)c.click();})()")
        return {"ok": True, "dry": True, "selected": hit["text"][:40]}

    box = pg.evaluate(r"""(() => {
      const b = document.querySelector('.choose-resume-dialog .footer button, .choose-resume-dialog .footer .btn');
      if (!b) return null;
      const r = b.getBoundingClientRect();
      return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};
    })()""")
    if not box:
        return {"ok": False, "err": "找不到发送按钮"}
    pg.click_xy(box["x"], box["y"])
    time.sleep(2.6)

    gone = pg.evaluate("(() => !document.querySelector('.choose-resume-dialog'))()")
    chat = B.read_current_chat(pg) or {}
    msgs = chat.get("messages") or []
    last = msgs[-1]["text"] if msgs else ""
    sent = bool(gone) and (key[:8] in last or "简历" in last or not last)
    return {"ok": sent, "dialog_closed": gone, "last_msg": last[:80],
            "resume": hit["text"][:40]}


# ---------------- 组合 ----------------
def ensure_in_pool(pdf_path, pg=None, policy=None, slug=None, dry=False):
    """保证这份 PDF 在附件池里；必要时腾位置。返回 {ok, action, ...}"""
    own = pg is None
    if own:
        pg, _ = B.open_and_attach(RESUME_URL, network=False, settle=7)
    try:
        st = pool(pg)
        if find_in_pool(pg, pdf_path):
            return {"ok": True, "action": "already", "name": upload_name(pdf_path)}

        if not st.get("found"):
            return {"ok": False, "err": "附件区没加载出来"}

        used, limit = st.get("used"), st.get("limit") or POOL_LIMIT
        need_free = used is not None and used >= limit

        # 腾位置：优先删自己传的；policy=oldest 才允许删别人的
        policy = policy or "own"
        victim = None
        if need_free:
            mine = _own_uploads(slug) if slug else []
            if policy in ("own", "oldest"):
                for it in st["items"]:
                    if any(_short(m.get("name", ""))[:14] in (it.get("text") or "")
                           for m in mine):
                        victim = it
                        break
            if victim is None and policy == "oldest":
                victim = st["items"][0] if st["items"] else None
            if victim is None:
                return {"ok": False, "action": "pool_full",
                        "err": f"附件池已满 {used}/{limit}，且没有本程序上传的文件可删",
                        "have": [it["text"][:26] for it in st["items"]]}

        if dry:
            return {"ok": True, "action": "would_upload", "dry": True,
                    "free_up": victim["text"][:26] if victim else None,
                    "name": upload_name(pdf_path)}

        if victim is not None:
            log(f"  腾位置：删除 {victim['text'][:26]}")
            d = delete_by_index(pg, victim["i"])
            if not d.get("ok"):
                return {"ok": False, "err": f"删除失败 {d}"}
            time.sleep(1.5)

        up = upload_pdf(pg, pdf_path)
        if not up.get("ok"):
            return {"ok": False, "err": up.get("err"), "pool": up.get("pool")}
        if slug:
            mine = _own_uploads(slug)
            mine = [m for m in mine if _short(m.get("name", "")) != _short(upload_name(pdf_path))]
            mine.append({"name": upload_name(pdf_path),
                         "at": time.strftime("%Y-%m-%d %H:%M")})
            _save_own_uploads(slug, mine)
        return {"ok": True, "action": "uploaded", "name": upload_name(pdf_path)}
    finally:
        if own:
            pg.close()
            B.close_all_pages()


def _pick_conv(convs, keys):
    """在会话列表里按 keys 由严到宽地找，返回 (idx, text)"""
    for k in keys:
        if not k:
            continue
        for c in convs:
            if k in (c.get("text") or ""):
                return c["idx"], c.get("text") or ""
    return None, ""


def deliver(pdf_path, peer_keyword=None, dry=False, policy=None, slug=None, extra_keys=None):
    """上传（如需）+ 发给 HR。peer_keyword 为空则发给当前/第一个会话"""
    if slug is None:
        try:
            slug = PL.load().slug
        except Exception:
            slug = None

    r1 = ensure_in_pool(pdf_path, policy=policy, slug=slug, dry=dry)
    log(f"  附件池: {r1.get('action') or r1.get('err')}")
    if not r1.get("ok"):
        return {"ok": False, "stage": "upload", **r1}

    pg, _ = B.open_and_attach(B.CHAT_URL, network=False, settle=7)
    try:
        convs = B.list_conversations(pg) or []
        idx, peer = 0, ""
        if peer_keyword or extra_keys:
            keys = []
            if peer_keyword:
                keys += [peer_keyword, peer_keyword[:20], peer_keyword[:12]]
            keys += [k for k in (extra_keys or []) if k]
            idx, peer = _pick_conv(convs, keys)
            if idx is None:
                return {"ok": False, "stage": "find_peer",
                        "err": f"没找到会话 {keys[0]!r}"}
        peer = B.open_conversation(idx, pg) or peer
        time.sleep(2.5)
        r2 = send_attachment(pg, pdf_path, dry=dry)
        log(f"  发送: {peer[:26]} → {r2.get('ok')} {r2.get('err') or ''}")
        return {"ok": r2.get("ok"), "stage": "send", "peer": peer[:40], **r2}
    finally:
        pg.close()
        B.close_all_pages()


# ---------------- 批量：找出该发的会话 ----------------
REJECT_WORDS = ("不合适", "不匹配", "不太合适", "暂不", "遗憾", "祝您",
                "不匹配该职位", "不完全一致", "不匹配这个岗位", "不考虑")


def _is_rejection(text):
    t = text or ""
    return any(w in t for w in REJECT_WORDS)


def _peer_key(peer_text):
    """从台账的 peer 快照里抠出「姓名+公司+职位」这段，用来在实时会话列表里定位"""
    if not peer_text:
        return None
    s = re.sub(r"^\d{1,2}:\d{2}\s*", "", peer_text.strip())
    s = re.split(r"\[(?:送达|已读|未读)\]", s)[0].strip()
    return s or None


def _delivered_path(slug):
    return PL.load_or_die(slug).pdata("delivered_resumes.json")


def _delivered(slug):
    p = _delivered_path(slug)
    if not os.path.exists(p):
        return []
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def pending_targets(slug, only_replied=True):
    """从台账里挑出「HR 已回复 / 要过简历，且有定制 PDF」的会话"""
    P = PL.load_or_die(slug)
    led_path = P.pdata("ledger.json")
    if not os.path.exists(led_path):
        return []
    with open(led_path, encoding="utf-8") as f:
        ledger = json.load(f)

    done = {(d.get("job_id"), d.get("pdf")) for d in _delivered(slug)}
    out, seen = [], set()
    for e in ledger:
        pdf = e.get("resume_pdf")
        if not pdf or not os.path.exists(pdf):
            continue
        hr = (e.get("hr_reply") or "").strip()
        if only_replied and not hr:
            continue
        if _is_rejection(hr):          # HR 已经明确说不合适，别再发简历打扰
            continue
        kw = _peer_key(e.get("peer")) or (e.get("company") or "").strip()
        if not kw or len(kw) < 2:
            continue
        key = (e.get("job_id"), os.path.basename(pdf))
        if key in done or kw in seen:
            continue
        seen.add(kw)
        out.append({
            "job_id": e.get("job_id"),
            "company": e.get("company"),
            "pdf": pdf,
            "peer_key": kw,
            "company_key": (e.get("company") or "").strip(),
            "hr_reply": hr[:60],
        })
    return out


def deliver_pending(slug=None, dry=False, limit=None):
    """批量投递：HR 回复过的会话，把对应 JD 的定制 PDF 上传并发送"""
    P = PL.load_or_die(slug)
    B.set_profile(P)
    cfg = P.delivery
    if cfg["auto_send"] == "off":
        log("自动发送附件简历已关闭（delivery.auto_send=off）")
        return []
    limit = limit or cfg["max_per_run"]

    targets = pending_targets(slug, only_replied=(cfg["auto_send"] == "on_reply"))
    log(f"待发定制简历: {len(targets)} 个" + (f"（本轮最多 {limit}）" if len(targets) > limit else ""))
    results = []
    for t in targets[:limit]:
        log(f"  → {t['company']} | {os.path.basename(t['pdf'])[:36]}")
        r = deliver(t["pdf"], peer_keyword=t["peer_key"], dry=dry,
                    policy=cfg["pool_policy"], slug=slug,
                    extra_keys=[t.get("company_key")])
        r["company"] = t["company"]
        r["pdf"] = os.path.basename(t["pdf"])
        results.append(r)
        if r.get("ok") and not dry:
            items = _delivered(slug)
            items.append({"job_id": t["job_id"], "company": t["company"],
                          "pdf": os.path.basename(t["pdf"]),
                          "peer": r.get("peer", "")[:40],
                          "at": time.strftime("%Y-%m-%d %H:%M")})
            with open(_delivered_path(slug), "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=1)
        time.sleep(2)
    ok_n = sum(1 for r in results if r.get("ok"))
    log(f"定制简历投递完成: 成功 {ok_n} / {len(results)}")
    return results


# ---------------- CLI ----------------
if __name__ == "__main__":
    argv = sys.argv[1:]
    slug = None
    if "--profile" in argv:
        i = argv.index("--profile")
        slug = argv[i + 1]
        del argv[i:i + 2]
    P = PL.load_or_die(slug)
    B.set_profile(P)
    cmd = argv[0] if argv else "list"

    if cmd == "list":
        print(json.dumps(pool(), ensure_ascii=False, indent=1))
    elif cmd == "ensure":
        print(json.dumps(ensure_in_pool(argv[1], policy=P.delivery["pool_policy"],
                                        slug=P.slug), ensure_ascii=False, indent=1))
    elif cmd == "send":
        peer = None
        if "--peer" in argv:
            peer = argv[argv.index("--peer") + 1]
        print(json.dumps(deliver(argv[1], peer_keyword=peer, dry="--dry" in argv,
                                 policy=P.delivery["pool_policy"], slug=P.slug),
                         ensure_ascii=False, indent=1))
    elif cmd == "deliver":
        lim = None
        if "--limit" in argv:
            lim = int(argv[argv.index("--limit") + 1])
        print(json.dumps(deliver_pending(slug=P.slug, dry="--dry" in argv, limit=lim),
                         ensure_ascii=False, indent=1))
    elif cmd == "pending":
        print(json.dumps(pending_targets(P.slug), ensure_ascii=False, indent=1))
    else:
        print(__doc__)
