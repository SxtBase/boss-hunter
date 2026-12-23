#!/usr/bin/env python3
"""
boss-hunter 主入口

用法:
  python main.py login                    # 有头浏览器扫码登录(首次)
  python main.py search -k "AI 产品经理" --city 北京 --pages 3
  python main.py jobs --limit 10          # 抓 JD 详情
  python main.py resume                   # 按 JD 定制简历
  python main.py apply --limit 5          # 投递
  python main.py chat                     # 对话推进 + 排面试
  python main.py list                     # 查看所有岗位
  python main.py export                   # 导出面试表
  python main.py all -k "AI 产品经理" --city 北京   # 一键跑全流程
"""
import argparse, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import boss_bot as bb
import apply_chat as ac
import schedule as sch

def main():
    p = argparse.ArgumentParser(prog="boss-hunter", description="Boss 直聘自动化寻职")
    p.add_argument("cmd", choices=["login","search","jobs","resume","apply","chat","list","export","all","ping"])
    p.add_argument("-k","--keyword", default="AI 产品经理")
    p.add_argument("--city", default="北京")
    p.add_argument("--pages", type=int, default=3)
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--job-id", default=None)
    p.add_argument("--title", default=None)
    p.add_argument("--headed", action="store_true", help="显示浏览器窗口(登录用)")
    p.add_argument("--dry-run", action="store_true", help="不实际操作,只打印将要做什么")
    args = p.parse_args()

    if args.cmd == "ping":
        # 连通性自测
        from playwright.sync_api import sync_playwright
        try:
            with sync_playwright() as pw:
                b = pw.chromium.launch(headless=True)
                pg = b.new_page()
                pg.goto("https://www.zhipin.com/", timeout=30000)
                print("PING OK, title:", pg.title())
                b.close()
        except Exception as e:
            print("PING FAIL:", e)
            sys.exit(1)
    elif args.cmd == "login":
        bb.cmd_login(args)
    elif args.cmd == "search":
        bb.cmd_search(args)
    elif args.cmd == "jobs":
        bb.cmd_jobs(args)
    elif args.cmd == "resume":
        bb.cmd_resume(args)
    elif args.cmd == "apply":
        ac.cmd_apply(args)
    elif args.cmd == "chat":
        ac.cmd_chat(args)
    elif args.cmd == "list":
        _list()
    elif args.cmd == "export":
        ac.export_interviews()
    elif args.cmd == "all":
        bb.log("===== 一键全流程 =====")
        bb.log(f"[1/5] 搜索: {args.keyword} @ {args.city}")
        bb.cmd_search(args)
        bb.log("[2/5] 抓 JD")
        bb.cmd_jobs(args)
        bb.log("[3/5] 定制简历")
        bb.cmd_resume(args)
        bb.log("[4/5] 投递")
        ac.cmd_apply(args)
        bb.log("[5/5] 对话推进 + 排面试")
        ac.cmd_chat(args)
        bb.log("===== 完成 =====")

def _list():
    jobs = bb.load_jobs()
    if not jobs:
        print("（暂无岗位，先跑 search）"); return
    for j in jobs:
        jd = "有JD" if j.get("jd_desc") else "无JD"
        ap = "已投" if j.get("applied") else "未投"
        iv = j.get("interview") or {}
        ivs = f"面试:{iv.get('status','')}" if iv.get("datetime") else ""
        print(f"  {j.get('company','?'):12s} {j.get('title','?'):16s} {j.get('salary','')} [{jd}][{ap}] {ivs}")
    print(f"\n共 {len(jobs)} 个岗位")

if __name__ == "__main__":
    main()
