---
name: boss-hunter
display_name: "Boss直聘自动投递助手"
display_name_en: "Boss Zhipin Auto-Apply"
description: "在 Boss 直聘上自动寻职投递、自动回复 HR、生成定制简历并维护投递台账的自动化工作流，含本地监控网页（投递进度、已投岗位清单、开始/暂停/继续/停止按钮、投递数量上限与间隔控制）。触发词：Boss 直聘 / BOSS直聘 / 自动投递 / 自动打招呼 / 投简历 / 找工作自动投 / 投递监控 / 暂停投递 / 投递台账 / 每日复盘投递。首次使用必须先走「初始化」步骤：向用户收集并写入个人登录信息与账号配置。"
description_zh: "基于 Chrome CDP 驱动 Boss 直聘自动投递：搜索岗位、抓取 JD、按匹配度投递、自动打招呼/回复 HR、扫描会话判定正向/婉拒/未回、按 JD 定制简历 PDF、维护投递台账并每日复盘。首次使用需先初始化并收集个人登录信息。"
description_en: "Automate job applications on Boss Zhipin via Chrome CDP: search jobs, fetch JDs, apply by match score, auto-greet/reply HR, classify conversations (positive/reject/no-reply), tailor resume PDFs per JD, and maintain an application ledger with daily review."
examples_zh:
- "在 Boss 直聘上帮我投 30 个岗位"
- "打开投递监控页，先暂停，把数量改成 10 再继续"
- "扫描一下 Boss 会话，哪些 HR 正向回复了？"
- "给 HR 要简历的岗位重新做一份定制简历并发送"
examples_en:
- "Apply to 30 jobs on Boss Zhipin for me"
- "Scan Boss conversations and show which HRs replied positively"
- "Redo and send custom resumes for jobs where HR requested one"
version: 1.3.0
author: "WorkBuddy"
agent_created: true
---

# Boss Hunter（Boss 直聘自动投递）

## Overview

把 boss-hunter 项目封装为可复用工作流。项目本身是一个基于 Chrome CDP 的 Boss 直聘自动寻职定时任务脚本库，能：搜索岗位 → 抓取 JD → 按匹配度投递 → 自动打招呼/回复 HR → 扫描会话判定「正向/婉拒/未回」→ 按 JD 定制简历 PDF → 维护投递台账 → 每日复盘。**项目源码随技能自带**（见「可移植版」），不强制依赖某台机器的固定路径。

本技能的核心价值：
1. **初始化即收集「个人登录信息」**——第一次使用必须向使用者收集并写入 profile.json + resume.json + 完成 Boss 扫码登录（见「Step 1」）。
2. 一键驱动一轮完整投递（`./cron_run.sh N --profile <slug>` 或 `./run.sh` 子命令）。
3. 把投递结果整理为可汇报的「实际投递数 / 自动回复数 / 会话状态分布」。
4. **投递监控控制台**（v1.1 新增）：本地网页实时显示进度、已投递岗位、日志，提供开始 / 暂停 / 继续 / 停止按钮，并可随时修改投递数量上限与岗位间隔。适合来不及回复 HR 时先暂停、随时恢复。
5. **多专业背景方向预设**（v1.2 新增）：专升本 / 双学位 / 跨专业时，把专科或第二专业扩展成并行的投递方向（内置「电梯工程技术 → 电梯维保 / 机电设备」预设），不覆盖主方向、可一键撤销，见「Step 1b」。

## 可移植版说明（重要）

- 技能自带一份 boss-hunter 源码副本，扁平化放在 `<skill>/scripts/`（含 run.sh / cron_run.sh / run_flow.py / profile_loader.py / setup_env.sh 等核心文件；注意官方限制技能包仅两级目录）。
- 项目根解析优先级：`--project` 传参 > 环境变量 `BOSS_HUNTER_ROOT` > 技能自带副本 `<skill>/scripts` > 默认 `D:\boss\boss-hunter`。
- 使用自带副本时，运行数据会**隔离在技能目录内**（`<skill>/profiles|data|outputs`，因其 ROOT=`<skill>`），不会污染原有项目，也便于在多台机器上自包含运行。
- 新机器首次使用先初始化环境：`python <skill>/scripts/init_boss.py --setup-env`（会运行 setup_env.sh，创建 bossbot venv 并安装 playwright/pypdf/flask/websocket-client）。若该脚本在 Windows 下探测不到 Python，可直接 `python -m venv <skill>/.venv` 后 `pip install -r requirements.txt`，启动脚本会自动识别 `.venv`。
- **不含任何机器绝对路径**：`profiles/<slug>/profile.json` 的 `chrome_profile_dir` 用相对技能根目录的路径，由 `profile_loader.py` 统一解析；Chrome 与 Python 解释器均为运行时自动探测。整包复制到另一台机器即可使用，只需重新走一次扫码登录。

## 前置约定

- 项目根目录：按 `--project` 传参 > 环境变量 `BOSS_HUNTER_ROOT` > 技能自带副本 `<skill>/scripts` > 默认 `D:\boss\boss-hunter` 解析（见「可移植版」）。
- 项目所有脚本必须用含 `websocket` 模块的 Python 环境运行，`run.sh` / 启动脚本按以下顺序自动探测，也可用 `BOSS_PY` 覆盖：
  `$HOME/.workbuddy-ai/binaries/python/envs/bossbot/Scripts/python.exe`（Windows venv）→
  同级 `bin/python3`（Unix venv）→ `<skill>/.venv` → 系统 `python3` / `python`。
- 运行时数据/配置目录以项目根为基准：`profiles/<slug>/`（人员配置）、`data/<slug>/`（台账/会话）、`outputs/<slug>/`（简历/日志/复盘）。用自带副本时这些会隔离在技能目录内。
- 每个人员必须使用**独立的 Chrome 用户数据目录 + 独立 CDP 端口**（默认 9222，可逐个递增），否则两个账号互相踢下线。

## Workflow Decision Tree

```
首次使用 / 换号 / 换岗位  →  Step 1 初始化（收集个人登录信息）
                            │
                            └── Step 2 Boss 扫码登录（开机即登录态，由 Chrome profile 持久化）
                            │
日常运行（已有 profile + 已登录）
   ├─ 要网页监控 / 暂停 / 控制数量 → Step 3b（投递监控控制台，推荐）
   ├─ 投一轮完整流程  →  Step 3（cron_run.sh 或 run.sh auto）
   ├─ 只投指定数量    →  run.sh apply N --profile slug
   ├─ 只看匹配不投    →  run.sh dry --profile slug
   ├─ 扫描会话回执    →  run.sh scan --profile slug  （判定 正向/婉拒/未回）
   ├─ 定制简历并按 JD 重做 →  run.sh redo --profile slug
   ├─ 查看台账        →  run.sh ledger --profile slug
   └─ 汇报             →  读取 data/<slug>/ledger.json 计算分布
```

## Step 1 — 初始化：向使用者收集「个人登录信息」（首次必做）

> 本步骤是技能的第一优先动作。任何 `boss-hunter` 任务开始前，若 `profiles/<slug>/` 不存在或用户要求换号/换岗，必须先把下面这些信息向使用者逐项问清，再写入配置文件。

优先复用交互式向导 `setup_profile.py`（它按 6 段问答收集全部字段）。若向导不可用或需要 WorkBuddy 代填，可按「初始化清单」问用户后调用 `scripts/init_boss.py --config <path>` 直接写 JSON。

### 需要收集的信息清单

**① 个人基本资料**（写入 `profile.json.basic`）
- `name` 姓名（必填）
- `title` 目标岗位/简历标题（如「AI 产品经理 / 项目经理」）
- `city` 常驻城市（如「北京」，用于 HR 回复话术）
- `phone` 手机号（必填，HR 联系用）
- `email` 邮箱
- `gender` 性别
- `job_intention` 求职意向一句话

**② 账号与浏览器（写入 `profile.json.account`）**
- `chrome_profile_dir` Chrome 用户数据目录（**默认按 slug 独立命名** `.boss_profile_<slug>`）
- `cdp_port` CDP 调试端口（默认 9222，多账号逐个错开）
- 需要用户提供：是否本机已装 Chrome、登录用哪个账号的手机号/App

**③ 求职偏好（写入 `profile.json.job`）**
- `keywords` Boss 搜索关键词列表（如 `["AI项目经理","FDE"]`）
- `city` 目标地区（如「北京」；多地区写「四川,重庆」，见 Step 1c）
- `region_allow` 地域白名单（可选，如 `["四川","重庆"]`；未配置时从 `city` 解析）
- `reply.city_label` HR 回复话术里的地域表述（可选，如「川渝地区」；多地区时避免「我在四川,重庆」）
- `salary_min` 期望月薪下限（K）
- `min_score` 匹配度阈值（低于不投，默认 45）
- `apply_per_round` 每轮投递数（默认 30）
- `pages_per_keyword` 每关键词翻页数（≥4 易触发风控，默认 4）
- `title_good` 标题必须含其一
- `title_bad` 标题含这些即排除（销售/实习/兼职…）
- `company_block` 黑名单公司（大厂内置 + 用户补充）

**④ 打招呼语（写入 `profile.json.greeting`）**
- `template` 打招呼模板（含 `{name}` `{years}` `{domain}` `{cert}` `{hook}` `{title}` 占位）
- `years` 工作年限；`domain` 行业方向；`cert` 证书（可空）
- `max_len` 最大长度（默认 150）
- `hooks` 关键成果列表：每条 = {text, keys}，按 JD 关键词命中数挑一条填 `{hook}`

**⑤ 自动回复信息（写入 `profile.json.reply`）**
- `salary` 期望薪资（建议区间+可谈）
- `notice_period` 到岗时间
- `phone` 联系电话
- `available_slots_hint` 可面试时间段

**⑥ 简历素材（写入 `resume.json`）**
- `basic` 姓名/岗位/城市/手机/邮箱/性别（多取自 basic）
- `summary` 个人简介一句话
- `skills`、`highlights` 技能标签与亮点
- `education`、`certifications` 教育与证书
- `match_pool` 与岗位匹配点（title + fact + keys）
- `strength_pool` 个人优势（text + keys）
- `experiences` 工作经历、`projects` 项目经验
- `skills_rows` 专业技能行、`fin_keywords`/`fin_force_row`(可选金融专供)
- `section_titles` PDF 段标题、`target_suffix` 简历标题后缀

### 写入方式

```bash
# 用项目自带向导（交互式）：
cd "$BOSS_HUNTER_ROOT" && ./run.sh new --slug <slug> --clone <已有slug>   # 或从零问答

# 或由 WorkBuddy 代填（已有信息存为 JSON 后）：
python "$BOSS_HUNTER_ROOT/scripts/../scripts/init_boss.py" --project "$BOSS_HUNTER_ROOT" \
  --slug <slug> --config <path/to/config.json>
```

写入后校验：
```bash
cd "$BOSS_HUNTER_ROOT" && ./run.sh people            # 应看到 <slug>
python -c "import profile_loader as PL; print(PL.load('<slug>').slug)"
```

## Step 1b — 多专业背景 / 专科方向扩展（专升本、双学位、跨专业）

只按最高学历的专业搜岗位，会漏掉专科 / 第二专业更对口的一批机会。例如**专科电梯工程技术 + 本科电子信息工程**，除了电子信息 / 通信 / 技术支持，还应并行投「电梯维保、电梯维修、电梯工程师、机电设备、特种设备」这类岗位。

技能自带方向预设库 `templates/direction_presets.json` 与应用脚本 `scripts/apply_direction.py`，把第二方向**追加**到已有配置，不覆盖主方向：

| 命令 | 作用 |
|---|---|
| `python scripts/apply_direction.py --list` | 列出可用预设 |
| `python scripts/apply_direction.py --show elevator` | 查看预设详情 |
| `python scripts/apply_direction.py --apply elevator --slug <slug>` | 追加关键词 / 标题词 / 招呼语素材 / 简历素材 |
| 上一条加 `--with-template` | 额外把招呼语模板换成含 `{intro}` 的双背景版本 |
| `python scripts/apply_direction.py --remove elevator --slug <slug>` | 精确撤销，逐字还原主方向配置 |

`elevator` 预设（电梯工程技术专科 → 电梯维保 / 机电设备方向）会合并：
- 搜索词 5 个：电梯维保 / 电梯维修 / 电梯工程师 / 机电设备 / 特种设备。
- 标题正向词 10 个（电梯、维保、维修、机电、特种设备、保养、调试、安装、设备、检验），负向词排除「电梯销售」。
- 2 条带证照与实操的招呼语素材（keys 命中 JD 越多越优先）；`{intro}` = 「专科电梯工程技术 + 本科电子信息工程」，由 `run_flow.greeting_for()` 填入，未配置时退回「N年+方向经验」。
- `summary` / `skills` / `highlights` 追加电梯专业词汇 —— **这些也会进入 JD 精筛 `jd_score` 的匹配语料**，电梯类岗位才不会被 `min_score` 砍掉。
- `resume.json` 追加 `strength_pool` 与 `skills_rows`，定制简历同样覆盖电梯方向。

自定义新方向：照 `templates/direction_presets.json` 的 `_fields` 加一个 preset 即可，不用改代码。脚本幂等（重复执行不产生重复项），新增项记在 `profile.json` 的 `_direction_added`，`--remove` 只删自己加过的内容（含还原原招呼语模板）。示例学历描述是通用示例，移植时按本人情况改。

**注意**：关键词变多会拉长每轮搜索时间并提高风控概率，方向多时把 `job.pages_per_keyword` 或控制台的页数调小（2 页通常够用）。

## Step 1c — 地域白名单（只在指定省市投递）

`job.city` 支持单城市（「成都」）也支持多地区（「四川,重庆」「成都,重庆」），或在 `job.region_allow` 单独声明地域白名单。机制（v1.3）：

- **BOSS 没有省级城市码**（实测 `101270000` 返回 0 个岗位），所以含省份时自动走「全国」搜索，再按岗位 `cityName` 严格过滤；例如 `["四川","重庆"]` 覆盖四川 21 个市州 + 重庆，不会漏掉绵阳、乐山、广元等。
- 若白名单里全是已知城市码（如 `["成都","重庆"]`，见 `boss_cdp.CITY`），则逐个城市码精确搜索，速度更快。
- 粗筛阶段还有一道 `boss_cdp.in_regions()` 二次过滤，保证外地岗位绝不进入投递队列。
- `profile_loader.city_label` / `reply.city_label` 控制 HR 回复话术里的地域表述，多地区时自动转成「四川/重庆地区」或自定义「川渝地区」。

**注意**：走全国搜索再过滤时，川渝岗位只占全国结果的一小部分。若目标数量较大（如 50 个），把控制台页数设到 `4`（上限），并留意候选池大小；一个地区池子投完后，需要再开一轮补搜（已投岗位会自动去重）。

## Step 2 — 登录 Boss 直聘（扫码，初始化后一次即可）

启动带 CDP 的 Chrome（用 boss_cdp.launch），让用户在浏览器里用 Boss App 扫码登录。

```bash
cd "$BOSS_HUNTER_ROOT" && python -c "import boss_cdp; print(boss_cdp.launch())"
```

- 登录页：https://www.zhipin.com/web/user/?ka=header-login
- 登录态由 Chrome profile 目录持久化，后续无需重复登录。
- 若页面跳「安全验证」，提示用户手动点「点击按钮进行验证」。
- 验证登录成功：`curl -s http://127.0.0.1:<port>/json/version` 可访问，且页面能看到头像/巡查无二维码。
- 负责并发登录的多账号隔离：绝不共用 `chrome_profile_dir` / `cdp_port`。

## Step 3 — 日常投递（跑一轮完整流程）

```bash
cd "$BOSS_HUNTER_ROOT" && ./cron_run.sh 30 --profile <slug>
# 等价：./run.sh auto 30 --profile <slug>
# 或只投不跑复盘：./run.sh apply 30 --profile <slug>
```

- 演练（不真投）：`./run.sh dry --profile <slug>`
- 只处理 HR 要附件简历：`./run.sh resume --profile <slug>`
- 打开本地网页控制台：`./run.sh ui --port 8787` → http://127.0.0.1:8787

## Step 3b — 投递监控控制台（推荐）

启动（任选一种，都是本机 8787 端口，不对外网开放）：

```bash
# Windows：双击 <skill>/启动控制台.bat
# macOS / Linux / Git Bash：
bash <skill>/启动控制台.sh
# 或在任意环境直接用已配好的解释器：
python <skill>/scripts/webui_api.py --port 8787
```

打开 http://127.0.0.1:8787 → 左侧「投递监控」。页面提供：

| 区域 | 内容 |
|---|---|
| 运行状态 | 状态灯（空闲/投递中/已暂停/正在停止/已完成/出错）、**当前阶段**（启动浏览器 / 搜索岗位 / 标题粗筛 / 抓取 JD 精筛 / 投递中 N/M / 已完成）、本轮已投 / 目标、百分比进度条、CDP 连接、候选池与累计已投 |
| 控制 | **本轮投递数量上限**（0~500）、**岗位间隔秒数**（3~600，防风控）、**演练开关**（改完即自动保存，也可点「保存设置」）、开始 / 暂停 / 继续 / 停止按钮 |
| 本轮明细 | 逐个岗位的时间、公司、岗位、薪资、成功/失败 |
| 实时日志 | 每 2 秒轮询的引擎日志 |
| 历史已投递岗位 | 读 `data/<slug>/applied.json`，与总览、投递台账同源 |

行为约定：
- **暂停**：当前岗位处理完后停住，不再投下一个；不杀线程、不关 Chrome、不丢登录态。
- **数量上限**：运行中改数量也生效；已达到目标自动进入「已完成」。`target=0` 为安全兜底，不投递任何岗位（不设"不限数量"，防止误投整个候选池）。
- **阶段显示**：`running` 覆盖「搜索岗位 → 抓 JD 精筛 → 投递」全过程；抓 JD 会逐个打开/关闭岗位详情页（看起来像浏览器频繁开关，属正常），网页会显示当前阶段，不要误判为卡死。搜 6 个关键词 + 精筛 20 个 JD 约需 2~3 分钟。
- **参数即时保存**：数量 / 间隔 / 演练三个控件的 `change` 事件会直接调用 `/api/controller/config` 自动保存；轮询同步加了 `S.cfgDirty` 锁与 `activeElement` 判断，不会把用户刚改的值覆盖回服务端旧值（v1.1 修复：早期版本必须点「保存设置」，否则 2 秒后被轮询跳回，容易被误认为参数功能不可用）。
- **监控页不会被投递流程关掉**（v1.1.1 修复）：投递引擎每搜一个关键词都会 `close_all_pages()` 清标签页，早期版本会把开在 CDP Chrome 里的 `127.0.0.1:8787` 监控页一起关掉，表现为「点开始投递后网页消失」。现在 `boss_cdp.is_console_target()` 保护所有本机回环地址标签，且当只剩监控页时会补开 `about:blank` 工作页。控制台还提供「↗ 独立窗口打开监控页」按钮（`POST /api/console/open`），用独立 `--user-data-dir=.monitor_profile` 的 Chrome 窗口打开，与投递浏览器物理隔离。
- **演练开关**：开启后只走搜索/筛选/按钮检测，不给 HR 发任何消息，也不写投递账本。
- **停止**：发停止信号，线程在下一个检查点退出，状态回到「空闲」。

后端接口（便于二次开发）：`GET /api/controller/state`、`POST /api/controller/start|pause|resume|stop|config`、`POST /api/console/open`。
状态机实现在 `scripts/controller.py`，进度与配置持久化在 `data/controller_state.json`。

## Step 4 — 结果整理与汇报

读取台账并给出分布，格式参考：

```bash
cd "$BOSS_HUNTER_ROOT" && python -c "
import json,collections,sys,os
sys.path.insert(0,'.')
import profile_loader as PL
p=PL.load('<slug>')
r=json.load(open(os.path.join(PL.ROOT,'data','<slug>','ledger.json'),encoding='utf-8'))
c=collections.Counter(x.get('status') for x in r)
print('本轮/累计投递总数=', len(r))
print('正向=',c.get('positive',0),' 婉拒=',c.get('reject',0),' 未回=',c.get('no_reply',0),
      ' 未扫描(unknown)=',c.get('unknown',0),' 待评估(hold)=',c.get('hold',0),' 中性(neutral)=',c.get('neutral',0))
replied=sum(c.get(s,0) for s in ('positive','reject','hold','neutral'))
print('真人回复率=', round(replied/len(r)*100,1) if r else 0, '%')
"
```

汇报字段：**实际投递数 / 自动回复数 / 会话状态分布（正向、婉拒、未回、未扫描）**。

## 关键坑位

- **绝对不要并发跑多个投递实例**（最重要的坑）：后台任务被重复启动、或 `TaskStop` 只杀了 shell 而没杀掉 Python 子进程时，会残留多个 `run_flow.py` 实例。它们互相关闭标签页、抢同一个 CDP 端口、反复拉起 Chrome，表现为「浏览器频繁开关」且**一个岗位都投不出去**。已加三重防护：`run_flow.py` 单例锁（127.0.0.1:9233）、`controller.py` 单线程状态机、`boss_cdp.close_all_pages()` 至少保留一个标签页。排查时先查残留进程：`Get-CimInstance Win32_Process -Filter "name='python.exe'" | Where CommandLine -like '*run_flow*'`。
- **Chrome CDP 掉线**：若出现 `WinError 10061` / `Handshake status 500`，先按上一条排查并发；排除后再看磁盘空间 / 进程回收。自愈逻辑会反复拉起，但会导致抓 JD 和投递失败。
- **Playwright `connect_over_cdp` 的 `browser.close()` 会关掉整个 Chrome**，不只是断开连接；父 Python 进程退出时也可能连带关闭由它启动的 Chrome。控制台改用纯 CDP 长驻线程，避免这个问题。
- **`pg.close()` 关掉唯一标签页 = Chrome 退出**：`boss_cdp.greet()` / `job_detail()` 的 `finally` 里原本先 `pg.close()` 再 `close_all_pages()`，页面只剩一个时会触发「CDP 未就绪，自动拉起 Chrome」。已改为只由 `close_all_pages()` 统一清理（它保证至少留一个 page）。
- **清标签页会误杀监控网页**：`close_all_pages()` 早期只保留 `ts[0]`，用户把控制台开在 CDP Chrome 里时，点「开始投递」后监控页被关掉。修复：`is_console_target()` 识别 `127.0.0.1` / `localhost` / `[::1]` 并永久保护；至少保留一个**非保护**工作页，全是保护页就 `cdp.open_page("about:blank")`。不要为了"清理干净"把保护逻辑删掉。
- **补发定制招呼语要按公司名匹配**：Boss 会话列表显示的是「HR 姓名 + 公司名」，**不含岗位标题**。只按 `title` 调 `chat_send_to()` 会返回 `no conversation matching`，结果只剩 Boss 默认话术。已在 `controller._apply_one()` 加公司名兜底（去掉截断的 `...`）。
- **判断是否真的投成功**：看会话列表第一条是否出现刚投公司 + 时间 + `[送达]`，或读 `data/<slug>/applied.json`；不要只看命令行输出或个人主页。
- **账号级限制误报**：`⛔ 检测到账号级限制` 常由网络/连接被拒误触发，不一定是真实风控，先排查连接。
- **BOSS 省级 city 码无效**：`101270000`（四川省）返回 0 个岗位，且连续试探相邻码容易触发 `code=37` 风控；已验证 `101270100`=成都、`101040100`=重庆。要按省限制，别猜城市码，走 `region_allow` 全国搜索 + `cityName` 白名单过滤（v1.3）。
- **每个 profile 独立 Chrome 目录**：克隆或新建时务必改 `chrome_profile_dir` 与 `cdp_port`。
- **附件池只有 3 格**：定制的附件简历需先删旧再传，`no delete btn` 表示删除按钮未定位到。

## Resources

### scripts/
- `controller.py` — **投递状态机**（v1.1）：idle/running/paused/stopping/done/error，逐岗投递、数量上限、可中断间隔等待、进度持久化、日志环形缓冲。
- `webui_api.py` + `webui_index.html` — 本地控制台后端与前端；`/api/controller/*` 提供监控与控制接口，「投递监控」视图提供进度条、按钮、数量设置、明细与日志。
- `run_flow.py` — 命令行批处理主流程（含单例锁）；`boss_cdp.py` — Chrome CDP 封装（搜索/抓 JD/沟通/会话，含 `parse_regions` / `in_regions` 地域白名单）。
- `init_boss.py` — 初始化脚本：校验环境、定位项目根、按 JSON 或交互式写入 `profiles/<slug>/profile.json` + `resume.json`，并输出登录引导。
- `apply_direction.py` — **方向预设应用/撤销**（v1.2）：`--list` / `--show` / `--apply` / `--remove`，幂等合并、可精确还原。

### 根目录
- `启动控制台.bat` / `启动控制台.sh` — 跨平台一键启动控制台（自动探测 Python、缺依赖自动装）。
- `requirements.txt` — playwright / pypdf / flask / websocket-client。

### references/
- `commands.md` — `run.sh` / `cron_run.sh` 全部子命令、参数与多 profile 用法。
- `profile_schema.md` — `profile.json` 与 `resume.json` 字段逐项说明（初始化时按此收集）。
- `login.md` — Boss 直聘登录/扫码/多账号隔离/自愈说明。

### templates/
- `profile_template.json` — `profile.json` 的可复用模板（含注释占位符），供初始化快速起底。
- `resume_template.json` — `resume.json` 的可复用模板。
- `example_init_config.json` — 可直接填写的「个人登录信息」示例配置（含 profile 与 resume），配合 `init_boss.py --config` 使用。
- `direction_presets.json` — **投递方向预设库**（v1.2），内置 `elevator`（电梯工程技术专科 → 电梯维保 / 机电设备）；字段含义见文件内 `_fields`。
