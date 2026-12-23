#!/usr/bin/env bash
#
# 定时任务专用：一轮完整的「投递 → 判定回复 → 重做简历 → 更新台账」
#
# 用法:
#   ./cron_run.sh                          # 用默认人员，投 profile 里配的数量（默认 30）
#   ./cron_run.sh 20                       # 投 20 个
#   ./cron_run.sh 30 --dry                 # 全链路演练，不真投递
#   ./cron_run.sh 30 --profile <slug>     # 指定人员
#
# 设计要点:
#   - 每一步失败都不中断后续（投递挂了也要更新台账，否则记录会失真）
#   - 全程写日志到 outputs/<slug>/logs/cron-<日期>-<时间>.log
#   - 附件简历按 JD 定制后会自动上传并发给已回复的 HR；Boss 附件池只有 3 格，
#     所以只维护一个"定制位"，轮换时只删自己传的那份（详见 resume_deliver.py）
#
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# Python 解释器：$BOSS_PY 优先 → 本机 bossbot 环境 → 系统 python3
PY="${BOSS_PY:-}"
for c in "/Users/mac/.workbuddy-ai/binaries/python/envs/bossbot/bin/python3" \
         "$HOME/.workbuddy-ai/binaries/python/envs/bossbot/bin/python3" \
         "python3"; do
  if [ -n "$PY" ]; then break; fi
  if [ -x "$c" ] || command -v "$c" >/dev/null 2>&1; then PY="$c"; fi
done
[ -n "$PY" ] || { echo "[错误] 找不到 python3（可 export BOSS_PY=... 指定）"; exit 1; }

# ---- 参数解析：N / --dry / --profile ----
N=""
DRYFLAG=""
PROFILE_ARG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry)     DRYFLAG="--dry-run" ;;
    --profile) shift; PROFILE_ARG="$1" ;;
    *)         [ -z "$N" ] && N="$1" ;;
  esac
  shift
done

PROF_FLAG=""
[ -n "$PROFILE_ARG" ] && PROF_FLAG="--profile $PROFILE_ARG"

# 前置校验：给了不存在的 slug 现在就退出，别等跑十分钟才报错
# 注意：macOS 自带 bash 3.2 在 set -u 下，同一个双引号字符串里混用多字节字符（emoji）
# 和 $变量 会把变量名解析错。所以错误信息统一用 ASCII 前缀，emoji 单独一行。
if [ -n "$PROFILE_ARG" ] && ! $PY profile_loader.py show "$PROFILE_ARG" >/dev/null 2>&1; then
  echo "[错误] 人员 $PROFILE_ARG 不存在。现有："
  $PY profile_loader.py list
  exit 2
fi

# 人员 slug 决定日志和产出目录：问一下 loader，拿不到就用 _default
SLUG=$($PY -c "
import sys, profile_loader as PL
try:
    print(PL.load('${PROFILE_ARG}' or None).slug)
except Exception:
    print('_default')
" 2>/dev/null)
[ -z "$SLUG" ] && SLUG="_default"

# 没给数量就用 profile 里配的
if [ -z "$N" ]; then
  N=$($PY -c "
import profile_loader as PL
try:
    print(PL.load('${PROFILE_ARG}' or None).job.get('apply_per_round') or 30)
except Exception:
    print(30)
" 2>/dev/null)
fi
[ -z "$N" ] && N=30

STAMP=$(date "+%Y%m%d-%H%M")
LOG="../outputs/${SLUG}/logs/cron-${STAMP}.log"
mkdir -p "../outputs/${SLUG}/logs"

say() { echo "[$(date '+%H:%M:%S')] $*" | tee -a "$LOG"; }

say "===== 定时任务开始 · 人员 ${SLUG} · 目标投递 ${N} 个 ${DRYFLAG:+（演练模式）} ====="

# 0. 浏览器就绪检查（launch 会自己拉起该人员独立 profile 的 Chrome）
PORT=$($PY -c "
import profile_loader as PL
try:
    print(PL.load('${PROFILE_ARG}' or None).cdp_port)
except Exception:
    print(9222)
" 2>/dev/null)
[ -z "$PORT" ] && PORT=9222
say "[0/6] 检查 Chrome CDP :${PORT} ..."
if ! curl -s --noproxy '*' --max-time 5 "http://127.0.0.1:${PORT}/json/version" >/dev/null; then
  say "  CDP 未就绪，尝试由 run_flow 自行拉起"
else
  say "  CDP 正常"
fi

# 1. 搜索 → 抓 JD → 投递 → 补定制话术 → 自动回复 → 排期
say "[1/6] 投递主流程 ..."
$PY run_flow.py --apply "$N" --jd "$((N + 15))" $PROF_FLAG $DRYFLAG \
    --max-replies 8 2>&1 | tee -a "$LOG"
RC1=${PIPESTATUS[0]}
say "  主流程退出码 $RC1"

# 2. 会话分类：谁正向、谁婉拒、谁没回
say "[2/6] 扫描会话回复状态 ..."
$PY outcomes.py $PROF_FLAG 2>&1 | tee -a "$LOG"
say "  分类完成"

# 3. 只对正向回复的岗位重做简历（生成 PDF，不发送）
say "[3/6] 按正向回复重做简历 ..."
$PY redo_resume.py $PROF_FLAG 2>&1 | tee -a "$LOG"

# 4. 更新投递台账（这一步会把 resume_pdf 写进台账，下一步靠它配对）
say "[4/6] 更新投递台账 ..."
$PY ledger.py $PROF_FLAG 2>&1 | tee -a "$LOG"

# 5. 把按 JD 定制的附件简历上传并发给已回复的 HR
say "[5/6] 发送定制附件简历 ..."
if [ -n "$DRYFLAG" ]; then
  $PY resume_deliver.py deliver --dry $PROF_FLAG 2>&1 | tee -a "$LOG"
else
  $PY resume_deliver.py deliver $PROF_FLAG 2>&1 | tee -a "$LOG"
fi
say "  定制简历投递结束"

# 6. 每日复盘：从简历和 JD 两个角度诊断为什么没回复，给出改进建议（演练模式跳过，别污染趋势）
if [ -n "$DRYFLAG" ]; then
  say "[6/6] 演练模式，跳过复盘"
else
  say "[6/6] 每日复盘（为什么没回复 + 简历/策略改进）..."
  $PY daily_review.py $PROF_FLAG 2>&1 | tee -a "$LOG"
fi

say "===== 结束 · 日志 $LOG ====="

# 最后一行给调用方（自动化）读，别删
$PY - "$SLUG" "${PROFILE_ARG}" <<'PYEOF'
import json, os, sys
from collections import Counter
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile_loader as PL
slug, cli = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else None)
try:
    p = PL.load(cli or None)
    ledger = p.pdata("ledger.json")
except Exception:
    ledger = ""
try:
    rows = json.load(open(ledger, encoding="utf-8"))
except Exception:
    rows = []
c = Counter(r.get("status") for r in rows)
total = len(rows)
replied = sum(c.get(s, 0) for s in ("positive", "reject", "hold", "neutral"))
reply_rate = round(replied / total * 100, 1) if total else 0
pos_rate = round(c.get('positive', 0) / total * 100, 1) if total else 0
print(f"SUMMARY 人员={slug} 投递总数={total} 正向={c.get('positive',0)} "
      f"婉拒={c.get('reject',0)} 未回={c.get('no_reply',0)} 待评估={c.get('hold',0)} "
      f"真人回复率={reply_rate}% 正向率={pos_rate}%")
PYEOF
