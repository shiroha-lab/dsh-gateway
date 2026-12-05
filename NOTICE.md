# NOTICE — 来源与改动说明

本仓库是 **dsh-gateway**：一层很薄的、面向本地开发者的封装，把
[codebuddy2api](https://github.com/maiphucgiang/codebuddy2api)（MIT，© 2026 墨菊）
的推理网关，加上一个 Windows 桌面控制台、一套号池运维能力和一份踩坑记录。

```
dsh-gateway/
├── codebuddy2api/     ← 上游代码（v1.5.4，MIT），含本项目的补丁
├── app/               ← 本项目自研：控制台后端 + 单页前端
└── *.ps1 / *.vbs / *.cmd  ← 部署与启动脚本
```

## 上游

| 项 | 值 |
|---|---|
| 项目 | codebuddy2api |
| 版本 | **v1.5.4**（`VERSION` 文件） |
| 作者 | 墨菊 |
| 仓库 | https://github.com/maiphucgiang/codebuddy2api |
| 许可证 | MIT（见 `LICENSE`，已保留原始版权声明） |

`codebuddy2api/web/dist/` 是上游前端（Vite）的**构建产物**，一并收录是为了免装 Node
环境也能直接打开上游自带的 `/dashboard`。它可由 `codebuddy2api/web/` 源码重新构建：

```bash
cd codebuddy2api/web && pnpm install && pnpm build
```

## 本仓库对上游做的改动

按 v1.5.4 官方发行包逐目录比对得出（不含运行期目录）：

**修改**

| 文件 | 改动 |
|---|---|
| `converter.py` | 渠道指纹净化（`sanitize_fingerprint` / 折行方案，解决 `400 code 11128`）；号池消耗来源固定（`CredentialPool._preferred` + `/admin/routing-preference`）；签到接口补 `daily-checkin`；`_prepare_payload()` 接入净化 |
| `app/control_store.py` | 新增 `routing_preference()` / `set_routing_preference()`，把「消耗来源」持久化进 `runtime_state` |
| `app/web_search.py` | 联网搜索字段类型兜底（`rest_results()`：`date` 给空串不给 `null`），兼容 DeepSeek 官方 `count` 字段名 |
| `app/credential_actions.py` | 签到动作与额度同步的衔接 |
| `app/buddy_task.py` | 个人账号任务链的开关细化 |
| `preview/upstream.py` | 本地预览模式的模拟上游适配 |
| `tests/test_buddy_task.py` | 跟随上述改动 |

**新增**

| 文件 | 说明 |
|---|---|
| `app/model_busy.py` | 上游「模型繁忙」状态的探测与上报 |
| `tests/test_model_busy.py` | 对应单测 |

**本项目自有（不在上游）**

- `app/server.py`：Windows 桌面控制台后端（8790），启停网关、号池管理、一键签到、模型配置写入
- `app/web/index.html`：控制台单页前端（无构建、无依赖）
- `app/assets/`：图标
- `start.ps1` / `setup.ps1` / `login.cmd` / `launch.vbs` / `install-shortcut.vbs` / `wbtool.ps1` / `usage.ps1`
- `docker-compose.yml`、`dsh-provider.example.yml`
- `PROJECT.md`（现状总览）、`README.md`（落地页 + 事故档案）、`项目功能说明.md`

## 没随仓库发布的

| 内容 | 原因 |
|---|---|
| `auth2/*.info` | 每个文件是一个登录账号的 `uid + access_token + refresh_token` |
| `control.sqlite3` / `logs.sqlite3` | 账号池状态与每一次请求的完整报文 |
| `.env` | 含 `CODEBUDDY2API_KEY`（管理密码兼推理密钥） |
| `app/*.log` | 请求日志，含 prompt 与模型回答原文 |
| `_tools/`、`.cua-probe/` | 本机排查用的探针脚本，含抓包产物与密钥片段 |

仓库只保留「从零能重建的东西」。你把 `auth2/` 和 `.env` 换成一自己的，就能跑起来。

## 免责

本项目把**你自己的**订阅额度在本机暴露成 OpenAI / Anthropic 兼容接口，仅用于个人开发环境。
它会修改发往上游的 system 提示词以规避第三方客户端指纹识别——**这违反上游服务条款**，
可能导致账号被限流或封禁。请自行评估风险，不要用于商业分发或批量共享账号。
作者不对账号封禁、余额损失或任何连带后果负责。
