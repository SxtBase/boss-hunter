#!/usr/bin/env bash
#
# boss-hunter 一键环境初始化（跨机器迁移后跑一次）
#
# 做四件事：
#   1) 探测 / 创建 Python 环境（bossbot venv，含 playwright / pypdf / flask）
#   2) 确保 Playwright Chromium 浏览器就位
#   3) 自检：环境 OK + 人员配置可读
#   4) 演示：用一段示例 JD 生成一份测试 PDF（验证 PDF 链路，Chrome 没开自动走 Playwright）
#
# 幂等：可重复执行，已就绪的步骤会跳过。
# 用法：
#   bash boss-hunter/setup_env.sh            # 在任意目录执行均可
#   BOSS_SKIP_DEMO=1 bash boss-hunter/setup_env.sh   # 跳过最后的测试 PDF 演示
#
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
ROOT="$(cd .. && pwd)"
PYENV="$HOME/.workbuddy-ai/binaries/python/envs/bossbot/bin/python3"

say() { echo "[$(date '+%H:%M:%S')] $*"; }

# ---------- 1) 找 Python 解释器 ----------
# 优先级：现有 bossbot venv → WorkBuddy 托管 python（最高版本）→ 系统 python3
find_python() {
  local c
  for c in "$PYENV" \
           "$HOME/.workbuddy-ai/binaries/python/versions/"*/bin/python3 \
           /usr/bin/python3 python3; do
    if [ -x "$c" ]; then
      if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then
        echo "$c"; return 0
      fi
    fi
  done
  return 1
}

PYBASE=$(find_python) || { echo "[错误] 找不到 Python >= 3.10，请先安装（如 brew install python）"; exit 1; }
say "[1/4] Python 解释器: $PYBASE"

# ---------- 2) 建 venv + 装依赖（已有则跳过） ----------
if [ -x "$PYENV" ]; then
  say "[2/4] bossbot venv 已存在，跳过创建: $PYENV"
else
  say "[2/4] 创建 venv: $PYENV"
  mkdir -p "$(dirname "$PYENV")"
  "$PYBASE" -m venv "$(dirname "$PYENV")" || { echo "[错误] venv 创建失败"; exit 1; }
  "$PYENV" -m pip install --upgrade pip >/dev/null 2>&1 || true
  "$PYENV" -m pip install playwright pypdf flask websocket-client || { echo "[错误] pip 安装失败（网络？）"; exit 1; }
fi
"$PYENV" -c 'import playwright, pypdf, flask, websocket' 2>/dev/null \
  || { say "      依赖不全，补装 ..."; "$PYENV" -m pip install playwright pypdf flask websocket-client || { echo "[错误] 补装失败"; exit 1; }; }
say "      依赖 OK（playwright / pypdf / flask / websocket-client）"

# ---------- 3) Playwright Chromium（有缓存则跳过） ----------
PW_CACHE=""
for d in "$HOME/Library/Caches/ms-playwright" "$HOME/.cache/ms-playwright"; do
  [ -d "$d" ] && [ -n "$(ls -A "$d" 2>/dev/null)" ] && PW_CACHE="$d" && break
done
if [ -n "$PW_CACHE" ]; then
  say "[3/4] Playwright Chromium 已有缓存: $PW_CACHE"
else
  say "[3/4] 下载 Playwright Chromium（约 150MB，首次需要）..."
  "$PYENV" -m playwright install chromium || { echo "[错误] Chromium 下载失败（网络？）"; exit 1; }
fi

# ---------- 4) 自检 ----------
say "[4/4] 自检 ..."
"$PYENV" profile_loader.py list || { echo "[错误] 人员配置读取失败（profiles/ 是否在正确位置？）"; exit 1; }
"$PYENV" -c 'import sys,os; sys.path.insert(0,"."); import profile_loader' && echo "      模块加载 OK"

# ---------- 演示：示例 JD → 测试 PDF（可跳过） ----------
if [ "${BOSS_SKIP_DEMO:-0}" != "1" ]; then
  # 用第一个人员做一次生成演示（多人员机器可 BOSS_SKIP_DEMO=1 跳过）
  DEMO_SLUG=$("$PYENV" -c 'import sys,os; sys.path.insert(0,"."); import profile_loader as PL; ps=PL.list_profiles(); print(ps[0] if ps else "")' 2>/dev/null)
  if [ -n "$DEMO_SLUG" ]; then
    say "demo: sample JD -> test PDF (profile $DEMO_SLUG)"
    "$PYENV" resume_pdf.py --text "负责 AI 产品从 0 到 1 落地，熟悉大模型应用、RAG 知识库、智能问数、大模型接入与私有化部署，有政企客户经验优先。" \
      --title "AI 产品经理" --company "环境自检" --tag "环境自检-示例" --profile "$DEMO_SLUG"
    say "      测试 PDF 在 outputs/$DEMO_SLUG/resumes/环境自检-示例.pdf"
  else
    say "      跳过演示（profiles/ 下没有人员）"
  fi
fi

say "===== 环境就绪 ====="
say "下一步（需要操作 Boss 时）：让 WorkBuddy 帮你登录 Boss 直聘（扫码），"
say "然后即可用 ./run.sh 各子命令（people / jdresume / redo / auto ...）。"
