#!/usr/bin/env python3
"""投递控制器（Web 控制台的后端引擎）。

与 run_flow.py 的定位区别：
  - run_flow.py  = 一次性批处理「投完 N 个就退出」，适合命令行/定时任务
  - controller.py = 长驻线程状态机，可随时开始/暂停/继续/停止、随时改目标数量，
                    并把进度、已投岗位、实时日志暴露给监控网页

设计要点（踩过的坑都写在这里，移植时别改回去）：
  1. 全局只有一个 Controller 实例、一个投递线程。多实例并发会互相关闭
     Chrome 标签页、抢 CDP，导致一个都投不出去。
  2. 暂停用 threading.Event 分片等待，sleep 期间也能立刻响应，不用杀线程。
  3. 已投递岗位一律写回 profile 的 applied.json（与总览/台账共用同一份数据），
     控制台不做第二套账本。
  4. 所有路径基于本文件的上级目录（技能根目录）解析，不含任何机器绝对路径。
"""
import json
import os
import re
import threading
import time
from collections import deque
from datetime import datetime

import profile_loader as PL
import boss_cdp as B
from filters import is_blocked_company

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

INSTANCE_LOCK = threading.Lock()
_INSTANCE = None

VALID_STATUS = ("idle", "running", "paused", "stopping", "done", "error")


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_controller():
    """进程内唯一实例"""
    global _INSTANCE
    with INSTANCE_LOCK:
        if _INSTANCE is None:
            _INSTANCE = Controller()
        return _INSTANCE


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


class Controller:
    def __init__(self):
        self.lock = threading.RLock()
        self.slug = None
        self.prof = None
        self.status = "idle"
        self.target = 0
        self.applied = 0          # 本轮成功投递数
        self.attempted = 0        # 本轮尝试数（含失败）
        self.interval = 25        # 两岗之间间隔秒（防风控）
        self.dry = False
        self.pages = 2            # 每个关键词翻几页
        self.queue = []           # 待投候选池
        self.records = []         # 本轮明细
        self.logs = deque(maxlen=400)
        self.last_error = ""
        self.phase = "空闲"       # 细分阶段，避免网页只显示笼统的「投递中」
        self.started_at = None
        self.updated_at = _now()
        self._thread = None
        self._pause_evt = threading.Event()
        self._pause_evt.set()
        self._stop_evt = threading.Event()
        self._restore()

    # ---------------- 持久化 ----------------
    def _state_path(self):
        """状态放技能根 data/ 下（不依赖具体人员），换人也不丢配置"""
        return os.path.join(ROOT, "data", "controller_state.json")

    def _restore(self):
        d = _read_json(self._state_path(), {})
        if not isinstance(d, dict):
            return
        self.slug = d.get("slug")
        self.target = int(d.get("target") or 0)
        self.interval = int(d.get("interval") or 25)
        self.dry = bool(d.get("dry"))
        self.pages = int(d.get("pages") or 2)
        # 进程重启后线程已不存在，绝不能恢复成 running
        self.logs.extend(d.get("logs", [])[-100:])
        self.records = d.get("records", [])[-200:]
        self.applied = int(d.get("applied") or 0)
        self.attempted = int(d.get("attempted") or 0)

    def _save(self):
        _write_json(self._state_path(), {
            "slug": self.slug, "target": self.target, "interval": self.interval,
            "dry": self.dry, "pages": self.pages,
            "applied": self.applied, "attempted": self.attempted,
            "status": self.status, "records": list(self.records)[-200:],
            "logs": list(self.logs)[-100:], "updated_at": _now(),
        })

    # ---------------- 日志 ----------------
    def log(self, *a):
        line = time.strftime("[%H:%M:%S] ") + " ".join(str(x) for x in a)
        with self.lock:
            self.logs.append(line)
            self.updated_at = _now()
        print(line, flush=True)

    def _set_phase(self, phase):
        with self.lock:
            self.phase = phase
            self.updated_at = _now()

    # ---------------- 对外状态 ----------------
    def snapshot(self):
        with self.lock:
            total = 0
            history = []
            if self.prof:
                history = _read_json(self.prof.pdata("applied.json"), []) or []
                total = len([x for x in history if x.get("ok")])
            pct = round(self.applied / self.target * 100, 1) if self.target else 0
            return {
                "ok": True,
                "status": self.status,
                "phase": self.phase,
                "slug": self.slug,
                "name": self.prof.name if self.prof else None,
                "target": self.target,
                "applied": self.applied,
                "attempted": self.attempted,
                "percent": min(pct, 100),
                "interval": self.interval,
                "dry": self.dry,
                "pages": self.pages,
                "queue_size": len(self.queue),
                "cdp_alive": B.alive(self.prof.cdp_port) if self.prof else False,
                "history_total": total,
                "started_at": self.started_at,
                "updated_at": self.updated_at,
                "last_error": self.last_error,
                "records": list(self.records)[-60:],
                "history": [
                    {"company": (x.get("job") or {}).get("company"),
                     "title": (x.get("job") or {}).get("title"),
                     "salary": (x.get("job") or {}).get("salary"),
                     "city": (x.get("job") or {}).get("city"),
                     "score": (x.get("job") or {}).get("score"),
                     "time": x.get("time") or x.get("ts"),
                     "greeting_ok": x.get("greeting_ok")}
                    for x in reversed(history) if x.get("ok")
                ][:60],
                "logs": list(self.logs)[-80:],
            }

    # ---------------- 控制指令 ----------------
    def start(self, slug=None, target=None, dry=False, interval=None, pages=None):
        with self.lock:
            if self._thread and self._thread.is_alive():
                return False, "已有投递任务在运行，请先暂停或停止"
            slug = slug or self.slug
            if not slug:
                return False, "请先指定人员（profile）"
            try:
                prof = PL.load(slug)
            except Exception as e:
                return False, f"人员配置加载失败: {e}"
            self.slug = slug
            self.prof = prof
            self.target = max(0, int(target if target is not None else
                                     (prof.job.get("apply_per_round") or 10)))
            self.interval = max(3, int(interval if interval is not None else self.interval))
            self.pages = max(1, min(4, int(pages if pages is not None else self.pages)))
            self.dry = bool(dry)
            self.applied = 0
            self.attempted = 0
            self.records = []
            self.last_error = ""
            self.queue = []
            self.status = "running"
            self.started_at = _now()
            self._pause_evt.set()
            self._stop_evt.clear()
            self._save()
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name="boss-controller")
            self._thread.start()
        self.log(f"▶ 开始：{prof.name}（{slug}）目标 {self.target} 个，"
                 f"间隔 {self.interval}s，模式={'演练' if self.dry else '真实投递'}")
        return True, "已开始"

    def pause(self):
        with self.lock:
            if self.status != "running":
                return False, "当前不在运行中"
            self._pause_evt.clear()
            self.status = "paused"
            self._save()
        self.log("⏸ 已暂停（当前岗位处理完后停住，不会继续投下一个）")
        return True, "已暂停"

    def resume(self):
        with self.lock:
            if self.status != "paused":
                return False, "当前不是暂停状态"
            self._pause_evt.set()
            self.status = "running"
            self._save()
        self.log("▶ 已继续")
        return True, "已继续"

    def stop(self):
        with self.lock:
            if self.status in ("idle", "done", "error"):
                self.status = "idle"
                self._save()
                return True, "已就绪"
            self._stop_evt.set()
            self._pause_evt.set()   # 别让线程卡在暂停等待里
            self.status = "stopping"
            self._save()
        self.log("⏹ 正在停止…")
        return True, "已发送停止信号"

    def set_config(self, target=None, interval=None, dry=None):
        """运行中也可改目标数 / 间隔 / 演练开关"""
        with self.lock:
            if target is not None:
                self.target = max(0, min(500, int(target)))
            if interval is not None:
                self.interval = max(3, min(600, int(interval)))
            if dry is not None:
                self.dry = bool(dry)
            self._save()
        self.log(f"⚙ 配置更新：目标 {self.target} 个，间隔 {self.interval}s，"
                 f"演练={'开' if self.dry else '关'}")
        return True, "配置已更新"

    # ---------------- 等待（可中断） ----------------
    def _wait(self, seconds):
        """分片等待：暂停/停止都能立刻响应"""
        deadline = time.time() + seconds
        while time.time() < deadline:
            if self._stop_evt.is_set():
                return False
            if not self._pause_evt.is_set():
                # 暂停中：小步等待，直到继续或停止
                self._pause_evt.wait(0.4)
                continue
            self._stop_evt.wait(min(0.4, max(0, deadline - time.time())))
        return not self._stop_evt.is_set()

    # ---------------- 主循环 ----------------
    def _run(self):
        try:
            # 安全兜底：数量上限为 0 时绝不进入投递循环，避免"不限数量"误投整池
            if self.target <= 0:
                self._finish("done", "目标数量为 0，未投递任何岗位")
                return
            self._set_phase("启动浏览器")
            B.set_profile(self.prof)
            if not B.launch():
                raise RuntimeError("Chrome 启动失败，请先在『Boss 账号连接』里启动并扫码登录")
            self.log("Chrome 已就绪，开始准备候选岗位…")
            self._set_phase("准备候选岗位")
            self.queue = self._prepare()
            self.log(f"候选池 {len(self.queue)} 个（按匹配度排序）")
            self._set_phase(f"投递中 0/{self.target}")
            if not self.queue:
                self._finish("done", "候选池为空：换个关键词或放宽筛选条件")
                return

            for job in self.queue:
                if self._stop_evt.is_set():
                    break
                # 暂停点：先等恢复，再检查数量上限（运行中改目标数也生效）
                while not self._pause_evt.is_set() and not self._stop_evt.is_set():
                    with self.lock:
                        if self.status != "paused":
                            self.status = "paused"
                    time.sleep(0.4)
                if self._stop_evt.is_set():
                    break
                with self.lock:
                    if self.status == "paused":
                        self.status = "running"
                    if self.applied >= self.target > 0:
                        self._finish("done", f"已达目标 {self.target} 个")
                        return

                with self.lock:
                    self._set_phase(f"投递中 {self.applied + 1}/{self.target}")
                ok, info = self._apply_one(job)
                with self.lock:
                    self.attempted += 1
                    if ok:
                        self.applied += 1
                    self._save()
                if self._stop_evt.is_set():
                    break
                if not self._wait(self.interval):
                    break

            if self._stop_evt.is_set():
                self._finish("idle", "已手动停止")
            else:
                self._finish("done", f"本轮结束，成功 {self.applied} 个")
        except Exception as e:
            self.last_error = str(e)[:200]
            self.log("❌ 异常:", self.last_error)
            self._finish("error", self.last_error)

    def _finish(self, status, msg):
        with self.lock:
            self.status = status
            self.phase = "已完成" if status == "done" else ("已停止" if status == "idle" else "出错")
            self.updated_at = _now()
            self._pause_evt.set()
            self._stop_evt.clear()
            self._save()
        self.log("■ " + msg)

    # ---------------- 候选池 ----------------
    def _prepare(self):
        """搜索 → 标题/薪资/黑名单粗筛 → (可选) JD 精筛 → 排序"""
        # 延迟导入：复用主流程同一套打分与话术，避免两处逻辑分叉
        import run_flow as RF
        p = self.prof
        history = _read_json(p.pdata("applied.json"), []) or []
        applied_ids = {a["job"]["id"] for a in history
                       if a.get("ok") and a.get("job")}

        regions = p.regions
        self._set_phase(f"搜索岗位（{len(p.keywords)} 个关键词"
                        + (f" · 仅{'/'.join(regions)}" if regions else "") + "）")
        jobs = B.search(p.keywords, city=p.city, pages=self.pages, regions=regions)
        B.save_jobs(jobs)
        self.log(f"搜索到 {len(jobs)} 个去重岗位"
                 + (f"（仅 {'/'.join(regions)}）" if regions else ""))
        self._set_phase("标题粗筛")

        good = p.title_good or []
        bad = p.title_bad or []
        salary_min = int(p.job.get("salary_min") or 0)
        cands = []
        for j in jobs:
            if regions and not B.in_regions(j.get("city"), regions):
                continue
            if j["id"] in applied_ids:
                continue
            if is_blocked_company(j.get("company"), p.company_block,
                                  p.job.get("block_anonymous_big_tech", True)):
                continue
            t = j.get("title") or ""
            if any(b in t for b in bad):
                continue
            if good and not any(g.lower() in t.lower() for g in good):
                continue
            if salary_min:
                m = re.match(r"(\d+)-(\d+)K", j.get("salary") or "")
                if m and int(m.group(1)) < salary_min:
                    continue
            j["pre"] = RF.pre_score(j)
            if j["pre"] < 20:
                continue
            cands.append(j)
        cands.sort(key=lambda x: -x["pre"])
        self.log(f"粗筛后 {len(cands)} 个候选")

        # 精筛：配了 min_score 才抓 JD，避免每次都慢
        min_score = float(p.job.get("min_score") or 0)
        if min_score > 0 and cands:
            need = min(len(cands), max(self.target * 3, 20))
            self._set_phase(f"抓取 JD 精筛（{need} 个，会连续开关详情页）")
            scored = []
            for i, j in enumerate(cands[:need], 1):
                if self._stop_evt.is_set():
                    break
                r = B.job_detail(j)
                if r.get("jd_done"):
                    r["score"] = RF.jd_score(r, p.data)
                    if r["score"] >= min_score:
                        scored.append(r)
                if not self._wait(1.2):
                    break
            scored.sort(key=lambda x: -(x.get("score") or 0))
            self.log(f"精筛（≥{min_score}分）后 {len(scored)} 个候选")
            return scored + cands[need:]
        return cands

    # ---------------- 单个岗位投递 ----------------
    def _apply_one(self, job):
        import run_flow as RF
        title = (job.get("title") or "").strip()
        company = (job.get("company") or "").strip()
        tag = f"{company or '?'} · {title[:18]}"
        try:
            ok, info = B.greet(job, dry_run=self.dry)
            if not ok:
                self.log(f"  ✗ {tag} | {info}")
                self._record(job, False, info, "", False)
                return False, info

            msg = RF.greeting_for(job, self.prof)
            sent = False
            if not self.dry:
                # 会话列表显示的是「HR姓名 + 公司名」，不含岗位标题，
                # 所以必须先按标题试（少数情况命中），再退回公司名兜底。
                # 只按标题匹配会漏发定制招呼语，只剩 Boss 默认话术。
                r = B.chat_send_to(title, msg) if title else {"ok": False, "err": "无标题"}
                if not r.get("ok") and company:
                    key = company.replace("...", "").strip()
                    if key and "no conversation" in r.get("err", ""):
                        r = B.chat_send_to(key, msg)
                sent = bool(r.get("ok"))
                if not sent:
                    self.log(f"    招呼语未发出：{str(r.get('err',''))[:80]}")
            else:
                sent = True    # 演练：只记录将要发的话术
            self.log(f"  {'✓' if ok else '✗'} {tag} | {info} | 招呼语{'已发' if sent else '待补'}")
            self._record(job, True, info, msg, sent)
            return True, info
        except Exception as e:
            err = str(e)[:150]
            self.log(f"  ✗ {tag} | 异常 {err}")
            self._record(job, False, err, "", False)
            return False, err

    def _record(self, job, ok, info, greeting, greeting_ok):
        rec = {
            "job": {k: job.get(k) for k in
                    ("id", "title", "company", "salary", "city", "url", "score", "pre")},
            "ok": ok, "info": info, "greeting": greeting,
            "greeting_ok": greeting_ok, "time": _now(), "dry": self.dry,
        }
        with self.lock:
            self.records.append(rec)
        if self.prof and ok and not self.dry:
            # 与总览/台账共用同一份账本
            path = self.prof.pdata("applied.json")
            hist = _read_json(path, []) or []
            hist.append(rec)
            _write_json(path, hist)


if __name__ == "__main__":
    # 命令行自检：只打印状态，不投递
    print(json.dumps(get_controller().snapshot(), ensure_ascii=False, indent=2))
