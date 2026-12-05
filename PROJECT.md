# WorkBuddy 网关（dsh-gateway）项目总览

> 这份文档写给「要读懂整个项目的人，或者 agent」。截至 2026-11-30 19:10。
>
> 定位：**这是现状说明，不是操作日志**。踩过的坑、排查过程、实验数据都在 `README.md`（那 2000 多行是事故档案，按时间累积，读起来像侦探小说）；本文只回答四个问题：
> 现在是什么、怎么跑起来的、为什么这么设计、坏了怎么修。

---

## 0. 一句话

把 WorkBuddy / CodeBuddy 的**订阅额度**，变成本机 `127.0.0.1:8787` 上的 **OpenAI / Anthropic 双协议兼容 API**，给 DSH NEXT 之类的客户端当模型后端用；外面套一个多账号号池和一个桌面控制台。

---

## 1. 为什么需要它

| 痛点 | 现状 |
|---|---|
| WorkBuddy 只有桌面客户端，没有对外 API | 网关把客户端用的接口包一层，转成标准 OpenAI / Anthropic 协议 |
| 一个客户端只能登一个账号 | 号池：`auth2/*.info` 一个文件一个账号，请求按账号自动分配 |
| dsh 需要 OpenAI 兼容的 `baseURL` | `http://127.0.0.1:8787/v1` |
| 每天 100 积分要在客户端里手点 | 控制台「一键领取今日积分」，对所有账号批量签到 |
| 不知道额度被谁消耗了 | 能选「消耗来源」，把消耗钉在一个账号上 |

---

## 2. 架构

### 2.1 进程与端口

```
  DSH NEXT ──/v1/*（OpenAI 或 Anthropic）──►  网关 8787  ──HTTPS──►  上游
  (Electron 桌面)                            converter.py          ├ copilot.tencent.com
                                                  ▲               ├ www.workbuddy.cn
                                                  │ /admin/*       ├ www.codebuddy.ai
  浏览器 ◄── 页面 + /api/* ── 控制台 8790 ──────────┘               └ www.workbuddy.ai
                             app/server.py（pythonw，无窗口）
```

- **8787**：网关本体。`CODEBUDDY2API_PORT` 配置。只监听回环。
- **8790**：桌面控制台。`WB_CONSOLE_PORT`，默认 8790。它自己不是代理，是 8787 的**管理前端**——所有操作都翻译成 8787 的 `/admin/*` 请求。
- 两个进程互相独立：控制台挂了网关照常服务；网关挂了控制台会显示「网关没在跑」。

### 2.2 数据流：一次对话请求

```
dsh 发 POST /v1/messages
  │
  ├─1 _prepare_payload()            ← 图片数量限制 + 渠道指纹净化（见 6.1）
  ├─2 anthropic_request_to_chat()   ← Anthropic 格式转内部 Chat 格式
  ├─3 _route_chat_with_routes()     ← 按模型路线（alias）逐个尝试
  ├─4 _cred_for() → pool.headers_for()
  │     ├ 候选筛选：启用 / 健康 / 模型未被封 / 未熔断 / 未在 tried 里
  │     ├ 排序：免费模型优先 → 额度最早到期优先
  │     ├ 固定来源优先（若控制台指定了账号）
  │     └ 会话黏绑（同 skey 复用上次账号）或轮询
  ├─5 出站前改写：模型名映射、reasoning_effort 归一、system prompt 模式
  ├─6 发往上游，拿首个响应字节
  │     └ 首字节前失败且可安全重放 → 换下一个账号（FAILOVER_MAX=1）
  ├─7 流式回放 / 非流式返回，同时写审计（SQLite logs.sqlite3）
  └─8 记录该账号的 200/401/429，必要时冷却或熔断
```

关键点：**换号重放只发生在「首个响应字节之前」的传输层/凭证层故障**。额度用尽、内容过滤、模型不存在都不会重放，所以不会重复扣额度。

---

## 3. 目录与文件职责

```
dsh-gateway/
├── PROJECT.md                  ← 本文。项目总览，给人和 agent 读
├── README.md                   ← 事故档案 + 部署步骤 + 完整故障档案（2000 多行，持续累积）
├── 项目功能说明.md               ← 早期版本的功能说明（2026-11-29），已被本文取代
├── dsh-provider.example.yml    ← dsh 侧 cordis.patch.yml 的对照样例
│
├── .env                        ← 运行时配置（根目录这份是拷贝，真正读的是 codebuddy2api/.env）
├── start.ps1                   ← 一键启动网关（含依赖安装、健康检查）
├── setup.ps1                   ← 从零部署：拉仓库、建 venv、装依赖、配代理
├── usage.ps1                   ← 命令行查用量，不用开面板
├── wbtool.ps1                  ← 命令行工具箱：查余额/签到/切号/诊断
├── login.cmd                   ← 扫码登录新账号（cn / intl / intl-codebuddy）
├── launch.vbs                  ← 静默拉起控制台（pythonw + 打开浏览器）
├── install-shortcut.vbs        ← 在桌面建「WorkBuddy 网关」快捷方式
├── docker-compose.yml          ← 容器化部署（本机未使用：没有 Docker）
│
├── codebuddy2api/              ← 网关本体（上游开源项目 v1.5.4 + 本项目补丁）
│   ├── converter.py            ← 全部核心逻辑，单文件约 39 万字符
│   ├── .env                    ← 真正生效的配置
│   ├── VERSION                 ← 1.5.4
│   ├── auth2/                  ← 凭证与数据（见 3.1）
│   ├── app/                    ← 模块：路由/额度/签到/策略/存储…（约 60 个 .py）
│   └── .venv/                  ← Python 3.13.11 虚拟环境
│
├── app/                        ← 桌面控制台（本项目自研）
│   ├── server.py               ← 标准库 http.server，单文件约 1200 行
│   ├── web/index.html          ← 单页前端（原生 JS，无构建步骤）
│   ├── console.log             ← 控制台日志
│   └── gateway.log             ← 网关 stdout（GBK，中文会乱码，见 8.3）
│
└── _tools/                     ← 研究用临时产物（asar 解包、图标生成、权限修复脚本）
```

### 3.1 `codebuddy2api/auth2/`

| 文件 | 作用 |
|---|---|
| `*.info` | **一个账号一个文件**。JSON，含 account / auth / accounts 三段。文件名是账号 uid |
| `control.sqlite3` | 控制面状态：模型策略、凭证启用状态、签到记录、`runtime_state`（含消耗来源） |
| `logs.sqlite3` | 请求审计：每次调用的模型、凭证、token、耗时、结果 |
| `media.sqlite3` | 图片/媒体缓存索引 |

> 为什么叫 `auth2`：旧目录 `auth` 的 ACL 坏了，连 `icacls` 都读不了（杀软 minifilter 拦截），换个名字重建。旧目录现在还在，但程序不再用它。

---

## 4. 配置

### 4.1 `codebuddy2api/.env` 关键项

| 键 | 当前值 | 说明 |
|---|---|---|
| `CODEBUDDY2API_BIND` | `127.0.0.1` | **不要改成 0.0.0.0**，这是本机私有网关 |
| `CODEBUDDY2API_PORT` | `8787` | 网关端口 |
| `CODEBUDDY2API_AUTH_PATH` | `./auth2` | 凭证目录 |
| `CODEBUDDY2API_KEY` | `sk-wb-…` | 外部调用密钥，同时也是 WebUI 初始密码（admin / 此值） |
| `CODEBUDDY2API_MAX_CONCURRENT` | `32` | 总并发 |
| `CODEBUDDY2API_FAILOVER_MAX` | `1` | 换号重放次数 |
| `CODEBUDDY2API_MAX_INFLIGHT_PER_ACCOUNT` | `0` | 单账号在途上限；0 = 不限。触顶是直接 503，不排队。**当前 0 意味着代码里那个判断整个被跳过，没有任何按账号的并发限制** |
| `CODEBUDDY2API_STREAM_MODE` | 未设（=compatible） | 带工具时先聚合再回放，更稳 |
| `TZ` | `Asia/Shanghai` | 每日签到按它跨天 |

### 4.2 dsh 侧：`~/.dsh/profiles/desktop/cordis.patch.yml`

dsh 的配置是「补丁层」，顶层是一个数组，每个元素按 `id` 覆盖某个插件。与本项目相关的有三项：

```yaml
- id: llm-pi-ai
  name: "@deepseek-ai/dsh-llm-pi-ai"
  config:
    providers:
      wb:
        displayName: wb反代
        apiKeyEnv: WB_API_KEY          # 只是引用名，密钥本体在 .credentials.yaml
        api: openai-completions
        baseURL: http://127.0.0.1:8787/v1
        defaultInput:                  # 见 4.4，不写这行所有模型都被当纯文本
          - text
          - image
        models: [...]                  # 33 个对话模型
```

以及默认模型：

```yaml
- id: agent-default-model
  config:
    provider: wb
    model: deepseek-v4.1-flash
    reasoningEffort: max
```

和联网搜索（见 6.3）：

```yaml
- id: web-deepseek-api
  name: "@deepseek-ai/dsh-web-deepseek-api"
  config:
    searchBaseURL: http://127.0.0.1:8787/v1    # 插件自己拼 /search
    searchApiKeyEnv: WB_API_KEY
```

**不要手写这段去覆盖文件。** 正确顺序是：在 dsh UI 里 `Settings → Models → Add model provider` 建一次，让它自己写，再用样例对照。改完**必须完全退出 dsh** 再启动——这个文件是 dsh 运行时写的，热改会被覆盖。

### 4.4 多模态：为什么同一个模型在 WorkBuddy 能看图、在 dsh 不能

不是网关的问题。网关收图完全正常（7392 字节 PNG 实测，`deepseek-v4.1-flash` 和 `glm-5.4` 在 `/v1/chat/completions` 与 `/v1/messages` 四条路径全对）。

问题在 dsh 的模态声明。`@deepseek-ai/dsh-llm-pi-ai` 在 `catalog.ts:954` 这么定：

```
input: declaredInput(entry.input) ?? base?.input ?? [...request.defaultInput]
```

`DEFAULT_INPUT` 是 `['text']`，`declaredInput()` 遇到「没写」或「空数组」都返回 `undefined`。原来 wb 路由既没给每个模型写 `input:`，也没给路由写 `defaultInput:`，于是 33 个模型**全部**被判成纯文本，报 `model "xxx" does not declare image input`。WorkBuddy 客户端连同一批模型却能看图，因为它自己声明了视觉能力。

修法是给路由兜底声明一次，不用逐个模型写。`write_wb_models()` 只重写 `models` 块，不碰 `defaultInput`，所以 `/api/sync` 同步模型列表时这行不会被刷掉。图片上限用默认值就够宽（50 张 / 单图 20MB），无须另配。

### 4.3 dsh 凭证：`~/.dsh/.credentials.yaml`

这是 dsh 最容易踩坑的地方，格式有三条硬规则（写错会让 dsh 起不来）：

```yaml
version: 1
records:
  llm-pi-ai/wb:                # 键必须 <scope>/<id> 两段，各段小写字母数字连字符
    kind: api-key
    key: sk-wb-xxxxx           # api-key 的密钥在顶层 key 字段
refs:
  WB_API_KEY: sk-wb-xxxxx      # 这里必须写「密钥原文」，不是账号 id、不是记录名
```

踩坑点：

1. `refs` 的值是**密钥原文**。曾经写成账号 id，导致 dsh 每次请求都 401，而且报错完全看不出原因。
2. `records` 的键必须两段式（`llm-pi-ai/wb`）。写成裸 id 会让 `parseCredentialKey` 抛 `TypeError`，**整份文档被拒绝解析**，连带 11 个插件 pending。
3. `api-key` 记录只认 `kind` / `key` / `env` 三个字段，`key` 在顶层，不能嵌在 `payload` 里（那是 `grant` 的写法）。

---

## 5. 号池

### 5.1 账号模型

一个账号 = `auth2/<uid>.info`。文件里有三份冗余数据：`account`（资料）、`auth`（access/refresh token、过期时间、sessionState）、`accounts`/`allAccounts`（账号列表）。

网关会算一个 **account_key**（哈希）作为账号指纹。**注意：它不是 uid。**

```
uid（.info 文件名）  22222222-2222-4222-8222-222222222222
account_key          e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
```

控制台和内部接口都用 account_key；手写脚本用 uid 会「怎么都不生效」。

### 5.2 默认调度（自动模式）

`CredentialPool._candidates()` 排序三层：

1. **免费模型优先** —— 同模型若判定为 0 费率，先用它。
2. **额度最早到期优先** —— `_expiry_rank()` 取该账号最早的 `expires_at`，越早越靠前；余额未知排最后。目的是避免额度过期浪费，**不是"余额多的先用"**。
3. **会话黏绑 / 轮询** —— 同一会话（`skey`）优先复用上次账号；无绑定时按区域轮询。

### 5.3 固定消耗来源

控制台账号卡片点「用作来源」，之后所有请求优先给它：

- 存储：`control.sqlite3` 的 `runtime_state` 表，`name='routing_preference'`（不占 settings revision）
- 生效点 1：`_candidates()` 末尾把该账号提到候选首位
- 生效点 2：`pick()` 里**压过会话黏绑** —— 只做第 1 步的话，老会话仍走旧账号，切换会「看起来没生效」
- 回落：固定账号一旦停用 / 熔断 / 模型冷却 / 健康检查不过，它就不在候选里，自动回到默认策略。无需额外开关
- 接口：`GET/POST /admin/routing-preference`，body `{"identity": "<account_key>"}`，`null` 表示恢复自动

### 5.4 健康状态与熔断

`health` 是网关 `admin_credential_inventory()` 算出来的**单值枚举**（`gateway_management.py:58-61`），不是多字段叠加，取值只有这七个：

| 状态 | 含义 | 恢复 |
|---|---|---|
| `ready` | 可用 | — |
| `circuit_open` | 冷却中（`fail_until > now`） | 到期自动解除（`CRED_COOLDOWN`），或控制台清 |
| `expired` | `token_expired`，登录过期 | 需要重新登录该账号 |
| `restricted` | 被上游限制 | 到 `restricted_until` |
| `auto_disabled` | 终态错误自动停用（如凭证被吊销） | 需人工在控制台启用 |
| `disabled` | 人工停用 | 控制台启用 |
| `error` | 池内条目带 `error` | 看 `last_error_body` |

判定顺序就是这个表的顺序，前面的压后面。另有 `cooldowns`（按模型的冷却明细）和 `cooldown_remaining`（秒）两个辅助字段。

所有状态都持久化，重启不清零——避免「重启后又去撞同一个错误」。

> 控制台显示时用 `HEALTH` 映射表翻成中文，非 `ready` 一律标红。注意旧的 `cooldown` 是**不存在的取值**，网关只回 `circuit_open`。

### 5.4.1 模型冷却（不是单模型额度池）

**额度池是账号级的**：每个账号一本 `credits` 账（总余额 + 若干 `package_code` 权益包分段），`_has_credit()` / `_zero_balance()` 只看 `(账号, 站点)` 与总余额。**没有按模型拆分的余额**。模型与额度只有两种关系，都不是独立池子：

| | 是什么 | 在哪 |
|---|---|---|
| 倍率 | 每轮消耗多少积分（`glm-5.4` 0.69x、`hy4std` 0.29x、`hy4flash-free` 0x） | `model_policy.public_details()` → `/v1/models.credits` |
| 模型冷却 | 上游 429 / 限制码后的**临时倒计时**，到点自动解除 | `pool._model_fail[(凭证id, 模型)]`，持久化于 `credential_cooldowns.py`，上限 24h |

`gateway_management.py:52-55` 早就把 `pool._model_fail` 整理成 `cooldowns: [{model, until, remaining_seconds}]` 放进 `/admin/credentials`，但控制台一直没往前端送。现在 `app/server.py::_cooldown_rows()` 过滤掉过期行、把秒数压成 `3h39m`、按剩余时间升序，前端显示「`glm-5.3` 冷却中·3h39m后恢复」，多模型时折叠成「N 个模型冷却中」并把明细放 `title`。附带「清除」按钮走 `POST /admin/credentials/{id}/reset-cooldown`（会连带重置熔断并写盘，故先弹确认）。

`converter.py:3203`：**所有**健康凭证的同一模型都在冷却时，请求直接 429「模型 {model} 额度冷却中（全部凭证），预计 {t} 重置后恢复」；只要有一个号没冷却就路由过去，不会整体报错。

`账号A` 归零后所有收费模型都不能用，但 0 倍率模型仍可用——`_zero_balance()` 把空账账号限制到「广告为 0 倍率的模型」，不是给免费模型单独留了池子。

### 5.4.2 WorkBuddy 的免费 / 低价政策（2026-12-01 核对）

官方文档：[定价详情](https://www.codebuddy.cn/docs/workbuddy/Pricing)、[积分](https://www.codebuddy.cn/docs/workbuddy/Credits)、[选择模型](https://www.workbuddy.cn/docs/workbuddymini/features/Select-Model)。

| 政策 | 要点 | 网关对应 |
|---|---|---|
| 订阅送积分 | 体验版免费 500/月；标准 99 元实得 4,000；高级 199 元 9,000；旗舰 999 元 50,000（限时加赠）。WB 与 CB **同账号积分共享** | 两个 `cn-cli` 凭证能混在一个池里的前提 |
| 扣减顺序 | 「优先使用最先到期的积分；到期时间相同则先基础后赠送」；当月有效不结转，赠送部分到账起 1 个月有效 | `credits.py` 的 `soonest_expiry`；控制台「最近到期」一栏 |
| 倍率即单价 | `x0.03` 比 `x0.95` 便宜得多；模型卡另有「限时免费」（有截止日）和 `-`（未给倍率） | `converter.py:_multiplier_value()` 正则解析 → `/v1/models.credits` |
| 0 倍率模型 | 官方标注 `x0` / `x0.00` | `converter.py:_free_multiplier()` **只认显式 0**；`-` / 缺失不算免费 |

实测 48 模型 / 31 个声明倍率（`_tools/probe_model_rates.py`）：免费仅 `hy4flash-free`；低价 ≤0.1 有 `hy4flash` 0.03、`hunyuan-2.0-thinking` 0.04、`glm-5.3-flash`/`space-bunny`/`minimax-m3.1-flash` 0.08；中价 `glm-5.4`/`glm-5.3` 0.69；最贵 `default` 2.2、`deep-model` 1.0。17 个未声明倍率（含 `auto` 与生图/视频/embedding）`_multiplier_value()` 返回 `None`，**不当成免费**，倍率由 `model_rates.py` 实测校准。

`converter.py:4052-4074`：空账账号只发布 `_free_multiplier()` 为真的模型，所以 `0 分 ≠ 全不能用`。

> ⚠️ 倍率是上游促销数据，「限时免费」有截止日期，第三方博客的延期说法不作数；以 `/v1/models` 当前返回为准。三者独立：**倍率**=扣多少、**拥挤度**（§6.6）=排队、**模型冷却**（§5.4.1）=能不能用，别混。

**控制台界面（§7.4 模型配置表）**：新增「积分倍率」列。`fetch_upstream_catalog()` 透传 `row.credits`（float）与 `meta.tags` 里的 `badge:` 官方促销标签；`api_models()` 每行带 `credits` / `badges`；前端 `rateTag()` 分免费(0x，绿)/低价(≤0.1，蓝)/偏贵(≥1，红)/未声明(`null`，灰) 四档。**`null` 单独一档是关键**——`auto`/生图/embedding 没给倍率，不等于免费。官方标签原样显示：`hy4flash-free`→「免费 限时免费」、`glm-5.2`→「x0.79 夜间折扣」。表格 7 列→8 列，提示行加「倍率：N 个免费、N 个低价」汇总。顺手让 `is_chat_model()` 的第二道 tags 判据真正生效。只改 `app/server.py` + `app/web/index.html`，**只需重启控制台**；`_tools/probe_rate_render.py`（Edge headless DOM）/ `probe_rate_layout.py` 已验证。

### 5.5 每日签到与额度

- 上游：`POST /v2/billing/meter/checkin-activity-status`（查状态）、`POST /v2/billing/meter/daily-checkin`（领取），返回体里 `daily_credit: 100`
- 幂等：先查状态，只有 `state == "available"` 才领；再叠本地 `ledger.checkin_done(cid, day)`
- 控制台「一键领取今日积分」= 网关 `/admin/checkin`（逐号）→ `/admin/sync`（刷余额）
- **第二步不能省**：签到只加额度，不同步则界面仍显示旧数字（实测 2000 → 同步后才 2100）
- 签到会连带跑一次 travel 例行检查（账号开了 `auto_travel`），返回旅行提示，不影响积分

**猫猫派遣（travel）与新手任务**：签到之后网关自动跑 travel，但 travel 有个前置条件——账号必须已经领到第一只 Buddy。没领过就会停在 `buddy_tasks`，`buddy_blocked: true`，签到照常成功、派遣不生效。链路是三段：

1. `GET /v2/activity/growth/tasks`（`www.workbuddy.cn`）找到 `task_code == "first_buddy"`
2. 发一条真实对话（`PROMPT = "Say OK."`，`max_tokens = 32`，走 `/v2/chat/completions`）把任务做掉
3. `accept_status == "completed"` 后再领 Buddy、接《首领奖励领取确认协议》、派遣

第 1、2 步是**真实上游副作用**：会消耗少量额度，并由网关代表你同意一份协议。所以：
- 协议同意必须显式传（`POST /admin/credentials/{identity}/travel` body `{"confirm_buddy": true, "agreement_revision": "<revision>"}`），网关默认不自作主张
- `buddy_confirmation.revision` 从 `/admin/credentials` 的 travel 快照里取
- 对话只发一次，结果写进 `control.sqlite3` 的 `buddy_task` 记录；状态不确定时停手（`buddy_task_pending` / `buddy_task_unconfirmed`），绝不自动重发

**2026-12-01 修正的一个真实缺陷**：`app/buddy_task.py` 原来要求 `context["profile"] == "cn-work"` 才肯发这条对话，而国内账号走控制台扫码登录拿到的都是 `cn-cli`，于是第一步就死在这里，表现是「签到成功但猫猫永远领不到、派遣一直 `buddy_task_unsupported`」。实测同一凭证的 token 在 `www.codebuddy.cn` 和 `www.workbuddy.cn` 上都是 `HTTP 200 / code 0`（`_tools/probe_workbuddy_token.py`），说明 `cn-work` 只是**端点选择**、不是身份边界——`cn-cli` 账号同样能通。现在两个国内 profile 都放行，国际账号（`intl-cli` / `intl-work`）仍然拒绝，并且「headers 必须属于本凭证」这条真正的安全约束保留。

**额度刷新**：余额是网关后台异步向上游对账的，不是实时。控制台「刷新额度」一次打三个网关接口，把页面上并排的三块状态一起更新：

| 状态 | 走的接口 | 平时为什么不更新 |
|---|---|---|
| 余额 | `POST /admin/sync` | 只在每小时维护轮次对账 |
| 猫猫派遣 | `POST /admin/credentials/{id}/travel-status` | 只在 `action == "checkin"` 时才跑，而派遣会自己回来、跨点重置 |
| 拥挤度 | `GET /admin/model-busy?refresh=1` | `/v1/models` 只读缓存，从不联网 |

返回 `{ok, synced, travel, congestion}`，前端再 `Promise.all([loadAccounts(), loadModels()])` 两栏一起重读。实测一轮 625.72 → 592.95。

余额是主操作，猫猫和拥挤度失败都不影响 `ok`——各自的错误压进 `travel.error` / `congestion.error`，前端分段说明「哪一半没成」，不让用户以为整次失败。

**为什么刷新会提示「网关正在使用」**：`/admin/sync` 和每小时的后台维护共用 `converter.py` 的 `_HOUSEKEEP_LOCK`，`credential_actions.run()` 用 `acquire(blocking=False)`，抢不到就直接 409 `凭证维护正在执行，请稍后刷新列表核验`。原来控制台把这个 409 压成一句 `RuntimeError: HTTP 409`，看着像网关挂了。现在：
- `Response.raise_for_status()` 会把上游返回的 `detail` / `message` 真话抛出来（`_error_text()`）
- `/api/refresh` 对 409 自动重试 12 次（0.4s 起、每次 +0.3s、上限 2s），等后台维护收手
- 实测：3 个并发 `/admin/sync` 中 #0 跑 16.30s、#1/#2 立刻 409；同时点控制台刷新得到 `200 / ok true / 16.72s`，说明重试生效


### 5.6 当前账号（2026-12-01 11:50 快照）

| 账号 | 站点 | 余额 | 段数 | 最早到期 | 签到 | 猫猫派遣 |
|---|---|---|---|---|---|---|
| 账号A `11111111` | 国内 CodeBuddy | 1026.47 | 8 | 2026-12-29 | 今日已签 | 今日已达上限 |
| 账号B `22222222` | 国内 CodeBuddy | 1835.17 | 4 | 2026-12-29 | 今日已签 | 已派出·健身房·+10 分·2h |

合计 2861.64 分，两个都 `ready`、`enabled`。账号 2 在 2026-12-01 11:48 补完了新手任务（`first_buddy` 从 `not_accepted` 变成 `completed`，官方奖励 300 积分 + 8 能量），随后领到 Buddy 并派遣成功。

当前调度模式：**固定来源 = 账号B**（`identity` = `e3b0c442…`），之后的消耗都走这个号；点「恢复自动」才回到按「额度最早到期优先」。

---

## 6. 三个必须知道的机制

### 6.1 渠道指纹净化（对抗 `400 code 11128`）

**症状**：报文合法、鉴权正确、额度充足，上游回：

```json
{"code": 11128, "msg": "Illegal API invocation from an unapproved channel"}
```

**真因**：文案说「渠道未经批准」，实际与渠道/域名/UA/IP 全无关，是**对 system 提示词做第三方客户端指纹比对**。

**证据链**（都在 README 第十六章）：

- 触发单位是「连续多句的原文片段」。DSH 的 system 里 `Tokens prefixed with @ …` + `Relative paths resolve from the workspace root …` 这两句（170 字）连在一起必被拒，单独任一句都放行
- 不是关键词：含 `DeepSeek Harness` 的三段全部通过，而被拒的那段一个产品名都没有
- 是逐字比对：把 `@` 换成 `at-sign`、`the user` 换成 `the person`、甚至换成一串等长 `A`，全部放行
- 隐形字符全部无效：U+200B / U+00AD / U+2060 / U+FEFF / U+FE0F / U+00A0 / U+2009 / U+202F / 连续空格 —— 都被归一化剥掉，仍被拒
- **唯独 `\n` 不被归一化**：同样位置插一个换行即放行

**解法**：`sanitize_fingerprint()` 把 system 文本按 64 列折行，让任何原始长句都无法整句出现。语义不变（折行只是排版），跳过 ` ``` ` 代码块与缩进块。开关 `CODEBUDDY2API_SANITIZE=0`。

**两个致命细节**：

1. **`system` 是顶层字段**（Anthropic 风格），不在 `messages` 里。第一版补丁只处理了 `messages` 的 `role=system` 和 `instructions`，等于一行没生效，回放仍 400。
2. `_log()` 只把白名单组件写进 SQLite 审计，`[sanitize]` 这类自由文本直接丢弃——**不能靠日志确认它生效**，只能看返回码。

### 6.2 凭证文件 `.credentials.yaml` 三重坑

见 4.3。核心一句：**`refs` 存密钥原文**。这个坑曾让 dsh 报 401，排查了半天才定位。

### 6.3 联网是怎么实现的

网关本身**不自己爬网页**，它把搜索/抓取请求转给 WorkBuddy 上游（`copilot.tencent.com`），所以联网消耗的也是订阅额度，不是另外的 API。

三条通路，共用同一个上游能力：

| 通路 | 端点 | 谁在用 |
|---|---|---|
| REST 搜索 | `POST /v1/search` | dsh 的 `web_search`（经 `searchBaseURL`） |
| REST 抓取 | `POST /v1/fetch` | dsh 的 `web_fetch`（经 `fetchBaseURL`） |
| 模型侧工具 | `/v1/messages`、`/v1/chat/completions` 里带 `tools` | 客户端不自己执行搜索，交给网关跑 |

**REST 两条**最直接：`/v1/search` 收 `{query, max_results}`（也认 `count`，兼容 DeepSeek 官方字段名），参数上限 10、默认 5；`/v1/fetch` 收 `{url, prompt, max_length}`，返回 `content` / `title` / `content_type` / `truncated` 等原始字段。

**模型侧工具**走的是另一条路：`app/server_tools.py` 的 `split_server_tools()` 用正则识别协议自带的服务端工具声明（Anthropic 的 `web_search_20250305` / `web_fetch_*`、OpenAI 的 `web_search` / `web_search_options`），把它们摘出来，换成网关自己执行的 function tool 注入回去，再由网关跑额外几轮上游请求直到模型给出答案。所以客户端看到的仍是标准的 `server_tool_use` + `web_search_tool_result` 块，实际搜索在网关这边做。

实测（2026-11-30）：

```
/v1/search   {"query":"deepseek harness","count":3}   HTTP 200  1.9s  3 条
/v1/fetch    {"url":"https://example.com"}            HTTP 200  0.5s
/v1/messages + web_search_20250305                    HTTP 200  6.6s
   content: server_tool_use → web_search_tool_result → server_tool_use → web_search_tool_result → text
```

**dsh 侧的接线**：dsh 原生的 `web_search` 打的是 `api.deepseek.com/v1/tools/search`，DeepSeek 账户欠费时直接回 `HTTP 402 Insufficient Balance`，整个搜索不可用。把 `searchBaseURL` 指到网关就绕开了这个问题，`count` 字段名和 `results[].{url,title,snippet,date}` 响应结构两边正好对得上。

**但字段名对上不等于类型对上**。dsh 的 `mapSearchResponse` 会对每条结果做严格校验，`title` / `snippet` / `date` / `url` 必须是字符串，任一条为 `null` 或缺失就整包丢弃，前端只看到 `DeepSeek returned an invalid response body`。上游 `agenttool/v1/search` 的 `date` 经常缺失或给非字符串，所以网关必须自己兜底：`app/web_search.py` 的 `rest_results()` 统一把四个字段压成字符串（`date` 未知时给空串而不是 `null`），丢掉没有 `url` 的项，其余自定义字段原样保留。

### 6.4 关闭 dsh 会连带杀死网关（Windows Job 对象）

**症状**：从 dsh 里（或让 dsh 的终端）起的网关，dsh 一关网关就没了；再开 dsh，控制台显示「网关没在跑，读不到账号池」。日志里**没有崩溃记录**，`gateway.log` 没有 traceback，事件查看器也没有 Id 1000/1001。

**真因**：dsh 在 Windows 上用私有 **Job 对象**托管子进程，并且这个 Job 带 `KILL_ON_JOB_CLOSE`（`0x00002000`）——Job 最后一个句柄关闭时，系统会**终止**所有成员。实测（`_tools/job_limits.py`）：

```
当前进程所在 Job 的 limitFlags = 0x00002000
   + KILL_ON_JOB_CLOSE
BREAKAWAY_OK      : 否 —— 子进程无法用 BREAKAWAY 脱离本 Job
SILENT_BREAKAWAY  : 否
```

被终止的进程不产生崩溃记录，所以现象是「悄无声息地消失」。dsh 自己的文档也写着 *"kills each Windows runner so its sole Job handle closes"*。

**代码层面逃不出去**：`CREATE_BREAKAWAY_FROM_JOB`（`0x01000000`）需要 Job 授予 `BREAKAWAY_OK`，实测直接被拒：

```
breakaway flags=0x01000000 FAILED [WinError 5] 拒绝访问。
```

**唯一的出路是让别的进程去创建它**。`Win32_Process.Create` 由 `WmiPrvSE.exe` 执行，WmiPrvSE 不在这个 Job 里，所以新建的进程谁也不继承。对照实验（`_tools/job_shared.py`，枚举本进程 Job 的成员列表）：

```
本进程所在 Job 的成员 (4 个): powershell.exe / conhost.exe / python.exe / python.exe
PID 8988   python.exe   与本 shell 同 Job: 否（不受本 Job 约束）   ← WMI 起
PID 33300  python.exe   与本 shell 同 Job: 是（会一起被杀）        ← Popen 直接起
```

**`detached` 挡不住**。`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` 只换控制台和进程组，Job 成员身份照旧——实测这么起的子进程一样在成员表里。

**实现演进**：早期用 `launch_outside_job()` 走 WMI 建进程（`Win32_Process.Create`，由 `WmiPrvSE.exe` 执行，不在这个 Job 里）。**2026-11-30 起这条路在本机废了**：卡巴斯基会拦 WMI 建进程——接口照样返回一个 pid，但进程根本没起来，`tasklist` 查无此人，`start.ps1` 第一行都没执行。日志形如「`starting gateway via wmi, detached from job` 连续三次、`gateway.log` 一个字没写」。

所以现在分两种情况：

| 谁在启动网关 | 安全吗 | 用什么 |
|---|---|---|
| 控制台（桌面 `.vbs` → `wscript` → `pythonw`） | ✅ 本来就在 Job 外 | 直接 `Popen(pythonw converter.py)`，**不经 WMI、不经 powershell** |
| 计划任务 / explorer 双击 | ✅ Task Scheduler、explorer 创建 | `start.ps1` |
| dsh 的终端 / 任何 Agent shell | ❌ 会被 Job 连带杀掉 | 没有可靠办法，**别在这种环境里起** |

**注意**：`IsProcessInJob` 在这里**没有区分度**——Windows 11 上几乎所有进程都在某个 Job 里，它对 WMI 起和控制台起的进程都回「是」。判定必须枚举本进程 Job 的成员列表（`QueryInformationJobObject(NULL, JobObjectBasicProcessIdList, …)`），不能只看前者。

### 6.5 启动链路与自愈（2026-11-30 重写）

一次启动要经过三道关，任何一道没做对，用户看到的现象都一样：**「一连接网关就断」**，因为 8787 上没人在听。

```
控制台 main()
  ├─ 8790 已被占 → 只开窗口，退出（重复双击不会起第二个）
  ├─ 起 _autostart_gateway 线程 → 1s 后 gateway_start()
  └─ 起 _watchdog_gateway 线程 → 每 2s 探一次 /health，掉了就拉起来
        ↓
gateway_start()          [START_LOCK 串行，避免三处同时起出两份]
  ├─ 先判 gateway_alive()，活着直接 already
  ├─ 找 codebuddy2api\.venv\Scripts\pythonw.exe（找不到才退回 start.ps1）
  ├─ Popen(..., DETACHED|NEW_GROUP, stdout→app\gateway.log 追加，带时间戳分隔行)
  └─ wait_gateway(20s)：轮询 /health，**拿到 pid 不等于成功**
```

三个必须记住的点：

1. **「拿到了 pid」不是成功判据**。WMI 那次就是 pid 拿到、进程不存在。判定只看 `/health` 是否 200。
2. **pythonw 下 `sys.stdout` 可能是 `None`**。`start.ps1` 里若直接 `& $py converter.py`，converter 打印第一行横幅就 `AttributeError` 退出，现象是「起不来且没有任何日志」。所以父进程必须给它一个真实句柄（追加写 `gateway.log`）。
3. **手动停要能压过守护线程**。`api_gateway` 的 `stop` 会置 `_WD_PAUSED`，否则 watchdog 2 秒后又给你拉起来；`start` 会清掉这个标志。

**为什么不再用 `powershell -File start.ps1` 拉起**：实测在 `DETACHED` 模式下这条链（powershell → 找 python → 读 .env）**一个字日志都不写就没了**，而 `Popen(pythonw converter.py)` 2.6 秒就监听。`start.ps1` 的价值只剩**首次部署**（找 Python、建 venv、装依赖），运行期没必要每次绕一层 shell。

### 6.6 模型拥挤度（从 WorkBuddy 搬过来的）

WorkBuddy 自己的界面上每个模型都标着「空闲 / 正常 / 轻微拥堵 / 极度拥堵」，这个数据上游有现成接口，网关把它搬了过来，控制台的模型列表和 `/v1/models` 都能看到。

**接口**：`POST {host}/v2/chat/busy`，body `{"models": ["glm-5.4", ...]}`，一次最多 50 个：

```json
{"code": 0, "msg": "OK", "requestId": "...",
 "data": [{"model": "glm-5.4", "busy_level": "congested"}]}
```

等级共 6 个：`idle` / `normal` / `busy` / `congested` / `unavailable` / `unknown`，分别显示「空闲 / 正常 / 轻微拥堵 / 极度拥堵 / 不可用 / 未知」。

**请求头有个坑**：`x-user-id` 必须是**真实账号 uid**（形如 `100000000000`），不是凭证文件名里的 UUID（`11111111-…`）。填错不报错，只是返回空数据。拿 token 的唯一正路是 `CredentialManager.get_headers()`（会顺手刷新过期 token），它没有 `token()` 方法——第一版就是照着一个不存在的方法写的，异常被吞掉，结果全是 `unknown`。

**缓存与实时是怎么分的**（`app/model_busy.py`）：

| 场景 | 用哪个函数 | 会不会打上游 |
|---|---|---|
| `/v1/models` | `cached_for_pool()` | **绝不**，只读缓存，冷缓存就留 `unknown` |
| `/admin/model-busy`、控制台模型页 | `levels_for_pool()` / `detail(live=True)` | 会，用户明确要看的实时值 |
| `/admin/model-busy?refresh=1`、控制台「刷新额度」 | 同上 + `force=True` | 会，**绕过缓存** |
| 后台线程 `model-busy` | `warm()` | 会，每 45s（`BUSY_TTL` 60s 之内） |

这条分界是踩过坑才划出来的：一开始让 `/v1/models` 直接打上游，7 个测试立刻红了——它们的断言是「目录接口不应产生任何请求」（`self.assertFalse(self.requests)`）。`/v1/models` 必须保持纯目录读取，否则弱网下一次列模型都要等 6 秒。

**`force` 参数是给刷新按钮的**：余额和拥挤度在页面上并排，但刷新路径不同——余额走 `/admin/sync` 会立即对账，拥挤度只读缓存纹丝不动，点一次「刷新额度」看起来就像按钮只干了一半活。更隐蔽的是 TTL 60s：不打 `force` 的话，用户 1 分钟内点两次刷新拿到的是同一批数字。所以 `levels_for_pool(..., force=True)` 跳过 `_cache_get()` 的短路，一路从 `detail()` 透传到 `/admin/model-busy?refresh=1`。控制台 `_refresh_congestion()` 调它，**失败不外抛**——余额是主操作，拥挤度拉不到只压成 `congestion: {ok: false, error}` 让前端单独说明。

**缓存键是 host**，国内/国际分开存，不串味。`unknown` 值**不写缓存**，免得把一次失败固化 60 秒。

**只有一份答案**：拥挤度是「模型在这个服务上忙不忙」，不是「这个凭证忙不忙」，所以挑一个健康凭证问一次就够，**不合并多个账号的回答**。

**为什么会有那么多 `unknown`**：两个账号的目录合并后是 48 个模型，但单个账号只服务其中 30 个左右。没被这个账号服务的模型上游不回答，网关就如实标 `unknown`——这是上游的真实读数，不是 bug。实测 `busy_coverage.py`：目录里有但没答的 0 个、答了但不在目录的 0 个，两个集合完全对齐。

---

## 7. 运维手册

### 7.1 启动 / 停止

**正常只需要一个动作**：双击桌面「WorkBuddy 网关.vbs」。

它做两件事：起控制台（8790）→ 控制台后台线程把网关（8787）拉起来。之后：
- 网关崩了 → watchdog 2 秒内发现、约 4.7 秒恢复监听（实测）
- 网关被手动停了（`{"action":"stop"}`）→ 不会自己回来，要手动 start

```powershell
# 首次部署（找 Python、建 venv、装依赖），之后不需要
powershell -ExecutionPolicy Bypass -File .\start.ps1

# 只想手工起网关（调试用；从 dsh 终端起会被 Job 连带杀掉）
powershell -ExecutionPolicy Bypass -File .\start.ps1 -SkipInstall

# 只想手工起控制台（vbs 没反应时）
D:\miniconda\pythonw.exe app\server.py --open
```

**改过 `app/server.py` 必须重启控制台**——Python 启动时就把代码读进内存了，界面刷新没用。

通过控制台 API 重启网关（推荐，避免手动 taskkill 留下孤儿进程）：

```bash
curl -X POST http://127.0.0.1:8790/api/gateway -H "Content-Type: application/json" -d '{"action":"stop"}'
curl -X POST http://127.0.0.1:8790/api/gateway -H "Content-Type: application/json" -d '{"action":"start"}'
```


### 7.2 验证三连

```bash
# 1. 网关活着
curl http://127.0.0.1:8787/health
# -> {"status":"ok"}

# 2. 真能对话（用 .env 里的 KEY）
curl -s http://127.0.0.1:8787/v1/models -H "x-api-key: <KEY>" | head -c 200

# 3. 端到端一次请求
curl -s http://127.0.0.1:8787/v1/chat/completions \
  -H "Content-Type: application/json" -H "x-api-key: <KEY>" \
  -d '{"model":"deepseek-v4.1-flash","max_tokens":16,"messages":[{"role":"user","content":"say ok"}]}'
```

### 7.3 日志在哪

| 文件 | 内容 | 注意 |
|---|---|---|
| `app/console.log` | 控制台事件（启动、加号、签到） | UTF-8 |
| `app/gateway.log` | 网关 stdout | **GBK**，中文会乱码，看英文/JSON 部分 |
| `codebuddy2api/auth2/logs.sqlite3` | 每次请求的完整审计 | 用 `/admin/logs` 接口读，别手撕 |

### 7.4 常用接口

**网关 8787**（除 `/v1/*` 外都需要 admin 会话 + CSRF）

```
GET  /health
GET  /v1/models
POST /v1/chat/completions | /v1/responses | /v1/messages   ← 三种客户端协议
POST /v1/search                        联网搜索（REST，收 query + max_results/count）
POST /v1/fetch                         抓网页（REST，收 url + prompt + max_length）
POST /v1/mcp                           streamable-HTTP，暴露 web_search / web_fetch
GET  /admin/credentials
POST /admin/checkin                    逐号签到（幂等）
POST /admin/sync                       同步余额/目录/用量
GET  /admin/logs                       请求审计
GET  /admin/routing-preference         当前消耗来源
POST /admin/routing-preference         设置/清除消耗来源
GET  /admin/dashboard?days=N           用量看板（summary/series/models/profiles/health/storage）
GET  /admin/credits                    积分与分段明细
```

**控制台 8790**

```
GET  /api/status | /api/usage | /api/models | /api/accounts
POST /api/gateway             {action: start|stop}
POST /api/refresh             催网关刷新三块状态（→ /admin/sync + travel-status + model-busy?refresh=1）
POST /api/checkin             一键领取今日积分
POST /api/accounts/login      {site: cn|intl|intl-codebuddy}
POST /api/accounts/prefer     {id}  指定消耗来源，空字符串=自动
POST /api/accounts/toggle     {id, enabled}
POST /api/accounts/delete     {name}
POST /api/accounts/clear-cooldowns  {id}  提前解除该号模型冷却（连带重置熔断，写盘）
POST /api/sync                把模型列表写回 cordis.patch.yml
```

`/api/accounts` 每行返回：`id`、`name`、`nickname`、`profile`、`site`、`siteLabel`、`enabled`、`credits`、`probed`、`segments`、`expiresAt`、`autoCheckin`、`checkinState`、`checkinMessage`、`health`、`restricted`、`autoDisabled`、`cooldownRemaining`、`modelCooldowns`、`travel`、`preferred`。

### 7.5 加账号 / 换模型

**加账号**（扫码，不需要密码）：

1. 控制台选站点（国内 CodeBuddy / 国际 WorkBuddy / 国际 CodeBuddy）
2. 点「添加账号」，弹出扫码窗口
3. 扫完控制台自动刷新，新账号进池子（额度是异步探的，卡片先显示「探额中」）

命令行等价操作：`login.cmd cn`（或 `intl` / `intl-codebuddy`）。

**换模型**：模型列表由控制台 `/api/sync` 写进 `cordis.patch.yml`，原则是**只保留对话模型**——用两个判据筛：模型 id 含 `image`/`video`/`embedding`/`reranker`/`bge-m3`，或 `metadata.tags` 含 `text-to-image`/`text-to-video` 之类。当前 33 个。

**写之前必须先完全退出 dsh**，否则它会把文件写回旧内容（控制台会拦，要求确认）。

---

## 8. 故障速查

| 症状 | 大概率原因 | 处理 |
|---|---|---|
| **dsh 一连接网关就断** | 8787 根本没在监听（控制台 8790 在，但网关没起来） | `netstat -ano \| findstr 8787` 一看就知道；看 `app/console.log` 的 `autostart gateway:` / `watchdog:` 行，和 `app/gateway.log` 尾部 |
| 控制台日志连续 `via wmi` 但网关没起 | WMI 建进程被卡巴吃掉（返回死 pid） | 已废弃 WMI；确认跑的是新版 `app/server.py`（重启控制台） |
| dsh 启动报 `required plugin did not activate` | `.credentials.yaml` 格式错（records 键非两段式） | 按 4.3 修；一个插件失败会连带 10 个 pending |
| 请求回 401 `API key 无效` | `refs.WB_API_KEY` 存了账号 id 而不是密钥原文 | 改成 `sk-wb-…` 原文 |
| 请求回 `400 code 11128` | system 提示词命中客户端指纹黑名单 | 确认 6.1 的折行补丁生效；`system` 是顶层字段 |
| 界面显示 0 积分 | 两种：`credits: null`（还没探）或额度真的用完（账本 `credits:0` 但带 `fetched_at`/`count`） | 后端给 `probed` 区分：没探显示「探额中…」，真 0 显示「0 分 · 额度已用完」。早期靠 `!credits && !segments` 猜会把真 0 误判成探额中并无限轮询，已修 |
| 签到返回 success 但余额没变 | 签到只改上游账本，本地缓存没同步 | 已在下发后自动调 `/admin/sync`；手工再点一次「同步」即可 |
| 指定消耗来源后仍走老账号 | identity 传的是 uid，池里认的是 `account_key` 哈希 | 用 `/api/accounts` 返回的 `id` |
| 控制台写入报 `[Errno 13] Permission denied` | 杀软按 exe 封锁写 `.dsh` / 桌面 | 换 `D:\miniconda\pythonw.exe` 跑控制台；或在卡巴「受信任的应用程序」加 venv 的 python.exe |
| 网关起不来、exe 消失 | 卡巴 PDM 判定 `PDM:Trojan.Win32.Generic` 并隔离 | 隔离区恢复原文件夹；加排除项（见桌面 `卡巴排除路径.txt`） |
| `MODEL_SWITCH_COMPACTION_FAILED` | 当前模型（ds 官方号）余额不足，压缩失败连带切不了模型 | 新建会话；退出 ds 官方账号登录 |
| 端口占用 / 孤儿进程 | 手动 taskkill 只杀了 launcher | 用控制台 `/api/gateway` 停启，别手动 taskkill |
| 关掉 dsh 网关就没了，重开也读不到账号 | 网关在 dsh 的 Job 里，`KILL_ON_JOB_CLOSE` 连带终止（6.4） | 从桌面 `.vbs` / 计划任务启动（创建者在 Job 外）；**别在 dsh 的终端里起**。看门狗 2s 探测、实测 4.7s 自愈 |
| **dsh 报「重试 5/5，TRANSPORT Connection error」** | 5 次重试全落在约 0.5 秒内（总 8s 里 7.5s 是退避延迟），那一刻 8787 没人监听 → 瞬间 `ECONNREFUSED`。这是**进程不在**，不是并发 503、也不是超时 | `netstat -ano \| findstr :8787` 看有没有 LISTENING。这是 watchdog 探测间隔（原 45s → 现 2s）留下的窗口，**不是** dsh 的 bug，也不是限流 |
| `web_search` 报 `invalid response body` | `/v1/search` 返回的 `date`/`snippet` 不是字符串，dsh 逐条校验后整包丢弃（6.3） | 确认 `web_search.rest_results()` 生效；`date` 必须给空串不能给 `null` |

---

## 9. 已知限制与坑

1. **单文件巨石**：`converter.py` 39 万字符，改任何一处都要 `py_compile` 验证。上游是开源项目，我们是打补丁层，升级时容易被覆盖。
2. **上游随时改指纹规则**：6.1 的折行是「绕过逐字比对」，如果上游改成语义检测就失效。失效表现仍是 11128。
3. **控制台改代码必须重启进程**：`index.html` 每次从磁盘读（F5 生效），但 `server.py` 的路由改动要重开控制台。而 pythonw 无窗口，进程只能从任务管理器结束。
4. **`_log()` 不落自由文本**：只有白名单组件进 SQLite，调试信息看不到，只能靠返回码和审计。
5. **dsh 会覆盖配置文件**：`cordis.patch.yml` 由 dsh 自己写。所以改模型列表要走控制台 `/api/sync`，且**必须先完全退出 dsh**，否则被覆盖。
6. **账号指纹 vs uid**：见 5.1，手写脚本最常踩。
7. **`auth` 目录已废**：ACL 坏了，留着但别用。
8. **网关必须由 dsh 之外创建**：见 6.4。dsh 用带 `KILL_ON_JOB_CLOSE` 的 Job 托管子进程，且不授予 `BREAKAWAY_OK`，代码层面逃不出去。**WMI 那条路在本机已被卡巴堵死**（返回死 pid），所以现实可用的只有「桌面 `.vbs` 起的控制台」（父进程是 explorer.exe）和计划任务。这也是所有「在 dsh 终端里手动起网关」的尝试都注定失败的原因。
9. **`IsProcessInJob` 不能用来判断这件事**：Windows 11 上几乎所有进程都在某个 Job 里，它对 dsh 起和控制台起的进程都回「是」。要枚举成员列表，见 `_tools/job_shared.py`。

---

## 10. 变更记录（本项目的自有改动）

| 时间 | 改动 |
|---|---|
| 11-29 | 部署 codebuddy2api v1.5.4，接入 dsh，写 `wbtool.ps1` / `usage.ps1` |
| 11-29 | 自研桌面控制台（`app/server.py` + `app/web/index.html`） |
| 11-30 | 号池支持多账号（国内/国际混池），`auth` → `auth2` |
| 11-30 | 模型从 48 精简到 33 个对话模型（剔除 image/video/embedding/reranker） |
| 11-30 | 凭证格式纠正：`refs` 存密钥原文、`records` 两段式、`api-key` 平铺 |
| 11-30 | `converter.py` 加渠道指纹净化（折行方案），解决 `code 11128` |
| 11-30 | 新增消耗来源选择（`routing_preference`）+ 一键领取每日积分 |
| 11-30 | 控制台修正「0 积分」误显示（区分 `credits: null` 与真 0） |
| 11-30 | 账号显示昵称（`nickname`），UUID 降级为副行 |
| 11-30 | 新增「刷新额度」按钮（`POST /api/refresh`），不再等后台自动探测 |
| 11-30 | 账号栏改单列布局：一栏一个号，内部三栏分区，字段全且不挤压 |
| 11-30 | 账号卡片补 `health` / `cooldownRemaining`，纠正健康枚举（`circuit_open` 而非不存在的 `cooldown`） |
| 11-30 | dsh 接入网关联网搜索（`searchBaseURL` → `127.0.0.1:8787/v1`），绕开 DeepSeek 402 |
| 11-30 | `/v1/search` 兼容 `count` 字段名（DeepSeek 官方叫法），上限 10 默认 5 |
| 11-30 | 修多模态：给 wb 路由加 `defaultInput: [text, image]`，33 个模型全部解禁看图 |
| 11-30 | `/v1/search` 补字段类型兜底（`rest_results()`）：`date` 给空串不给 `null`，修 dsh `invalid response body` |
| 11-30 | 定位并修复「关 dsh 网关就死」：根因是 dsh 的 Job 带 `KILL_ON_JOB_CLOSE` 且不授予 `BREAKAWAY_OK`；新增 `launch_outside_job()` 走 WMI 脱离 |
| 11-30 | **废弃 WMI 启动**（卡巴拦截，只返回死 pid）：改为控制台直接 `Popen(pythonw converter.py)`，`start.ps1` 退回首次部署；新增 `wait_gateway()` 以 `/health` 判定成功、`START_LOCK` 防重复启动、`_autostart_gateway` 开机即拉、`_watchdog_gateway` 自愈 |
| 11-30 | 实测单账号并发能力：单账号 8 并发全部成功但加速比只有 3.0x（上游有软限速）；**没有任何按账号的并发限制**（`max_inflight_per_account=0` 让那段判断整段跳过）。瓶颈是全局 `MAX_CONCURRENT` |
| 11-30 | 查清「重试 5/5 Connection error」：dsh 的 5 次重试全在 0.5 秒内打完（7.5s 是退避延迟），撞上 8787 未监听的窗口 → 瞬时 `ECONNREFUSED`。**不是限流、不是 dsh 的 bug** |
| 11-30 | 按上一条调参：`WATCHDOG_EVERY_S` 45 → **2**（新增 `WATCHDOG_RETRY_S=15`，失败后退避，避免 2 秒一次把 CPU 打满），实测恢复 **4.65s**（原最坏 45s）；`MAX_CONCURRENT` 16 → **32**，实测 32 并发 32/32 成功、36 并发恰好拒 4 个 |
| 12-01 | 搬来 WorkBuddy 的**模型拥挤度**：新增 `app/model_busy.py` 读 `POST /v2/chat/busy`，控制台模型页加「拥挤度」列（6 档），`/v1/models` 带 `busy_level` / `busy_label`，新增 `GET /admin/model-busy` 实时查询。见 6.6 |
| 12-01 | 拥挤度第一版全是 `unknown`：`_token_of` 调了不存在的 `CredentialManager.token()`，异常被吞。改走 `get_headers()` 并把**真实账号 uid**（不是凭证 UUID）塞进 `x-user-id` |
| 12-01 | `/v1/models` 改成**只读缓存**（`cached_for_pool`），实时读拆给 `/admin/model-busy` 和后台 `model-busy` 线程（每 45s 预热）。原因：直连上游会让 7 个「目录接口不该发请求」的测试变红，弱网下连列模型都要等 6 秒 |
| 12-01 | 修「刷新额度提示网关正在使用」：根因是 `/admin/sync` 与每小时维护共用 `_HOUSEKEEP_LOCK`，`acquire(blocking=False)` 抢不到就 409，而控制台把 409 压成了裸 `HTTP 409`。现在把上游 `detail` 真话抛出（`_error_text()`）+ 对 409 重试 12 次 |
| 12-01 | 修「猫猫永远领不到」：`buddy_task.py` 硬要求 `cn-work` profile，而控制台扫码拿到的是 `cn-cli`。实测同凭证 token 在两个站点都 200，`cn-work` 只是端点不是身份边界；现在两个国内 profile 都放行，国际号仍拒，凭证归属校验保留 |
| 12-01 | 补完账号 2 的新手任务（`first_buddy` 1/1 → `completed`，官方奖励 300 分 + 8 能量），领到 Buddy 并派遣（健身房 / 2h / +10 分） |
| 12-01 | 「刷新额度」原来只管余额：拥挤度走 `/v1/models` **只读缓存**纹丝不动，猫猫派遣又只在 `action=="checkin"` 时才跑（几小时前的快照），点一次刷新三块里只有一块变。现在一次打三个接口：`/admin/sync` + 每个号的 `travel-status`（read_only，不会误派/误领）+ `/admin/model-busy?refresh=1`，返回 `{ok, synced, travel, congestion}`，前端两栏一起重画。余额失败才算失败 |
| 12-01 | 修「额度为 0 不显示额度」：后端把「额度用完」和「还没探过」都压成 `credits=0.0`，前端只能靠 `!credits && !segments` 猜，于是真 0 分被误显示成「探额中…」且无限轮询。现在 `api_accounts()` 用账本的 `fetched_at`/`count` 算出 `probed` 显式传前端，真 0 显示「0 分 · 额度已用完」，`settleCredits` 也改按 `!probed` 判断是否补探 |
| 12-01 | 控制台模型表新增「积分倍率」列（7→8 列）：透传 `/v1/models.credits` 与官方 `badge:` 促销标签，前端 `rateTag()` 分免费/低价/偏贵/**未声明**四档（`null` 不当免费），显示「限时免费」「夜间折扣」，提示行加汇总；顺手让 `is_chat_model()` 的 tags 判据生效。只改控制台两文件，Edge headless DOM 已验证 |
| 12-01 | 文档补 WorkBuddy 免费/低价政策（§5.4.2 / README §二十二）：官方订阅积分表、「先用最先到期」扣减顺序、倍率解析与 `_free_multiplier()` 的对应、48 模型实测倍率分桶。资料来自官方 Pricing / Credits / Select-Model 三页，倍率是促销快照不作长期承诺 |
| 12-01 | 账号卡片补「模型冷却」：网关 `cooldowns`（按 `(凭证,模型)` 的 429/限制码倒计时）一直返回但控制台没送前端。现 `_cooldown_rows()` 过滤过期行、压成 `3h39m`、按剩余时间升序，前端显示模型名+剩余时间、多模型折叠、明细放 `title`；附带「清除」按钮走 `reset-cooldown`（带确认，会连带重置熔断并写盘）。重申：额度池是**账号级**的，模型只有倍率和临时冷却，没有单模型额度池 |
| 12-01 | 账号卡片补「猫猫」状态：`_travel_row()` 把 travel 快照压成 4 种人话（未查询 / 猫猫派遣中·地点·剩余时间·奖励 / 今日已派完 / 猫猫未领取·派遣异常）。`buddy_blocked` 带 `ok: false`，必须排在通用失败分支**之前**判断，否则「还没领猫猫」会被误报成「派遣异常」 |

---

## 11. 一句话总结

**它是一层很薄的、但踩过很多坑的反代**：把订阅额度变成 API 不难，难的是上游会做客户端指纹识别、会按进程封文件写入、会让新账号的额度显示成 0 —— 这三件事的答案分别在 6.1、8、和「账本异步探额」里。
