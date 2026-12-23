#!/usr/bin/env python3
"""boss-hunter 初始化脚本 —— 技能「Step 1：收集个人登录信息」落地。

一句话：把使用者的「个人基本信息 + 求职偏好 + 账号/CDP + 打招呼语 + 自动回复信息 + 简历素材」
写进 profiles/<slug>/profile.json 与 resume.json，并校验环境、给出 Boss 扫码登录引导。

两种用法：
  1) 由 WorkBuddy 代填（提供 config JSON）
       python init_boss.py --project D:/boss/boss-hunter --slug zhangsan --config my.json
  2) 交互式（委托给项目自带的 setup_profile.py 向导）
       python init_boss.py --project D:/boss/boss-hunter --interactive --slug zhangsan

config JSON 结构（profile / resume 严格对应项目里的两个同名文件）：
  {
    "slug": "zhangsan",
    "profile": { "basic": {"name":..,"title":..,"city":..,"phone":..,"email":..,
                 "job_intention":..},
                 "account": {"chrome_profile_dir": ".boss_profile_zhangsan", "cdp_port": 9222},
                 "job": {"keywords":["产品经理"],"city":"北京","salary_min":28,"min_score":45,
                         "apply_per_round":30,"pages_per_keyword":4,
                         "title_good":[...],"title_bad":[...],"company_block":[...]},
                 "greeting": {...}, "reply": {...},
                 "summary":"...","skills":[...],"highlights":[...],
                 "education":[...],"certifications":[...] },
    "resume": { "basic":{...}, "match_pool":[...], "strength_pool":[...],
                "experiences":[...], "projects":[...], "skills_rows":[...] }
  }
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

DEFAULT_PROJECT = "D:/boss/boss-hunter"


def log(*a):
    print(time_str(), *a, flush=True)


def time_str():
    import time
    return time.strftime("[%H:%M:%S]")


def find_project_root(explicit: str) -> str:
    """定位项目根（可移植版）。

    优先级：显式 --project > 环境变量 BOSS_HUNTER_ROOT >
    技能自带副本（本项目已扁平化到 <skill>/scripts，即 init_boss.py 所在目录）> 默认 D:/boss/boss-hunter。
    """
    from os.path import dirname, abspath, join, isdir, isfile
    cand = explicit or os.environ.get("BOSS_HUNTER_ROOT")
    if cand:
        cand = abspath(cand)
        if isdir(cand):
            return cand
        print(f"[warn] 指定项目根不存在，尝试其它来源：{cand}", file=sys.stderr)
    # 技能自带的源码副本：本项目文件与 init_boss.py 同在 scripts/ 下
    bundled = dirname(abspath(__file__))
    if isfile(join(bundled, "run_flow.py")):   # run_flow.py 是项目的标志文件
        return bundled
    cand = abspath(DEFAULT_PROJECT)
    if not isdir(cand):
        raise SystemExit(
            f"[错误] 找不到 boss-hunter 项目。可：\n"
            f"  1) export BOSS_HUNTER_ROOT=/你的项目路径\n"
            f"  2) 或直接使用技能自带副本（当前在 {bundled}，请确认目录含 run_flow.py）")
    return cand


def find_env_python():
    """探测可用 Python：bossbot venv 真实 exe 优先，退而求其次系统 python3。

    注意：Windows 下 bossbot venv 的 bin/python3 是 bash shim（Python subprocess 直接
    拉不起），真正的解释器是 Scripts/python.exe，务必优先探测它。
    """
    import glob
    home = os.path.expanduser("~").replace("\\", "/")
    # 1) bossbot venv 真实 Windows 解释器
    exe = glob.glob(os.path.join(home, ".workbuddy-ai", "binaries", "python",
                                 "envs", "bossbot", "Scripts", "python.exe"))
    # 2) WorkBuddy 托管 / 其它 venv 的 python3（bash shim，交给 bash 探测）
    shims = glob.glob(os.path.join(home, ".workbuddy-ai", "binaries", "python",
                                   "envs", "*", "bin", "python3")) + \
            glob.glob(os.path.join(home, ".workbuddy-ai", "binaries", "python",
                                   "versions", "*", "bin", "python3"))
    cands = exe + shims + ["python3", "python"]
    for c in cands:
        try:
            # bash shim 需经 bash 启动；.exe 直接启
            if c.endswith(".exe"):
                r = subprocess.run([c, "-c", "import websocket;__import__('sys').exit(0)"],
                                   capture_output=True, timeout=20)
            else:
                r = subprocess.run(["bash", "-c", f"'{c}' -c 'import websocket'"],
                                   capture_output=True, timeout=20)
            if r.returncode == 0:
                return c
        except Exception:
            continue
    return "python3"


def check_env(project: str) -> bool:
    """校验项目可被 python 导入（profile_loader / cdp 依赖），返回是否就绪。"""
    py = find_env_python()
    if not py:
        log("[warn] 未找到可用 Python，请先安装 websocket-client（bossbot venv 最佳）")
        return False
    r = subprocess.run([py, "-c", "import websocket"],
                       capture_output=True, timeout=20)
    if r.returncode != 0:
        log("[warn] 当前 Python 缺少 websocket（cdp.py 依赖）。请用 bossbot venv：")
        log("      export BOSS_PY=$HOME/.workbuddy-ai/binaries/python/envs/bossbot/bin/python3")
        log(f"      或执行项目 setup_env.sh 一键初始化环境")
        return False
    log(f"[ok] Python 环境可用：{py}")
    return True


def profiles_dir(project: str) -> str:
    """按 profile_loader 的规则推导 profiles 目录。

    项目内 profile_loader.py 的 ROOT = dirname(dirname(profile_loader.py))，
    profiles 位于 ROOT/profiles。对自带副本（<skill>/scripts/boss_hunter），
    会解析为 <skill>/scripts/profiles，与运行脚本取到的目录完全一致。
    """
    loader = os.path.abspath(os.path.join(project, "profile_loader.py"))
    root = os.path.dirname(os.path.dirname(loader))
    return os.path.join(root, "profiles")


def write_profile(project: str, slug: str, profile: dict, resume: dict):
    """写 profiles/<slug>/profile.json 与 resume.json。"""
    profiles = profiles_dir(project)
    if not os.path.isdir(profiles):
        os.makedirs(profiles, exist_ok=True)
    d = os.path.join(profiles, slug)
    if not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    profile.setdefault("slug", slug)
    for obj, name in ((profile, "profile"), (resume, "resume")):
        obj.pop("_comment", None)
        obj.pop("_how_to", None)
        with open(os.path.join(d, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
    log(f"[ok] 已写入 {d}/profile.json 与 resume.json")
    return True


def run_interactive(project: str, slug: str, extra: list[str]):
    """委托给项目自带 setup_profile.py 向导。"""
    py = find_env_python()
    cmd = [py, os.path.join(project, "setup_profile.py")]
    if slug:
        cmd += ["--slug", slug]
    cmd += extra
    log("[..] 启动交互式向导（记得补齐姓名/手机等必填项）")
    return subprocess.run(cmd, cwd=project).returncode == 0


def setup_env(project: str) -> bool:
    """可移植版：用项目自带 setup_env.sh 初始化 Python 环境（bossbot venv + 依赖）。"""
    import subprocess
    sh = os.path.join(project, "setup_env.sh")
    if not os.path.isfile(sh):
        log(f"[error] 未找到 {sh}，无法初始化环境")
        return False
    log("[..] 运行 setup_env.sh 初始化环境（创建 bossbot venv + 安装依赖）...")
    r = subprocess.run(["bash", sh], cwd=project)
    if r.returncode == 0:
        log("[ok] 环境就绪")
        return True
    log("[warn] setup_env.sh 退出码非 0，请检查 Python/网络")
    return False


def print_login_guide(project: str, slug: str):
    profiles = os.path.join(profiles_dir(project), slug, "profile.json")
    port = 9222
    chrome_dir = f".boss_profile_{slug}"
    try:
        p = json.load(open(profiles, encoding="utf-8"))
        port = (p.get("account") or {}).get("cdp_port", 9222)
        chrome_dir = (p.get("account") or {}).get("chrome_profile_dir", chrome_dir)
    except Exception:
        pass
    print()
    print("=" * 66)
    print("  下一步：登录 Boss 直聘（扫码，仅需一次；登录态由 Chrome 持久化）")
    print("=" * 66)
    print(f"  1) 启动带 CDP 的 Chrome：")
    print(f"       cd {project}")
    print(f"       python -c \"import boss_cdp; print(boss_cdp.launch())\"")
    print(f"       （CDP 端口 {port}，用户目录 {chrome_dir}）")
    print(f"  2) 用 Boss App 扫码登录：")
    print(f"       https://www.zhipin.com/web/user/?ka=header-login")
    print(f"  3) 登录成功标志：页面上方出现头像、无登录二维码；")
    print(f"       curl -s http://127.0.0.1:{port}/json/version 可访问。")
    print(f"  4) 多账号隔离：此人独用 CDP 端口 {port} 与目录 {chrome_dir}，勿与他号混用。")
    print()


def main():
    ap = argparse.ArgumentParser(description="boss-hunter 初始化：收集并写入个人登录信息")
    ap.add_argument("--project", default="", help="项目根目录（默认 $BOSS_HUNTER_ROOT 或技能自带副本）")
    ap.add_argument("--slug", default="", help="人员短名（目录名），如 zhangsan")
    ap.add_argument("--config", default="", help="含 profile 与 resume 的 JSON 配置文件路径")
    ap.add_argument("--interactive", action="store_true", help="走项目自带 setup_profile.py 交互向导")
    ap.add_argument("--clone", default="", help="从已有人员复制底稿（配合 --interactive 或 --config）")
    ap.add_argument("--setup-env", action="store_true", help="只运行 setup_env.sh 初始化 Python 环境")
    args = ap.parse_args()

    project = find_project_root(args.project)
    log("===== boss-hunter 初始化 · Step 1：个人登录信息 =====")
    log(f"项目根：{project}")

    # 只初始化环境
    if args.setup_env:
        setup_env(project)
        sys.exit(0 if True else 1)

    env_ok = check_env(project)
    if not env_ok:
        log("[warn] 环境未就绪，但仍可先写入配置（登录/投递需 bossbot 环境）")

    # 交互式：委托 setup_profile.py
    if args.interactive:
        extra = ["--clone", args.clone] if args.clone else []
        ok = run_interactive(project, args.slug, extra)
        if ok:
            print_login_guide(project, args.slug)
        sys.exit(0 if ok else 1)

    # 从配置写
    if args.config:
        cfg = json.load(open(args.config, encoding="utf-8"))
        slug = cfg.get("slug") or args.slug
        if not slug:
            log("[error] 未提供 slug（--slug 或 config.slug）")
            sys.exit(1)
        profile = cfg.get("profile", {})
        resume = cfg.get("resume", {})
        if not (profile and resume):
            log("[error] config 缺少 profile 或 resume")
            sys.exit(1)
        # 若从克隆起底但未给 account，则按新 slug 生成独立目录/端口，避免共享踢下线
        if args.clone:
            profile.setdefault("account", {})
            acc = profile["account"]
            acc.setdefault("chrome_profile_dir", f".boss_profile_{slug}")
            acc.setdefault("cdp_port", 9222)
        if write_profile(project, slug, profile, resume):
            print_login_guide(project, slug)
            sys.exit(0)
        sys.exit(1)

    # 无 config 也无 --interactive：提示
    log("用法：")
    log("  python init_boss.py --project <root> --slug <slug> --config <my.json>   # 代填")
    log("  python init_boss.py --project <root> --slug <slug> --interactive        # 交互向导")
    sys.exit(0)


if __name__ == "__main__":
    main()
