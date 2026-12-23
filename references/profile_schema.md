# profile.json / resume.json 字段说明（初始化时按此收集）

> 一个人员一个目录 `profiles/<slug>/`，含 `profile.json`（账号/偏好/话术）与 `resume.json`（简历素材）。改 `basic/job/greeting/reply/resume` 即可换人，无需动代码。

## profile.json

### basic（个人基本资料）
| 字段 | 说明 | 例子 |
|---|---|---|
| `name` | 姓名（必填） | 张三 |
| `title` | 目标岗位/简历标题 | AI 产品经理 / 项目经理 |
| `city` | 常驻城市（用于 HR 回复话术） | 北京 |
| `gender` | 性别 | 男 |
| `phone` | 手机号（HR 联系用） | 138xxxxxxxx |
| `email` | 邮箱 | xx@qq.com |
| `job_intention` | 求职意向一句话 | AI 产品经理、AI 项目经理、大模型应用负责人（北京） |

### job（投什么岗位）
| 字段 | 说明 |
|---|---|
| `city` | 目标地区：单城市「北京」或多地区「四川,重庆」 |
| `region_allow` | 地域白名单（可选，如 `["四川","重庆"]`；未配则从 `city` 解析）。含省份时走全国搜索 + 岗位 `cityName` 过滤，支持四川 21 市州 / 重庆 |
| `keywords` | Boss 搜索关键词列表，如 `["AI项目经理","FDE"]` |
| `apply_per_round` | 每轮投递数（默认 30） |
| `pages_per_keyword` | 每关键词翻页数（4 页以上易触发风控） |
| `salary_min` | 期望月薪下限（K） |
| `min_score` | 匹配度阈值（低于不投，默认 45） |
| `title_good` | 岗位标题必须含其一，命中才算候选 |
| `title_bad` | 岗位标题含这些即排除（销售/实习/兼职/客服/运营专员/主播/猎头/招聘专员…） |
| `company_block` | 黑名单公司（内置大厂 + 用户补充） |
| `block_anonymous_big_tech` | 是否连「某大型互联网公司」这类匿名大厂一并排除 |

### account（账号，Chrome 独立目录）
| 字段 | 说明 |
|---|---|
| `chrome_profile_dir` | Chrome 用户数据目录（相对项目根或绝对路径）。**每个人员独立**，如 `.boss_profile_<slug>` |
| `cdp_port` | CDP 调试端口（每个人员错开，默认 9222） |

> 克隆/新建必须改这两个字段，否则两账号互相踢下线。

### greeting（打招呼语）
| 字段 | 说明 |
|---|---|
| `template` | 打招呼模板，含占位 `{name} {years} {domain} {cert} {hook} {title}`；多专业背景可用 `{intro}`（见 `intro`） |
| `intro` | 可选，多专业/双学历自我介绍（如「专科电梯工程技术 + 本科电子信息工程」）；未配置时 `{intro}` 自动退回「N年+方向经验」 |
| `years` | 工作年限（数字） |
| `domain` | 行业/方向，填进「N年+__经验」 |
| `cert` | 持有证书（可空） |
| `max_len` | 最大长度（默认 150） |
| `hooks` | 关键成果列表；每条 `{text, keys}`，按 JD 关键词命中数挑一条填 `{hook}` |

### reply（自动回复固定信息）
| 字段 | 说明 |
|---|---|
| `city_label` | HR 回复话术里的地域表述（可选，如「川渝地区」；多地区时避免「我在四川,重庆」） |
| `salary` | 期望薪资（建议区间+可谈） |
| `notice_period` | 到岗时间 |
| `phone` | 联系电话（HR 要联系方式时用） |
| `available_slots_hint` | 可面试时间段 |

### 其它（profile.json 顶层）
`summary`（个人简介一句话）、`skills`（技能标签数组）、`highlights`（亮点数组）、`education`（教育经历数组）、`certifications`（证书数组）。

## resume.json（简历素材）

> 按 JD 生成 PDF 简历时，程序拿这里的每条与 JD 关键词打分，命中多的排前面。`keys` 要写全该条能对应的岗位语言。

| 字段 | 说明 |
|---|---|
| `basic` | 姓名/岗位/城市/手机/邮箱/性别（多取自 basic） |
| `match_pool` | 「与岗位的匹配点」表格，每条 `{title, fact, keys}`，取前 6 条 |
| `strength_pool` | 「个人优势」列表，每条 `{text, keys}`，取前 6 条 |
| `experiences` | 工作经历，全保留不重排（时间倒序写），每条 `{company,title,period,desc}` |
| `projects` | 项目经验，全保留但按 keys 命中数重排，每条 `{name,role,items,keys}` |
| `skills_rows` | 专业技能四行，`k` 是分类名，`v` 是内容 |
| `fin_keywords` / `fin_force_row` | JD 出现这些词时强制保留该匹配点（金融专供，非金融留空） |
| `section_titles` | PDF 各段标题文案 |
| `target_suffix` | 简历标题后面的方向后缀 |

## 初始化收集顺序（建议）

1. 基本资料 → 2. 求职偏好 → 3. 账号/CDP → 4. 打招呼语 → 5. 自动回复信息 → 6. 简历素材

写完后用 `./run.sh people` 确认能看到该人员，再进入登录步骤。
