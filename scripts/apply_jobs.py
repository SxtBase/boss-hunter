"""对指定岗位执行投递：点「立即沟通」→ 补一条按 JD 定制的打招呼语 → 记 applied.json

只做「发起沟通 + 一句话自我介绍」，不上传附件（附件等 HR 回复后再由 resume_deliver 发）。

用法：
  python apply_jobs.py --profile <slug> --ids <id1,id2,...> [--dry]
  python apply_jobs.py --profile <slug> --from-v2        # 投 tailored_v2.json 里的全部
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime

import boss_cdp as B
import profile_loader as PL
import run_flow as F

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def main():
    argv = sys.argv[1:]
    slug = argv[argv.index("--profile") + 1] if "--profile" in argv else None
    dry = "--dry" in argv
    P = PL.load(slug)
    B.set_profile(P)
    if not B.launch():
        print("Chrome 启动失败")
        return

    led = json.load(open(os.path.join(DATA, P.slug, "collected_jobs.json"), encoding="utf-8"))
    if "--from-v2" in argv:
        v2 = json.load(open(os.path.join(DATA, P.slug, "tailored_v2.json"), encoding="utf-8"))
        ids = [x["id"] for x in v2]
    else:
        ids = argv[argv.index("--ids") + 1].split(",")

    hist = json.load(open(P.pdata("applied.json"), encoding="utf-8"))
    done = {(a.get("job") or {}).get("id") for a in hist if a.get("ok")}
    greeted = {(a.get("job") or {}).get("id") for a in hist if a.get("greeting_ok")}

    out = []
    for jid in ids:
        e = led.get(jid)
        if not e:
            print("  跳过（台账无此岗）", jid)
            continue
        job = dict(e)
        job.setdefault("tags", e.get("jd_tags") or [])
        label = f"{(job.get('company') or '')[:14]} · {(job.get('title') or '')[:20]}"
        if jid in done:
            print(f"  = 已投过，跳过 {label}")
            continue

        ok, info = B.greet(job, dry_run=dry)
        print(f"  {'OK ' if ok else 'ERR'} 沟通 {label} | {info}")
        rec = {"job": job, "ok": ok, "info": info,
               "at": datetime.now().isoformat(timespec="seconds")}
        if ok and not dry:
            time.sleep(3.5)
            msg = F.greeting_for(job, P)
            title = (job.get("title") or "").strip()
            company = (job.get("company") or "").strip()
            r = B.chat_send_to(title, msg) if title else {"ok": False, "err": "无标题"}
            if not r.get("ok") and company and "no conversation" in r.get("err", ""):
                r = B.chat_send_to(company, msg)
            rec["greeting"] = msg
            rec["greeting_ok"] = bool(r.get("ok"))
            print(f"      ✉ {msg[:60]}" + ("" if r.get("ok") else f"  ({r.get('err')})"))
        out.append(rec)
        if not dry:
            hist.append(rec)
            json.dump(hist, open(P.pdata("applied.json"), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
        time.sleep(5)

    print(f"完成：成功 {len([r for r in out if r.get('ok')])} / {len(out)}")
    json.dump(out, open(os.path.join(DATA, P.slug, "last_apply_result.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
