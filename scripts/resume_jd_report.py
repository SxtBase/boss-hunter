#!/usr/bin/env python3
"""把 resume_jd_audit.json 渲染成一份人看的 HTML 核对报告（深色）

数据来源：data/<slug>/resume_jd_audit.json（由 resume_jd_audit.py 生成）
人工判断：下面的 JOBS 字典（按 encryptJobId 索引），只写"机器算不出来"的部分
          —— 核心诉求、投不投、具体怎么改。分数和命中/缺失项一律来自 JSON，不手写。

用法：python resume_jd_report.py --profile <slug>
"""
from __future__ import annotations

import html
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")

# ---------------- 人工判断（按岗位 id） ----------------
# core   : JD 核心诉求一句话
# take   : 建议（投 / 谨慎投 / 不投）+ 一句话理由
# advice : 具体动作（改简历哪块、补什么）
JOBS = {
    "6352a1b160a6e3fe03x93ti9E1tX": {
        "core": "证券业务里的大模型提效产品：挖业务痛点 → 原型与提示词设计 → 数据监控 → 内部规模化推广。",
        "take": ("投", "JD 三个关键词（金融/大模型/提示词）全中，且是内部 B 端，没有 C 端短板。"),
        "advice": [
            "把「证券 / 财富管理」行业词提到个人优势第一行 —— JD 明确写证券业务创新应用。",
            "补一句「提示词设计与反馈机制」的具体做法（几轮迭代、指标怎么变），对应 JD 第 2 条。",
            "JD 要求 8 年以上产品策划经验，18 年工龄远超，建议把「资深」做成优势（带过团队/能独立扛线）。",
        ],
    },
    "2a8d5cc6bb4bd4b60nN5392-GFtY": {
        "core": "行业落地型 AI 产品：把 LLM/Agent 能力做成能卖进行业的方案，从 0 到 1 定义场景并交付。",
        "take": ("投", "17 个维度命中 14 个，是全场覆盖最广的一份；B 端行业落地正是主线经验。"),
        "advice": [
            "把「行业落地」从项目名里拎出来单独成行：哪个行业、解决什么痛点、上线后指标变化。",
            "补商业化口径（签约客户数 / 客单价 / 复购），JD 反复强调「转化为商业价值」。",
            "缺 ToC/电商 不影响 —— 这是 B 端岗，别为了凑关键词硬加。",
        ],
    },
    "20b29aa4f7a03f2f0nx529u-FlFY": {
        "core": "FDE：驻客户现场，用 Agent / Skill / 工具调用 / 知识库把工业场景跑通，从 PoC 做到规模化。",
        "take": ("投", "工业+能源+RAG+私有化全中，是全场地基最稳的一份；只差术语表述。"),
        "advice": [
            "简历里显式写出「工具调用（Function Calling）/ Skill / MCP」——实际做过工作流编排，但没写这几个字，机器和 HR 都筛不到。",
            "补客户现场交付证据：驻场、验收、客户培训、PoC 转商用的数量。",
            "JD 提到设备运维、视觉质检、能源审计，把电力/能源类项目往前提（有就直接对上）。",
        ],
    },
    "3bffb7f9121e3eb40nx42dW-EVZU": {
        "core": "AI 办公智能体的创作工作流：无限画布 + 生图生视频 + Agent/Skills 编排，落到广告/电商视觉/短剧场景。",
        "take": ("谨慎投", "智能体+工作流+多模态对得上，但产品形态是创作者工具，且 JD 只要 1~3 年，18 年属超配。"),
        "advice": [
            "把「多模态生成 + 工作流编排」的动手细节写细（哪个模型、怎么编排、效果指标），压过「管理」叙事。",
            "弱化「12 年 / 带 10 人团队」，避免被判定为超配、成本高、留不住。",
            "内容创作侧（画布/剪辑/素材）确实没有，别编；用「智能体编排能力可迁移」的角度讲。",
        ],
    },
    "138380ca6afc27580nZy3Ni1GVpU": {
        "core": "Agent 产品的设计取舍：主/子 Agent 分工、上下文隔离、Skill 与 RAG 的边界、失败模式护栏与评估体系。",
        "take": ("谨慎投", "这是全场最硬核的 Agent 岗，考的是设计判断；能力接近但简历没写这些取舍。"),
        "advice": [
            "加一段「Agent 设计取舍」：什么任务派给子 Agent、上下文怎么隔离、失败怎么降级 —— 直接对应 JD 前三条。",
            "把「上下文管理」「工具调用」写成明确小节，现在只有「工作流编排」一个近义词。",
            "准备 3 个能口述的真实案例（子 Agent vs 垂类 bot、Skill vs RAG、上下文窗口是稀缺资源），JD 明确要求不借工程师也能讲清。",
        ],
    },
    "aab0bdc930e2c93a0nx-3t-7EFVZ": {
        "core": "面向欧美市场的移动 App + 语音助手 + LLM 应用，从产品规划到交付全流程。",
        "take": ("谨慎投", "LLM 与产品规划对得上，但 ToC 移动端和出海经验是硬缺口。"),
        "advice": [
            "若要投：把语音/多模态交互、移动端相关经历往前提，英语能力单独写一行（JD 面向欧美用户）。",
            "985/211 + 移动 App 设计经验是明写的门槛，先自查是否满足，不满足别浪费沟通次数。",
        ],
    },
    "eacf9b70e0ab60010nx739q5F1tQ": {
        "core": "多模态 Agent 底座（编排/调度/记忆）+ Eval Harness 评估基准 + 人机协同 HITL + AIGC 内容创作落地。",
        "take": ("谨慎投", "Agent/Eval/多模态三项对得上，但 JD 把「AIGC/多模态核心落地」写成了硬要求。"),
        "advice": [
            "补 Eval Harness 的具体做法（指标口径、测试集规模、badcase 闭环），这是本岗最看重的一块。",
            "HITL（人机协同）与自校验/自修复没写过 —— 若做过人工审核闭环，换成这个说法写进去。",
            "内容创作/可控编辑确实缺，且 JD 写了「核心落地经验」优先，属于真实短板。",
        ],
    },
    "f073143657979a1a0nV93dm5FVBT": {
        "core": "AI APP 的 C 端体验：Agent 与用户触达的界面/流程设计，前后端能力边界与迭代指标。",
        "take": ("低优先", "C 端交互与电商场景都缺，技术理解力是加分项但不是决定项。"),
        "advice": [
            "真要投：突出「把复杂 AI 能力转成直观界面」的案例（智能问数/问答产品的交互设计）。",
            "补一个用户指标口径（留存/使用频次/满意度），C 端岗看这个。",
        ],
    },
    "443e61d90e6938880nx409-1GVFV": {
        "core": "服务器/算力硬件的产品全生命周期：部件选型、EVT/DVT/PVT 验证、NPI 试产量产、供应链与竞品分析。",
        "take": ("不投", "本质是硬件产品经理，软件/数据背景对不上；硬件选型与供应链是绕不过去的门槛。"),
        "advice": [
            "这份 PDF 不用再改 —— 命中项都是「项目管理/产品规划」这类通用词，属于表面相似。",
            "如果一定要碰算力方向，找「算力平台/调度软件」而不是「服务器整机」的岗位。",
        ],
    },
    "f33ee0e8d17bc35b0nN52NW5EFFW": {
        "core": "物理世界大模型 / 3D 人体重建 / 具身交互的产品化，加 API 能力包与行业解决方案商业化。",
        "take": ("不投", "3D/具身/硬件是硬门槛，15 个维度里缺 8 个，47% 主要来自通用项。"),
        "advice": [
            "3D 重建、动作理解、具身交互没有任何相关经历，投了也是陪跑。",
            "可留作观察：如果后续做「AI+工业视觉」的岗位再回看这家。",
        ],
    },
    "c734c8baaa7373bd0nx43Nu8FVNZ": {
        "core": "C 端 AI 娱乐产品：好玩、有记忆点、会被留下来；移动端设计 + 出海 + 英语工作语言。",
        "take": ("不投", "C 端/出海/英语三项硬门槛全缺，且 JD 只要求 1 年以上，定位是年轻执行型产品。"),
        "advice": [
            "不匹配是结构性的（B 端 12 年 vs C 端娱乐产品），改简历也补不出来。",
            "已取消收藏，不再跟进。",
        ],
    },
    "79b36df4b0db36fd0nN_2ty7E1VU": {
        "core": "JD 只有三句话：懂 AI（从产品角度）、懂产品（或高强度用过 AI）、懂技术（从技术角度）。",
        "take": ("手动确认", "JD 信息量太少（99 字），关键词核对不适用，需要人工看详情页判断。"),
        "advice": [
            "100-190K 的定价通常对应大厂 P8+/负责人岗，先确认是否要求大厂背景或团队规模。",
            "这类岗看作品与判断力，简历里最该前置的是「你定义过什么产品、结果如何」。",
        ],
    },
}


def esc(s):
    return html.escape(str(s or ""))


def ring(score):
    if score is None:
        return ('<div class="ring na"><span>n/a</span><small>JD 过短</small></div>')
    color = "#3ddc84" if score >= 75 else ("#4da3ff" if score >= 60 else "#ffb020")
    deg = round(score * 3.6)
    return (f'<div class="ring" style="background:conic-gradient({color} {deg}deg,#242936 0deg)">'
            f'<div class="ring-in"><b style="color:{color}">{score}</b><small>匹配度</small></div></div>')

def chip(text, cls):
    return f'<span class="chip {cls}">{esc(text)}</span>'


def build(rows, meta):
    n = len(rows)
    scored = [r for r in rows if r["score"] is not None]
    avg = round(sum(r["score"] for r in scored) / len(scored)) if scored else 0
    high = len([r for r in scored if r["score"] >= 70])
    mid = len([r for r in scored if 55 <= r["score"] < 70])
    low = len([r for r in scored if r["score"] < 55])
    take_count = {}
    for r in rows:
        t = JOBS.get(r["id"], {}).get("take", ("—", ""))[0]
        take_count[t] = take_count.get(t, 0) + 1

    # 共性缺口：按「缺这一项的岗位数」统计，别手写数字（容易和明细对不上）
    def miss_n(concept):
        return len([r for r in rows if concept in r["missing"]])

    n_toc = miss_n("ToC/用户产品")
    n_biz = miss_n("商业化/变现")
    n_tool = miss_n("工具链/Function Calling")
    n_ctx = miss_n("上下文工程")
    n_aigc = miss_n("生成式AI/AIGC")

    # ---- 顶部汇总表 ----
    trs = []
    for r in rows:
        j = JOBS.get(r["id"], {})
        sc = f"{r['score']}" if r["score"] is not None else "n/a"
        w = r["score"] if r["score"] is not None else 0
        color = "#3ddc84" if w >= 75 else ("#4da3ff" if w >= 60 else "#ffb020")
        take = j.get("take", ("—", ""))[0]
        tcls = {"投": "ok", "谨慎投": "warn", "低优先": "warn", "不投": "bad",
                "手动确认": "na"}.get(take, "na")
        trs.append(f"""<tr>
          <td class="c-name">{esc(r['company'])}<div class="sub">{esc(r['title'])}</div></td>
          <td class="c-sal">{esc(r['salary'])}</td>
          <td class="c-bar"><div class="bar"><i style="width:{w}%;background:{color}"></i></div><span>{sc}%</span></td>
          <td class="c-dim">{r['jd_dimensions']} 维 <span class="conf c{r['confidence']}">{r['confidence']}置信</span></td>
          <td><span class="tag {tcls}">{esc(take)}</span></td>
        </tr>""")

    # ---- 岗位卡片 ----
    cards = []
    for r in rows:
        j = JOBS.get(r["id"], {})
        matched = "".join(chip(x, "ok") for x in r["matched"]) or '<span class="muted">—</span>'
        missing = "".join(chip(x, "bad") for x in r["missing"]) or '<span class="muted">无缺口</span>'
        advice = "".join(f"<li>{esc(a)}</li>" for a in (j.get("advice") or []))
        take, why = j.get("take", ("—", ""))
        tcls = {"投": "ok", "谨慎投": "warn", "低优先": "warn", "不投": "bad",
                "手动确认": "na"}.get(take, "na")
        exp = r.get("exp")
        exp_html = ""
        if exp:
            exp_html = (f'<span class="meta-item">JD 要求 {exp["jd_min"]}'
                        f'{"-" + str(exp["jd_max"]) if exp.get("jd_max") else ""} 年'
                        f' · 实际 {exp["resume_years"]} 年'
                        f' <b class="{"ok-t" if exp["ok"] else "bad-t"}">'
                        f'{"满足" if exp["ok"] else "不足"}</b></span>')
        cards.append(f"""
        <article class="card">
          <div class="card-h">
            {ring(r['score'])}
            <div class="card-title">
              <h3>{esc(r['company'])}</h3>
              <p class="role">{esc(r['title'])} <span class="sal">{esc(r['salary'])}</span></p>
              <p class="meta">
                <span class="tag {tcls}">{esc(take)}</span>
                <span class="meta-item">JD {r['jd_chars']} 字 / 识别 {r['jd_dimensions']} 个能力维度</span>
                {exp_html}
              </p>
            </div>
          </div>
          <p class="core"><b>核心诉求</b>{esc(j.get('core') or '—')}</p>
          <p class="verdict"><b>判断</b>{esc(why)}</p>
          <div class="sect"><div class="lbl">命中（简历里有证据）</div><div class="chips">{matched}</div></div>
          <div class="sect"><div class="lbl">缺失（JD 要求但简历没写）</div><div class="chips">{missing}</div></div>
          <div class="sect"><div class="lbl">建议动作</div><ul class="adv">{advice}</ul></div>
          <div class="foot">
            <span>{esc(r['pdf'] or 'PDF 缺失')}</span>
            <a href="{esc(r['url'])}" target="_blank">岗位详情 ↗</a>
          </div>
        </article>""")

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>简历 × JD 核对报告 · {esc(meta['name'])}</title>
<style>
  :root {{
    --bg:#0f1115; --card:#171a21; --card2:#1c202a; --line:#262b36;
    --txt:#e6e9ef; --dim:#9aa3b2; --ok:#3ddc84; --bad:#ff6b6b;
    --blue:#4da3ff; --warn:#ffb020;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--txt);
         font:14px/1.65 -apple-system,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif; }}
  .wrap {{ max-width:1180px; margin:0 auto; padding:40px 24px 72px; }}
  header h1 {{ font-size:26px; margin:0 0 6px; letter-spacing:.3px; }}
  header .sub {{ color:var(--dim); font-size:13px; }}
  .stats {{ display:grid; grid-template-columns:repeat(5,1fr); gap:12px; margin:26px 0 30px; }}
  .stat {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }}
  .stat b {{ display:block; font-size:24px; line-height:1.2; }}
  .stat span {{ color:var(--dim); font-size:12px; }}
  .stat.g b {{ color:var(--ok); }} .stat.b b {{ color:var(--blue); }}
  .stat.w b {{ color:var(--warn); }} .stat.r b {{ color:var(--bad); }}
  h2 {{ font-size:16px; margin:34px 0 12px; color:#cfd6e4; font-weight:600;
        display:flex; align-items:center; gap:8px; }}
  h2::before {{ content:""; width:3px; height:15px; background:var(--blue); border-radius:2px; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card);
           border:1px solid var(--line); border-radius:12px; overflow:hidden; }}
  th {{ text-align:left; font-size:12px; color:var(--dim); font-weight:500;
        padding:10px 14px; background:var(--card2); border-bottom:1px solid var(--line); }}
  td {{ padding:12px 14px; border-bottom:1px solid #1f232c; vertical-align:middle; font-size:13px; }}
  tr:last-child td {{ border-bottom:none; }}
  .c-name {{ font-weight:600; }}
  .c-name .sub {{ font-weight:400; color:var(--dim); font-size:12px; margin-top:2px; }}
  .c-sal {{ color:var(--warn); white-space:nowrap; font-variant-numeric:tabular-nums; }}
  .c-bar {{ width:190px; }}
  .bar {{ height:6px; background:#242936; border-radius:4px; overflow:hidden; margin-bottom:4px; }}
  .bar i {{ display:block; height:100%; border-radius:4px; }}
  .c-bar span {{ font-size:11px; color:var(--dim); }}
  .c-dim {{ color:var(--dim); font-size:12px; white-space:nowrap; }}
  .conf {{ font-size:10px; padding:1px 5px; border-radius:4px; margin-left:4px; }}
  .conf.c高 {{ background:#12321f; color:var(--ok); }}
  .conf.c中 {{ background:#332a12; color:var(--warn); }}
  .conf.c低 {{ background:#2a1a1a; color:var(--bad); }}
  .tag {{ font-size:11px; padding:2px 8px; border-radius:20px; white-space:nowrap; }}
  .tag.ok {{ background:#12321f; color:var(--ok); border:1px solid #1d4a30; }}
  .tag.warn {{ background:#332a12; color:var(--warn); border:1px solid #4a3a17; }}
  .tag.bad {{ background:#2a1616; color:var(--bad); border:1px solid #4a2020; }}
  .tag.na {{ background:#1e222c; color:var(--dim); border:1px solid var(--line); }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px;
           padding:20px 22px; margin-bottom:16px; }}
  .card-h {{ display:flex; gap:18px; align-items:flex-start; }}
  .ring {{ width:84px; height:84px; border-radius:50%; flex:0 0 84px; display:grid; place-items:center; }}
  .ring-in {{ width:68px; height:68px; border-radius:50%; background:var(--card);
              display:flex; flex-direction:column; align-items:center; justify-content:center; }}
  .ring-in b {{ font-size:21px; line-height:1; font-variant-numeric:tabular-nums; }}
  .ring-in small {{ font-size:9px; color:var(--dim); margin-top:3px; letter-spacing:.5px; }}
  .ring.na {{ background:#242936; }}
  .ring.na span {{ color:var(--dim); font-size:14px; }}
  .ring.na small {{ display:block; font-size:9px; color:#5f6878; margin-top:3px; }}
  .card-title h3 {{ margin:2px 0 3px; font-size:17px; }}
  .role {{ margin:0 0 8px; color:#c3cbd9; font-size:13px; }}
  .role .sal {{ color:var(--warn); margin-left:6px; font-variant-numeric:tabular-nums; }}
  .meta {{ margin:0; display:flex; gap:8px; flex-wrap:wrap; align-items:center; }}
  .meta-item {{ font-size:11px; color:var(--dim); }}
  .ok-t {{ color:var(--ok); }} .bad-t {{ color:var(--bad); }}
  .core, .verdict {{ margin:14px 0 0; font-size:13px; color:#d3dae6; }}
  .core b, .verdict b {{ display:inline-block; font-size:11px; color:var(--blue);
    background:#12233a; border:1px solid #1d3a5c; padding:1px 7px; border-radius:5px;
    margin-right:8px; font-weight:500; }}
  .verdict b {{ color:var(--warn); background:#2e2612; border-color:#4a3a17; }}
  .sect {{ margin-top:14px; }}
  .lbl {{ font-size:11px; color:var(--dim); margin-bottom:7px; letter-spacing:.3px; }}
  .chips {{ display:flex; flex-wrap:wrap; gap:6px; }}
  .chip {{ font-size:12px; padding:3px 9px; border-radius:6px; border:1px solid; }}
  .chip.ok {{ background:#0f2a1c; color:#7ce8ad; border-color:#1d4a30; }}
  .chip.bad {{ background:#2a1616; color:#ff9b9b; border-color:#4a2020; }}
  ul.adv {{ margin:0; padding-left:18px; }}
  ul.adv li {{ font-size:12.5px; color:#c3cbd9; margin-bottom:5px; }}
  ul.adv li::marker {{ color:var(--blue); }}
  .foot {{ margin-top:16px; padding-top:12px; border-top:1px solid #1f232c;
           display:flex; justify-content:space-between; font-size:11px; color:#5f6878; }}
  .foot a {{ color:var(--blue); text-decoration:none; }}
  .muted {{ color:#5f6878; font-size:12px; }}
  .note {{ background:#141a24; border:1px solid #1d2a3a; border-left:3px solid var(--blue);
           border-radius:8px; padding:12px 16px; font-size:12.5px; color:#b9c2d0; margin-top:10px; }}
  .note b {{ color:var(--txt); }}
  ol.glob {{ margin:0; padding-left:20px; }}
  ol.glob li {{ margin-bottom:8px; font-size:13px; color:#c3cbd0; }}
  ol.glob li b {{ color:#fff; }}
  @media (max-width:820px) {{
    .stats {{ grid-template-columns:repeat(2,1fr); }}
    .card-h {{ flex-direction:column; }}
    .c-bar {{ width:auto; }}
  }}
</style></head><body><div class="wrap">

<header>
  <h1>简历 × JD 逐岗核对报告</h1>
  <div class="sub">{esc(meta['name'])} · {esc(meta['city'])} · 工龄 {meta['years']} 年 ·
    核对时间 {esc(meta['at'])} · 数据源：Boss 直聘今日收藏的 {n} 个岗位 + 对应定制 PDF</div>
</header>

<div class="stats">
  <div class="stat"><b>{n}</b><span>核对岗位</span></div>
  <div class="stat b"><b>{avg}%</b><span>平均匹配度</span></div>
  <div class="stat g"><b>{high}</b><span>≥70% 可主投</span></div>
  <div class="stat w"><b>{mid}</b><span>55-69% 需补</span></div>
  <div class="stat r"><b>{low}</b><span>&lt;55% 不建议</span></div>
</div>

<div class="note">
  <b>怎么算的：</b>从定制 PDF 正文抽文本（已剔除简历头部「求职意向」行，避免岗位名假命中），
  用 34 类能力词典把 JD 拆成「能力维度」，逐项在简历里找证据 → 命中 / 缺失，命中率即匹配度。
  维度 ≥6 记「高」置信，3-5 记「中」，&lt;3 记「低」（JD 太短，只能人工判断）。
  <b>分数只说明「简历有没有写到 JD 要的词」，不代表面试通过率。</b>
</div>

<h2>总览</h2>
<table>
  <thead><tr><th>公司 / 岗位</th><th>薪资</th><th>匹配度</th><th>JD 维度</th><th>建议</th></tr></thead>
  <tbody>{''.join(trs)}</tbody>
</table>

<h2>逐岗核对</h2>
{''.join(cards)}

<h2>共性结论（{n} 份简历放在一起看）</h2>
<ol class="glob">
  <li><b>真正的短板是 ToC / C 端产品经验</b>：{n_toc} 个岗把「C 端 / 用户体验」写进了要求，简历几乎全是 B 端政企/金融，
      这不是措辞问题，是经历结构问题 —— 建议直接放弃纯 C 端岗（Loopit、Shopee、智能硬件出海）。</li>
  <li><b>「工具调用 / Function Calling / 上下文管理」这几个字必须补</b>：{n_tool} 个岗要工具调用、
      {n_ctx} 个岗要上下文工程（西门子、作业帮、上海软件最典型）。实际做过（工作流编排、知识库、多轮对话），
      但简历里没有这几个词，机器筛和 HR 速读都抓不到。</li>
  <li><b>商业化口径几乎全缺</b>：{n_biz} 个岗出现「商业化/变现/ROI/营收」，简历里没有一处量化结果。
      补法：每个项目末尾加一句「签约 N 家 / 覆盖 N 人 / 效率提升 N% / 客单价 N 万」。</li>
  <li><b>生成式内容创作是结构性缺口</b>：{n_aigc} 个岗要求 AIGC 落地（生图/生视频/可控编辑），
      这块经历确实薄，硬凑会翻车 —— 遇到这类岗要么不投，要么用「Agent 编排能力可迁移」的角度讲。</li>
  <li><b>年限口径要统一</b>：简历里同时写着「12 年企业服务产品与项目经验」和「8 年以上产品经理」，
      而经历表按产品岗算（2016.05 起）只有 10 年、总工龄（2008.07 起）{meta['years']} 年 —— 四个数字并存，
      面试官一定会追问。建议统一成「{meta['years']} 年 IT 从业 / 10 年产品经理」这一套口径。</li>
  <li><b>优先级建议</b>：中金财富、百融云创、西门子 FDE 三份最值得推（业务线对得上、缺口是措辞不是经历）；
      云渲染、作业帮、上海软件属于「补两句话可以一试」；半导体、星曜同谐、Loopit 建议不投。</li>
</ol>

<div class="note" style="margin-top:22px">
  <b>本轮已剔除（不参与核对）：</b>上海阶跃星辰（AI 产品实习生，200-300 元/天）、
  可梦 AI（AI 短剧，200-300 元/天）、飞鹤集团（24 年~26 年毕业，应届校招）——
  三个岗位均已在 Boss 上取消收藏，并从台账移除；实习/应届岗已加入每日任务的自动过滤规则。
</div>

</div></body></html>"""


def main():
    import profile_loader as PL
    argv = sys.argv[1:]
    slug = None
    if "--profile" in argv:
        i = argv.index("--profile")
        if i + 1 < len(argv):
            slug = argv[i + 1]
    P = PL.load(slug)

    src = os.path.join(DATA, P.slug, "resume_jd_audit.json")
    d = json.load(open(src, encoding="utf-8"))
    rows = d["rows"]

    meta = {
        "name": P.name, "city": P.city, "years": d.get("career_years", 0),
        "at": time.strftime("%Y-%m-%d %H:%M"),
    }
    out = P.out_dir("简历JD核对报告.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(build(rows, meta))
    print("写入:", out, os.path.getsize(out), "bytes")


if __name__ == "__main__":
    main()
