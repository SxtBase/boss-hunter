"""Boss Hunter 本地控制台 — 后端 API

配好就能跑，不碰命令行：
  人员管理 / 简历编辑 / Boss 账号连接 / 自动化任务配置 / 一键运行 + 实时日志 / 投递台账

启动：
  python webui_api.py            # 默认 http://127.0.0.1:8787
  python webui_api.py --port 9000

设计约束：
  - 只监听 127.0.0.1，不对局域网开放（里面全是个人资料和 Boss 登录态）
  - 所有写操作都先做 JSON 校验，坏数据不落盘
  - 跑任务用子进程 + 日志文件，前端轮询 tail，避免长连接把浏览器挂住
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid

from flask import Flask, jsonify, request, send_file

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import profile_loader as PL          # noqa: E402
import boss_cdp as B                 # noqa: E402
import controller as CTRL            # noqa: E402  投递状态机（监控页用）

UI_DIR = HERE
INDEX = os.path.join(HERE, "webui_index.html")
AUTOMATION = "automation.json"
PORT_DEFAULT = 8787
CONSOLE_PORT = PORT_DEFAULT   # main() 里按 --port 覆盖，供 /api/console/open 使用

app = Flask(__name__, static_folder=None)

# ---------------------------------------------------------------- 运行中的任务
RUNS = {}          # run_id -> dict
RUNS_LOCK = threading.Lock()


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read_json(path, default=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path


def _err(msg, code=400):
    return jsonify({"ok": False, "error": msg}), code


def _slug_of(argv_key="slug"):
    """从 query / body / header 里取人员 slug"""
    s = (request.args.get("profile")
         or request.headers.get("X-Profile")
         or (request.get_json(silent=True) or {}).get("profile")
         or request.args.get("slug"))
    return (s or "").strip() or None


def _load_profile_or_none(slug=None):
    try:
        return PL.load(slug)
    except PL.ProfileError:
        return None


# ================================================================ 总览 / 人员
@app.get("/")
def index():
    if not os.path.exists(INDEX):
        return _err(f"缺少界面文件 {INDEX}", 500)
    return send_file(INDEX)


@app.get("/api/state")
def api_state():
    """首页要的一切：有哪些人、谁在跑、CDP 通不通、各人投了多少"""
    people = []
    for slug in PL.list_profiles():
        p = _load_profile_or_none(slug)
        if p is None:
            people.append({"slug": slug, "broken": True})
            continue
        applied = _read_json(p.pdata("applied.json"), []) or []
        ok = [a for a in applied if a.get("ok")]
        convs = _read_json(p.pdata("conversation_status.json"), []) or []
        stat = {}
        for c in convs:
            stat[c.get("status", "?")] = stat.get(c.get("status", "?"), 0) + 1
        people.append({
            "slug": p.slug,
            "name": p.name,
            "title": p.title,
            "city": p.city,
            "keywords": p.keywords,
            "chrome_profile_dir": p.account.get("chrome_profile_dir"),
            "cdp_port": p.cdp_port,
            "cdp_alive": B.alive(p.cdp_port),
            "applied": len(ok),
            "conv_total": len(convs),
            "conv_stat": stat,
            "greeting": p.greeting,
            "reply": p.reply,
        })
    active = _load_profile_or_none()
    running = [{"id": r["id"], "slug": r["slug"], "mode": r["mode"],
                "dry": r["dry"], "started": r["started"], "rc": r.get("rc")}
               for r in RUNS.values()]
    return jsonify({
        "ok": True,
        "people": people,
        "active_slug": getattr(active, "slug", None),
        "running": running,
        "root": ROOT,
        "now": _now(),
    })


@app.post("/api/profile")
def api_profile_create():
    """新建人员。body: {slug, mode: blank|clone, from}"""
    body = request.get_json(silent=True) or {}
    slug = (body.get("slug") or "").strip()
    if not slug or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", slug):
        return _err("slug 只能用字母/数字/-/_，1-32 位")
    mode = body.get("mode") or "blank"
    try:
        if mode == "clone":
            src = (body.get("from") or "").strip()
            if not src or not os.path.isdir(os.path.join(PL.PROFILES_DIR, src)):
                return _err(f"要克隆的对象 profiles/{src} 不存在")
            import shutil
            dst = os.path.join(PL.PROFILES_DIR, slug)
            if os.path.exists(dst):
                return _err(f"profiles/{slug} 已存在")
            shutil.copytree(os.path.join(PL.PROFILES_DIR, src), dst)
            # 账号必须分开，否则两个 Chrome 互相踢下线
            d = _read_json(os.path.join(dst, "profile.json"), {})
            acc = d.setdefault("account", {})
            acc["chrome_profile_dir"] = f".boss_profile_{slug}"
            acc["cdp_port"] = _free_port()
            acc.pop("note", None)
            _write_json(os.path.join(dst, "profile.json"), d)
        else:
            PL.new_profile(slug, "template")
    except Exception as e:
        return _err(str(e)[:200])
    return jsonify({"ok": True, "slug": slug})


def _free_port(start=9222, end=9350):
    import socket
    used = set()
    for s in PL.list_profiles():
        p = _load_profile_or_none(s)
        if p:
            used.add(p.cdp_port)
    for port in range(start, end):
        if port in used:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
            sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sk.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


@app.get("/api/profile/<slug>")
def api_profile_get(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    return jsonify({"ok": True, "slug": p.slug, "profile": p.data,
                    "resume": p.resume_data})


@app.put("/api/profile/<slug>")
def api_profile_put(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    body = request.get_json(silent=True) or {}
    obj = body.get("profile")
    if not isinstance(obj, dict):
        return _err("body.profile 必须是对象")
    if obj.get("basic", {}).get("name") in (None, ""):
        return _err("basic.name 不能为空")
    obj["slug"] = p.slug
    _write_json(os.path.join(p.dir, "profile.json"), obj)
    return jsonify({"ok": True, "path": os.path.join(p.dir, "profile.json")})


@app.put("/api/resume/<slug>")
def api_resume_put(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    body = request.get_json(silent=True) or {}
    obj = body.get("resume")
    if not isinstance(obj, dict):
        return _err("body.resume 必须是对象")
    for k in ("match_pool", "strength_pool", "experiences", "projects", "skills_rows"):
        if not isinstance(obj.get(k, []), list):
            return _err(f"resume.{k} 必须是数组")
    _write_json(os.path.join(p.dir, "resume.json"), obj)
    return jsonify({"ok": True, "path": os.path.join(p.dir, "resume.json")})


# ================================================================ Boss 账号连接
LOGIN_JS = r"""(() => {
  const bodyText = (document.body.innerText || '');
  const url = location.href;
  const hasList = !!document.querySelector('.friend-content, .chat-list, '
      + '.geek-sidebar, .user-info, .nav-avatar, .cur');
  const looksLogin = /login|qrcode|scan/i.test(url)
      || !!document.querySelector('.login-btn, .btn-login, .login-container, '
                                 + '.qr-code, [class*="qrcode"]');
  // 有登录态却没渲染出主体，多半是还在加载
  return {
    url: url,
    logged_in: hasList && !looksLogin,
    looks_login: looksLogin,
    body_len: bodyText.length,
    title: (document.title || '').slice(0, 60),
  };
})()"""


def _check_login(slug):
    """开一个标签页看登录态。返回 dict，不抛异常。"""
    p = _load_profile_or_none(slug)
    if p is None:
        return {"ok": False, "error": "人员不存在"}
    if not B.alive(p.cdp_port):
        return {"ok": False, "error": "CDP 未连接", "cdp_alive": False}
    B.set_profile(p)
    pg = None
    try:
        # open_and_attach 内部走 _port()，所以必须先 set_profile 再开页
        pg, _tid = B.open_and_attach(B.CHAT_URL, network=False, settle=6)
        info = B.evaluate_retry(pg, LOGIN_JS, tries=2, wait=1.5) or {}
        return {"ok": True, "cdp_alive": True, **info}
    except Exception as e:
        return {"ok": False, "cdp_alive": True, "error": str(e)[:200]}
    finally:
        try:
            if pg is not None:
                pg.close()
        except Exception:
            pass
        B.close_all_pages()


@app.get("/api/account/<slug>")
def api_account_get(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    return jsonify({
        "ok": True,
        "slug": p.slug,
        "account": p.account,
        "cdp_port": p.cdp_port,
        "cdp_alive": B.alive(p.cdp_port),
        "chrome_profile_dir": p.chrome_profile_dir,
        "chrome_dir_exists": os.path.isdir(p.chrome_profile_dir),
        "chrome_url": f"http://127.0.0.1:{p.cdp_port}",
    })


@app.post("/api/account/<slug>/launch")
def api_account_launch(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    B.set_profile(p)          # 必须先定人再开浏览器，否则会开错账号
    if B.alive(p.cdp_port):
        return jsonify({"ok": True, "already": True,
                        "msg": "Chrome 已在运行，CDP 已就绪"})
    ok = B.launch(p.cdp_port, wait=30)
    if not ok:
        return _err(f"Chrome 启动失败（端口 {p.cdp_port}）。"
                    f"确认目录 {p.chrome_profile_dir} 存在且未被其他 Chrome 占用")
    return jsonify({"ok": True, "msg": "Chrome 已启动"})


@app.post("/api/account/<slug>/check")
def api_account_check(slug):
    return jsonify(_check_login(slug))


@app.post("/api/account/<slug>/close")
def api_account_close(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    B.set_profile(p)
    B.close_all_pages()
    return jsonify({"ok": True, "msg": "已关闭该人员的所有标签页"})


@app.put("/api/account/<slug>")
def api_account_put(slug):
    """改 Chrome 目录 / CDP 端口"""
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    body = request.get_json(silent=True) or {}
    acc = body.get("account")
    if not isinstance(acc, dict):
        return _err("body.account 必须是对象")
    d = dict(p.data)
    cur = dict(d.get("account") or {})
    cur.update(acc)
    try:
        cur["cdp_port"] = int(cur.get("cdp_port"))
    except Exception:
        return _err("cdp_port 必须是整数")
    if not (1024 < int(cur["cdp_port"]) < 65536):
        return _err("cdp_port 超出范围")
    if not (cur.get("chrome_profile_dir") or "").strip():
        return _err("chrome_profile_dir 不能为空")
    # 端口撞车检测：另一个人占了这个端口就会互相踢下线
    for s in PL.list_profiles():
        if s == p.slug:
            continue
        q = _load_profile_or_none(s)
        if q and q.cdp_port == int(cur["cdp_port"]):
            return _err(f"端口 {cur['cdp_port']} 已被人员 {s} 占用，请换一个")
    d["account"] = cur
    _write_json(os.path.join(p.dir, "profile.json"), d)
    return jsonify({"ok": True, "account": cur})


# ================================================================ 自动化任务配置
AUTOMATION_DEFAULT = {
    "enabled": False,
    "times": ["08:00", "12:00", "17:00"],
    "weekdays_only": True,
    "apply_per_round": 30,
    "pages_per_keyword": 4,
    "max_replies": 8,
    "dry_run": False,
    "upload_resume": False,
    "keywords": [],
    "note": "times 是每天跑的时刻；改完要点「保存」再点「写入系统计划任务」",
}


def _auto_path(p):
    return os.path.join(p.dir, AUTOMATION)


@app.get("/api/automation/<slug>")
def api_automation_get(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    cfg = _read_json(_auto_path(p), None) or dict(AUTOMATION_DEFAULT)
    if not cfg.get("keywords"):
        cfg["keywords"] = p.keywords
    cfg["cron_lines"] = _cron_lines(p, cfg)
    return jsonify({"ok": True, "automation": cfg,
                    "cron_available": _cron_available()})


def _cron_available():
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, timeout=8)
        return r.returncode == 0 or b"no crontab" in (r.stderr or b"")
    except Exception:
        return False


def _cron_lines(p, cfg):
    """生成 crontab 行（展示 + 可写入）"""
    times = [t for t in (cfg.get("times") or []) if re.fullmatch(r"\d{1,2}:\d{2}", t or "")]
    dow = "1-5" if cfg.get("weekdays_only", True) else "*"
    out = []
    for t in times:
        hh, mm = t.split(":")
        cmd = (f"cd {ROOT}/boss-hunter && "
               f"./cron_run.sh {int(cfg.get('apply_per_round') or 30)} "
               f"--profile {p.slug}")
        if cfg.get("dry_run"):
            cmd += " --dry"
        out.append(f"{int(mm)} {int(hh)} * * {dow} {cmd} >> {p.out_dir('logs')}/cron-$(date +\\%Y\\%m\\%d).log 2>&1")
    return out


@app.put("/api/automation/<slug>")
def api_automation_put(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    body = request.get_json(silent=True) or {}
    cfg = body.get("automation")
    if not isinstance(cfg, dict):
        return _err("body.automation 必须是对象")
    clean = dict(AUTOMATION_DEFAULT)
    clean.update({k: v for k, v in cfg.items() if k in clean})
    times = []
    for t in clean.get("times") or []:
        t = (t or "").strip()
        if not re.fullmatch(r"\d{1,2}:\d{2}", t):
            return _err(f"时间格式不对：{t}，应该像 08:00")
        hh, mm = (int(x) for x in t.split(":"))
        if not (0 <= hh < 24 and 0 <= mm < 60):
            return _err(f"时间超出范围：{t}")
        times.append(f"{hh:02d}:{mm:02d}")
    clean["times"] = sorted(set(times))
    for k in ("apply_per_round", "pages_per_keyword", "max_replies"):
        try:
            clean[k] = max(1, min(200, int(clean.get(k) or 1)))
        except Exception:
            return _err(f"{k} 必须是数字")
    clean["enabled"] = bool(clean.get("enabled"))
    clean["dry_run"] = bool(clean.get("dry_run"))
    clean["weekdays_only"] = bool(clean.get("weekdays_only"))
    clean["keywords"] = [str(k).strip() for k in (clean.get("keywords") or []) if str(k).strip()]
    _write_json(_auto_path(p), clean)
    return jsonify({"ok": True, "automation": clean,
                    "cron_lines": _cron_lines(p, clean),
                    "cron_available": _cron_available()})


@app.post("/api/automation/<slug>/install")
def api_automation_install(slug):
    """把定时配置写进系统 crontab。沙箱里可能没权限，失败就返回可手动执行的命令。"""
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    cfg = _read_json(_auto_path(p), None) or dict(AUTOMATION_DEFAULT)
    lines = _cron_lines(p, cfg)
    if not lines:
        return _err("没有有效的时间配置，先保存再安装")
    MARK = "# boss-hunter:" + p.slug
    try:
        cur = subprocess.run(["crontab", "-l"], capture_output=True, timeout=8)
        cur_txt = cur.stdout.decode("utf-8", "replace") if cur.returncode == 0 else ""
        keep = [l for l in cur_txt.splitlines()
                if l.strip() and MARK not in l and "boss-hunter" not in l]
        new = "\n".join(keep + [MARK] + lines) + "\n"
        r = subprocess.run(["crontab", "-"], input=new.encode("utf-8"),
                           capture_output=True, timeout=10)
        if r.returncode != 0:
            raise OSError(r.stderr.decode("utf-8", "replace")[:120])
        return jsonify({"ok": True, "installed": True, "lines": lines})
    except Exception as e:
        return jsonify({
            "ok": False,
            "installed": False,
            "error": str(e)[:160],
            "manual": ["crontab -e", ""] + lines,
            "lines": lines,
        })


# ================================================================ 运行控制
MODES = {
    "full":    "完整一轮（搜索→JD→投递→回复→排期）",
    "apply":   "只投递（可设数量）",
    "reply":   "只自动回复 HR",
    "scan":    "只扫描会话状态",
    "redo":    "只对正向回复重做简历",
    "ledger":  "只更新台账",
    "deliver": "发送定制附件简历（上传+发给 HR）",
    "review":  "每日复盘（为什么没回复 + 简历/策略改进）",
    "chats":   "只刷新会话和面试排期表",
}


def _cmd_for(p, mode, dry, apply_n):
    py = sys.executable
    # 只有 run_flow.py 认 --dry-run；ledger / redo_resume 是自己的参数体系
    rf = [py, os.path.join(HERE, "run_flow.py"), "--profile", p.slug]
    if mode == "full":
        out = rf + ["--apply", str(apply_n), "--reply", "--max-replies", "8",
                    "--resume-scan"]
    elif mode == "apply":
        out = rf + ["--apply", str(apply_n)]
    elif mode == "reply":
        out = rf + ["--reply", "--max-replies", "8"]
    elif mode == "scan":
        out = rf + ["--resume-scan"]
    elif mode == "chats":
        out = rf + ["--chats"]
    elif mode == "redo":
        out = [py, os.path.join(HERE, "redo_resume.py"), "--profile", p.slug]
    elif mode == "ledger":
        out = [py, os.path.join(HERE, "ledger.py"), "--profile", p.slug]
    elif mode == "deliver":
        out = [py, os.path.join(HERE, "resume_deliver.py"), "deliver",
               "--profile", p.slug]
        if dry:
            out.append("--dry")
    elif mode == "review":
        out = [py, os.path.join(HERE, "daily_review.py"), "--profile", p.slug]
    else:
        out = rf
    if dry and mode in ("full", "apply", "reply", "scan", "chats"):
        out.append("--dry-run")
    return out


def _tail(path, n=4000):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - n))
            return f.read().decode("utf-8", "replace")
    except Exception:
        return ""


@app.post("/api/run")
def api_run():
    body = request.get_json(silent=True) or {}
    slug = (body.get("profile") or "").strip()
    mode = body.get("mode") or "full"
    dry = bool(body.get("dry"))
    apply_n = int(body.get("apply") or 30)
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在")
    if mode not in MODES:
        return _err(f"未知模式 {mode}，可选：{', '.join(MODES)}")
    with RUNS_LOCK:
        busy = [r for r in RUNS.values() if r.get("rc") is None]
        if busy:
            return _err(f"已有任务在跑（{busy[0]['slug']} / {busy[0]['mode']}），"
                        f"等它结束或先停止")
    logdir = p.out_dir("logs")
    os.makedirs(logdir, exist_ok=True)
    rid = uuid.uuid4().hex[:8]
    logfile = os.path.join(logdir, f"webui-{rid}.log")
    cmd = _cmd_for(p, mode, dry, apply_n)
    env = dict(os.environ)
    env["BOSS_PROFILE"] = p.slug
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    with open(logfile, "wb") as lf:
        _popen_kw = {}
        if os.name == "nt":
            _popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            _popen_kw["start_new_session"] = True
        proc = subprocess.Popen(cmd, cwd=HERE, stdout=lf, stderr=subprocess.STDOUT,
                                env=env, **_popen_kw)
    with RUNS_LOCK:
        RUNS[rid] = {
            "id": rid, "slug": p.slug, "mode": mode, "dry": dry,
            "apply": apply_n, "started": _now(), "proc": proc,
            "logfile": logfile, "rc": None, "cmd": cmd,
        }
    return jsonify({"ok": True, "id": rid, "cmd": " ".join(cmd), "logfile": logfile})


@app.get("/api/run/<rid>")
def api_run_get(rid):
    with RUNS_LOCK:
        r = RUNS.get(rid)
    if r is None:
        return _err("任务不存在", 404)
    rc = r["proc"].poll()
    if rc is not None and r.get("rc") is None:
        r["rc"] = rc
    return jsonify({
        "ok": True,
        "id": rid,
        "slug": r["slug"], "mode": r["mode"], "dry": r["dry"],
        "started": r["started"],
        "running": r["proc"].poll() is None,
        "rc": r.get("rc"),
        "cmd": " ".join(r["cmd"]),
        "log": _tail(r["logfile"], 6000),
    })


@app.post("/api/run/<rid>/stop")
def api_run_stop(rid):
    with RUNS_LOCK:
        r = RUNS.get(rid)
    if r is None:
        return _err("任务不存在", 404)
    if r["proc"].poll() is None:
        try:
            os.killpg(os.getpgid(r["proc"].pid), 15)
        except Exception:
            try:
                r["proc"].terminate()
            except Exception:
                pass
        r["rc"] = "stopped"
        return jsonify({"ok": True, "msg": "已发送停止信号"})
    return jsonify({"ok": True, "msg": "任务已经结束"})


@app.get("/api/runs")
def api_runs():
    with RUNS_LOCK:
        out = []
        for r in RUNS.values():
            rc = r["proc"].poll()
            if rc is not None and r.get("rc") is None:
                r["rc"] = rc
            out.append({"id": r["id"], "slug": r["slug"], "mode": r["mode"],
                        "dry": r["dry"], "started": r["started"],
                        "running": r["proc"].poll() is None, "rc": r.get("rc"),
                        "logfile": r["logfile"]})
    return jsonify({"ok": True, "runs": list(reversed(out))})


# ================================================================ 投递监控控制台
@app.post("/api/console/open")
def api_console_open():
    """在独立 Chrome 窗口重新打开监控页（与投递浏览器隔离，不会被清标签页）"""
    url = f"http://127.0.0.1:{CONSOLE_PORT}/"
    ok = _open(url)
    return jsonify({"ok": ok, "url": url,
                    "msg": "已在新窗口打开监控页" if ok else "打开失败，请手动访问 " + url})


def _ctrl():
    c = CTRL.get_controller()
    # 首次打开监控页时惰性绑定人员，历史投递记录才看得见
    if c.prof is None:
        slug = _slug_of()
        p = _load_profile_or_none(slug) if slug else None
        if p is None:
            try:
                p = PL.load()
            except Exception:
                p = None
        if p is not None:
            with c.lock:
                c.slug = p.slug
                c.prof = p
    return c


@app.get("/api/controller/state")
def api_controller_state():
    """监控页轮询：状态 + 进度 + 已投岗位 + 实时日志"""
    return jsonify(_ctrl().snapshot())


@app.post("/api/controller/start")
def api_controller_start():
    body = request.get_json(silent=True) or {}
    c = _ctrl()
    ok, msg = c.start(
        slug=body.get("profile") or c.slug,
        target=body.get("target"),
        dry=bool(body.get("dry", False)),
        interval=body.get("interval"),
        pages=body.get("pages"),
    )
    if not ok:
        return _err(msg)
    return jsonify({"ok": True, "msg": msg, "state": c.snapshot()})


@app.post("/api/controller/pause")
def api_controller_pause():
    c = _ctrl()
    ok, msg = c.pause()
    return jsonify({"ok": ok, "msg": msg, "state": c.snapshot()}) if ok else _err(msg)


@app.post("/api/controller/resume")
def api_controller_resume():
    c = _ctrl()
    ok, msg = c.resume()
    return jsonify({"ok": ok, "msg": msg, "state": c.snapshot()}) if ok else _err(msg)


@app.post("/api/controller/stop")
def api_controller_stop():
    c = _ctrl()
    ok, msg = c.stop()
    return jsonify({"ok": ok, "msg": msg, "state": c.snapshot()}) if ok else _err(msg)


@app.post("/api/controller/config")
def api_controller_config():
    """运行中也能改目标数量 / 间隔 / 演练开关"""
    body = request.get_json(silent=True) or {}
    c = _ctrl()
    ok, msg = c.set_config(target=body.get("target"),
                           interval=body.get("interval"),
                           dry=body.get("dry"))
    return jsonify({"ok": ok, "msg": msg, "state": c.snapshot()})


# ================================================================ 数据查询
@app.get("/api/ledger/<slug>")
def api_ledger(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    rows = _read_json(p.pdata("ledger.json"), []) or []
    md = p.out_dir("投递台账.md")
    return jsonify({"ok": True, "rows": rows,
                    "md_path": md if os.path.exists(md) else None})


@app.get("/api/conversations/<slug>")
def api_conversations(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    convs = _read_json(p.pdata("conversation_status.json"), []) or []
    return jsonify({"ok": True, "conversations": convs})


@app.get("/api/resumes/<slug>")
def api_resumes(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    d = p.out_dir("resumes")
    files = []
    if os.path.isdir(d):
        for n in sorted(os.listdir(d), reverse=True):
            fp = os.path.join(d, n)
            if os.path.isfile(fp) and n.lower().endswith(".pdf"):
                files.append({"name": n, "size": os.path.getsize(fp),
                              "mtime": time.strftime("%m-%d %H:%M",
                                                     time.localtime(os.path.getmtime(fp)))})
    return jsonify({"ok": True, "resumes": files})


@app.get("/api/resume-file/<slug>/<path:name>")
def api_resume_file(slug, name):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    base = os.path.realpath(p.out_dir("resumes"))
    fp = os.path.realpath(os.path.join(base, name))
    if not fp.startswith(base) or not os.path.isfile(fp):
        return _err("文件不存在", 404)
    return send_file(fp, mimetype="application/pdf")


@app.get("/api/jobs/<slug>")
def api_jobs(slug):
    p = _load_profile_or_none(slug)
    if p is None:
        return _err(f"人员 {slug} 不存在", 404)
    jobs = []
    fp = p.shared_data("scored.jsonl")
    if os.path.exists(fp):
        with open(fp, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                jobs.append({"company": o.get("company"), "title": o.get("title"),
                             "score": o.get("score"), "city": o.get("city"),
                             "salary": o.get("salary")})
    jobs.sort(key=lambda x: -(x.get("score") or 0))
    return jsonify({"ok": True, "jobs": jobs[:60]})


@app.get("/api/file")
def api_file():
    """看一个文本产出（台账 / 排期表 / 日志）"""
    path = (request.args.get("path") or "").strip()
    if not path:
        return _err("缺少 path")
    real = os.path.realpath(path)
    if not (real.startswith(os.path.realpath(ROOT)) and os.path.isfile(real)):
        return _err("只允许读项目目录内的文件", 403)
    if os.path.getsize(real) > 2_000_000:
        return _err("文件太大（>2MB）")
    try:
        with open(real, encoding="utf-8") as f:
            return jsonify({"ok": True, "path": real, "text": f.read()})
    except Exception as e:
        return _err(str(e)[:120])


# ================================================================ 入口
def main():
    global CONSOLE_PORT
    import argparse
    ap = argparse.ArgumentParser(description="Boss Hunter 本地控制台")
    ap.add_argument("--port", type=int, default=PORT_DEFAULT)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    url = f"http://{args.host}:{args.port}"
    print(f"Boss Hunter 控制台 → {url}")
    print("（只监听本机，不对局域网开放；关闭用 Ctrl+C）")
    if not args.no_browser:
        threading.Timer(1.0, lambda: _open(url)).start()
    CONSOLE_PORT = args.port
    app.run(host=args.host, port=args.port, debug=False, threaded=True)


def _open(url):
    """用独立 Chrome 用户目录打开控制台。

    投递流程用的是 --remote-debugging-port=9222 的那个 Chrome，会周期性
    清理标签页；监控页若开在它里面就有被误关的风险（现已加保护）。
    这里再进一步：单独起一个不带调试端口、不同 user-data-dir 的 Chrome
    窗口，两边物理隔离，投递再多轮也碰不到监控页。
    """
    import webbrowser
    chrome = B._find_chrome()
    try:
        if os.path.exists(chrome):
            prof = os.path.join(ROOT, ".monitor_profile")
            kw = {}
            if os.name == "nt":
                kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kw["start_new_session"] = True
            subprocess.Popen(
                [chrome, f"--user-data-dir={prof}", "--no-first-run",
                 "--no-default-browser-check", "--new-window", url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
            return True
    except Exception:
        pass
    try:
        webbrowser.open(url)
        return True
    except Exception:
        return False


if __name__ == "__main__":
    main()
