"""会话结果分类：谁真回了、谁拒了、谁没动静

给「按 HR 回复重做简历」和「投递记录」提供数据源。
结果写到 data/<slug>/conversation_status.json（每个账号互不干扰）。

用法：
  python outcomes.py                 # 用默认 profile
  python outcomes.py --profile xxx   # 指定人员
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

import boss_cdp as B
import profile_loader as PL

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---- 语义判定 ----
REJECT_KW = ["不合适", "不太合适", "不匹配", "不太匹配", "暂不考虑", "暂时不考虑",
             "抱歉", "遗憾", "已经招到", "已招到", "招满了", "已招满", "不符合",
             "暂时不需要", "已找到", "感谢关注", "谢谢关注", "不看了", "已有合适"]
POSITIVE_KW = ["可以聊", "聊一聊", "聊聊", "方便", "简历", "面试", "面聊", "面谈",
               "约个", "约一下", "什么时间", "时间", "加微信", "微信", "电话",
               "沟通", "来公司", "到面", "复试", "初试", "期望", "薪资", "到岗",
               "你好啊", "您好", "有兴趣", "感兴趣", "发一份", "发我"]
HOLD_KW = ["已收到", "收到", "评估", "稍后", "会尽快", "合适会联系", "内部"]
# Boss 系统卡片/通知，不算 HR 真人回复
SYSTEM_KW = ["竞争者PK", "查看详细分析", "优秀竞争者", "共人投递",
             "附件简历内的联系方式", "您加密的附件简历", "该职位竞争者",
             "是否同意", "点击查看附件", "已发送给Boss", "已发送给 Boss",
             "交换简历", "同意 拒绝"]


def is_system(text):
    return any(k in text for k in SYSTEM_KW)


def classify(hr_texts):
    """hr_texts: 按时间顺序的 HR 真人消息列表。返回 (status, reason)"""
    real = [t for t in hr_texts if t and not is_system(t)]
    if not real:
        return "no_reply", "仅系统卡片"
    joined = " ".join(real)
    if any(k in joined for k in REJECT_KW):
        return "reject", real[-1][:60]
    if any(k in joined for k in POSITIVE_KW):
        return "positive", real[-1][:60]
    if any(k in joined for k in HOLD_KW):
        return "hold", real[-1][:60]
    return "neutral", real[-1][:60]


def scan(profile=None):
    """遍历所有会话，返回 [{peer, company, hr_name, status, reason, last_mine, msgs}]"""
    P = profile or PL.load_or_die()
    B.set_profile(P)
    pg, _ = B.open_and_attach(B.CHAT_URL, network=False, settle=6)
    out = []
    try:
        convs = B.list_conversations(pg) or []
        B.log(f"[{P.name}] 扫描 {len(convs)} 个会话 ...")
        for c in convs:
            peer = B.open_conversation(c["idx"], pg)
            if not peer:
                continue
            time.sleep(1.2)
            chat = B.read_current_chat(pg)
            msgs = chat.get("messages") or []
            hr_texts = [m["text"] for m in msgs if not m["mine"]]
            status, reason = classify(hr_texts)
            out.append({
                "idx": c["idx"],
                "peer": peer,
                "list_text": c["text"],
                "status": status,
                "reason": reason,
                "n_msgs": len(msgs),
                "last_mine": bool(msgs and msgs[-1]["mine"]),
                "hr_msgs": [t for t in hr_texts if not is_system(t)][-3:],
                "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            B.log(f"  [{status:9}] {peer[:26]} | {reason[:40]}")
    finally:
        pg.close()
        B.close_all_pages()
    path = P.pdata("conversation_status.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


def _cli_profile():
    argv = sys.argv[1:]
    if "--profile" in argv:
        i = argv.index("--profile")
        if i + 1 < len(argv):
            return argv[i + 1]
    return None


if __name__ == "__main__":
    rows = scan(PL.load_or_die(_cli_profile()))
    from collections import Counter
    print(Counter(r["status"] for r in rows))
