"""投递后监控：逐个体检「已投岗位」的会话状态（是否送达 / 有没有 HR 回复）

用法：
  python monitor_applies.py --profile <slug>                    # 监控 watchlist.json 里的岗位
  python monitor_applies.py --profile <slug> --add <id,id>      # 追加监控目标
  python monitor_applies.py --profile <slug> --days 3           # 只监控最近 3 天投的

输出：
  data/<slug>/apply_monitor.json   每岗最新状态（末条消息、是否已回复、回复原文）
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta

import boss_cdp as B
import profile_loader as PL

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def load(path, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def norm(s):
    return (s or "").replace(" ", "").replace("　", "")


def main():
    argv = sys.argv[1:]
    slug = argv[argv.index("--profile") + 1] if "--profile" in argv else None
    P = PL.load(slug)
    B.set_profile(P)
    if not B.launch():
        print("Chrome 启动失败")
        return

    wl_path = os.path.join(DATA, P.slug, "watchlist.json")
    wl = load(wl_path, {})

    led = load(os.path.join(DATA, P.slug, "collected_jobs.json"), {})
    if "--add" in argv:
        for jid in argv[argv.index("--add") + 1].split(","):
            e = led.get(jid)
            if e:
                wl[jid] = {"id": jid, "company": e.get("company"), "title": e.get("title"),
                           "salary": e.get("salary"), "url": e.get("url")}
    if "--days" in argv:
        n = int(argv[argv.index("--days") + 1])
        hist = load(P.pdata("applied.json"), [])
        since = (datetime.now() - timedelta(days=n)).isoformat()
        for a in hist:
            j = a.get("job") or {}
            if (a.get("at") or "") >= since and j.get("id") and a.get("ok"):
                wl[j["id"]] = {"id": j["id"], "company": j.get("company"),
                               "title": j.get("title"), "salary": j.get("salary"),
                               "url": j.get("url")}
    json.dump(wl, open(wl_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if not wl:
        print("监控列表为空（用 --add 或 --days 指定）")
        return

    pg, _ = B.open_and_attach(B.CHAT_URL, network=False, settle=6)
    convs = B.list_conversations(pg) or []
    out = {}
    for jid, w in wl.items():
        comp = norm(w.get("company"))
        title = norm(w.get("title"))
        hit = None
        for c in convs:
            t = norm(c["text"])
            if comp and comp in t:
                hit = c
                break
        if not hit:
            for c in convs:
                t = norm(c["text"])
                if title and title in t:
                    hit = c
                    break
        if not hit:
            out[jid] = {**w, "found": False, "replied": None,
                        "note": "会话列表里没有该岗位（对方可能未回/已关闭会话）",
                        "checked_at": datetime.now().isoformat(timespec="seconds")}
            continue
        B.open_conversation(hit["idx"], pg)
        time.sleep(1.8)
        d = B.read_current_chat(pg=pg) or {}
        msgs = [m for m in (d.get("messages") or [])
                if m.get("text") and "竞争者PK" not in m.get("text", "")]
        hr = [m["text"] for m in msgs if not m.get("mine")]
        out[jid] = {**w, "found": True, "replied": bool(hr),
                    "peer": (hit.get("text") or "")[:60],
                    "hr_msgs": hr[-3:],
                    "last_mine": next((m["text"] for m in reversed(msgs) if m.get("mine")), ""),
                    "note": "HR 已回复" if hr else "已送达，暂无回复",
                    "checked_at": datetime.now().isoformat(timespec="seconds")}
        time.sleep(1.2)
    pg.close()
    B.close_all_pages()

    json.dump(out, open(os.path.join(DATA, P.slug, "apply_monitor.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"监控 {len(out)} 个岗位")
    for jid, r in out.items():
        flag = "★回复" if r.get("replied") else ("无会话" if not r.get("found") else "待回")
        print(f"  [{flag}] {(r.get('company') or '')[:16]} · {(r.get('title') or '')[:20]}"
              + (f" | HR: {r['hr_msgs'][-1][:40]}" if r.get("hr_msgs") else ""))


if __name__ == "__main__":
    main()
