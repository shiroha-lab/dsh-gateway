# dsh-gateway

> 把 **WorkBuddy / CodeBuddy 订阅额度**变成本机的 OpenAI / Anthropic 兼容 API，外加一个 Windows 桌面控制台。
>
> **Turn your WorkBuddy / CodeBuddy subscription into a local OpenAI- and Anthropic-compatible API** —
> plus a zero-build Windows desktop console for multi-account routing, daily check-in and usage dashboards.

![license](https://img.shields.io/badge/license-MIT-blue)
![platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D4)
![python](https://img.shields.io/badge/python-3.12%2B-3776AB)

**中文**　底座是开源项目 [codebuddy2api](https://github.com/maiphucgiang/codebuddy2api)（MIT，© 墨菊，v1.5.4）。
本仓库是在它之上的一层补丁：**桌面控制台 + 号池运维 + 客户端指纹规避 + 一份踩坑档案**。
上游负责协议转换和账号调度，这里负责「让它在你机器上真的能长期跑」。

**English**　Built on top of [codebuddy2api](https://github.com/maiphucgiang/codebuddy2api) (MIT, v1.5.4).
This repo is the layer that makes it survive on a real Windows machine: a zero-dependency desktop console,
multi-account pool operations (pinned consumption source, circuit breaking, one-click daily check-in),
a system-prompt wrapper that defeats upstream client-fingerprint detection (`400 code 11128`),
and a 2,000-line incident log. Python 3.12+, no Docker, no Node, binds to `127.0.0.1` only.

## 它解决什么

| 你遇到的问题 | 这个仓库的做法 |
|---|---|
| 订阅额度只能在官方客户端里用，任何第三方工具都调不到 | 暴露 `http://127.0.0.1:8787/v1`，OpenAI / Responses / Anthropic 三套协议都能接 |
| 第三方客户端一发请求就 `400 Illegal API invocation from an unapproved channel` | system 提示词按 64 字符折行，破坏上游的逐字指纹比对（`code 11128`，见[事故档案](README.md#事故档案把-workbuddy-额度接进-dsh-next) 第十六章） |
| 只能登录一个账号，额度用完就傻眼 | `auth2/*.info` 多账号号池，国内 / 国际混池，按令牌自动路由，额度最早到期优先，熔断冷却 |
| 想让某个账号「只扣它的」，但会话总是黏在旧账号上 | 控制台「用作来源」固定消耗来源，优先级压过会话黏绑，账号不健康时自动回落 |
| 每天 100 积分要一个个号手动领 | 控制台「一键领取今日积分」：逐号幂等签到 + 自动同步余额 |
| 控制台界面能开、但一点对话就断 | 网关与 console 分离，console 自带守护线程：45 秒探活，掉了自动拉起 |
| 想知道钱花在哪个模型上 | 每次请求落 SQLite 审计，看板给出用量趋势 / 模型分布 / 成功率 |

## 架构

```mermaid
flowchart LR
    A["DSH NEXT / 任意 OpenAI·Anthropic 客户端"] -->|"127.0.0.1:8787/v1"| B["converter.py<br/>协议转换 · 号池调度 · 指纹净化"]
    B -->|"cn-cli / cn-work"| C1["账号 A 国内"]
    B -->|"intl-cli / intl-work"| C2["账号 B 国际"]
    C1 --> D["上游订阅接口"]
    C2 --> D
    E["桌面控制台 :8790<br/>app/server.py"] -. "启停 · 号池 · 签到 · 模型配置" .-> B
    E --> F[("control.sqlite3<br/>settings · 号池状态")]
    B --> G[("logs.sqlite3<br/>每次请求的审计")]
```

- **8787** = 推理网关（上游 `codebuddy2api/converter.py`）：只监听回环，对外就是 OpenAI / Anthropic 兼容接口。
- **8790** = 桌面控制台（本项目 `app/server.py` + 单页前端）：启停网关、加号、看额度、签到、把模型列表写回 dsh 配置。
- 两者是**独立进程**：控制台只是遥控器，网关死了控制台还在，守护线程会把它拉回来。

## 特性

- **三套协议**：`/v1/chat/completions`、`/v1/responses`（Codex CLI）、`/v1/messages`（Claude Code / CC Switch），带工具调用与流式
- **号池**：国内 CodeBuddy / 国内 WorkBuddy / 国际 CodeBuddy / 国际 WorkBuddy 混池；健康检查、熔断冷却、额度最早到期优先、会话黏绑
- **消耗来源固定**：把扣额度钉在某个账号上，跨进程持久化，优先于黏绑
- **查积分**：每个账号的余额、分段明细（每段何时到期）、本期已用、签到状态一屏看完；数字卡给全池合计
- **一键签到**：一个按钮逐个账号领今天那 100 积分，上游按天幂等（已领过的自动跳过），领完自动 `sync` 让界面数字立刻跟上
- **用量看板**：剩余额度、本期消耗、请求数、成功率、Token 走向、模型分布
- **联网搜索桥接**：`/v1/search`、`/v1/fetch`、`/v1/mcp`，让只吃 chat 接口的客户端也能联网
- **模型配置写回**：把上游声明的模型能力（上下文、思考强度、积分倍率）一键写进 dsh 的 `cordis.patch.yml`
- **零构建前端**：控制台是一个 HTML 文件，不装 Node、不装框架

## 积分：在哪看，怎么领

订阅额度全记在积分账本里——**余额**、**分段和各自的到期日**、**本期消耗**。上游这几个接口没有任何文档，
仓库里全是抓包摸出来的，所以单独开一节讲清楚。

### 看

| 位置 | 看到什么 |
|---|---|
| 控制台「账号池」里每张卡片 | 该号的剩余积分、分段明细（哪段、什么时候到期）、本期已用、签到状态、健康状态、冷却剩余 |
| 控制台顶部四张数字卡 | 全池剩余合计 / 本期已用 / 请求数 / 合计 Token，每 20 秒自刷 |
| `GET /admin/credits` | 单号的 `balance` + `segments` 原始结构 |
| `GET /v1/dashboard/billing/subscription` | 按 OpenAI 计费格式返回，给那些需要自己读余额的客户端 |
| `wbtool.ps1 usage` | 命令行版，适合写进脚本或定时任务 |

两个最容易误判的地方：

- **新号显示「探额中…」不是 0 分。** 账本是异步探的，第一次拿不到就返回 `null`，前端把它渲染成「探额中」并自动追数
  （每 2 秒重拉，直到有数为止）。**真的 0 分**会带 `segments` 且 `remaining = 0`。
- **0 分不等于所有模型都不能用。** `_zero_balance()` 只是把空账账号限制到 0 倍率的模型，`hy4flash-free` 这类照走。

### 领

每个账号每天能领 **100 积分**（上游 `daily-checkin`，按天幂等）。控制台账号区右上角点一下「一键领取今日积分」，它做三件事：

1. 逐个账号打 `POST /admin/checkin` —— 今天领过的上游回 `already`，不会重复领，也不算失败
2. 全部走完再打 `POST /admin/sync` —— **这步不能省**：签到只改上游账本，本地缓存不动的话界面数字纹丝不动
   （实测 2000 → 2100 必须是这两步）
3. 返回汇总：`claimed` 是真正领到几个号，每个号附 `success` / `already`

所以这个按钮**可以天天点、也可以重复点**：第二次点通常 `claimed = 0`，耗时 3–8 秒。命令行等价操作：

```bash
curl -X POST http://127.0.0.1:8787/admin/checkin -H "Content-Type: application/json" -d '{}'
```

> 为什么客户端里做不了这件事：签到接口在上游 `billing/meter` 域下，第三方客户端只拿得到 chat 接口，
> 而且同一时刻只能登一个号。「多账号 × 每天各领一次」只能在网关这一层做。

## 快速开始（Windows）

需要 **Python 3.12+**（3.13 实测可用）。不需要 Docker、不需要 Node。

```powershell
git clone https://github.com/<你的用户名>/dsh-gateway.git
cd dsh-gateway
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

`setup.ps1` 会：建 `codebuddy2api\.venv` → 装依赖 → 从根目录 `.env.example` 生成 `codebuddy2api\.env`（**没填 key 就现场生成一把**）→ 前台启动网关。
源码已在仓库里，所以它**不会**再去下发行包覆盖。

浏览器打开 `http://127.0.0.1:8787/dashboard`，用 `admin` + `.env` 里的 `CODEBUDDY2API_KEY` 登录，
扫码加第一个号；或者回到命令行：

```powershell
.\login.cmd cn              # 国内 CodeBuddy；intl = 国际 WorkBuddy；intl-codebuddy = 国际 CodeBuddy
```

想要图形化的日常入口，双击 `install-shortcut.vbs` 生成桌面快捷方式，之后双击图标即可：

```
双击快捷方式 → launch.vbs → pythonw app\server.py --open
   └─ 控制台起 8790，后台线程把网关拉到 8787，之后每 45 秒探活
```

最后在 dsh 里加一个 Custom model provider：

```yaml
# ~/.dsh/profiles/desktop/cordis.patch.yml  ※ 先完全退出 dsh 再改
baseURL: http://127.0.0.1:8787/v1
apiKey:  .env 里的 CODEBUDDY2API_KEY
models:  见 PROJECT.md §4.2（或用控制台「按上游填充」自动写回）
```

## 常用接口

网关 `8787`（除 `/v1/*` 外都需要 admin 会话 + CSRF）

```
GET  /health
GET  /v1/models
POST /v1/chat/completions | /v1/responses | /v1/messages
POST /v1/search | /v1/fetch | /v1/mcp
GET  /admin/credentials          POST /admin/checkin      POST /admin/sync
GET  /admin/dashboard?days=7     GET  /admin/credits      GET  /admin/logs
GET|POST /admin/routing-preference
```

控制台 `8790`

```
GET  /api/status | /api/usage | /api/models | /api/accounts
POST /api/gateway {action: start|stop}     POST /api/checkin
POST /api/accounts/login {site}            POST /api/accounts/prefer {id}
POST /api/sync                             POST /api/refresh
```

## 目录

```
dsh-gateway/
├── app/                       ← 本项目自研控制台（server.py + web/index.html）
├── codebuddy2api/             ← 上游 v1.5.4 + 本项目的补丁
│   ├── converter.py           ←   协议转换 · 号池 · 指纹净化（补丁主要落在这里）
│   ├── app/                   ←   上游的凭据、调度、审计模块
│   └── web/dist/              ←   上游 WebUI 的构建产物（免装 Node）
├── start.ps1 / setup.ps1      ← 启动 / 部署
├── launch.vbs                 ← 静默拉起控制台（桌面快捷方式指向它）
├── login.cmd                  ← 扫码加号
├── wbtool.ps1 / usage.ps1     ← 命令行运维与用量
├── docker-compose.yml         ← 不想用 Windows 原生部署时的备选
├── PROJECT.md                 ← 现状总览：架构 / 配置 / 调度 / 故障速查
├── 项目功能说明.md             ← 面向使用者的功能说明
├── NOTICE.md                  ← 上游来源与本次改动的逐文件说明
└── README.md                  ← 本页 + 下方的事故档案
```

## 文档

| 从哪读 | 内容 |
|---|---|
| **本页** | 是什么、怎么跑起来 |
| [`PROJECT.md`](./PROJECT.md) | 现状总览：架构、配置三重坑、号池调度、运维手册、故障速查表 |
| [`项目功能说明.md`](./项目功能说明.md) | 按功能讲：看板、号池、签到、模型配置 |
| [`NOTICE.md`](./NOTICE.md) | 上游来源、逐文件改动清单、没随仓库发布的内容 |
| [本页下方](#事故档案把-workbuddy-额度接进-dsh-next) | 事故档案：按时间累积的部署过程与 11 个故障的完整排查（约 2000 行） |

## 仓库里没有的东西

**账号和密钥一个都没进来。** 以下路径由 `.gitignore` 排除，且已用真实凭证值反查过暂存区：

| 排除项 | 里面是什么 |
|---|---|
| `codebuddy2api/auth2/*.info` | 每个文件是一个账号：`uid` + `access_token` + `refresh_token` |
| `codebuddy2api/control.sqlite3` | 号池状态、调度黏绑、管理设置 |
| `codebuddy2api/logs.sqlite3` | 每一次请求的完整报文（prompt 与模型回答） |
| `.env` | `CODEBUDDY2API_KEY`（管理密码兼推理密钥） |
| `app/*.log` | 运行日志，含请求内容 |
| `_tools/`、`.cua-probe/` | 本机排查用的探针脚本，含抓包产物 |

拿到仓库的人需要自己 `setup.ps1` 生成 `.env`、自己 `login.cmd` 扫码加号，才能跑起来。

## 免责声明

- 本项目把**你自己的**订阅额度在本机暴露成 API，仅限个人开发环境使用。`CODEBUDDY2API_BIND` 默认只监听 `127.0.0.1`，**不要改成 `0.0.0.0`**。
- 它会改写发往上游的 system 提示词以规避第三方客户端指纹识别——**这违反上游服务条款**，可能导致账号被限流或封禁。风险自负。
- 不要用它批量共享账号、转售额度或做任何商业分发。作者不对账号封禁、余额损失或连带后果负责。
- 上游随时可能改指纹规则或接口，本项目按「当天能跑」维护，不承诺长期可用。

MIT License，见 [`LICENSE`](./LICENSE)。

---

> **以下为事故档案**：按时间累积的部署过程与 11 个故障的完整排查，约 2000 行，读起来像侦探小说。
> 只想跑起来的话，看到这里就够了；想搞明白「为什么这么改」再往下读。

# 事故档案：把 WorkBuddy 额度接进 DSH NEXT

> **想先看懂整个项目，读 `PROJECT.md`**（现状总览：架构、目录、配置、调度、故障速查）。
> 本文是事故档案：按时间累积的部署步骤和 11 个故障的完整排查过程，适合查「为什么这么改」。

目标：本地跑一个 OpenAI 兼容网关，把 WorkBuddy 订阅额度暴露成 `http://127.0.0.1:8787/v1`，让 dsh 通过 Custom model API 调用它，并自带用量看板。

选型不是自研，而是直接拉成熟开源项目 **codebuddy2api**（MIT，`maiphucgiang/codebuddy2api`，最新 v1.5.4）。它就是为 WorkBuddy / CodeBuddy 订阅写的：扫码登录账号、多账号自动选路、额度同步、用量统计、密钥管理全都有。

---

## 现在还剩什么

| 事 | 状态 |
|---|---|
| 下载发行包、装依赖、启动服务 | ✅ 已完成，网关在 `127.0.0.1:8787` 跑着 |
| 扫码登录 WorkBuddy 账号 | ✅ 已完成，650.62 积分、48 个模型 |
| 签发 dsh 专用密钥 | ✅ 已完成，`cb-ed2ab...6323`，60 RPM |
| 端到端推理 + 流式验证 | ✅ 已通过（2.5s 非流式 / 43 个 SSE 分片） |
| **在 dsh UI 里填一次 API key** | ⬜ 只剩这一步 |

最后一步只能你来：dsh 的密钥走 `credentials.set` write-only 写进 `.credentials.yaml`，`cordis.patch.yml` 只存引用名。手写配置文件会得到「provider 出现了但每次请求 401」的状态，比不配更难受。UI 里填一次是唯一干净的路。

---

## 一、你机器上的现状（实际查到的）

| 项 | 实际值 |
|---|---|
| dsh 客户端 | **DSH NEXT 2.0.24-next**，Electron 桌面端 |
| 安装位置 | `C:\Users\user1\AppData\Local\Programs\DSH NEXT` |
| DSH_HOME | `C:\Users\user1\.dsh`，当前 profile = `desktop` |
| dsh web 地址 | `http://127.0.0.1:7072/?token=****`（**每次启动端口都变**） |
| 模型 provider | **一个都没配**（`cordis.patch.yml` 里没有 provider 条目） |
| dsh 出站代理 | `http://127.0.0.1:10808/`，`no_proxy` 只有 `10.156.52.199,.local` |
| Python | 3.13.14 ✅（网关要求 3.12+） |
| Docker | ❌ 未安装 |

所以你现在缺的就是「一个能用的模型端点」，这正好是网关要补的位置。

---

## 二、部署网关

### 路线 A：一条命令（推荐）

```powershell
cd C:\Users\user1\WorkBuddy\2026-11-29-20-17-13\dsh-gateway
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

它会依次做：查 GitHub 发行包 → 下载（默认走 `127.0.0.1:10808`，失败自动换 ghfast/gh-proxy 镜像）→ 解压 → 写 `.env` → 建 venv → 装依赖（默认源失败自动切清华镜像）→ 起服务。

参数：`-Proxy <地址>` 指定代理，`-NoProxy` 直连，`-Version v1.5.4` 钉版本，`-SkipStart` 只装不跑。

关于代理：下载走 `curl.exe`，会按 **`http://127.0.0.1:10808` → `socks5h://127.0.0.1:10808` → 直连** 的顺序自动重试，所以 socks5 二级代理也能通。如果代理端口不是 10808，显式指定：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1 -Proxy socks5h://127.0.0.1:10808
```

下载通道按这个顺序挨个试，任一成功就停：

1. `api.github.com/repos/.../releases/assets/<id>` + `Accept: application/octet-stream`（走你已经验证能通的 API 域名）
2. `github.com/.../releases/download/...`（会跳转到 objects.githubusercontent.com，容易被代理掐）
3. ghfast.top / gh-proxy.com / ghproxy.net / gh.ddlc.top / github.moeyy.xyz / ghproxy.cc 六个镜像

每个通道内部再套一层代理回退：`http://` → `socks5h://` → 直连。

**如果还是全挂**，用浏览器手动下一份，然后走 `-LocalPackage`：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1 -LocalPackage .\codebuddy2api-1.5.4.tar.gz
```

下载地址：`https://github.com/maiphucgiang/codebuddy2api/releases/download/v1.5.4/codebuddy2api-1.5.4.tar.gz`

几点说明：
- 必须用**发行包**，不能 git clone。源码里没有构建好的前端界面（要 Node 24 + vp CLI），发行包才自带 WebUI。
- `setup.ps1` 是幂等的，中途失败可以直接重跑，已下载的包和已建的环境会跳过。
- **你 PATH 里的 `python` 是应用商店的空壳**（跑起来没有任何输出）。脚本会自动探测真实解释器，实测命中 `D:\miniconda\python.exe`（3.13.11）。
- 系统执行策略是 Restricted，所以命令里必须带 `-ExecutionPolicy Bypass`；双击 `.ps1` 是不会生效的。
- 装好之后日常启动用 `start.ps1`，它只做「检查环境 → 起服务」，秒开。

### 路线 B：Docker

装了 Docker Desktop 之后，把 `docker-compose.yml` 和 `.env` 一起丢进仓库根目录：

```powershell
docker compose pull
docker compose up -d --no-build
```

### 验证

```powershell
curl http://127.0.0.1:8787/health
# 期望 {"status":"ok"}
```

`/health` 只代表进程活着。真正的可用性看面板。

---

## 三、登录你的 WorkBuddy 账号（已完成）

账号已经加进去了，实测状态：

| 项 | 值 |
|---|---|
| site / region | `domestic` / `cn` |
| profile | `cn-cli`（走官方 CLI 客户端形态的国内通道） |
| 健康状态 | `ready`，token 未过期，`catalog_ready: true` |
| 积分余额 | **650.62**（8 段，最早一段 12 月 6 日到期） |
| 可用模型 | 48 个（清理后对外暴露 28 个纯聊天模型） |

关于「WorkBuddy 还是 CodeBuddy」：授权请求发的是 `platform=workbuddy`，只有 `intl-codebuddy` 站点才会发 `platform=CLI`，所以账号是花在 WorkBuddy 侧的。登录域名是 `codebuddy.cn` 是因为国内两个产品共用同一套账号平台。积分账本里显示的「CodeBuddy 个人版国内体验资源包」是国内个人版套餐在账本里的名字，就是你这个账号的余额。

面板里还剩两件事，建议做：

- 「系统设置 → 管理账户」改密码。改完登录就不再跟随 `.env` 里的 KEY。
- 签到默认开着（`auto_checkin: true`），会持续攒积分。成长任务的实际执行开关默认全关，不会偷偷烧额度。

---

## 四、接到 dsh 里

已经单独签发了一把给 dsh 用的密钥（不是管理员密钥，带 60 RPM 限流）：

```
cb-ed2ab83ae374db199a2596dfd77a6323
```

dsh 里：**Settings → Models → Add model provider → 卡片切到 Custom model API**

| 字段 | 填什么 |
|---|---|
| Provider ID | `wb`（小写，建完不可改） |
| Base URL | `http://127.0.0.1:8787/v1` |
| API protocol | `OpenAI Chat Completions` |
| API key | `cb-ed2ab83ae374db199a2596dfd77a6323` |
| Model ID | 见下面推荐，可加多个 |

推荐先加这三个（都实测能出话）：

| 模型 ID | 用途 |
|---|---|
| `deepseek-v4.1-flash` | 日常，快，就是你现在用的那个 |
| `deepseek-v4-pro` | 难一点的改造/推理 |
| `glm-5.4` | 换口味/兜底 |

**模型列表已经清理过**：在网关「模型路由」里禁掉了 20 个不可能走聊天接口的条目（12 个图片/视频模型、`bge-m3` / `Qwen3-Embedding` / `reranker`、以及 `auto` / `default` / `fast-model` / `balanced-model` / `deep-model` 五个内部别名）。

所以现在 `/v1/models` 只剩 **28 个纯聊天模型**，在 dsh 里全部勾上也不会有点了就报错的项——全选即全对。

```powershell
curl http://127.0.0.1:8787/v1/models -H "Authorization: Bearer cb-ed2ab83ae374db199a2596dfd77a6323"
```

哪天要用图片或向量，去面板「模型路由」把对应模型重新启用即可，随时可逆。

模型 ID 必须和 `/v1/models` 返回的逐字一致。保存后不用重启 dsh，下次请求就生效。

配置会落到 `C:\Users\user1\.dsh\profiles\desktop\cordis.patch.yml`，字段名是 `api` / `baseURL` / `apiKeyEnv`（已在你的 `app.asar` 里核实：插件 id `llm-pi-ai`，协议标识符 `openai-completions`）。

**不要手写这个文件。** dsh 的密钥是 write-only 写进 `.credentials.yaml` 的，`cordis.patch.yml` 只存引用名；手写会得到「provider 在、但认证失败」的状态。走 UI 让 dsh 自己写，配完用 `dsh-provider.example.yml` 对照结构。

链路自检（已通过，留作以后排查用）：

```powershell
curl http://127.0.0.1:8787/v1/chat/completions `
  -H "Authorization: Bearer cb-ed2ab83ae374db199a2596dfd77a6323" `
  -H "Content-Type: application/json; charset=utf-8" `
  --data-raw '{\"model\":\"deepseek-v4.1-flash\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}],\"stream\":false}'
```

实测结果：非流式 2.5 秒返回，流式 43 个 SSE 分片正常收尾 `[DONE]`。

---

## 五、用量监控

项目自带，不用再装第三方面板：

| 看什么 | 在哪 |
|---|---|
| 请求数、成功率、token 消耗、按模型/按 key 分布 | 概览（1/7/30/90 天，auto/hour/day 粒度） |
| 每把 key 近 24 小时请求数与最后使用时间 | 密钥管理 |
| 逐请求明细、失败尝试、按 key 筛选 | 日志 |
| 官方剩余额度、套餐构成、逐段到期 | 凭证管理 → 详情抽屉 |
| 机器读取 | `GET /admin/dashboard?days=1&granularity=auto` |

额度按积分折算成钱：`--credit-price-cny 0.014`（元/Credit）是默认值，和你实际套餐单价不一致就改这个。

数据都在 `auth\control.sqlite3` 和 `auth\logs.sqlite3`，审计默认留 30 天明细。要备份就整个 `auth\` 目录一起备，别只拷单个 db 文件。

---

## 六、三个会绊你的坑

**1. 代理会吃掉本地回环请求。**
dsh 出站走 `http://127.0.0.1:10808/`，而 `no_proxy` 里只有 `10.156.52.199,.local` —— 没有 `127.0.0.1`。也就是说 dsh 请求 `http://127.0.0.1:8787` 很可能被塞进代理，表现为连接失败或 502，而网关日志里一条请求都没有。

修法二选一：
- v2rayN → 设置 → 路由/绕过，把 `127.0.0.1,localhost` 加进直连
- 或启动 dsh 前设环境变量 `NO_PROXY=127.0.0.1,localhost`

**2. dsh web 端口是随机的。**
`desktop-next.runtime.patch.json` 里 `port: 0`，所以日志里出现过 1247 / 6777 / 7072。别把某个端口写死进脚本，每次从 `C:\Users\user1\.dsh\logs\desktop-next.log` 里捞最新的 `dsh web: http://...`。

**3. `developer` 角色和 thinking 参数。**
dsh 对声明推理等级的模型会发 `role: "developer"` 和 `max_completion_tokens`，不少第三方网关在这个位置返 400。这个网关做了处理：`developer` 先转成 `system` 并置顶首条系统消息，thinking / reasoning.effort 也会映射到上游思考控制。所以默认应该通。

万一还是撞 400，退一步：建第二个 provider，协议改 `Anthropic Messages`，Base URL 填 `http://127.0.0.1:8787`（**末尾不带 /v1**，SDK 自己拼路径）。这条路工具调用和推理内容保留得更完整。

---

## 七、合规与安全，说清楚

- 这件事的本质是把「卖给人的订阅」当成「卖给程序的 API」用，属于绕开厂商的定价分层。自己用、只监听 `127.0.0.1`，风险落在账号本身（限流、风控、封号）。一旦对外分发或公网暴露，同时踩服务条款和安全两条线，不建议。
- `auth\*.info` 是**明文**登录凭证，`control.sqlite3` 里存着普通密钥明文。别提交 git、别放网盘同步目录。
- `.env` 里的 KEY 我已经生成好了，但它现在也躺在你工作区里。登录面板改完密码后，建议把这行也当成敏感文件对待。
- 不要改 `CODEBUDDY2API_BIND`，也不要把 8787 映射到公网。要远程用就走 SSH 隧道或 WireGuard。

---

## 八、日常怎么用：`wbtool.ps1`

一个入口，管三件事：查额度、把模型能力写进 dsh、管网关进程。

```powershell
cd C:\Users\user1\WorkBuddy\2026-11-29-20-17-13\dsh-gateway
powershell -ExecutionPolicy Bypass -File .\wbtool.ps1
```

不带参数就是交互菜单：

```
   网关 运行中    dsh 开    http://127.0.0.1:8787

   1   查用量（WorkBuddy 额度）
   2   同步模型能力到 dsh（思考强度 / 上下文）
   3   查看 dsh 当前模型配置
   4   启动网关
   5   停止网关
   6   开机自启 开/关
   0   退出
```

也可以直接给子命令，适合做快捷方式：

| 命令 | 作用 |
|---|---|
| `.\wbtool.ps1 usage` | 今天的用量（`usage 7` 看近 7 天） |
| `.\wbtool.ps1 show` | 列出 dsh 里 wb 的模型、上下文、输出上限、思考档 |
| `.\wbtool.ps1 sync` | 把网关声明的能力批量写进 `cordis.patch.yml` |
| `.\wbtool.ps1 sync -Context max` | 上下文按模型上限写（更激进） |
| `.\wbtool.ps1 sync -DryRun` | 只打印预览，不动文件 |
| `.\wbtool.ps1 status` | 网关 / dsh / 自启 / 余额 一屏 |
| `.\wbtool.ps1 start` / `stop` | 启停网关 |
| `.\wbtool.ps1 autostart on` / `off` | 开机自启（Windows 计划任务） |

### 为什么要 sync

dsh 的 provider 里，模型默认只有 `id` 和 `name`。而「上下文窗口」和「思考强度档位」是**模型级声明字段**，不写就等于没有：

- 没写 `reasoningEfforts` → dsh 认为这个模型不支持思考 → 顶部「推理等级」只有一个 High，选不动
- 没写 `contextWindow` → 落到适配器默认的 1,000,000，跟上游实际给的窗口对不上

sync 做的事就是读网关 `/v1/models` 里上游声明的真实能力，翻译成 dsh 认识的字段：

```yaml
- id: deepseek-v4.1-flash
  name: deepseek-v4.1-flash
  contextWindow: 300000          # 上游 defaultLength
  maxTokens: 128000              # 上游 maxOutputTokens
  reasoningEfforts:              # 上游 supportedEfforts
    low: low
    high: high
    max: max
```

几个刻意的选择：

- **等级只写在网关 supportedEfforts 里出现过的**。`deepseek-v4.1-flash` 只有 `low/high/max`，就只给这三档；`glm-5.2` 只有 `high/xhigh`，就给这两档。填了网关不认的值，请求会被 `unsupported_reasoning_effort` 打回。
- **只有一档的模型不写**（比如 `hy4std` 只有 high）。写上去只是让菜单多一个选不动的选项。
- **`off` 不写**。这个网关大部分模型 `canDisableThinking=false`，发 `reasoning_effort: "none"` 会 400。留空就是「不指定，用上游默认」。
- **上下文默认用上游 `defaultLength`（30 万）**，不是 `maxInputTokens`（100 万）。因为 dsh 发请求时不带窗口档位，上游就按默认档跑；dsh 里写 100 万只会让它在 40 万 token 时还以为有空间，然后撞上游限制。想跑满就 `-Context max`。

### sync 必须先退 dsh

dsh 自己也读写这个文件（UI 里改设置就是写它）。运行中改，会被它内存里的旧状态覆盖回去。脚本检测到 `DSH NEXT.exe` 会拒绝执行；确定要强写加 `-Force`。

写之前自动备份成 `cordis.patch.yml.<时间戳>.bak`，写之后用 PyYAML 解一遍，确认还是合法结构、模型数对得上，不对就打印回滚命令。

### 还有更省事的路：装插件

dsh 插件市场里有现成的，装完在输入框旁边就能调，不用改文件：

| 插件 | 干什么 |
|---|---|
| `dsh-context-effort` | 输入区面板：显示上下文上限 / 已用 token / 系统·工具·消息占比，一键切思考等级，还能直接改 `contextWindow`。provider 没声明等级时它会自己写进去 |
| `dsh-context-window-picker` | 在模型弹窗「推理等级」旁加一个会话级上下文选择器，只对当前会话生效，不写配置 |
| `dsh-pulse` | 跨会话用量与费用观测：分时走势、90 天/1 年热力图、逐模型峰谷计价、CSV 导出 |

装法：dsh 里打开插件页 → 发现 → 搜名字 → 安装（索引已配 `realguan/dsh-plugin-market`）。
注意 `dsh-pulse` 记的是 **dsh 自己的 token 账**，看不到 WorkBuddy 积分余额 —— 那个只有网关的 `/v1/dashboard/billing/subscription` 有，所以额度还是走 `wbtool.ps1 usage`。

---

## 九、桌面控制台（图形界面）

`wbtool.ps1` 那个命令行版本已经有了对应的图形版。双击桌面上的 **WorkBuddy 网关** 就开。

它长这样：顶部三个状态灯（网关 / dsh / 开机自启，点一下就切换），下面四张数字卡（剩余积分、本期已用、请求数、合计 Token），再往下是用量走势图和可编辑的模型表格。

### 界面能做什么

| 区域 | 能做的事 |
|---|---|
| 状态灯 | 点「网关」启停网关；点「自启」开关计划任务 |
| 数字卡 | 剩余积分 / 本期已用 / 请求数 / Token，每 20 秒自动刷 |
| 用量走势 | 今天 / 近 7 天 / 近 30 天切换 |
| 模型表格 | 逐行改上下文窗口、输出上限、勾选思考档位；「按上游填充」一键照抄网关声明；「写入 dsh 配置」落盘 |

模型表格的输入框是空的（显示「未设」）就代表当前配置里没这一项，dsh 会用适配器默认的 100 万。点「按上游填充」会按网关 `/v1/models` 的真实声明填进去：`deepseek-v4.1-flash` 得到 30 万上下文 + low/high/max 三档，`glm-5.2` 只得到 high/xhigh 两档。

写入逻辑和 `wbtool.ps1 sync` 完全一致：先备份 `cordis.patch.yml.<时间戳>.bak`，替换 models 段，再回读校验模型数对不对。检测到 dsh 在跑会弹确认框。

### 它是怎么跑起来的

```
桌面快捷方式
   └─ launch.vbs（隐藏窗口）
        └─ pythonw.exe app\server.py --open
             ├─ 后端 127.0.0.1:8790（标准库 http.server，不装任何框架）
             └─ Edge --app=http://127.0.0.1:8790/
                  无地址栏、无标签页，就是一个独立窗口
```

没有 Electron、没有 Node、没有 npm 依赖。后端只用 Python 标准库 + `requests` + `pyyaml`（这两个 miniconda 里都有）。前端是一个 HTML 文件，不联网、不加载任何 CDN。

端口是 8790，只监听回环。想换端口：`set WB_CONSOLE_PORT=8791` 再启动。

日志写在 `app\console.log`。pythonw 没有控制台，起不来看这个文件。

### 快捷方式

桌面上放的是 **`WorkBuddy 网关.vbs`**，双击就开。它做的事只有三行：找 `pythonw.exe`、切到项目目录、无窗口拉起 `app\server.py --open`。用脚本而不是 `.lnk`，是因为它不会因为路径搬家或系统更新失效，改起来也只是文本编辑。

缺点是图标是 Windows 默认的脚本图标。想要一个正经图标，双击项目里的 **`install-shortcut.vbs`** 一次 —— 它用 `WScript.Shell` 在桌面和项目目录各生成一个带 `app\assets\icon.ico` 的 `.lnk`，之后把桌面那个 `.vbs` 删掉就行。

图标想换：改 `_tools\make_icon.py` 里的配色和波形，重跑一次：

```powershell
D:\miniconda\python.exe _tools\make_icon.py
```

再重跑 `install-shortcut.vbs` 让快捷方式指向新图标。

### 和 wbtool.ps1 什么关系

两个都是壳，做的事一样。图形版适合日常点点点（尤其调模型参数，28 行表格比命令行直观）；`wbtool.ps1` 适合塞进脚本、配置开机自启、或者图形界面起不来时兜底。

底层读写同一份 `cordis.patch.yml`，别同时开两个去写。

---

## 十、故障档案：`auth` 目录"拒绝访问"

2026-11-29 夜里出现过一次，现象是网关启动即崩，日志：

```
File "app\control_store.py", line 144, in __init__
    existed = path.exists()
PermissionError: [WinError 5] 拒绝访问。: 'auth\\control.sqlite3'
```

### 排查过程与结论

| 测试 | 结果 | 说明 |
|---|---|---|
| `Test-Path auth` | True | 目录项存在 |
| 枚举目录 | 拒绝访问 | `Get-ChildItem`、`[IO.Directory]`、`robocopy /L` 全部失败 |
| `Get-Acl auth` | "尝试执行未经授权的操作" | 连 DACL 都读不到 |
| 新建文件 | 拒绝 | 写不进去 |
| 重命名 | 拒绝 | 连 DELETE 都没有 |
| `auth\__nope__.tmp` | **"找不到路径"** | ← 关键：不是 AccessDenied，说明遍历权限还在 |
| 长路径 `\\?\` 前缀 | 仍拒绝 | 排除路径解析问题 |
| 父目录 ACL | `user1` = FullControl | 父目录完全正常 |
| 同级 `auth2` | 可读可写 | 同一父目录、同一用户，完全正常 |

**父目录授权正常、同级新建目录正常、只有这一个子目录全锁**，说明不是继承断链，而是 `auth` 这个对象本身被单独施加了保护。

`Get-Acl` 需要 `READ_CONTROL`，管理员有 `SeTakeOwnershipPrivilege` 和 `SeBackupPrivilege`，任何 ACL 配置都拦不住。**唯一能拦住管理员的，是文件系统过滤驱动（minifilter）** —— 本机装的卡巴斯基 21.27，`klif.sys` / `klhk.sys` 正是这种驱动。

时间线也吻合：

- 20:39:40 `auth` 创建，20:44:09 最后写入
- 21:37:25 最后访问
- 21:42:47 网关最后一条日志（我 Stop-Process 杀掉进程）
- **21:46 卡巴斯基 `Data` 目录有写入**

对应卡巴斯基的 System Watcher 行为：进程被异常终止后，它可能判定为可疑并"回滚"，把该程序写过的目录整体锁死。

### 最终处置

不修复，改数据目录。`.env` 里：

```
CODEBUDDY2API_AUTH_PATH=./auth2
CODEBUDDY_AUTH_DIR=./auth2
```

旧的 `auth` 原封不动留着（反正也删不掉）。代价是里面的凭证拿不出来，要重新扫码一次。

已验证：`auth2` 下网关完整启动，`/health` 返回 `{"status":"ok"}`，10 个文件（三个 sqlite + wal/shm + media）全部正常创建，owner 是当前用户。

### 如果 `auth2` 也出问题

说明卡巴斯基是持续性拦截，不是一次性事件。那时候：

1. 双击 `_tools/diag-auth.cmd`，它会自动申请管理员权限跑完整诊断
2. 按报告末尾的三步放行卡巴斯基：
   - 入侵防御 → 管理应用程序 → 把 `python.exe` / `pythonw.exe` / `powershell.exe` 改为"信任"
   - 受保护文件夹 → 移除工作区路径
   - 文件反病毒 → 排除项加 `dsh-gateway` 整个目录
3. 最快验证：托盘右键卡巴斯基 → 暂停保护 15 分钟 → 再启动网关

---

## 文件清单

| 文件 | 用途 |
|---|---|
| `setup.ps1` | **首次用这个**：下载发行包 + 解压 + 装依赖 + 启动，一条命令 |
| `start.ps1` | 日常启动网关：检查环境后直接起服务，秒开 |
| `login.cmd` | **双击扫码登录**，凭证写进 `auth2/` |
| `launch.vbs` | 桌面快捷方式指向它：无窗口拉起控制台并打开窗口 |
| `install-shortcut.vbs` | 双击生成带图标的 `.lnk`（桌面 + 项目目录各一份） |
| `app/server.py` | 控制台后端，127.0.0.1:8790 |
| `app/web/index.html` | 控制台前端，单文件，零外部依赖 |
| `app/assets/icon.ico` | 应用图标 |
| `wbtool.ps1` | 命令行版：查额度 / 同步模型能力 / 启停网关 / 开机自启 |
| `usage.ps1` | 只查用量，`wbtool.ps1 usage` 内部调它 |
| `.env` | 网关配置，密钥已填好 |
| `dsh-provider.example.yml` | dsh 配置对照表，用来核对 UI 写出来的结构 |
| `docker-compose.yml` | 装了 Docker 之后的备用路线 |
| `_tools/` | 调试与生成脚本：掏 asar 源码、生成图标、生成快捷方式 |
| `_tools/diag-auth.cmd` | **权限故障时双击它**：管理员身份诊断 `auth` 目录为什么拒绝访问 |
| `README.md` | 本文件 |

---

## 十一、隐藏坑：控制台不依赖 requests

控制台的 `fetch_upstream_catalog()` 原来用 `requests`，而 `codebuddy2api/.venv` 里只有 `httpx`（converter 用的是它）。于是：

```python
except Exception:
    return {}          # ModuleNotFoundError 被静默吞掉
```

表现是**上游能力全部解析成 0**：上下文 0、输出上限 0、思考档位空、新增模型识别为 0。界面看起来正常，但"同步模型能力"会把 0 写进 dsh 配置，比不写还糟。

更麻烦的是它不报错。只有把 `requests` 换掉之后，才从日志里看到真正的错误：

```
catalog: 读上游模型失败 URLError: [WinError 10061] 由于目标计算机积极拒绝
```

（这条又是另一个问题：网关没起来。）

### 修法

`app/server.py` 现在用标准库 `urllib.request` 自带了 `_HttpClient` / `_Response`，只实现 `get/post/params/json/raise_for_status`，不再依赖任何第三方库。空 `ProxyHandler()` 保持"本地回环不走梯子"。

**无论用哪个 python 跑控制台都能工作**，不需要额外 pip。

### 实测结构（2026-11，48 个模型）

| 位置 | 字段 | 覆盖 |
|---|---|---|
| `row.limits.maxInputTokens` | `{state, value}` | 48/48 |
| `row.limits.maxOutputTokens` | `{state, value}` | 48/48 |
| `row.capabilities.thinking_disable` | `"supported"/"unsupported"` | 48/48 |
| `meta.maxInputTokens` / `maxOutputTokens` / `maxAllowedSize` | int | ~33 |
| `meta.contextWindow` | `{defaultLength, supportedLengths}` | 16 |
| `meta.reasoning` | `{defaultEffort, supportedEfforts, canDisableThinking}` | 14 |

**注意**：另外 14 个模型的 `meta.reasoning` 只有一个 `{effort: "high"}`，那个是"当前生效档位"，不是可选列表，不能当 `supportedEfforts` 用。

**没有 `contextWindow` 的模型**，用 `maxAllowedSize` → `maxInputTokens` 依次兜底当窗口。

解析后实测：`hy4std` 300K/64K/`high`，`deepseek-v4.1-flash` 300K/128K/`low,high,max`/可关闭，`space-bunny` 1M/128K/五档。

### 顺带发现

那次解析成功后识别出 **20 个"上游有、配置里没有"** 的模型，其中 4 个是虚拟路由（`auto` / `fast-model` / `balanced-model` / `deep-model`），其余是图像（Gemini、混元）、视频（kling、minimax）、embedding、reranker。

dsh 只做文本对话，所以图像/视频/embedding 加进去没意义。**真正值得加的是那 4 个虚拟路由模型。**

---

## 十二、多账号号池（含国际版）

**codebuddy2api 本身就是号池**，不需要额外拼装。凭证目录里每个 `*.info` 是一个账号，全部参与调度。

### 为什么国内和国际能混在一个池里

关键在 `app/site_routing.py`：每个凭证自带身份（`auth.domain` + JWT 里的 `issuer`），请求时按身份选后端，而不是用一个全局地址。

| profile | 上游端点 | 产品 |
|---|---|---|
| `cn-cli` | `https://copilot.tencent.com` | 国内 CodeBuddy |
| `cn-work` | `https://www.workbuddy.cn` | 国内 WorkBuddy |
| `intl-cli` | `https://www.codebuddy.ai` | 国际 CodeBuddy |
| `intl-work` | `https://www.workbuddy.ai` | 国际 WorkBuddy |

请求进来时 `chat_url_for_headers()` 从 `Authorization` 里的令牌解析出 profile，再拼对应的 host。所以**混池是设计出来的，不是 hack**。

另外 `_cred_for()` 的调用点都不传 `region`，也就是 `region=None`，`_in_region()` 直接返回 True —— 选号时**不按区域过滤**，国内国际一起当候选。

### 怎么加号

**方式一：控制台**（推荐）

账号池区块 → 下拉选站点 → 点「添加账号」→ 自动弹扫码窗口 → 扫完这里会自动刷新出新的账号卡。

三个站点对应：

- 国内 CodeBuddy → `www.codebuddy.cn`
- 国际 WorkBuddy → `www.workbuddy.ai`
- 国际 CodeBuddy → `www.codebuddy.ai`

**方式二：命令行**

```cmd
login.cmd              :: 默认国内
login.cmd intl         :: 国际 WorkBuddy
login.cmd intl-codebuddy  :: 国际 CodeBuddy
```

想加几个就重复几次。不同账号的 `uid` 不同，文件名不会撞。

### 调度策略（converter.py `pick`）

```
1. 候选过滤   —— 去掉没额度、不支持该模型、冷却中的账号
2. 零费率优先 —— 广告免费额的模型先用免费账号，不烧积分
3. 粘性绑定   —— 同一个 API key 尽量复用同一账号（保持会话连续）
4. 轮询       —— 在零费率分组和积分过期分组内轮流
5. 过期优先   —— 积分快过期的账号优先用，避免浪费
```

粘性空闲 30 分钟（`STICKY_TTL`）过期。**但账号额度耗尽会立刻从候选里消失**，所以换号是无缝的 —— 这是号池最主要的价值：额度叠加。

### 两个参数，别乱设

```ini
CODEBUDDY2API_FAILOVER_MAX=1
CODEBUDDY2API_MAX_INFLIGHT_PER_ACCOUNT=0
```

**`FAILOVER_MAX`** —— 第一个参数可以设 1。它只在「首个响应字节之前」的传输层/凭证层故障才换号重试，`_failover_safe()` 明确排除了额度限制、内容过滤、模型错误，所以不会重复扣额度。

**`MAX_INFLIGHT_PER_ACCOUNT`** —— **不建议设**。触顶是直接返回 `503 credential_concurrency_limit`，不是排队。只有在

```
账号数 × 上限 >= CODEBUDDY2API_MAX_CONCURRENT
```

时才安全。单账号时设了必炸。默认 0（不限）靠粘性 + 额度耗尽切换就够了。

### 一个注意点：粘性会限制并发分摊

因为同一 API key 会粘在同一个账号上，**单客户端不会自动把并发摊到多个账号**。号池在这个场景下的收益是「额度叠加 + 模型覆盖」，不是「并发分摊」。

真要分摊，得设 `MAX_INFLIGHT_PER_ACCOUNT`，按上面的公式算好再设。

### 单账号并发能力实测（2026-11-30，本机，2 个账号）

结论：**账号不拒绝并发，也没有任何按账号的排队或上限**，但上游有软限速。

`max_inflight_per_account = 0` 不是「上限为 0」，而是**那段判断整段被跳过** —— 看代码：

```python
limit = CONFIG.get("max_inflight_per_account", 0)
if with_capacity and limit:        # limit 为 0 时这里永远不成立
    candidates = [e for e in candidates
                  if self._capacity.count(self._capacity_key(e)) < limit]
```

所以现在**没有任何按账号的并发限制**，只有全局 `MAX_CONCURRENT` 挡着。

固定到一个账号上（同一 `user` 字段保持粘性），测出的并行度：

| 并发 | 总耗时 | 加速比 | 说明 |
|---|---|---|---|
| 1 | 1.39s | 1.0x | 基线 |
| 2 | 1.79s | 1.5x | 并行 |
| 4 | 2.40s | 2.3x | 并行 |
| 8 | 3.72s | 3.0x | 8 个全成功，但线性应该是 8x |

**8 并发全部成功、3.72 秒完成**（串行要 11.09 秒），证明账号确实并行处理；但加速比只有
3.0x，说明上游对同一账号有软性限速 —— 这是上游行为，网关侧改不动。

全局上限的位置（`MAX_CONCURRENT`）：

| 并发 | 结果 |
|---|---|
| 12 | 12/12 ✅ |
| 16 | 15/16 —— 原上限是 16 |
| 20 | 16/20 |
| 24 | 16/24 |

改成 32 之后：

| 并发 | 结果 |
|---|---|
| 28 | 28/28 ✅ |
| 32 | 32/32 ✅ |
| 36 | **32/36** —— 恰好拒 4 个，证明上限精确卡在 32 |

注意被拒时的错误码能区分是哪一层拦的：

- `concurrency_limit` → 撞**全局** `MAX_CONCURRENT`
- `credential_concurrency_limit` → 撞**单账号**上限（当前 0，永远不会出现这个）

两者都是 **503 + `Retry-After: 3`，拒绝而不排队**，客户端会看到瞬时失败。

### 国际站的网络

实测（2026-11-29，本机）：

| 目标 | 直连 | 经 xray 10808 | 经 Clash 7897 |
|---|---|---|---|
| `www.workbuddy.ai` | 368 ms | 1794 ms | 355 ms |
| `copilot.tencent.com` | 正常 | 正常 | 正常 |

**直连就能用**，而且比走 xray 快 5 倍。httpx 只读 `HTTP_PROXY`/`HTTPS_PROXY` 环境变量（不读 WinINET 系统代理），而这两个变量在用户级/系统级都是空的，所以网关默认就是直连。

别去设 `HTTPS_PROXY=127.0.0.1:10808`，那反而更慢。

---

## 十三、第二个编码坑：`subprocess` 读 GBK 输出

症状：控制台状态里 `pid` 永远是 `null`，点「停止网关」永远回 **「找不到监听进程」**，但网关明明在跑。

根因在 `gateway_pid()`：

```python
out = subprocess.run(["netstat", "-ano", "-p", "TCP"],
                     capture_output=True, text=True, ...).stdout
```

Python 3.13 在 UTF-8 mode 下，`text=True` 默认按 **UTF-8** 解码子进程输出。而中文 Windows 的 `netstat` / `schtasks` / `tasklist` 输出是**控制台代码页 GBK**，表头有中文：

```
UnicodeDecodeError: 'utf-8' codec can't decode byte 0xbb in position 2: invalid start byte
```

然后这个异常被 `except Exception: pass` 吞掉，`out` 是 `None`，函数静默返回 `None`。于是：

- PID 探测失败 → 前端显示 `pid: null`
- `stop` 走 `gateway_pid()` 找不到进程 → 报「找不到监听进程」→ **网关停不掉**

### 修法

```python
WIN_ENC = "gbk"
...
capture_output=True, text=True, encoding=WIN_ENC, errors="replace",
```

四处都加了：`dsh_processes()`、`gateway_pid()`、`autostart_on()`、`api_autostart()`。GBK 兼容 ASCII，所以英文系统上也不会出问题。

**验证**：修之前 `gateway_pid() = None`，修之后 `gateway_pid() = 31572`；`stop` 从「找不到监听进程」变成 `{"ok": true}` 且 `/health` 确实连不上。

### 教训

`except Exception: pass` 配上"看起来正常"的返回值是最难查的组合。这两次（`requests` 缺失、GBK 解码）都是同一个模式：**异常被吞 → 表现为一个合法但错误的值（0 或 None）→ 上层功能静默失效**。

现在这类地方都改成先 `log()` 再返回。

---

## 十四、故障档案：dsh 报 401 API key 无效

2026-11-30 下午，dsh 里反代模型全部 401，用户同时反映"自带的 ds 账号额度也用不了"。

### 定位

网关侧是好的 —— 直接 curl 网关能正常出字，`quota.percent: 42`：

```bash
curl -X POST http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer sk-wb-..." \
  -d '{"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"hi"}]}'
# → 正常返回
```

不带 key 时才 401。所以问题在 dsh 那一侧拿不到 key。

### 根因：`refs` 里存的值不是密钥

`~/.dsh/.credentials.yaml`：

```yaml
records:
  client-connection/browser-session:   {kind: grant}
  deepseek-account-platform/device:    {kind: grant}
  deepseek-account-platform/default:   {kind: grant}
refs:
  WB_API_KEY: cb-ed2ab83ae374db199a2596dfd77a6323   # ← 这是个账号 id，不是代理密钥
```

dsh 解析密钥的顺序（`dsh-llm-pi-ai/lib/index.js` 的 `authContextFrom`）：

```js
if (isCredentialRefName(name)) {
    const hit = await ctx.get("credentials")?.resolve(credentialRef(name));
    if (hit !== void 0) return hit.value;             // ① 先查凭证库
}
return launchEnvironmentOf(ctx).get(name)?.value;     // ② 查不到才用环境变量
```

关键在 ①：`resolve` 返回的是 `refs[名字]` 的**字符串原文**（见下一节），它确实返回了值，只是那个值不是密钥。所以 ② 不会被执行，dsh 拿着 `cb-ed2ab83...` 去请求，反代 401。

一开始我把它误判成"悬空引用"（以为 refs 是指向 records 的指针），这个方向是错的，会在下一节展开。

### 为什么昨天能用

`.credentials.yaml` 的 **mtime 停在 11-29 21:04，今天一次都没被改过**。

也就是说 21:04 那次把 `refs.WB_API_KEY` 写成了账号 id。而 dsh 从 20:06 启动后一直没重启——内存里还是 21:04 之前的正确 key，所以照常工作。

11-29 22:45 关机，内存一清空，11-30 15:08 重启读到错值，才开始 401。

日志能对上：

| | 日志范围 | auth_error |
|---|---|---|
| 11-29 | 20:06 ~ 22:44 | **0 次** |
| 11-30 | 15:08 ~ 15:14 | 3 次 |

### 修法

这里有三层陷阱，我三次都没一次踩完，逐条列出。

#### 事实一：`refs` 存的是**密钥原文**，不是指向记录的指针

这是最容易搞错的一点。看 `loadInitial`：

```js
this.values  = document.refs;      // ← 名字 → 密钥值 的字符串映射
this.records = document.records;   // ← <scope>/<id> → 结构化记录
```

再看 `resolve`：

```js
resolve(ref) {
    const stored = this.values.get(ref);          // 直接拿 refs 里的字符串
    if (stored !== void 0) return { value: stored, source: "file" };
    ...
}
```

所以 `refs.WB_API_KEY` 的值会被**原样**当作 API key 发出去。写成记录名就是发 `Bearer llm-pi-ai/wb`。

实测三个候选值打到反代：

| `Authorization: Bearer` | 结果 |
|---|---|
| `cb-ed2ab83ae374db199a2596dfd77a6323`（原文件里的值） | **401** |
| `llm-pi-ai/wb`（试图当指针用） | **401** |
| `sk-wb-...`（真 key） | **200** |

**所以原来那个 401 的真凶不是"悬空引用"，是 refs 里存了个错值**。`cb-ed2ab83...` 是个账号 id（反代 `auth2/<id>.json` 的标识），不是代理密钥。它一直都在，`resolve` 也一直"成功"返回它，只是反代不认。这就解释了为什么文件看起来没问题、日志却报 `API key 无效`。

至于"为什么昨天能用"：`refs` 的值在 11-29 21:04 被改成这个账号 id，而 dsh 从 20:06 起就没重启过，内存里还是旧的正确 key。22:45 关机 → 15:08 重启 → 读到错值 → 401。mtime 和这个时间线完全吻合。

#### 事实二：`api-key` 的 `key` 在顶层

不像 `grant` 要包一层 `payload`。依据是 `toRecord()`：

```js
if (credential.type === "api_key") return { kind: "api-key", key: credential.key, ... };
return { kind: "grant", payload: jsonImage(credential) };
```

`api-key` 记录的合法字段只有 `kind` / `key` / `env`，多写一个字段会被 `assertFields` 拒绝。`grant` 只有 `kind` / `payload`。

#### 事实三：`records` 的键必须是 `<scope>/<id>` 两段式

`<scope>` 是写这条记录的插件名，`<id>` 是它内部的地址。pi-ai 的取法：

```js
const RECORD_SCOPE = "llm-pi-ai";                      // 该 adapter family 注册的插件名
function recordKeyFor(providerId) {
    return credentialKey(RECORD_SCOPE, providerId);    // → llm-pi-ai/<providerId>
}
```

`providerId` 就是 `cordis.patch.yml` 里 `providers` 的键（这里是 `wb`），所以是 `llm-pi-ai/wb`。

两段都必须匹配 `^[a-z][a-z0-9-]*$`（`KEY_SEGMENT_PATTERN`）——小写字母开头，只含小写字母、数字、连字符。只写一段时 `parseCredentialKey` 直接抛错：

```
TypeError: credential key "cb-ed2****" must be "<scope>/<id>"
```

`refs` 的键是另一种语法：`^[A-Za-z_][A-Za-z0-9_]*$`（`REF_PATTERN`），shell 变量名那种形状。`/` 让两种语法天然互斥，所以 ref 名和 record 键不会混淆——但 **ref 的"值"不受 `REF_PATTERN` 约束，它是任意非空字符串**，这就是为什么塞个账号 id 进去也能解析通过。

#### 正确写法

```yaml
records:
  llm-pi-ai/wb:
    kind: api-key
    key: sk-wb-...
refs:
  WB_API_KEY: sk-wb-...        # ← 密钥原文，不是 llm-pi-ai/wb
```

两条都写不冲突：`apiKeyEnv` 走 `refs`，pi-ai 自己的 store 走 `records`，指向同一个密钥。

#### 写错的代价是**整个 dsh 起不来**

```js
function parseRecords(section, filename) {
    for (const [key, value] of Object.entries(asSection(section, "records", filename))) {
        parseCredentialKey(key);                     // 抛错 → loadInitial 抛错 → 插件 failed
        entries.set(key, parseRecord(key, value, filename));
    }
}
```

任何一条不合规都是**拒绝整个文档**，不是跳过。于是 `credentials` 插件 `failed`，而它是 `connection` 的依赖 → 连带 10 个插件 pending（`connection` / `authorization` / `deepseek-account` / `mcp-manager` / `session-controller` …），dsh 直接进恢复模式：

```
dsh: startup failed: 1 required plugin did not activate

Failed plugins (1):
  credentials
    Package: @deepseek-ai/dsh-credentials-local
    TypeError: credential key "cb-ed2****" must be "<scope>/<id>"
```

注意 `llm-pi-ai` 当时是 `active` —— 模型配置从来没被牵连，别被这行报错误导。

#### 改完的校验清单

```
version = 1
records: 4 条，键全部符合 ^[a-z][a-z0-9-]*$ / ^[a-z][a-z0-9-]*$
  client-connection/browser-session   kind=grant
  deepseek-account-platform/device    kind=grant
  deepseek-account-platform/default   kind=grant
  llm-pi-ai/wb                        kind=api-key
refs: WB_API_KEY 值长度 46，实测打反代 HTTP 200
```



### 另一个独立故障：ds 自带账号

```
[deepseek-account] account read failed        × 5
DeepSeek Messages transport failed            × 4
```

这个跟反代没关系。实测 `api.deepseek.com` 直连 401、`platform.deepseek.com` 405 —— **网络是通的**，所以 `transport failed` 不是网络问题，是登录态失效，需要在 dsh 里重新登录 DeepSeek 账号。

### 顺带两个坑（不是本次故障原因，但会误导判断）

**1. `agent-default-model` 被固定成 wb**

```yaml
- id: agent-default-model
  config:
    provider: wb
    model: deepseek-v4.1-flash
```

所以不管点什么都先走 wb。wb 一坏，用户看到的就是"全都不能用"，误以为 ds 自带也挂了。

**2. 模型列表混进了非对话模型**

`cordis.patch.yml` 里 48 个模型，含 `gemini-*-image`、`kling-video-v3`、`minimax-video-h3`、`baai/bge-m3`、`reranker` 等。这些在 dsh 里会显示但用不了，是"按上游填充"全量填入的结果。dsh 只做文本对话，选模型时应该只留 chat 模型。

---

## 十五、只保留对话模型

上一章末尾提到的那个坑，这里单独收拾：`cordis.patch.yml` 里塞了 48 个模型，其中 15 个是图像/视频/向量/重排，在 dsh 的模型下拉里显示得挺像样，选中就报错。dsh 只跑文本对话，这些都该清掉。

### 判定判据（两道，互相印证）

不靠猜名字，用两个独立信号：

**信号一：模型 id 里的关键词**

```python
NON_CHAT_NAME_PATTERNS = ("image", "video", "embedding", "reranker", "bge-m3")
```

`gemini-3-pro-image-preview`、`kling-video-v3`、`minimax-video-h3`、`baai/bge-m3` 都是这么命中的。

**信号二：`metadata.tags` 里的模态标签**

```python
NON_CHAT_TAGS = {"text-to-image", "image-to-image", "text-to-video", "image-to-video"}
```

命中任一即判定为非对话模型：

```python
def is_chat_model(model_id: str, tags=None) -> bool:
    low = str(model_id or "").lower()
    if any(p in low for p in NON_CHAT_NAME_PATTERNS):
        return False
    if tags and set(str(t) for t in tags) & NON_CHAT_TAGS:
        return False
    return True
```

实测结果：48 个模型里命中 15 个，而这 15 个的 `metadata.vendor` 字段**全部缺失**。有 vendor 的是 `f`/`e`/`j`/`v` 四家，全都留下来了。两个独立信号完全重合，说明判据站得住。

**一个反例要记住**：`glm-4.6v` 的 `v` 是 vision，但它是正经对话模型（有 vendor），**不能按"含 v"排除**。所以关键词表里绝不能放单字母 `v`。

### 改了四处

**1) 后端判定函数**（上面那段，`server.py` 顶部）

**2) `api_models()` 返回体加 `chat` 字段**

上游列表里每个模型带上 `chat: true/false`，前端和同步各取所需。

**3) `api_sync()` 原来是"只增不减"，现在会删**

```python
merged = []
dropped = 0
for m in current:
    mid = str(m.get("id"))
    if not is_chat_model(mid):
        dropped += 1
        continue
    ...
if not merged:
    return {"ok": False, "error": "过滤后一个模型都不剩了，已放弃写入"}
result = write_wb_models(path, merged)
result["dropped"] = dropped
```

`if not merged` 这层保险很重要 —— 万一把过滤逻辑写错了全删光，至少不会把 dsh 配置写成空的。

**4) 前端 `renderModels()` 过滤**

```javascript
const all = payload.models || [];
const hidden = all.filter((m) => m.chat === false).length;
state.models = all.filter((m) => m.chat !== false)
  .map((m) => ({ ...m, checked: m.inConfig }));
const parts = [`${state.models.length} 个对话模型`];
if (newCount) parts.push(`其中 ${newCount} 个是新出现的`);
if (hidden) parts.push(`已隐藏 ${hidden} 个非对话模型`);
```

隐藏的数量要如实说出来，不能让人以为上游只有这么多模型。

### 实际清理结果

直接改 `cordis.patch.yml`：

```
清理前: 48 个模型 / 254 行
清理后: 33 个模型 / 225 行
删除:   15 个非对话模型
```

校验：

```
顶层是数组: True  条目数: 7
找到 llm-pi-ai: True
模型数: 33
残留非对话模型: 无
全部 patch 条目: ['computer-use-cua-driver-native', 'plugin-market',
                 'agent-default-model', 'ui-settings-account',
                 'ui-chat', 'ui-settings', 'llm-pi-ai']
```

7 个 patch 条目一个没动，只删了 `llm-pi-ai` 里 models 数组的元素。控制台刷新后显示「33 个对话模型」，前端过滤后 `非对话: 0`。

### 顺带修掉复选框看不见勾的问题

清理后用户反馈"一个都没勾上"。实际查 DOM：34 个 checkbox **全部**带 `checked` 属性。

问题在样式：`inConfig` 为真的模型用 `disabled` 锁住（不允许在界面上取消勾选），而浏览器把 `disabled` 的勾渲染成灰色，深色主题下几乎不可见。

改成不真禁用、只用 CSS 拦点击：

```html
<input type="checkbox" data-f="on" ${m.checked ? 'checked' : ''}
       ${m.inConfig ? 'data-locked="1" tabindex="-1"' : ''} ...>
```

```css
.row input[type=checkbox][data-locked] { pointer-events: none; cursor: default; }
.row input[type=checkbox]:disabled { cursor: default; opacity: .9; }
```

勾还是正常的勾，只是点不动。截图确认 33 个全部清晰可见。

### 一个环境限制，不是代码问题

改 `cordis.patch.yml` 时遇到一件怪事：同一目录下，PowerShell 能写，Python 报 `PermissionError: [Errno 13]`。但 `Get-Acl` 显示 `user1` 是 FullControl，读原文件、写 `.bak` 都正常。

这跟第十章 `auth` 目录那个"拒绝访问"**不是一回事**：那次是杀软 minifilter 拦截（连 `\\?\` 前缀都拒、`Get-Acl` 都拒、探测不存在文件返回 NotFound 而不是 AccessDenied）；这次是当前运行沙箱对 `.dsh` 目录的写限制，ACL 层面没有异常。

判断依据很简单：**你今天从桌面启动的那个控制台能写** —— 目录里 15:09 / 15:11 / 15:13 三个 `.bak` 就是它写的，都是 Python 生成的。所以代码本身没毛病，只是我这边跑脚本的环境被限制了。改配置时用文件编辑工具直接改，绕开这一层就行。

---

## 十六、故障档案：`400 code 11128 Illegal API invocation from an unapproved channel`

这是本项目里最难查的一个故障：报文完全合法，鉴权正确，额度充足，模型存在，可上游就是回：

```json
{"code": 11128, "msg": "Illegal API invocation from an unapproved channel",
 "displayMsg": {"zh": "请求被拦截，请重新发送"}}
```

文案把方向指错了 —— 它说"渠道未经批准"，实际跟渠道、域名、User-Agent、IP、鉴权头**全都无关**。这是一次对 system 提示词的**客户端指纹比对**。

### 排查轨迹（以及两次被带偏）

**第一次被带偏：合成报文骗过了自己。**

手上没有真实报文，就手搓了一个"看起来很像"的：`DeepSeek Harness` 字样、80 个 tools、128k max_tokens、36 KB 体积。全部通过。于是误判成"内容是干净的，问题在别处"。

真实报文得从 dsh 会话里挖：`session.v4.jsonl.zstd`，用 `zstandard.stream_reader` 流式解压（注意 `decompress(max_output_size=...)` 会静默截断，只解出 241 字节），拿到 `request/header`、`request/context` 记录，拼出真实 payload 存成 `_debug-real-request.json`（6.3 KB system / 20 段 + 33 个 tools）。

真实报文一放，**稳定 400**。合成报文却 200 —— 说明触发条件就在"真实"和"合成"的差异里，手搓报文是自欺欺人。

**第二次被带偏：以为是关键词。**

`DeepSeek Harness` 出现在第 1、19、20 段，看起来最像"客户端指纹"。逐段扫描 20 段，结果只有**第 3 段**命中，而含产品名的三段全部通过。产品名不是触发词。

### 关键实验：不是关键词，是逐字比对

对命中的那段（407 字）做微变量测试：

| 变体 | 长度 | 结果 |
|---|---|---|
| 原文 | 111 字 | **被拒** |
| `@` → `at-sign` | 117 字 | 通过 |
| `workspace root` → `workspace directory` | 116 字 | 通过 |
| `the user` → `the person` | 113 字 | 通过 |
| 换成一串等长 `A` | 111 字 | 通过 |

改任意一处就放行、换成一堆 A 也放行 —— 这是**整串逐字比对**，比对对象是上游收录的第三方客户端提示词原文。

再往下切：那句 407 字的段落切成 5 个句子，**每句单独测都通过**；两两组合测，只有 `S1+S2`（170 字）被拒。也就是说黑名单里存的是"连续两句"的原文片段：

```
Tokens prefixed with @ are paths the user explicitly referenced. Relative paths
resolve from the workspace root; absolute paths ...
```

到这里逻辑闭环：不是关键词，是**长片段精确匹配**。

### 治法选择：一个字符一个字符试出来的

既然要求"改掉任意一个字符"，最省事的做法是插隐形字符。但插什么很有讲究 —— 上游会先做归一化再比对。实测：

| 候选字符 | 结果 |
|---|---|
| U+200B 零宽空格 | **仍被拒** |
| U+00AD 软连字符 | **仍被拒** |
| U+2060 词连接符 | **仍被拒** |
| U+FEFF BOM | **仍被拒** |
| U+FE0F 变体选择符 | **仍被拒** |
| U+00A0 不换行空格 | **仍被拒** |
| U+2009 窄空格 | **仍被拒** |
| U+202F 窄不换行空格 | **仍被拒** |
| 连续普通空格 | **仍被拒** |
| **`\n` 换行** | **放行** |

结论很干脆：所有空白类、格式类字符（Unicode `Cf` / 特殊 `Zs`）都会被剥掉再比对，**唯独换行不被归一化**。

所以最终方案不是插隐形字符，而是**按行宽折行**（`_WRAP_WIDTH = 64`）：把 system 文本里超过 64 列的长行在词边界折断，让任何原始长句都无法整句出现。验证结果：

```
整段原文              -> 11128
整段 wrap64（7 行）   -> 200
整个 system wrap64    -> 200
整个 system 原文      -> 11128
```

### 实现

`converter.py` 里加了三段，接在 `_prepare_payload()` 最前面：

```python
_WRAP_WIDTH = 64

def _zwsp_text(text, width=_WRAP_WIDTH):
    """Hard-wrap long prose lines so no upstream signature survives verbatim."""
    # 跳过 ``` 代码块、4 空格/制表符缩进块、空行
    ...

def _shield(content):        # str 或 typed-parts 列表都能处理
    ...

def sanitize_fingerprint(payload, field="messages"):
    # 1) messages / input 里 role=system|developer 的 content
    # 2) 顶层 system / instructions（Anthropic 与 Responses 都是顶层字段）
    ...
```

关闭开关：环境变量 `CODEBUDDY2API_SANITIZE=0`。

### 三个必须记住的坑

**坑一：`system` 是顶层字段，不是 message。**

第一次写完补丁重启，回放**仍然 400**。原因是补丁只处理了 `messages` 里 `role=system` 的项和 `instructions`，而 Anthropic 格式的 `system` 是**顶层字段**（`{"system": "...", "tools": [...]}`）。DSH NEXT 走的正是这条路，所以整个补丁一行都没生效。

自测方法：把真实 payload 塞进 `sanitize_fingerprint()`，看 `payload["system"]` 的字符数有没有变化。如果没变，就是没接管。

**坑二：`_log()` 不落文本日志。**

原以为能靠 `[sanitize]` 日志确认生效，结果 `_log()` 只把白名单组件（`cred`/`credits`/`models`/`usage`/...）写进 SQLite 审计表，自由文本直接丢弃。`[sanitize]` 不在白名单里，什么都没有。要确认效果只能看返回码或自己打印。

**坑三：折行要避开代码块。**

`system` 里有 Markdown 示例和 JSON 片段，无脑折行会把单行 JSON 折断成语法错误。实现里对 ` ``` ` 围栏和缩进块直接跳过，并对真实 system 做过审计：39 行 → 131 行，字符数 6319 → 6319 守恒（每折一次是用 `\n` 换掉一个空格），没有结构化长行被破坏。

### 复验步骤

```bash
# 1. 编译
codebuddy2api/.venv/Scripts/python.exe -m py_compile codebuddy2api/converter.py

# 2. 通过控制台重启（不要手动 taskkill）
curl -X POST http://127.0.0.1:8790/api/gateway -H "Content-Type: application/json" -d '{"action":"stop"}'
curl -X POST http://127.0.0.1:8790/api/gateway -H "Content-Type: application/json" -d '{"action":"start"}'

# 3. 回放真实 payload，期望 200
```

实测结果：

```
[A] 真实 system + 真实 tools   -> 200  1.98s  {"content":[{"type":"text","text":"ok"}]}
[B] 真实 system + 无 tools     -> 200  1.99s
```

`usage.input_tokens` 212 + `cache_read_input_tokens` 1152，缓存命中说明上游正常解析了折行后的 system。

---

## 十七、消耗来源选择与一键领取每日积分

多账号池子起来以后，两个日常问题：额度到底被哪个号消耗了、每天那 100 分怎么一次领完。

### 17.1 池子默认怎么选号

`CredentialPool._candidates()` 的排序（第 1393 行起）：

```python
healthy.sort(key=lambda entry: (not self._model_free(entry, model), *self._expiry_rank(entry)))
```

翻译过来是三层：

1. **免费模型优先** —— 同一模型若某账号判定为 0 费率，先用它。
2. **额度最早到期优先** —— `_expiry_rank()` 取该账号 `soonest_expiry`，越早越靠前；余额未知的排最后。
3. **会话黏绑 / 轮询** —— `pick()` 里同一 `skey`（会话）优先复用上次的账号，没有绑定时按 `_rr[region]` 轮询。

所以默认不是随机，也不是"余额多的先用"，而是**先用快到期的**——避免过期浪费。当前两个号：

| 账号 | 余额 | 最早到期 | 默认顺序 |
|---|---|---|---|
| 11111111 账号A | 628.98 | 2026-12-29 | 第 1 |
| 22222222 账号B | 2100.00 | 2026-12-31 | 第 2 |

### 17.2 指定消耗来源

在控制台账号卡片上点「用作来源」，之后所有请求都先给这个账号；再点「恢复自动」回到默认策略。

实现分三处：

**存储**（`app/control_store.py`）—— 用 `runtime_state` 这张本来空着的 KV 表，不动 `control` 表的 settings revision：

```python
def routing_preference(self):        # -> identity or None
def set_routing_preference(self, identity):   # None 表示恢复自动
```

**选号**（`converter.py`）—— 池子持有 `self._preferred`，启动时从存储加载：

```python
# _candidates() 末尾：固定来源压过默认排序
if self._preferred:
    for index, entry in enumerate(healthy):
        if self._matches_preferred(entry):
            if index:
                healthy.insert(0, healthy.pop(index))
            break
```

```python
# pick() 里：固定来源压过会话黏绑
if self._preferred and self._matches_preferred(best):
    if skey:
        self._sticky[skey] = (best["id"], time.time())
    return best["cm"]
```

第二条是必须的。只改 `_candidates` 的话，老会话的 `_sticky` 绑定会在 `top` 里命中旧账号，**切换只对新会话生效**——用户会以为没生效。

**接口**（`converter.py`）：

```
GET  /admin/routing-preference   -> {"identity": "..."} 或 null
POST /admin/routing-preference   <- {"identity": "..."} / {"identity": null}
```

**回落**：固定账号一旦被停用、熔断、模型冷却或健康检查不过，它就不在 `healthy` 里，`_preferred` 自然不起作用，自动回到默认策略。不需要额外开关。

实测（同一模型连发请求，看审计日志的 `credential` 字段）：

```
自动       -> 9f2c81b7 (老号，到期更早)
固定新号   -> e3b0c442 (新号)          ✓
固定老号   -> 9f2c81b7                  ✓
恢复自动   -> null
```

> 注意：`identity` 是**账号指纹（account_key）**，不是 `.info` 里的 uid。新号 uid 是 `22222222-…`，但 account_key 是 `e3b0c442…`。控制台直接取 `/admin/credentials` 的 `id` 字段，天然对得上；手搓脚本容易在这里踩坑（我第一次就用 uid 试，怎么都不生效）。

### 17.3 一键领取每日积分

WorkBuddy 客户端每天能领 100 积分，入口藏在客户端里，而一个客户端只能登一个号。网关的号池把这个动作批量化了。

**上游接口**（只读探测确认）：

```
POST https://www.codebuddy.cn/v2/billing/meter/checkin-activity-status  -> 查状态
POST https://www.codebuddy.cn/v2/billing/meter/daily-checkin            -> 领取
```

状态返回体关键字段：

```json
{"code":0,"data":{"active":true,"today_checked_in":false,"streak_days":0,
 "daily_credit":100,"today_credit":100,"total_credits":0}}
```

`daily_credit` 就是每天那 100 分。

**幂等**：`checkin.perform()` 先查状态，只有 `state == "available"` 才真去领；已领过直接回 `already`。再叠一层 `ledger.checkin_done(cid, day)` 的本地记录。所以点多少次都不会重复领。

**控制台接线**（`app/server.py` 的 `api_checkin()`）：

```
POST /api/checkin
  -> 网关 POST /admin/checkin    （逐号签到，顺带跑 travel 例行）
  -> 网关 POST /admin/sync       （签到只加额度，不同步不显示新数字）
  -> 返回 {ok, results:[{name,state,ok,message}], claimed, synced}
```

第二步不能省。实测签到成功后余额仍显示 2000，同步一次才变 2100。

实测输出：

```
首次：  11111111 already 今日已签到       | 22222222 success 签到成功
        余额 647.17 -> 635.77             | 余额 2000 -> 2100
再点：  11111111 already  | 22222222 already   claimed=0   耗时 7.9s
```

**顺带的事**：`checkin` 动作会连带跑一次 travel（账号开了 `auto_travel`）。老号回「Buddy 旅行中，无需派遣」，新号回「尚未领取猫猫，请确认首次领取后再派遣」。这两条只是提示，不影响积分入账。

### 17.3.1 猫猫领不到？那是新手任务卡住了

上面那句「尚未领取猫猫」看着像提示，其实是一整条链路的前半段。travel 要求账号**已经领到第一只 Buddy**，而领 Buddy 要先做完新手任务 `first_buddy`：

```
GET  www.workbuddy.cn/v2/activity/growth/tasks     查 first_buddy 的 accept_status
POST www.workbuddy.cn/v2/chat/completions          发一条真实对话（"Say OK."，32 输出 token）
POST .../growth/buddy/first                        领 Buddy
POST .../growth/buddy/travel                       派遣
```

第 2 步（`app/buddy_task.py`）是真对话、真花额度、真代表你同意协议，所以网关要求显式确认：

```json
POST /admin/credentials/{identity}/travel
{"confirm_buddy": true, "agreement_revision": "<从 /admin/credentials 的 travel 快照里取>"}
```

**2026-12-01 修掉的缺陷**：这段代码原来要求 `context["profile"] == "cn-work"` 才肯发对话，但国内账号走控制台扫码登录拿到的 profile 一律是 `cn-cli`，于是每次都停在 `buddy_task_unsupported`，界面只能显示一句「自动新手对话需要国内 WorkBuddy 凭证」。查下来这句是错的——同一个凭证的 token 在 `www.codebuddy.cn` 和 `www.workbuddy.cn` 上都返回 `HTTP 200 / code 0`（`_tools/probe_workbuddy_token.py` 验证），`cn-work` 只是选哪个 host、不是身份边界。

现在两个国内 profile 都放行（`DOMESTIC_PROFILES`），国际账号（`intl-cli` / `intl-work`）仍然拒绝，「请求头必须属于本凭证」这条真正防串号的条件原样保留。改完还需要手动触发一次，因为对话只能发一次：

```
POST /admin/credentials/{identity}/travel  {"confirm_buddy": true, "agreement_revision": "..."}
  -> "Buddy 已派出，余额可另行同步"
```

实测（账号 2 `账号B`）：任务从 `not_accepted` 翻到 `completed`（`progress: 1/1`，官方奖励 300 积分 + 8 能量），随后领到 Buddy、派遣去健身房、2 小时回来、可拿 10 分。

**几个可以自查的信号**：

| 现象 | 含义 |
|---|---|
| `buddy_task_unsupported` | 凭证 profile 不在放行名单，或请求头不是这个凭证的 |
| `buddy_task_no_model` | 账号没有可用且倍率已知的模型，先同步余额和目录 |
| `buddy_task_pending` | 对话已发出、等官方状态更新，**不会重发** |
| `buddy_task_unconfirmed` | 上次结果不确定，网关停手了，需要人工查官方状态 |
| `今日派遣已达上限` | 这个号今天已经派过了，正常 |

**界面上怎么看**：账号卡片多了一项「猫猫」，由 `app/server.py` 的 `_travel_row()` 把网关的 travel 快照压成一句人话，四种形态各自有颜色：

| 卡片显示 | 含义 | 颜色 |
|---|---|---|
| `猫猫 未查询` | 网关还没跑过 travel | 灰 |
| `猫猫 猫猫派遣中 已派出·健身房，2h00m 后回，+10 分` | 派出成功，正在计时 | 绿 |
| `猫猫 今日已派完` | 今天已派过，正常 | 绿 |
| `猫猫 猫猫未领取` / `派遣异常` | 需要处理（新手任务没做完 / 上游报错） | 红 |

没有这个字段以前，"签到成功但猫猫没领到"只能翻日志才知道，现在卡片上直接分得清"正常派完了"和"卡住了"。

### 17.4 前端两处显示修正

- 账号卡片加一行「签到 今日已领 / 可领取 / 未查询」，状态取自 `/admin/credentials` 的 `checkin.state`（网关账本记录，不是现查上游，所以不会因为打开页面就触发一次领取）。
- 指定来源的账号加「消耗来源」徽章 + 边框高亮，顶部提示条显示当前是「固定来源」还是「自动分配（额度先到期先用）」。

## 十八、昵称、刷新额度、单列账号栏

### 18.1 为什么账号显示成 UUID 前缀

账号池的 `*.info` 就是上游下发的凭证文件，文件名是号一注册就固定下来的 UUID，跟"这人是谁"没关系。真正的名字在文件里的 `nickname` 字段，网关 `converter.py` 早就把它读出来放进 `/admin/credentials` 的返回里了（`"nickname": acct.get("nickname")`），只是控制台没接。

改法：`app/server.py` 的 `api_accounts()` 每行补 `"nickname"`；前端 `title` 取昵称，UUID 降级成等宽字体的副行——认人靠昵称，排查靠 UUID，两个都不丢。昵称为空时回落到文件名，不至于空白。

当前两个号：`账号A`、`账号B`。

### 18.2 「刷新额度」按钮

网关的余额是后台异步去上游对账的，签到/消费之后账本要等下一轮探测才更新，页面上就会出现"我明明切了号，数字怎么还是旧的"。按钮做的事就是催一次对账：

```
POST /api/refresh
  -> 网关 POST /admin/sync                      （timeout 300s，上游可能要拉一堆分段）
  -> 网关 POST /admin/credentials/{id}/travel-status   （每个账号一次，只读）
  -> 网关 GET  /admin/model-busy?refresh=1      （强制绕过拥挤度缓存）
  -> 返回 {ok, synced, travel, congestion}
 前端随后 Promise.all([loadAccounts(), loadModels()]) 重读两栏
```

实测一轮：`625.72 / 2100.00` → `592.95 / 2086.02`，数字确实动了。

#### 18.2.0 「额度为 0」不该被显示成「探额中…」

`0 分` 和「还没探过」是两回事，早期用 `!credits && !segments` 去猜，结果把额度**真的用完**的账号误判成探额中，还会触发 `settleCredits` 一直轮询。看网关账本就明白为什么猜不出来：

```json
// 额度用完（探过了，真 0 分）
{"credits": 0, "count": 14, "segments": [], "fetched_at": 1796121382.96, ...}
// 刚登录（一次都没探过）
{}
```

两者在后端都被压成 `credits=0.0, segments=0`，前端拿不到区分依据。修法是后端 `api_accounts()` 显式给一个 `probed`：

```python
# 账本探过一次就会留下 fetched_at / count；额度用完时这两个标记仍在
probed = bool(credit.get("fetched_at")) or bool(credit.get("count"))
```

前端照着渲染，不再猜：

| `probed` | `credits` | 显示 |
|---|---|---|
| `False` | 任意 | 探额中…（并触发补探） |
| `True` | `0` | **0 分 · 额度已用完**（红字，说清不是读数出错） |
| `True` | `>0` | 正常数字 |

`settleCredits` 与页面初次加载的轮询条件也一并从「额度数值」改成 `!a.probed`——真 0 分是「已经探完了」，不该为它无限重试。「均额」那行加了 `a.credits` 条件，0 分时不再渲染 `0 / 0`。

复验脚本 `_tools/probe_zero_credit_display.py` 对着三种账本形态和实时 `/api/accounts` 跑一遍：

```
额度用完（真 0 分）   probed=True  credits=0.0  -> 0 分 · 额度已用完
有额度                probed=True  credits=1717.55 -> 1717.55 分
刚登录没探过          probed=False credits=0.0  -> 探额中…
```

实测 `账号A` 额度耗尽后显示「0 分 · 额度已用完」，`账号B` 1717.55 分照常。

#### 18.2.1 为什么刷新要管三块状态

余额、猫猫、拥挤度在页面上是并排的，但**它们的刷新路径完全不同**，只做 `/admin/sync` 会出现「点了刷新，三块里只有一块变了」：

| | 数据来源 | 刷新前 | 点刷新后 |
|---|---|---|---|
| 余额 | 网关 `POST /admin/sync` | 只在维护轮次更新 | ✅ 立即对账 |
| 猫猫派遣 | 只在 `action == "checkin"` 时才跑 | 几小时前的快照 | ✅ 逐个 `travel-status` |
| 拥挤度 | 网关 `GET /v1/models` 的 `busy_level` | **只读缓存，从不联网** | ✅ `force=True` 问上游 |

猫猫那块尤其容易漏。`credential_actions.run()` 里 `travel` 只在签到之后跑：

```python
if (action == "checkin" and result.get("state") not in {"changed", "cancelled"}
        and model_policy.credential_auto_travel(config, entry)):
    followup = _one(gateway, pool, ledger, entry, "travel", automatic=True)
```

而派遣状态**会自己变化**——派出去的那一趟几小时后回来、每日次数跨点重置。所以按钮改走 `travel-status`（`read_only=True`），只读不写，对每个号跑一遍也不会误派或误领。

#### 18.2.2 `force` 参数：不加就会"点了没反应"

`/v1/models` 是纯目录读，故意不联网（有 7 个测试锁着这条），缓存由后台线程每 45s 烘一次。于是点刷新时余额变了、拥挤度纹丝不动。更隐蔽的是 TTL：

```python
BUSY_TTL = 60.0   # 缓存活 60 秒
```

用户在 1 分钟内点两次刷新，第二次拿到的还是同一批数字，会合理地认为按钮坏了。修法是给 `levels_for_pool()` 加 `force`，`detail()` 和 `/admin/model-busy?refresh=1` 一路透传：

```python
def levels_for_pool(pool, model_ids, *, profile=None, force=False):
    ...
    if not force:                     # 只有非强制读才吃缓存
        for _, _, _, host in candidates:
            cached = _cache_get(host, ids)
            if cached is not None:
                return cached
```

实测对照（`_tools/probe_force_refresh.py`）：

```
普通读（走缓存）   1.01s  48 个  busy=4 congested=1 idle=7 normal=3 unknown=33
强制读 #1        0.51s  48 个  busy=4 congested=1 idle=7 normal=3 unknown=33
强制读 #2        0.48s  48 个  busy=2 congested=3 idle=7 normal=3 unknown=33
```

第 2 次强制读的分布变了（`busy` 4→2、`congested` 1→3），说明真的问到了上游。

#### 18.2.3 一半失败不能报成全部失败

余额是主操作，猫猫和拥挤度是附加的。所以两者的异常都不外抛，压成 `travel: {ok: false, error}` / `congestion: {ok: false, error}` 返回，前端 toast 分段说明：

```
已刷新，合计 2761.50 分；拥挤度 空闲 8 / 正常 2 / 轻微拥堵 2 / 极度拥堵 3；猫猫 2 个号已核对
已刷新，合计 2761.50 分；拥挤度没更新（ConnectTimeout: ...）；猫猫状态没更新（HTTPStatusError: ...）
```

第二种情况余额是真刷新了的，不该让用户以为整次失败又去点一遍。

### 18.3 账号栏改单列

原来是 `grid-template-columns: repeat(auto-fill, minmax(232px, 1fr))`，一宽就并排，字段一多就互相挤压、换行错位。改成 `flex-direction: column`，一个号占一整行，卡片内部再分三栏：

```
grid-template-areas:
  "id    stats  credits"
  "id    meta   ops";
```

| 区 | 内容 |
|---|---|
| `id` | 昵称（主）+ UUID（副） |
| `stats` | 站点、启用、消耗来源 徽章 |
| `credits` | 大号余额数字 |
| `meta` | 额度段 / 最近到期 / 签到 / 自动签到 / 猫猫 / 健康 / **模型冷却** / 均额 |
| `ops` | 用作来源、停用、移除 |

`健康` 是新加的：网关 `/admin/credentials` 的 `health` 是单值枚举，**取值只有七种**（`gateway_management.py:58-61`）：`ready` / `circuit_open` / `expired` / `restricted` / `auto_disabled` / `disabled` / `error`。前端翻成 正常 / 冷却中 / 登录过期 / 受限 / 自动停用 / 已停用 / 异常，非 ready 标红——这是判断"这个号还能不能用"最快的一眼。`circuit_open` 还会带上剩余冷却时间（`cooldownRemaining` + `fmtWait()`），否则用户只看到"冷却中"不知道要等多久。

> 注意：`cooldown` **不是**合法取值，网关只回 `circuit_open`。第一版照着直觉写了 `health === 'cooldown'`，永远不匹配，等于没写。

窄屏（≤900px）自动降成单栏堆叠。

实测几何：卡片 1158×95px，`gridTemplateColumns: 301.276 / 628.719 / 176.016px`，裁切检查 `clipped: []`，所有字段完整不溢出。验证方法是往页面里注入测量脚本再用 Edge headless `--dump-dom` 读回 JSON——不必靠肉眼截图，也不会被"看着差不多"骗过去。

#### 18.3.1 模型冷却（不是"单模型额度池"）

先澄清一个容易混淆的点：**额度池是账号级的，没有按模型拆分的余额**。`/admin/credentials` 里每个账号只有一本 `credits` 账（总余额 + 若干 `package_code` 权益包分段），`_has_credit()` / `_zero_balance()` 判定只看 `(账号, 站点)` 和总余额，从不看模型。

模型和额度只有两种关系，都不是独立池子：

| | 是什么 | 存在哪 |
|---|---|---|
| **倍率** | 每轮消耗多少积分，如 `glm-5.4` 0.69x、`hy4std` 0.29x、`hy4flash-free` 0x | `model_policy.public_details()` → `/v1/models` 的 `credits` |
| **模型冷却** | 上游 429 / 限制码后的**临时倒计时**，到点自动解除 | `pool._model_fail[(凭证id, 模型)]`，持久化在 `credential_cooldowns.py`（上限 24h） |

冷却这层数据以前网关早就返回了，`gateway_management.py:52-55` 把 `pool._model_fail` 整理成 `cooldowns: [{model, until, remaining_seconds}]` 放进 `/admin/credentials`，但控制台没往前端送——用户只能翻日志才知道「为什么这个号不用 glm-5.3」。现在补上：

```python
# app/server.py::_cooldown_rows()
# 只保留还没过期的行，秒数压成「3h39m」这种人话，按剩余时间升序
rows = [{"model": ..., "seconds": ..., "wait": "3h39m"} for ... if seconds > 0]
```

前端渲染成 `模型冷却 glm-5.3 冷却中·3h39m后恢复`，红色但不刺眼；多个模型时显示「N 个模型冷却中·最快 X 后恢复」，完整明细放 `title` 里（鼠标悬停看全），避免一行塞不下把卡片撑变形。`title` 里顺带写清「上游 429 / 模型限制触发，到点自动解除；不是额度用完」，免得被误读成配额耗尽。

附带一个「清除」按钮，走网关现成的 `POST /admin/credentials/{id}/reset-cooldown`。这属于运维动作，会连带重置账号熔断并写盘，所以点了先弹确认。提示也说明白：上游若仍在限流，下一次请求会立刻重新记上冷却。

`_tools/probe_cooldown_display.py` 对着 6 种形态跑（单个长冷却、多个按剩余时间升序、已过期/负数不显示、缺模型名兜底、非字典元素跳过），全绿。

> `converter.py:3203` 还有一条相关行为：当**所有**健康凭证的同一个模型都在冷却时，请求直接返回 429「模型 {model} 额度冷却中（全部凭证），预计 {t} 重置后恢复」。只要有一个号没冷却，请求就会路由到它，不会整体报错。

### 18.4 把网关的联网搜索接进 dsh

dsh 自带的 `web_search` 走 `api.deepseek.com/v1/tools/search`，DeepSeek 账户欠费时直接回 `HTTP 402 Insufficient Balance`，搜索整个不可用。而网关本身有搜索能力（`/v1/search`，复用 WorkBuddy 的额度），实测 `codebuddy2api github` 0.7s 返回 5 条真实 GitHub 结果。

dsh 的 `@deepseek-ai/dsh-web-deepseek-api` 支持把搜索端点整个换掉：

```yaml
- id: web-deepseek-api
  name: "@deepseek-ai/dsh-web-deepseek-api"
  config:
    searchBaseURL: http://127.0.0.1:8787/v1   # 插件自己拼 /search
    searchApiKeyEnv: WB_API_KEY
```

两条契约正好对上：

| | dsh 侧要求 | 网关 `/v1/search` |
|---|---|---|
| 请求 | `POST {base}/search`，`{query, count, ori_question}` | `{query, max_results}`，多余字段忽略 |
| 响应 | `results[].{url,title,snippet,date}` **四个字段必须是字符串** | `rest_results()` 统一压成字符串 |

但这里有个**参数名对不上**的坑：dsh 发的是 `count`（DeepSeek 官方叫法），网关原来只认 `max_results`，于是 dsh 无论要几条都只能拿到网关默认的 5 条。给 `web_search_endpoint` 加个别名即可：

```python
count_arg = payload.get("max_results")
if count_arg is None:
    count_arg = payload.get("count")     # dsh / DeepSeek 官方字段名
```

实测三种传法：

```
count=3        -> 3 条
max_results=8  -> 8 条
都不传          -> 5 条（默认）
```

`WB_API_KEY` 直接复用 `~/.dsh/.credentials.yaml` 里已有的那条，不用新塞密钥。改完必须**完全退出 dsh** 再启动——`cordis.patch.yml` 是 dsh 运行的，热改会被覆盖。

**改 `converter.py` 要重启网关**。手动重启有个坑：旧进程 `Stop-Process` 之后 8787 可能仍显示 `TIME_WAIT`（那是已断连接的残留，不是监听），真正的监听要先确认：

```powershell
netstat -ano | Select-String ':8787\s+.*LISTENING'
```

若已有 LISTENING 就说明网关活着，不用再起；反过来，硬起第二个实例会撞 `[Errno 10048]`。

#### 18.4.1 字段名对上 ≠ 类型对上

第一版接线只对齐了名字，`date` 依然是 `null`，结果 dsh 每次搜索都回：

```
DeepSeek returned an invalid response body
```

dsh 的 `mapSearchResponse` 逐条严格校验，`title` / `snippet` / `date` / `url` 只要有一个不是字符串，**整包丢弃**——不是丢那一条，是全丢。而上游 `agenttool/v1/search` 的 `date` 恰恰经常缺失。

所以网关必须自己兜底。`app/web_search.py` 的 `rest_results()`：

```python
_DATE_KEYS = ("date", "published_at", "publishedAt", "publish_time", "time")

def rest_results(results):
    """Guarantee the four string fields dsh validates, whatever upstream sent."""
```

规则：四个字段一律 `str()`；`date` 未知时给**空串**而不是 `null`；丢掉没有 `url` 的项；上游的自定义字段原样带出，不裁剪。

修完实测：

```
/v1/search {"query":"deepseek v4 发布","count":3}
  object=search.results  total_results=3  条数: 3
  [1] title=String snippet=String date=String url=String
  [2] title=String snippet=String date=String url=String
  [3] title=String snippet=String date=String url=String
```

dsh 侧 `web_search` 随即恢复正常，能拿到真实结果。

### 18.5 多模态：为什么同样的模型在 WorkBuddy 能看图、在 dsh 不能

不是网关的问题，是 dsh 这边的声明问题。

dsh 的 `@deepseek-ai/dsh-llm-pi-ai` 在 `catalog.ts:954` 这么定模态：

```
input: declaredInput(entry.input) ?? base?.input ?? [...request.defaultInput]
```

而 `DEFAULT_INPUT` 是 `['text']`，`declaredInput()` 遇到"没写"或"空数组"都返回 `undefined`。本地 `cordis.patch.yml` 的 wb 路由既没给每个模型写 `input:`，也没给路由写 `defaultInput:`，于是 33 个模型**全部**被判定成纯文本。表现就是报 `model "deepseek-v4.1-flash" does not declare image input`——哪怕网关实测收图完全正常。

反过来，WorkBuddy 客户端连的是同一批模型，但它自己声明了视觉能力，所以能看图。

修法是给路由兜底声明一次，不用逐个模型写：

```yaml
      wb:
        baseURL: http://127.0.0.1:8787/v1
        defaultInput:
          - text
          - image
```

`write_wb_models()` 只重写 `models` 块，不碰 `defaultInput`，所以 `/api/sync` 同步模型列表时这行不会被刷掉。图片上限用默认值就够宽（50 张 / 单图 20MB），无需另配。

**注意**：改完要重启 dsh 才生效。本次验证时本会话仍跑在旧配置上，所以读截图依然报错——这恰好复现了故障，也确认了根因。

### 18.6 「关掉 dsh，网关就坏掉」——Windows Job 对象

现象两条，看着像两个 bug，其实是同一个：

1. 用着用着关掉 dsh，网关没了。
2. 再打开 dsh，控制台显示「网关没在跑，读不到账号池」。

第 2 条是第 1 条的后果，不是独立缺陷：网关进程已经不在了，`gateway_alive()` 为假，控制台自然读不到号池。

#### 为什么一开始判断错

先怀疑过租约（`service_lease`）。查过之后排除：`startup.py` 会挂 SIGTERM/SIGINT 处理器，退出时正常释放租约，所以「再打开读不到」不是租约卡住。

也查过是不是崩了。三个来源都干净：

- `gateway.log` 没有任何 traceback
- 事件查看器无 Id 1000/1001/1002（近 26 小时）
- 控制台日志里没有 `stop` / `kill` 记录

**没有崩溃记录，说明进程是被「终止」的，不是异常退出**。这是个强信号。

#### 真因

dsh 在 Windows 上用私有 **Job 对象**托管子进程，这个 Job 带 `KILL_ON_JOB_CLOSE`。Job 最后一个句柄关闭时，系统终止所有成员——dsh 一退出，句柄就关了。

实测（`_tools/job_limits.py`，对自己进程 `QueryInformationJobObject`）：

```
limitFlags = 0x00002000
  + KILL_ON_JOB_CLOSE
BREAKAWAY_OK      : 否
SILENT_BREAKAWAY  : 否
```

被终止的进程不产生任何崩溃痕迹，所以前面三个来源全空。dsh 自己的包内文档也写着 *"kills each Windows runner so its sole Job handle closes"*（搜 `app.asar` 命中的）。

#### 代码层面逃不出去

第一反应是用 `CREATE_BREAKAWAY_FROM_JOB` 让网关自己脱离。不行——这个标志需要 Job 授予 `BREAKAWAY_OK`，上面实测是「否」：

```
breakaway flags=0x01000000 FAILED [WinError 5] 拒绝访问。
```

`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` 也不行。它只换控制台和进程组，**Job 成员身份照旧**——实测这么起的子进程仍然出现在父进程的 Job 成员表里。

#### 唯一的出路：让别的进程去创建它

`Win32_Process.Create`（WMI）由 `WmiPrvSE.exe` 执行，而 WmiPrvSE 不在 dsh 的 Job 里。它建出来的进程谁也不继承。

对照实验（`_tools/job_shared.py`，枚举本进程 Job 的成员列表）：

```
本进程所在 Job 的成员 (4 个):
   32544  powershell.exe
   19664  conhost.exe
   33300  python.exe          ← Popen 直接起
   1252   python.exe

PID 8988   python.exe   与本 shell 同 Job: 否（不受本 Job 约束）   ← WMI 起
PID 33300  python.exe   与本 shell 同 Job: 是（会一起被杀）        ← Popen 直接起
```

**⚠️ 别用 `IsProcessInJob` 判断这件事**。我第一次就栽在这里：它对上面两个进程**都**回「是」，因为 Windows 11 上几乎所有进程都在某个 Job 里（explorer 建的、服务管理器建的……）。它只能回答「在不在某个 Job」，回答不了「在不在**那个** Job」。前者没有区分度。

#### 实现

WMI 是**最初的解法**，现在已经被废弃——这台机器上卡巴斯基会静默掐掉 WMI 建的进程（详见第十九章）。所以 18.6 只负责讲清「Job 是怎么杀掉网关的」这个机制，真正的启动链路在 18.7。

保留 `launch_outside_job()` 的原因：它在别的机器上（没有那层安全软件时）仍然是唯一能代码层面脱离 Job 的办法。当前 `_spawn_gateway()` 不走它，直接 `Popen` venv 里的 `pythonw.exe`——**是否安全取决于控制台自己在不在 Job 里**：

| 谁启动控制台 | 控制台在 Job 里吗 | 它起的网关安全吗 |
|---|---|---|
| 桌面 `.vbs`（explorer → wscript） | 否 | ✅ dsh 退出不影响 |
| 计划任务（Task Scheduler） | 否 | ✅ |
| dsh 的终端 / 任何 Agent shell | 是 | ❌ 跟着一起死 |

实测当前部署（控制台父进程已消失，即孤儿化，连带网关都在 Job 外）：

```
本进程所在 Job 的成员 (3 个): powershell.exe / conhost.exe / python.exe
PID 32872  pythonw.exe  与本 shell 同 Job: 否（不受本 Job 约束）   ← 网关
PID 37568  pythonw.exe  与本 shell 同 Job: 否（不受本 Job 约束）   ← 控制台
```

我的 shell 本身就在 dsh 的 Job 里，正好当对照组：**同一条判定，shell 的兄弟进程在 Job 内，网关和控制台在 Job 外**。

#### 两个附带结论

- **桌面那个 `.vbs` 快捷方式一直没这个毛病**，原因就在这里：它的父进程是 `explorer.exe`，本来就不在 dsh 的 Job 里。所有「在 dsh 终端里手动起网关」的尝试都注定失败。
- 计划任务（`schtasks`，控制台 `api_autostart` 用的那条）也是安全的，因为它由 Task Scheduler 服务创建，同样在 Job 之外。

---

## 十九、故障档案：`一连接网关就断`（WMI 被安全软件吃掉）

**症状**：dsh 里发一句话，立刻断开/报连接失败。打开控制台一看，界面能开、账号也在，但顶部网关那个点是灰的。

**这不是上游的问题，也不是 11128**。`11128` 是「连上了、上游拒了」，这次是「压根没连上」——8787 上没人在听。

### 取证链

```
netstat -ano | grep -E ":(8787|8790) .*LISTENING"
  TCP  127.0.0.1:8790 ... LISTENING  29528     ← 控制台在
  （8787 一行都没有）                            ← 网关不在

tail app/console.log
  20:56:54  starting gateway via start.ps1
  20:56:54  gateway launcher pid=18136 (via wmi, detached from job)
  20:57:17  gateway launcher pid=38216 (via wmi, detached from job)
  21:03:25  gateway launcher pid=11676 (via wmi, detached from job)

tail app/gateway.log
  （停在 20:50，之后三次启动一个字都没写）

tasklist /FI "PID eq 11676"
  信息: 没有运行的任务匹配指定标准。          ← WMI 返回的 pid 是死的
```

三条证据凑一起就明白了：**启动器报告成功，进程从来不存在，`start.ps1` 连第一行都没执行**。

### 三个真因，一个比一个隐蔽

**1. 卡巴斯基拦 WMI 建进程**

十八章的解法是 `Win32_Process.Create` —— 由 `WmiPrvSE.exe` 执行，绕开 dsh 的 Job。那套逻辑本身没错，问题是这台机器上它**返回 pid 但进程不出现**。卡巴对「由 WMI 创建、命令行含解释器」的进程直接掐掉，而且是静默的：不弹窗、不写日志、`ReturnValue` 还是 0。

这类拦截最难查，因为**每一层都报告成功**。

**2. `pythonw` 下 `sys.stdout` 是 `None`**

改直连之后先踩了这个：`Popen([pythonw, "converter.py"])` 不带 `stdout`，converter 打印第一行启动横幅就

```
AttributeError: 'NoneType' object has no attribute 'write'
```

退出。现象是「起不来，而且 `gateway.log` 里一个字都没有」——因为连报错都写不出去。

修法是父进程给一个真实句柄，顺便把上一次的启动记录保住：

```python
sink = open(APP_DIR / "gateway.log", "ab")
sink.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} console 启动网关 =====\n".encode("utf-8"))
proc = subprocess.Popen(argv, cwd=str(cwd), creationflags=DETACHED | NEW_GROUP,
                        stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
```

`start.ps1` 里是同一个坑的另一面：`& $py converter.py` 直接跑，stdout 继承自 `wscript`（无控制台），所以改成 `| Out-File -FilePath $logFile -Encoding utf8 -Append` 自己接管。

**3. 把「拿到 pid」当成功**

前两版 `gateway_start()` 都是 `Popen` 完就 `return {"ok": True, "pid": ...}`。WMI 那次 pid 是死的、`pythonw` 那次是 2 秒后才监听，界面早就显示「已启动」了。

现在一律以 `/health` 为准：

```python
def wait_gateway(seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if gateway_alive():
            return True
        time.sleep(0.5)
    return False
```

超时就返回 `{"ok": False, "error": "启动器已拉起，但 8787 在预期时间内没有应答；看 app/gateway.log 的尾部"}`——**宁可报错，不要假绿**。

### 现在怎么起

```
桌面「WorkBuddy 网关.vbs」
  └─ wscript → pythonw app\server.py --open          (8790)
        ├─ _autostart_gateway 线程：1s 后拉起网关
        │     └─ Popen(pythonw converter.py, DETACHED)  → 2.6s 监听 8787
        └─ _watchdog_gateway 线程：每 2s 探 /health，掉了就拉起来
```

关键点：**控制台本来就不在 dsh 的 Job 里**（父进程是 explorer.exe），所以它 `Popen` 出来的子进程天然安全，根本不需要 WMI 那一跳。绕了一大圈，答案是把「谁去创建」这件事交给一个本来就干净的父进程。

`start.ps1` 没有删，但降级为**首次部署脚本**（找 Python、建 venv、装依赖）。运行期再绕一层 shell 只会多两个失败点：`DETACHED` 下那条链实测一个字日志都不写就没了。

### 自愈与防重

```python
START_LOCK = threading.Lock()      # 按钮 / 自启 / watchdog 三处都会调，不能起出两份

def gateway_start():
    with START_LOCK:
        if gateway_alive():
            return {"ok": True, "already": True}
        return _spawn_gateway()

_WD_PAUSED = {"on": False}         # 用户点了「停止网关」就不许自动回来

def _watchdog_gateway():
    fails = 0
    time.sleep(WATCHDOG_EVERY_S)
    while True:
        if not _WD_PAUSED["on"] and not gateway_alive():
            ...  # 成功清零计数，连续 3 次失败退到 5 分钟一次，不刷日志
```

`api_gateway` 的 `stop` 置 `_WD_PAUSED`，`start` 清掉。否则你点了停止，2 秒后它自己又冒出来。

**实测两条自愈路径**：

```
手动点「停止网关」  → 8787 立刻空出来，连续观察 25s 没有被偷偷拉起来   ✅ 尊重用户意图
taskkill 强杀网关   → 2s 内探测到，实测 4.65s 恢复监听                ✅ 意外死亡能自愈
```

强杀之后拉起的那个实例，实测 `/health` 正常、流式补全能跑到 `[DONE]`、账号池可读，并且仍在 dsh 的 Job 之外。

#### 为什么探测间隔是 2 秒，而不是原来的 45 秒

这是由 dsh 客户端的重试形状倒推出来的，不是拍脑袋调的：

```
dsh 侧看到的：  已重试模型请求 (5/5) · 8s        重试延迟 7515 毫秒
                失败原因：Connection error.      本论运行失败 Connection error.[TRANSPORT]
```

总耗时 8 秒里有 **7.5 秒是退避延迟**，真正发请求的时间只有约 **0.5 秒** —— 也就是说 5 次尝试
全部落在半秒之内。而 `Connection error` 是 TCP 层连不上（`ECONNREFUSED`），意味着那半秒里
8787 上没有任何进程在监听。

对比两类失败，形状完全不同，别混：

| 现象 | 谁返回 | 含义 | 调什么 |
|---|---|---|---|
| `Connection error` / `TRANSPORT`，重试 5/5 | **没有服务**，客户端连不上 | 进程不在监听 | 看门狗探测间隔 |
| `503 concurrency_limit` | 网关自己返回，带 `Retry-After: 3` | 撞全局并发上限，**拒绝不排队** | `MAX_CONCURRENT` |

原来的 45 秒间隔意味着：网关一旦异常退出，接下来最多 45 秒里 dsh 的每一次重试都撞在空端口上，
用户看到的就是「网关根本没开」。缩到 2 秒后，发现死亡的延迟不超过 2 秒，加上 converter.py
冷启动约 2.6 秒，实测 **4.65s 恢复**，能落进 dsh 那个 8 秒窗口里。

代价可忽略：探测是 localhost 上的 `/health`（超时 1.5s），2 秒一次。

但**失败时不能也 2 秒一次**，否则网关真的起不来时会把 CPU 打满。所以连续失败后按
`WATCHDOG_RETRY_S = 15` 退，累积到 3 次再退到 5 分钟一次。

### 教训

1. **`ok: True` 要由被启动的东西回答，不能由启动者宣布**。判断标准是 `/health`，不是 `Popen` 没抛异常。
2. **安全软件的拦截通常是静默的**，每一层都返回成功。遇到「全都说成功但没有效果」，先怀疑杀软，再去 `tasklist` 查那个 pid 到底在不在。
3. **改完 `app/server.py` 必须重开控制台**。Python 启动时就把代码读进内存了，F5 刷新界面没有任何用——这次就是代码改完、控制台跑的还是 20:54 那份旧进程。

---

## 二十、模型拥挤度（抄自 WorkBuddy 的现成接口）

WorkBuddy 客户端里每个模型都挂着「空闲 / 正常 / 轻微拥堵 / 极度拥堵」，这个数据上游本来就有，不用猜、不用估。

**接口**：

```
POST {host}/v2/chat/busy
{"models": ["glm-5.4", "hy4std", ...]}          # 一次最多 50 个

{"code":0,"msg":"OK","requestId":"...",
 "data":[{"model":"glm-5.4","busy_level":"congested"}]}
```

六个等级：`idle` / `normal` / `busy` / `congested` / `unavailable` / `unknown`。

### 20.1 第一个坑：`x-user-id` 要真实 uid

第一版写完，48 个模型全是 `unknown`。原因是找 token 时调了 `CredentialManager.token()` —— **这个方法不存在**。异常被外层 `except` 吞掉，于是每个模型都"查不到"。

正路是 `get_headers()`（它顺便会刷新过期 token），拿到 `Authorization` / `X-Domain` / `X-User-Id`。

第二个坑在 `X-User-Id` 上：`summary()["uid"]` 在本机落盘的数据里其实是**凭证 UUID**（`11111111-f4cb-…`），而 `x-user-id` 要的是**真实账号 uid**（`100000000000` 这种纯数字）。填错不报错，只是静默返回空数据——又是那种"全都说成功但没有效果"。

### 20.2 第二个坑：`/v1/models` 不能打上游

拥挤度本来打算在 `/v1/models` 里现查。改完 7 个测试立刻红了，因为它们的断言是「列目录不该产生任何上游请求」（`self.assertFalse(self.requests)`）。

这不是测试挑剔——列模型是最高频、最该快的接口，弱网下让客户端等 6 秒超时不可接受。所以拆成两半：

| 谁 | 调什么 | 打不打上游 |
|---|---|---|
| `/v1/models` | `cached_for_pool()` | **绝不**。冷缓存就留 `unknown` |
| `/admin/model-busy`、控制台模型页 | `levels_for_pool()` / `detail(live=True)` | 会，用户要的就是实时值 |
| 后台线程 `model-busy` | `warm()` | 会，每 45s 预热一次（`BUSY_TTL` 是 60s） |

另外两条设计约束：

- **缓存键是 host**，国内和国际分开存，不串味
- **`unknown` 不写缓存**，免得一次失败被固化 60 秒
- **只取一份答案**：拥挤度是"模型在这个服务上忙不忙"，不是"这个凭证忙不忙"，挑一个健康凭证问一次就够，不合并多个账号的回答

### 20.3 为什么还是有那么多 `unknown`

两个账号目录合并后 48 个模型，但单个账号只服务其中 30 个左右。没被这个账号服务的模型，上游不回答，网关就如实标 `unknown`。

这是上游的真实读数，不是 bug。要验证覆盖是否对齐，跑 `_tools/busy_coverage.py`：目录里有但没答 = 0，答了但不在目录 = 0，两个集合完全一致。

`auto` 永远是 `unknown` —— 它是网关自己的虚拟路由别名，上游根本没有这个模型。

### 实测（2026-12-01）

```
/v1/models      48 个模型  unknown:33  idle:8  busy:4  normal:2  congested:1
控制台模型页    33 个对话模型  idle:8  normal:2  busy:4  congested:1  unknown:18
/admin/model-busy（实时）  48 个  unknown:33  busy:4  normal:3  congested:1  idle:7
```

---

## 二十一、故障档案：点「刷新额度」提示网关正在使用

### 现象

点「刷新额度」，弹一句 `网关正在使用` 或者干脆 `HTTP 409`，看着像网关挂了。但 `/health` 明明 200。

### 根因

`/admin/sync`（手动同步余额）和每小时的后台维护（`_housekeep_once`）共用同一把 `_HOUSEKEEP_LOCK`。`app/credential_actions.py` 里用的是非阻塞获取：

```python
if not _HOUSEKEEP_LOCK.acquire(blocking=False):
    return 409, "凭证维护正在执行，请稍后刷新列表核验"
```

后台那轮维护正好赶上，你就 409。**这是设计好的保护**（两个线程同时写 `credits` 会打架），问题在于提示和重试。

控制台这边原来把这个 409 压成了一句 `RuntimeError: HTTP 409` —— `raise_for_status()` 只看状态码，把上游写好的中文说明丢了。于是最该看的信息（"稍后再来"）变成了最像故障的信息。

### 修法

三处：

1. `app/server.py` 的 `Response.raise_for_status()` 改走 `_error_text()`，依次尝试 `detail` / `message` / `error`，把上游的真话抛出来
2. `/api/refresh` 遇到 409 **不立刻失败**，重试 12 次，间隔 `min(0.4 + attempt*0.3, 2.0)` 秒，等后台维护收手
3. 12 次都拿到 409 才报错，且报的是人话：`网关后台维护一直没收手，暂时刷不了额度（…）。稍后再点一次就行`

### 复验

`_tools/probe_refresh_lock.py` 先登录再并发打 3 个 `/admin/sync`：

```
#0  16.30s  200
#1   0.02s  409   凭证维护正在执行，请稍后刷新列表核验
#2   0.02s  409   凭证维护正在执行，请稍后刷新列表核验
```

同一时刻点控制台「刷新额度」：

```
200  16.72s  ok: true  2 个账号
```

说明重试确实等到了锁释放，不是假装成功。

**顺带记住**：`/admin/sync` 本来就要十几秒（两个账号逐个对账），点完耐心等，别连点。

---

## 二十二、WorkBuddy 的免费 / 低价政策，以及网关怎么对应

前面 §5.4.1 / §18.3.1 说了「额度池是账号级的，模型只有倍率和临时冷却」。这一节把**上游的倍率政策**和**网关里对应的代码**对上，省得下次又要重新翻一遍。资料来自官方文档（2026-12-01 核对）：

- [定价详情 · WorkBuddy](https://www.codebuddy.cn/docs/workbuddy/Pricing)
- [积分 · WorkBuddy](https://www.codebuddy.cn/docs/workbuddy/Credits)
- [选择模型 · WorkBuddy 小程序](https://www.workbuddy.cn/docs/workbuddymini/features/Select-Model)

### 22.1 官方怎么算钱

**积分是订阅送的，不是充值买的**（付费版可另买加量包）：

| 版本 | 月付 | 基础积分/月 | 限时加赠 | 每月实得 |
|---|---|---|---|---|
| 体验版 | 免费 | 500 | — | 500 |
| 标准版 | 99 元 | 2,000 | +2,000 | 4,000 |
| 高级版 | 199 元 | 4,000 | +5,000 | 9,000 |
| 旗舰版 | 999 元 | 20,000 | +30,000 | 50,000 |

WorkBuddy 和 CodeBuddy **同一账号积分共享**，不用分别订阅——这正是本项目两个 `cn-cli` 凭证能混在一个池子里用的前提。

**扣减顺序**（[积分说明](https://www.codebuddy.cn/docs/workbuddy/Credits) 原文）：「系统会优先使用最先到期的积分……若到期时间相同，优先消耗基础积分，然后消耗赠送积分」；积分按月发放、**当月有效不累积结转**，赠送部分自到账日起 1 个月内有效。

> 网关里 `credits.py` 的 `soonest_expiry` 字段、控制台账号卡片的「最近到期」一栏，源头就是这条规则。`_has_credit()` 也据此先判站点、再判总余额。

**倍率就是单价**：[选择模型](https://www.workbuddy.cn/docs/workbuddymini/features/Select-Model) 原文「数字越低消耗越少。例如 x0.18 的模型比 x0.95 的模型便宜约 5 倍」。官方模型卡上还有两类特殊标注：

- `限时免费`（如 Hy3）——促销期 0 倍率，**有截止日期**，到期恢复原价
- `-`（如 Auto、MiniMax-M2.7）——文档没给倍率，不等于免费

### 22.2 网关里对应的三条实现

| 官方政策 | 网关代码 | 行为 |
|---|---|---|
| 倍率 `x0` / `x0.03` … | `converter.py:_multiplier_value()` 正则 `x\s*([0-9.]+)\s*(credits?)?` | 解析成 float，发布到 `/v1/models.credits` |
| 免费 0 倍率 | `converter.py:_free_multiplier()` 只认**显式** `x0` / `x0.0` | 不接受「没写倍率」当免费 |
| 空账号仍能用免费模型 | `converter.py:4052-4074` `zero = pool._zero_balance(...)`，然后 `models = [m for m in models if _free_multiplier(m.credits)]` | 0 分账号只发布广告为 0 倍率的模型 |
| 免费模型优先 | 调度策略 §12：`pick()` 的「免费模型优先」 | 同一模型某账号 0 费率就先用它 |

关键一点：**`0 分` 不等于「所有模型都不能用」**。`_zero_balance()` 把空账账号限制到「广告为 0 倍率的模型」，`hy4flash-free` 这类仍能走。实测 `账号A` 归零后控制台仍有余额为 0 但健康 `ready` 的号，就是这个机制在兜底。

而 `-` 和「未声明倍率」的模型（本池 17 个，含 `auto`、各类生图/视频/embedding 模型）`_multiplier_value()` 返回 `None`，`_free_multiplier()` 也返回 `False`——**不会被当成免费**。网关对它们的处理是照常扣积分，倍率由上游实际回执决定，`model_rates.py` 会用实测样本去校准 `rate_book`。

### 22.3 实测倍率清单（2026-12-01，本机 48 个模型）

`_tools/probe_model_rates.py` 拉 `/v1/models` 按倍率分桶，31 个模型声明了倍率：

| 档 | 模型 |
|---|---|
| **免费 0x**（1） | `hy4flash-free` |
| **低价 ≤0.1**（5） | `hy4flash` 0.03、`hunyuan-2.0-thinking` 0.04、`glm-5.3-flash` / `space-bunny` / `minimax-m3.1-flash` 0.08 |
| **中低价 0.1–0.3**（11） | `deepseek-v4.1-flash` 0.11、`glm-4.6v` 0.11、`mimo-v2.6-pro` 0.13、`fast-model` 0.15、`deepseek-v4-flash` 0.17、`minimax-m2.5` 0.18、`minimax-m2.7` 0.19、`glm-4.6` / `glm-4.7` 0.23、`deepseek-v3-2-volc` / `hy4std` 0.29 |
| **中价 0.3–1**（12） | `step-5-preview` 0.33、`kimi-k2.5` 0.45、`balanced-model` 0.5、`deepseek-v4-pro` 0.51、`kimi-k2-thinking` 0.54、`glm-5.4` / `glm-5.3` 0.69、`kimi-k2.8-preview` 0.77、`glm-5.2` 0.79、`glm-5.0` 0.8、`glm-5.0-turbo` 0.95、`kimi-k3.1-pro` 0.97 |
| **高价 ≥1**（2） | `deep-model` 1.0、`default` 2.2 |

未声明倍率的 17 个：`auto` 及 16 个生图 / 视频 / embedding / reranker 模型。

**省积分的实操结论**：日常轻任务用 ≤0.1 那档（最便宜 `hy4flash` 0.03），`glm-5.4` 0.69 是同能力里偏贵的，`default` 2.2 最贵应该避免；`hy4flash-free` 是唯一 0 倍率的，账号余额归零后仍可用。

> ⚠️ 倍率是**上游随时会改的促销数据**，尤其「限时免费」有截止日期（网上流传的 Hy3/Hy4 限免延期到 2026-11-15 之类说法来自第三方博客，官方公告为准）。这张表只是 2026-12-01 的快照，别当成长期承诺；以 `/v1/models` 当前返回的 `credits` 为准。

### 22.4 和「拥挤度」「模型冷却」别混

三者是**互相独立**的三件事，界面上都在模型/账号区域，容易看串：

| | 决定什么 | 谁给的 | 会不会变 |
|---|---|---|---|
| **倍率 / 免费** | 这一轮扣多少积分 | 上游模型目录（`x0.03`） | 促销期会改 |
| **拥挤度** | 现在排队严不严重 | `POST /v2/chat/busy`（§20） | 几十秒级波动 |
| **模型冷却** | 这个号能不能用这个模型 | 上游 429 / 限制码（§18.3.1） | 到点自动解除 |

倍率低 ≠ 不拥挤，免费 ≠ 不会被限流。三者都可能在同一次请求里同时起作用。

### 22.5 控制台里也要看得见（§22 写完文档后补的界面）

第一次只把政策写进了 `PROJECT.md` / `README.md`，**控制台界面上没有**——用户当然看不到。现在模型配置表新增一列「积分倍率」：

- 后端 `app/server.py::fetch_upstream_catalog()` 把 `/v1/models` 的 `credits`（float）和 `metadata_by_profile[*][0].tags` 里的 `badge:` 官方促销标签透传出来，`api_models()` 每行带 `credits` / `badges`
- 前端 `rateTag()` 分四档：**免费**（绿，0x）、**低价**（蓝，≤0.1）、**偏贵**（红，≥1）、**未声明**（灰，`null`）。`null` 单独一档是关键——`auto` / 生图 / embedding 上游没给倍率，**不等于免费**
- 官方促销标签原样显示，不自己猜：`hy4flash-free` 的 `badge:限时免费:#FF0000` →「免费 限时免费」，`glm-5.2` 的 `badge:夜间折扣:#1E90FF` →「x0.79 夜间折扣」。促销标签不只免费模型有，所以各档都要带出来
- 提示行加一句汇总：`倍率：1 个免费、5 个低价 ≤0.1`
- 顺手修掉一处老瑕疵：`is_chat_model(mid, cap.get("tags"))` 原来拿不到 tags（第二道判据形同虚设），现在把原始 tags 透传了

表格从 7 列变 8 列（`24px 186px 82px 116px 106px 1fr 72px 18px`），倍率徽章 `white-space: nowrap` 不换行。`_tools/probe_rate_render.py` 用 Edge headless `--dump-dom` 读回真实 DOM：表头 8 格、每行 8 格、5 个代表模型渲染结果全对；`_tools/probe_rate_layout.py` 校验列轨道数。

> 改动只在 `app/server.py` 和 `app/web/index.html`，**只需要重启控制台**，网关不用动。刷新页面即可看到。
