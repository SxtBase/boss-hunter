# boss-hunter 命令速查

> 所有命令在**项目根目录**下执行（含 `run.sh` / `cron_run.sh` 的那个目录）。项目根按优先级解析：`--project` 传参 > 环境变量 `BOSS_HUNTER_ROOT` > 技能自带副本 `<skill>/scripts` > 默认 `D:\boss\boss-hunter`。多人员用 `--profile <slug>` 选择（默认取 profiles/ 下唯一或第一个）。

## 运行入口

- `run.sh`：按模式运行（`all` 默认）。
- `cron_run.sh [N] [--profile slug] [--dry]`：一轮完整「投递→判定回复→重做简历→更新台账→发定制简历→复盘」。给自动化/定时用。
- `setup_env.sh`：一键初始化 Python 环境（bossbot venv 依赖：playwright / pypdf / flask / websocket-client）。
- `setup_profile.py`：新建人员交互向导。

## run.sh 子命令

| 命令 | 作用 |
|---|---|
| `./run.sh` | 完整一轮：搜索→JD→简历→投递→自动回复→排期 |
| `./run.sh apply N` | 只投 N 个 |
| `./run.sh dry` | 只看匹配，不投递 |
| `./run.sh reply` | 只自动回复 HR（推进到约面） |
| `./run.sh chats` | 只刷新会话 + 面试排期表 |
| `./run.sh resume` | 只处理「HR 要附件简历」的请求（自动点同意） |
| `./run.sh scan` | 扫描所有会话，判定 HR「正向/婉拒/没回」 |
| `./run.sh redo` | 按正向回复的 JD 重做简历（只做 positive） |
| `./run.sh redo-up` | 重做简历 + 直接传到 Boss 附件 |
| `./run.sh ledger` | 生成投递台账 |
| `./run.sh online` / `online-generic` / `online-show` | 在线简历「个人优势」预演排序 / 通用版 / 查看当前 |
| `./run.sh auto [N]` | 定时任务专用：投 N 个（默认 30） |
| `./run.sh jdresume --text "JD" --title 岗位 --profile slug` | 独立定制简历 → PDF（Chrome 未开自动回退 Playwright，无需 Boss） |
| `./run.sh people` | 列出所有人员 profile |
| `./run.sh new` | 交互式新建一个人员 profile |
| `./run.sh ui [--port 8787]` | 打开本地网页控制台，日常推荐 |

## cron_run.sh 参数

```
./cron_run.sh                          # 用默认人员、投 profile 里配置的数量（默认30）
./cron_run.sh 20                       # 投 20 个
./cron_run.sh 30 --dry                 # 全链路演练，不真投递
./cron_run.sh 30 --profile <slug>     # 指定人员
```

内部 6 步（每步失败不中断后续）：
0. Chrome CDP 就绪检查（未就绪尝试由 run_flow 自行拉起）
1. 投递主流程（搜索→抓JD→投递→补定制话术→自动回复→排期）
2. 扫描会话回复状态（outcomes.py）
3. 按正向回复重做简历（redo_resume.py）
4. 更新投递台账（ledger.py）
5. 发送定制附件简历（resume_deliver.py deliver）
6. 每日复盘（daily_review.py，`--dry` 跳过）

## 关键脚本（python 直调）

- `profile_loader.py`：人员配置加载。`show <slug>` / `list` / `load(<slug>)`。
- `boss_cdp.py`：Chrome 生命周期。`launch()` 拉起带 CDP 的 Chrome；`alive(port)` 检测；`open_and_attach(url)` 开页并附着（含自愈拉起）。
- `cdp.py`：裸 WebSocket Chrome DevTools Protocol 客户端（不依赖 Playwright，避免被 Boss 检测）。
- `outcomes.py`：会话分类（positive / reject / no_reply / hold / neutral）。
- `resume_deliver.py deliver`：把定制附件简历上传并发给已回复的 HR（Boss 附件池仅 3 格）。
- `daily_review.py`：没回复归因 + 简历/策略改进建议。
- `filters.py`：内置大厂黑名单 `COMPANY_BLOCK`。

## Python 解释器

项目脚本优先找 bossbot venv，其次系统 python3：
`$BOSS_PY` > `$HOME/.workbuddy-ai/binaries/python/envs/bossbot/bin/python3` > `python3`。
cdp.py 依赖 `websocket-client`，缺了会 `ModuleNotFoundError: No module named 'websocket'`。

## 常见失败与处理

- `WinError 10061 连接被拒` / `Handshake status 500`：Chrome CDP 掉线。自愈会反复拉起，但会导致抓 JD / 投递失败。先释放 C 盘空间或稳定 CDP。
- `⛔ 检测到账号级限制`：多半由连接被拒误触发，先确认网络再判断是否真实风控。
- `no delete btn`：附件池删除按钮未定位到，定制简历上传失败。可手动清一个附件位再试。
- `ModuleNotFoundError: websocket`：用错 Python 了，切到 bossbot venv。
