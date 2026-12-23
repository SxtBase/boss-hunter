#!/usr/bin/env bash
#
# Boss 直聘自动寻职 —— 一键脚本（CDP 版）
#
# 用法:
#   ./run.sh                        # 完整一轮: 搜索 → JD → 简历 → 投递 → 自动回复 → 排期
#   ./run.sh apply 3                # 只投 3 个
#   ./run.sh dry                    # 只看匹配，不投递
#   ./run.sh reply                  # 只自动回复 HR（推进到约面）
#   ./run.sh chats                  # 只刷新会话 + 面试排期表
#   ./run.sh resume                 # 只处理「HR 要附件简历」的请求（自动点同意）
#   ./run.sh scan                   # 扫描所有会话，判定 HR 是「正向 / 婉拒 / 没回」
#   ./run.sh redo                   # 按正向回复的 JD 重做简历（只做 positive）
#   ./run.sh redo-up                # 重做简历 + 直接传到 Boss 附件
#   ./run.sh jdresume --text "JD文本" --title 岗位 --profile <slug>
#                                   # 独立定制简历：丢任意 JD（文本/JSON/管道）→ PDF
#                                   # Chrome 没开自动回退 Playwright，无需 Boss
#   ./run.sh ledger                 # 生成投递台账
#   ./run.sh online                 # Boss 在线简历「个人优势」：按本地 JD 预演排序（不写）
#   ./run.sh online-generic         # 不针对具体 JD 的通用版
#   ./run.sh online-show            # 看当前在线简历存的是什么
#   ./run.sh auto [N]               # 定时任务专用：投 N 个（默认 30）
#   ./run.sh people                 # 列出所有人员 profile
#   ./run.sh new                    # 交互式新建一个人员 profile
#   ./run.sh ui [--port 8787]       # 打开本地网页控制台（推荐日常用这个）
#
# 换人：所有子命令都支持 --profile <slug>，例如
#   ./run.sh dry --profile zhangsan
#   ./run.sh auto 20 --profile zhangsan
# 也可以 export BOSS_PROFILE=zhangsan 后直接跑，不用每次带参数。
#
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# Python 解释器：$BOSS_PY 优先 → 本机 bossbot 环境 → 系统 python3
# 跨机器迁移时如果环境路径不同，export BOSS_PY=/path/to/python3 即可
PY="${BOSS_PY:-}"
# 跨平台自动探测：Windows venv 是 Scripts/python.exe，Unix 是 bin/python3。
# 全都基于 $HOME / 相对位置，不含任何机器专用绝对路径，方便整包移植。
for c in "$HOME/.workbuddy-ai/binaries/python/envs/bossbot/Scripts/python.exe" \
         "$HOME/.workbuddy-ai/binaries/python/envs/bossbot/bin/python3" \
         "$(dirname "${BASH_SOURCE[0]}")/../.venv/Scripts/python.exe" \
         "$(dirname "${BASH_SOURCE[0]}")/../.venv/bin/python3" \
         "python3" "python"; do
  if [ -n "$PY" ]; then break; fi
  if [ -x "$c" ] || command -v "$c" >/dev/null 2>&1; then PY="$c"; fi
done
[ -n "$PY" ] || { echo "[错误] 找不到 Python（可 export BOSS_PY=/path/to/python 指定）"; exit 1; }
MODE="${1:-all}"
shift 2>/dev/null || true

case "$MODE" in
  ui|web)
    PORT=8787
    for a in "$@"; do
      case "$a" in --port) ;; esac
    done
    if [ "${1:-}" = "--port" ] && [ -n "${2:-}" ]; then PORT="$2"; shift 2; fi
    echo "控制台 → http://127.0.0.1:${PORT}"
    exec $PY webui_api.py --port "$PORT" "$@"
    ;;
  people)
    exec $PY profile_loader.py list
    ;;
  new)
    exec $PY setup_profile.py "$@"
    ;;
  all)     exec $PY run_flow.py "$@" ;;
  dry)     exec $PY run_flow.py --dry-run "$@" ;;
  reply)   exec $PY run_flow.py --reply "$@" ;;
  chats)   exec $PY run_flow.py --chats "$@" ;;
  apply)
    N="${1:-6}"; shift 2>/dev/null || true
    exec $PY run_flow.py --apply "$N" "$@"
    ;;
  resume)  exec $PY run_flow.py --resume-scan "$@" ;;
  scan)    exec $PY outcomes.py "$@" ;;
  redo)    exec $PY redo_resume.py "$@" ;;
  redo-up) exec $PY redo_resume.py --upload "$@" ;;
  ledger)  exec $PY ledger.py "$@" ;;
  ledger)  exec $PY ledger.py "$@" ;;
  jdresume)  exec $PY resume_pdf.py "$@" ;;
  online)        exec $PY resume_live.py preview "$@" ;;
  online-generic) exec $PY resume_live.py generic "$@" ;;
  online-show)   exec $PY resume_live.py show "$@" ;;
  auto)
    N="${1:-}"
    # 不带数量时由 profile 的 job.apply_per_round 决定
    if [ -n "$N" ] && [[ "$N" != --* ]]; then
      shift
      exec $PY run_flow.py --apply "$N" --jd "$((N + 15))" --max-replies 8 "$@"
    else
      exec $PY run_flow.py --max-replies 8 "$@"
    fi
    ;;
  *)
    echo "用法: ./run.sh [all|dry|reply|chats|resume|scan|redo|redo-up|ledger|online|online-generic|online-show|auto [N]|apply N|ui|people|new] [--profile slug]"
    exit 1
    ;;
esac
