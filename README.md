# Boss Hunter · Boss 直聘自动投递助手

> 一个基于 **Chrome CDP** 的本地化求职自动化工具与 WorkBuddy Skill：自动搜索岗位、抓取 JD、按匹配度筛选并打招呼，附带**可视化监控网页**、**多专业背景方向预设**、**省市地域白名单**和**投递台账**，所有数据只保存在本机。

**版本**：v1.3.0 · **适用平台**：Windows / macOS / Linux · **Python**：3.9+ · **浏览器**：Google Chrome

---

## 这个项目做了什么

求职时反复在 BOSS 直聘上搜岗位、看 JD、复制打招呼话术、记录投过哪些公司，既耗时又容易漏。Boss Hunter 把这条链路做成可配置、可中断、可复用的自动化流程：

```
配置个人求职偏好 (profile.json / resume.json)
        │
        ▼
Chrome 扫码登录（登录态持久化，只需一次）
        │
        ▼
多关键词搜索 → 地域白名单过滤 → 标题粗筛 → JD 精筛打分
        │
        ▼
按 JD 挑定制招呼语 → 自动沟通 / 投递 → 写投递台账
        │
        ▼
本地监控网页实时看进度，随时暂停 / 继续 / 限量 / 演练
```

### 核心能力

| 能力 | 说明 |
|---|---|
| **可视化监控控制台** | 本地网页 `http://127.0.0.1:8787` 实时显示状态灯、当前阶段、进度条、本轮明细、已投岗位清单和实时日志；提供**开始 / 暂停 / 继续 / 停止**按钮，可随时设置**投递数量上限**、**岗位间隔秒数**和**演练开关**（改完自动保存）。来不及回复 HR 时先暂停，忙完再继续。 |
| **按 JD 定制招呼语** | 从 `hooks` 素材池中按 JD 关键词命中数挑最相关的一条，拼成不千篇一律的自我介绍，避免群发同一句话；补发话术按公司名兜底匹配会话，确保定制内容真正送达。 |
| **多专业背景方向预设** | 专升本 / 双学位 / 跨专业时，可把专科或第二专业**追加**成并行投递方向，不覆盖主方向、可一键撤销。内置 `elevator` 预设（电梯工程技术专科 → 电梯维保 / 电梯维修 / 机电设备 / 特种设备），新增方向只需在 JSON 里加一条，无需改代码。 |
| **省市地域白名单** | 支持单城市（如「成都」）或多地区（如「四川,重庆」）。实测 BOSS 无省级城市码，因此含省份时自动走全国搜索再按岗位城市名严格过滤，四川 21 个市州 + 重庆全覆盖；粗筛阶段二次过滤兜底，外地岗位绝不进入投递队列。HR 回复话术自动使用自然地域表述（如「川渝地区」）。 |
| **会话扫描与复盘** | 扫描 HR 回复并归类为「正向 / 婉拒 / 未回」，输出实际投递数、回复数与状态分布，维护 `applied.json` / `ledger.json` 台账。 |
| **按 JD 定制简历 PDF** | 根据岗位描述从 `resume.json` 素材中重排技能与亮点，生成针对性简历版本，支持附件简历上传/替换。 |
| **多账号隔离与安全兜底** | 每个 profile 使用独立 Chrome 用户数据目录与 CDP 端口；带单例锁防并发、可中断等待、演练模式（不发任何消息）、`target=0` 安全兜底；监控页与投递浏览器物理隔离，不会被清标签页流程误关。 |

---

## 快速开始

### 1. 环境准备

- Python 3.9+（建议单独建 venv）
- Google Chrome（用于 CDP 驱动与扫码登录）
- 安装依赖：

```bash
pip install -r requirements.txt
```

依赖仅 4 个：`playwright`、`pypdf`、`flask`、`websocket-client`。

### 2. 启动监控控制台

```bash
# Windows：双击 启动控制台.bat
# macOS / Linux / Git Bash：
bash 启动控制台.sh
# 或任意环境：
python scripts/webui_api.py --port 8787
```

浏览器打开 **http://127.0.0.1:8787**（只监听本机，不对外网开放）。首次启动会自动检查并安装缺失依赖。

### 3. 初始化个人配置

在控制台「人员配置」页填写，或按模板手工创建 `profiles/<slug>/profile.json` 与 `resume.json`：

```bash
cp templates/profile_template.json profiles/myname/profile.json
cp templates/resume_template.json   profiles/myname/resume.json
```

关键字段：

| 字段 | 示例 | 含义 |
|---|---|---|
| `job.keywords` | `["电梯维保", "电子工程师", "技术支持"]` | BOSS 搜索框关键词 |
| `job.city` / `job.region_allow` | `"四川,重庆"` / `["四川","重庆"]` | 目标地区 / 地域白名单 |
| `reply.city_label` | `"川渝地区"` | HR 回复话术中的地域表述 |
| `title_good` / `title_bad` / `company_block` | 见模板 | 标题正负向词与公司黑名单 |
| `greeting.hooks` | `[{text, keys}]` | 按 JD 命中挑选的招呼语素材 |
| `account.chrome_profile_dir` / `cdp_port` | `.boss_profile_myname` / `9222` | 独立浏览器目录与端口 |

完整字段说明见 [`references/profile_schema.md`](references/profile_schema.md)，示例配置见 [`templates/example_init_config.json`](templates/example_init_config.json)。

如需追加第二专业方向：

```bash
python scripts/apply_direction.py --list                          # 查看可用预设
python scripts/apply_direction.py --apply elevator --slug myname --with-template
# 撤销：python scripts/apply_direction.py --remove elevator --slug myname
```

### 4. 扫码登录 BOSS 直聘

在控制台点「启动浏览器」，用 BOSS App 扫码登录一次即可；登录态由 Chrome profile 持久化，之后无需重复扫码。若出现安全验证，手动点「点击按钮进行验证」。详见 [`references/login.md`](references/login.md)。

### 5. 开始投递

在控制台「投递监控」页：

1. 建议先打开 **演练** 跑一轮，确认筛选与话术符合预期（演练不发消息、不写台账）；
2. 关掉演练，设置**本轮投递数量**（如 `5`）与**间隔秒数**（如 `25`，防风控）；
3. 点 **▶ 开始投递**，观察阶段与明细；
4. 随时点 **⏸ 暂停 / ⏹ 停止**。

> 提示：抓 JD 精筛阶段会逐个打开/关闭岗位详情页，看起来像浏览器在频繁开关，这是正常的；监控页会显示当前阶段，不要误判为卡死。关键词越多、页数越多，耗时越长，建议每关键词 2～4 页。

---

## 目录结构

```
boss-hunter/
├── SKILL.md                    # WorkBuddy Skill 完整工作流与踩坑记录
├── README.md                   # 本文件
├── requirements.txt            # Python 依赖
├── 启动控制台.bat / .sh         # 跨平台一键启动监控网页
├── scripts/
│   ├── webui_api.py            # 本地控制台后端（Flask，仅 127.0.0.1）
│   ├── webui_index.html        # 监控网页前端
│   ├── controller.py           # 投递状态机（idle/running/paused/stopping/done/error）
│   ├── boss_cdp.py / cdp.py    # Chrome CDP 封装：搜索、抓 JD、沟通、会话
│   ├── run_flow.py             # 命令行批处理主流程（含单例锁）
│   ├── apply_direction.py      # 方向预设应用 / 撤销
│   ├── init_boss.py            # 初始化与环境校验
│   ├── profile_loader.py       # 配置解析、地域白名单与路径解析
│   └── ...                     # 简历定制、会话扫描、台账、每日复盘等脚本
├── templates/
│   ├── profile_template.json / resume_template.json
│   ├── example_init_config.json
│   └── direction_presets.json  # 方向预设库（内置 elevator）
└── references/
    ├── commands.md             # 全部命令行子命令与参数
    ├── profile_schema.md       # 配置文件字段逐项说明
    └── login.md                # 扫码登录与多账号隔离
```

运行时才生成、且**不入库**的目录：`profiles/`（个人配置）、`data/`（台账与状态）、`outputs/`（定制简历与日志）、`.boss_profile*/`（Chrome 登录态）、`.monitor_profile/`（独立监控窗口）。

---

## 命令行用法

不想用网页时，也可以直接跑命令行（详见 [`references/commands.md`](references/commands.md)）：

```bash
# 在 scripts/ 目录下（或设置 BOSS_HUNTER_ROOT 指向本仓库根目录）
bash run.sh dry --profile myname                  # 只搜索筛选，不发消息
bash run.sh apply 10 --profile myname             # 真实投递 10 个
bash run.sh auto 20 --profile myname              # 完整一轮：投递→自动回复→台账
bash run.sh scan --profile myname                 # 扫描 HR 会话并归类正向/婉拒/未回
bash run.sh ledger --profile myname               # 生成投递台账
bash run.sh ui --port 8787                        # 打开本地监控网页

# 等价直接调用 Python：
python run_flow.py --dry-run --profile myname --pages 2
python run_flow.py --apply 10 --profile myname
```

---

## 作为 WorkBuddy Skill 使用

整个目录就是一个符合 WorkBuddy Skill 规范的工作流包（带 `SKILL.md` frontmatter）。把本仓库放到 `~/.workbuddy/skills/boss-hunter` 后，可直接用自然语言驱动：

- 「在 Boss 直聘上帮我投 20 个电梯维保岗位，只看四川和重庆」
- 「打开投递监控页，先暂停，把数量改成 10 再继续」
- 「扫描一下哪些 HR 正向回复了」

---

## 已知限制与注意事项

- **BOSS 无省级城市码**：四川省码 `101270000` 返回 0 个岗位，按省筛选必须走「全国搜索 + 城市名白名单」，这会拉长搜索时间；地域收紧后单轮候选池可能小于目标数，需再开一轮补搜（已投岗位自动去重）。
- **关键词数量与风控**：方向越多、关键词越多，搜索越慢且越容易触发平台风控；建议每关键词 2～4 页、岗位间隔 ≥ 20 秒，不要并发启动多个投递实例。
- **登录态与验证码**：需本人扫码登录；遇到安全验证时由人工完成，脚本不绕过平台验证码或风控机制。
- **数据隐私**：所有个人配置、登录态与投递记录均存本机，`.gitignore` 已排除，请勿把真实账号凭据或投递数据提交到仓库。

## 免责声明

本项目仅供**个人求职学习与自用**，不提供任何绕过平台安全机制的能力，不得用于商业代投、批量骚扰或违反 BOSS 直聘服务条款的场景。使用者应自行控制投递频率、遵守平台规则并对投递内容负责；作者不对因使用本工具产生的账号限制或任何后果承担责任。

---

维护者：**SxtBase** · 基于 WorkBuddy Skill 工作流构建 · v1.3.0
