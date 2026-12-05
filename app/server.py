#!/usr/bin/env python3
"""WorkBuddy 网关控制台 —— 本地后端。

标准库 http.server + pyyaml，HTTP 调用走 urllib，不依赖任何第三方库。
监听 127.0.0.1:8790，只服务本机。

接口：
  GET  /api/status              运行状态（网关 / dsh / 自启 / 余额）
  GET  /api/usage?days=N        用量统计
  GET  /api/models              dsh 当前模型配置 + 上游声明能力
  GET  /api/accounts            账号池概览（多账号 / 国内国际混池）
  POST /api/sync                写入 dsh 配置
  POST /api/gateway             启停网关
  POST /api/autostart           开机自启开关
  POST /api/login               弹窗扫码登录（凭证写进 auth 目录）
  POST /api/accounts/login      按站点加账号：{site: cn|intl|intl-codebuddy}
  POST /api/accounts/toggle     启用/禁用账号：{id, enabled}
  POST /api/accounts/delete     移除账号：{name}
"""

import http.cookiejar
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
WEB_DIR = APP_DIR / "web"
LOG_FILE = APP_DIR / "console.log"

PORT = int(os.environ.get("WB_CONSOLE_PORT", "8790"))
TASK_NAME = "WorkBuddy Gateway"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
# 网关必须活得比控制台久。默认情况下 Popen 起的子进程会加入本进程所在的 Job 对象，
# Job 一关它就跟着死 —— 实测「关掉一个进程，网关跟着消失，再开也读不到账号」。
# DETACHED_PROCESS 脱离控制台，CREATE_BREAKAWAY_FROM_JOB 脱离 Job；
# CREATE_NEW_PROCESS_GROUP 让它不受本进程组的 Ctrl+C 影响。
DETACHED = 0x00000008 if os.name == "nt" else 0
BREAKAWAY = 0x01000000 if os.name == "nt" else 0
NEW_GROUP = 0x00000200 if os.name == "nt" else 0
# 拉起之后等多久才判定「网关真的起来了」。
# 脱离 Job 的那条路要经过 WmiPrvSE → powershell → python，链路长，给宽一点；
# 直连 spawn 少了 WMI 一跳，可以短一些。超过就认为失败，别让界面显示"已启动"。
DETACHED_WAIT_S = 14.0
ATTACHED_WAIT_S = 20.0
# 同一时刻只允许一个「拉起网关」的动作：按钮、开机自启、守护线程都会调，
# 三个同时进来会起出两份 converter.py，第二份绑不上 8787 只能报错退出。
START_LOCK = threading.Lock()
# 守护线程的节拍。网关崩了不需要用户发现，2 秒内自己回来。
#
# 为什么从 45 秒缩到 2 秒：dsh 的重试是「5 次、总耗时约 8 秒」，其中 7.5 秒是退避
# 延迟，真正发请求只有约 0.5 秒 —— 也就是 5 次尝试全落在半秒内。45 秒的探测间隔
# 意味着网关一旦异常退出，接下来最多 45 秒里每一次重试都撞在没人监听的端口上，
# 用户看到的就是「重试 5/5，TRANSPORT Connection error」，看起来像网关根本没开。
# 探测本身是 localhost 上的 /health（超时 1.5s），2 秒一次的成本可以忽略。
#
# 但注意：探测只能把「发现死亡」压到 2 秒内，真正恢复还要等 converter.py 冷启动
# （实测约 8s，要加载凭证池、探测目录、建 SQLite）。所以这里再做一件事：把重启
# 后的等待放宽，避免 watchdog 在网关还在冷启动时又判它死、再起一份。
WATCHDOG_EVERY_S = 2.0
WATCHDOG_MAX_TRIES = 3
WATCHDOG_COOLDOWN_S = 300.0
# 连续失败时不要每 2 秒重试一次：那样会把 CPU 打满。失败后按这个节拍退。
WATCHDOG_RETRY_S = 15.0
# netstat / schtasks / tasklist 的输出是控制台代码页（中文系统即 GBK），
# 而 Python 3.13 在 UTF-8 mode 下 subprocess 默认用 UTF-8 解码，会抛
# UnicodeDecodeError 并被 except 吞掉 —— 曾导致"停止网关"永远报找不到进程。
WIN_ENC = "gbk"

VALID_LEVELS = ["off", "minimal", "low", "medium", "high", "xhigh", "max"]

# 非对话模型的名字特征
NON_CHAT_NAME_PATTERNS = ("image", "video", "embedding", "reranker", "bge-m3")
# 上游 tags 里的生成类标记
NON_CHAT_TAGS = {
    "text-to-image", "image-to-image", "text-to-video", "image-to-video",
}


def is_chat_model(model_id: str, tags=None) -> bool:
    """这个上游模型能不能用于文本对话。

    dsh 只有对话界面，图像 / 视频 / embedding / reranker 塞进去只会在模型
    选择器里占位，一选就报错。这里用两道判据，命中任一即排除。

    实测 48 个模型里命中 16 个，而它们的 metadata 里 vendor 字段全部缺失，
    和名字判据完全重合 —— 两个独立信号互相印证，不是靠猜名字。
    """
    low = str(model_id or "").lower()
    if any(p in low for p in NON_CHAT_NAME_PATTERNS):
        return False
    if tags and set(str(t) for t in tags) & NON_CHAT_TAGS:
        return False
    return True


def log(msg: str):
    """pythonw 下没有 stdout，日志一律落文件。"""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass
    try:
        if sys.stdout:
            print(line, flush=True)
    except Exception:
        pass


# ---------------------------------------------------------------- 配置读取

def read_env() -> dict:
    for candidate in (ROOT / "codebuddy2api" / ".env", ROOT / ".env"):
        if candidate.exists():
            data = {}
            for line in candidate.read_text(encoding="utf-8", errors="replace").splitlines():
                m = re.match(r"^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$", line)
                if m:
                    data[m.group(1)] = m.group(2).strip('"').strip("'")
            return data
    return {}


ENV = read_env()
BASE_URL = "http://127.0.0.1:" + ENV.get("CODEBUDDY2API_PORT", "8787")
API_KEY = ENV.get("CODEBUDDY2API_KEY", "")
DSH_HOME = Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh"))
PROFILE = os.environ.get("WB_PROFILE", "desktop")

CREATE_NEW_CONSOLE = 0x00000010 if os.name == "nt" else 0


def auth_dir() -> Path:
    """网关的数据目录（凭证 + sqlite）。.env 里可能是 ./auth2 这种相对路径。"""
    raw = (ENV.get("CODEBUDDY2API_AUTH_PATH")
           or ENV.get("CODEBUDDY_AUTH_DIR")
           or "./auth").strip()
    p = Path(raw)
    if p.is_absolute():
        return p
    rel = raw[2:] if raw[:2] in ("./", ".\\") else raw
    return (ROOT / "codebuddy2api" / rel).resolve()


def auth_state() -> dict:
    """凭证是否就位。网关起来了但没凭证时 /v1/models 会是空列表。"""
    d = auth_dir()
    names = []
    try:
        if d.is_dir():
            names = sorted(f.stem for f in d.iterdir() if f.suffix == ".info")
    except Exception as exc:
        return {"dir": str(d), "count": 0, "loggedIn": False,
                "names": [], "error": str(exc)}
    return {"dir": str(d), "count": len(names), "loggedIn": bool(names),
            "names": names[:5]}


class _Response:
    """最小响应对象，只实现控制台用到的那几个方法。"""

    __slots__ = ("status_code", "content")

    def __init__(self, status_code: int, content: bytes):
        self.status_code = status_code
        self.content = content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            # 网关的错误体里写着人话（例如 409「凭证维护正在执行，请稍后刷新列表核验」），
            # 只报 "HTTP 409" 等于把唯一的线索扔了 —— 用户只会看到一串状态码。
            raise RuntimeError(_error_text(self))

    def error_detail(self) -> str:
        """网关返回的错误说明，取不到就退回状态码。"""
        return _error_text(self)


def _error_text(response) -> str:
    """从网关的错误响应里抽出可读的一句话。"""
    try:
        body = response.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        for key in ("detail", "message", "error"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                inner = value.get("message")
                if isinstance(inner, str) and inner.strip():
                    return inner.strip()
    text = (getattr(response, "text", "") or "").strip()
    if text and len(text) <= 200 and "<" not in text:
        return text
    return f"HTTP {response.status_code}"


def _timeout_seconds(t):
    """requests 接受 (连接, 读取) 元组，urllib 只吃单值，取后者。"""
    if isinstance(t, (tuple, list)):
        return float(t[-1]) if t else None
    return t


class _HttpClient:
    """极简 HTTP 客户端，只用标准库。

    刻意不用 requests：跑控制台的不一定是项目 venv 里那个 python，
    requests 未必装了。之前 fetch_upstream_catalog 就是被 ModuleNotFoundError
    静默吞掉，表现成"上游能力全 0"，排查了很久。

    自带 CookieJar：调用 /admin/credentials 这类接口要先 POST /admin/session
    拿会话，没有 Cookie 支持就没法读账号池。
    """

    def __init__(self):
        # 空 ProxyHandler = 不走系统代理，本地回环不能被梯子接管
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self._jar),
        )

    def request(self, method, url, headers=None, json=None, data=None, timeout=None):
        hdrs = dict(headers or {})
        body = data
        if json is not None:
            import json as _json
            body = _json.dumps(json).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with self._opener.open(req, timeout=_timeout_seconds(timeout)) as resp:
                return _Response(resp.status, resp.read())
        except urllib.error.HTTPError as exc:
            return _Response(exc.code, exc.read())

    def get(self, url, headers=None, params=None, timeout=None):
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        return self.request("GET", url, headers=headers, timeout=timeout)

    def post(self, url, headers=None, json=None, data=None, timeout=None):
        return self.request("POST", url, headers=headers, json=json, data=data, timeout=timeout)

    def patch(self, url, headers=None, json=None, timeout=None):
        return self.request("PATCH", url, headers=headers, json=json, timeout=timeout)

    def delete(self, url, headers=None, params=None, timeout=None):
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        return self.request("DELETE", url, headers=headers, timeout=timeout)


_http = None


def session() -> _HttpClient:
    global _http
    if _http is None:
        _http = _HttpClient()
    return _http


def patch_path() -> Path | None:
    root = DSH_HOME / "profiles"
    if not root.exists():
        return None
    target = root / PROFILE
    if not target.exists():
        dirs = sorted([d for d in root.iterdir() if d.is_dir()])
        if len(dirs) != 1:
            return None
        target = dirs[0]
    f = target / "cordis.patch.yml"
    return f if f.exists() else None


# ---------------------------------------------------------------- 进程状态

def dsh_processes() -> list:
    if os.name != "nt":
        return []
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq DSH NEXT.exe", "/NH"],
            capture_output=True, text=True, encoding=WIN_ENC, errors="replace",
            timeout=10,
            creationflags=NO_WINDOW,
        ).stdout
        return [ln for ln in out.splitlines() if "DSH NEXT" in ln]
    except Exception:
        return []


def gateway_alive() -> bool:
    try:
        r = session().get(BASE_URL + "/health", timeout=1.5)
        return r.status_code == 200
    except Exception:
        return False


def wait_gateway(seconds: float) -> bool:
    """Poll /health until the gateway answers or the deadline passes."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if gateway_alive():
            return True
        time.sleep(0.5)
    return False


def gateway_pid() -> int | None:
    port = BASE_URL.rsplit(":", 1)[-1]
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True, text=True, encoding=WIN_ENC, errors="replace",
            timeout=10, creationflags=NO_WINDOW,
        ).stdout
        for line in out.splitlines():
            if f"127.0.0.1:{port}" in line and "LISTENING" in line:
                return int(line.split()[-1])
    except Exception:
        pass
    return None


def autostart_on() -> bool:
    """计划任务注册后会落一个 XML，读它比 schtasks /query 快一个数量级。"""
    try:
        task_file = Path(os.environ["SystemRoot"]) / "System32" / "Tasks" / TASK_NAME
        if task_file.exists():
            return True
    except Exception:
        pass
    try:
        r = subprocess.run(
            ["schtasks", "/query", "/tn", TASK_NAME],
            capture_output=True, text=True, encoding=WIN_ENC, errors="replace",
            timeout=10, creationflags=NO_WINDOW,
        )
        return r.returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------- 网关数据

def login_admin() -> str:
    r = session().post(
        BASE_URL + "/admin/session",
        json={"username": "admin", "password": API_KEY},
        headers={"Origin": BASE_URL, "Referer": BASE_URL + "/dashboard"},
        timeout=15,
    )
    r.raise_for_status()
    return r.json()["csrf_token"]


def fetch_billing():
    try:
        r = session().get(
            BASE_URL + "/v1/dashboard/billing/subscription",
            headers={"Authorization": "Bearer " + API_KEY}, timeout=15,
        )
        if r.status_code != 200:
            return None
        d = r.json()
        return {
            "remaining": float(d.get("codebuddy_credits_remaining") or 0),
            "used": float(d.get("codebuddy_credits_used") or 0),
            "cny": float(d.get("codebuddy_balance_cny") or 0),
        }
    except Exception:
        return None


def fetch_usage(days: int):
    try:
        csrf = login_admin()
        r = session().get(
            BASE_URL + "/admin/dashboard",
            params={"days": days, "granularity": "auto"},
            headers={"Origin": BASE_URL, "Referer": BASE_URL + "/dashboard",
                     "X-CSRF-Token": csrf},
            timeout=40,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        return {"error": str(exc)}


def fetch_upstream_catalog() -> dict:
    """上游模型能力：{id: {efforts, defEffort, defCw, cwOptions, maxIn, maxOut, canDisable}}

    实测结构（2026-11，48 个模型）：

      row.limits.maxInputTokens          = {state, value}   48/48 都有
      row.limits.maxOutputTokens         = {state, value}   48/48 都有
      row.capabilities.thinking_disable  = "supported" / "unsupported"
      row.metadata_by_profile[<p>][0]    = meta
        meta.maxInputTokens / maxOutputTokens / maxAllowedSize   int，约 33 个有
        meta.contextWindow   = {defaultLength, supportedLengths}  16 个有
        meta.reasoning       = {defaultEffort, supportedEfforts, canDisableThinking}
                               约 14 个有；其余只有 {effort}，
                               那个是当前生效档位，不是可选列表，不能当 supportedEfforts 用
        meta.credits         = "x0.69" 字符串；row.credits 是已解析的 float
        meta.tags            = ["badge:限时免费:#FF0000"] 这类官方促销标签
        row.credits          = None 表示上游没给倍率（auto / 生图 / embedding），
                               不能当成 0 倍率免费
    """
    try:
        r = session().get(
            BASE_URL + "/v1/models",
            headers={"Authorization": "Bearer " + API_KEY}, timeout=(2, 25),
        )
        r.raise_for_status()
        rows = r.json().get("data") or []
    except Exception as exc:
        # 以前这里静默 return {}，结果上游能力全变 0，排查了半天
        log(f"catalog: 读上游模型失败 {type(exc).__name__}: {exc}")
        return {}

    def _val(node) -> int:
        """{state, value} 和裸数字都归一成 int。"""
        if isinstance(node, dict):
            node = node.get("value")
        try:
            return int(node or 0)
        except (TypeError, ValueError):
            return 0

    out = {}
    for row in rows:
        by_profile = row.get("metadata_by_profile") or {}
        meta = {}
        if by_profile:
            first = next(iter(by_profile.values()))
            if isinstance(first, list) and first:
                meta = first[0] or {}
            elif isinstance(first, dict):
                meta = first

        limits = row.get("limits") or {}
        caps = row.get("capabilities") or {}

        ctx = meta.get("contextWindow")
        if isinstance(ctx, dict):
            def_cw = int(ctx.get("defaultLength") or 0)
            cw_options = sorted({int(x) for x in (ctx.get("supportedLengths") or []) if x})
        else:
            def_cw, cw_options = _val(ctx), []

        max_in = _val(meta.get("maxInputTokens")) or _val(limits.get("maxInputTokens"))
        max_out = _val(meta.get("maxOutputTokens")) or _val(limits.get("maxOutputTokens"))

        # 没单独声明 contextWindow 的模型，用 maxAllowedSize / 输入上限当窗口
        if not def_cw:
            def_cw = _val(meta.get("maxAllowedSize")) or max_in
        if not cw_options and def_cw:
            cw_options = [def_cw]

        reasoning = meta.get("reasoning") or {}
        efforts = [e for e in (reasoning.get("supportedEfforts") or []) if e in VALID_LEVELS]
        def_effort = reasoning.get("defaultEffort") or reasoning.get("effort") or ""
        can_disable = (
            bool(reasoning.get("canDisableThinking"))
            or str(caps.get("thinking_disable") or "").lower() == "supported"
        )

        out[str(row.get("id"))] = {
            "efforts": efforts,
            "defEffort": str(def_effort),
            "defCw": def_cw,
            "cwOptions": cw_options,
            "maxIn": max_in,
            "maxOut": max_out,
            "canDisable": can_disable,
            "tags": [str(t) for t in (meta.get("tags") or [])],
            "vendor": str(meta.get("vendor") or ""),
            "chat": is_chat_model(str(row.get("id")), meta.get("tags")),
            # 拥挤度不在模型目录里，是网关另外向上游 /v2/chat/busy 取的，
            # 拼进 /v1/models 每一条。取不到时网关给 unknown，这里如实透传。
            "busy": str(row.get("busy_level") or "unknown"),
            "busyLabel": str(row.get("busy_label") or "未知"),
            # 倍率 = 这一轮扣多少积分。None 是「上游没声明」，不是免费；
            # 控制台要区分「免费 0x」和「未声明」，否则会把 auto 误标成 0 倍率。
            "credits": row.get("credits"),
            # 官方促销标签原样带来（如 badge:限时免费:#FF0000），界面上照抄即可，
            # 不自己判断哪些模型在促销——那是上游随时会改的数据。
            "badges": [t for t in (meta.get("tags") or []) if str(t).startswith("badge:")],
            # 原始 tags 给 is_chat_model() 做第二道判据（图像/视频/embedding 的排除标签）。
            "tags": [str(t) for t in (meta.get("tags") or [])],
        }
    return out


# ---------------------------------------------------------------- patch 读写

def load_patch_doc(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def find_llm_entry(doc) -> dict | None:
    if not isinstance(doc, list):
        return None
    for item in doc:
        if isinstance(item, dict) and item.get("id") == "llm-pi-ai":
            return item
    return None


def read_wb_models(path: Path):
    """返回 (models, provider_dict)。"""
    doc = load_patch_doc(path)
    entry = find_llm_entry(doc)
    if not entry:
        return [], None
    providers = (entry.get("config") or {}).get("providers") or {}
    wb = providers.get("wb") or {}
    return list(wb.get("models") or []), wb


def locate_models_block(lines: list) -> dict | None:
    entry = -1
    for i, line in enumerate(lines):
        if re.match(r"^\s*-\s*id:\s*llm-pi-ai\s*$", line):
            entry = i
            break
    if entry < 0:
        return None

    m_idx = -1
    m_indent = 8
    for i in range(entry + 1, len(lines)):
        line = lines[i]
        if not line.strip():
            continue
        if re.match(r"^\s*-\s*id:", line):
            break
        m = re.match(r"^(\s*)models:\s*$", line)
        if m:
            m_idx = i
            m_indent = len(m.group(1))
            break
    if m_idx < 0:
        return None

    end = len(lines)
    for i in range(m_idx + 1, len(lines)):
        line = lines[i]
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= m_indent:
            end = i
            break
    return {"models": m_idx, "indent": m_indent, "end": end}


def render_models_block(models: list, indent: int) -> list:
    pad = " " * indent
    item = " " * (indent + 2)
    field = " " * (indent + 4)
    sub = " " * (indent + 6)
    out = [pad + "models:"]
    for m in models:
        out.append(item + "- id: " + str(m["id"]))
        out.append(field + "name: " + str(m.get("name") or m["id"]))
        if m.get("contextWindow"):
            out.append(field + f"contextWindow: {int(m['contextWindow'])}")
        if m.get("maxTokens"):
            out.append(field + f"maxTokens: {int(m['maxTokens'])}")
        efforts = [e for e in VALID_LEVELS if e in (m.get("reasoningEfforts") or [])]
        if efforts:
            out.append(field + "reasoningEfforts:")
            for level in efforts:
                out.append(sub + f"{level}: {level}")
    return out


def write_wb_models(path: Path, models: list) -> dict:
    text = path.read_text(encoding="utf-8")
    lines = text.split("\n")
    block = locate_models_block(lines)
    if not block:
        raise RuntimeError("patch 里找不到 llm-pi-ai 的 models 块")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(path.name + f".{stamp}.bak")
    backup.write_bytes(path.read_bytes())

    head = lines[: block["models"]]
    tail = lines[block["end"]:]
    merged = head + render_models_block(models, block["indent"]) + tail
    new_text = "\n".join(merged)
    if not new_text.endswith("\n"):
        new_text += "\n"
    path.write_text(new_text, encoding="utf-8")

    # 回读校验
    doc = load_patch_doc(path)
    entry = find_llm_entry(doc)
    got = ((entry or {}).get("config") or {}).get("providers", {}).get("wb", {}).get("models") or []
    return {
        "ok": len(got) == len(models),
        "count": len(got),
        "expected": len(models),
        "backup": backup.name,
    }


# ---------------------------------------------------------------- 业务组装

def api_status() -> dict:
    up = gateway_alive()
    dsh = dsh_processes()
    payload = {
        "gateway": {"up": up, "baseUrl": BASE_URL, "pid": gateway_pid() if up else None},
        "dsh": {"running": bool(dsh), "count": len(dsh)},
        "autostart": autostart_on(),
        "billing": fetch_billing() if up else None,
        "auth": auth_state(),
        "patch": str(patch_path() or ""),
        "version": app_version(),
    }
    return payload


def app_version() -> str:
    """前端拿它自检：改了 index.html 后页面会自己重新加载。"""
    try:
        return str(int((WEB_DIR / "index.html").stat().st_mtime))
    except Exception:
        return "0"


def api_models() -> dict:
    path = patch_path()
    if not path:
        return {"error": "找不到 cordis.patch.yml", "models": []}
    models, provider = read_wb_models(path)
    upstream = fetch_upstream_catalog()

    rows = []
    seen = set()
    for m in models:
        mid = str(m.get("id"))
        seen.add(mid)
        cap = upstream.get(mid) or {}
        rows.append({
            "id": mid,
            "name": m.get("name") or mid,
            "contextWindow": m.get("contextWindow") or 0,
            "maxTokens": m.get("maxTokens") or 0,
            "efforts": list((m.get("reasoningEfforts") or {}).keys()),
            "upstream": cap,
            "inConfig": True,
            "chat": is_chat_model(mid, cap.get("tags")),
            "busy": cap.get("busy") or "unknown",
            "busyLabel": cap.get("busyLabel") or "未知",
            "credits": cap.get("credits"),
            "badges": cap.get("badges") or [],
        })

    # 上游有、配置里没有的：只列对话模型。图像/视频/embedding 列出来也只是噪音，
    # 勾了也用不了，所以直接不进候选。
    for mid, cap in upstream.items():
        if mid in seen:
            continue
        if not is_chat_model(mid, cap.get("tags")):
            continue
        rows.append({
            "id": mid,
            "name": mid,
            "contextWindow": 0,
            "maxTokens": 0,
            "efforts": [],
            "upstream": cap,
            "inConfig": False,
            "chat": True,
            "busy": cap.get("busy") or "unknown",
            "busyLabel": cap.get("busyLabel") or "未知",
            "credits": cap.get("credits"),
            "badges": cap.get("badges") or [],
        })

    return {
        "models": rows,
        "provider": {
            "displayName": provider.get("displayName") if provider else "",
            "baseURL": provider.get("baseURL") if provider else "",
            "api": provider.get("api") if provider else "",
        },
        "upstreamAvailable": bool(upstream),
        "patch": str(path),
        "levels": VALID_LEVELS,
        "newCount": sum(1 for r in rows if not r["inConfig"]),
        "nonChatCount": sum(1 for r in rows if not r["chat"]),
        "busyCounts": {level: sum(1 for r in rows if r["busy"] == level)
                       for level in ("idle", "normal", "busy", "congested", "unavailable", "unknown")},
    }


def api_usage(days: int) -> dict:
    if not gateway_alive():
        return {"error": "网关没在运行"}
    data = fetch_usage(days)
    billing = fetch_billing()
    return {"dashboard": data, "billing": billing, "days": days}


def api_sync(body: dict) -> dict:
    path = patch_path()
    if not path:
        return {"ok": False, "error": "找不到 cordis.patch.yml"}

    if dsh_processes() and not body.get("force"):
        return {"ok": False, "needConfirm": True,
                "error": "dsh 正在运行，写入会被它覆盖。请先完全退出 dsh。"}

    incoming = {str(item["id"]): item for item in body.get("models") or []}
    current, _ = read_wb_models(path)
    current_ids = {str(m.get("id")) for m in current}

    merged = []
    dropped = 0
    for m in current:
        mid = str(m.get("id"))
        # 配置里遗留的图像/视频/embedding 模型，顺手清掉 —— 它们在 dsh 里
        # 只会占个位置，一选就报错。
        if not is_chat_model(mid):
            dropped += 1
            continue
        base = {"id": mid, "name": m.get("name") or mid,
                "contextWindow": m.get("contextWindow") or 0,
                "maxTokens": m.get("maxTokens") or 0,
                "reasoningEfforts": list((m.get("reasoningEfforts") or {}).keys())}
        if mid in incoming:
            patch_item = incoming[mid]
            base["contextWindow"] = int(patch_item.get("contextWindow") or 0)
            base["maxTokens"] = int(patch_item.get("maxTokens") or 0)
            base["reasoningEfforts"] = [e for e in VALID_LEVELS
                                        if e in (patch_item.get("efforts") or [])]
        merged.append(base)

    # 只增不减：incoming 里带了配置中没有的（用户勾了"新增"），追加到末尾
    added = 0
    for mid, item in incoming.items():
        if mid in current_ids:
            continue
        if not is_chat_model(mid):
            continue
        merged.append({
            "id": mid,
            "name": mid,
            "contextWindow": int(item.get("contextWindow") or 0),
            "maxTokens": int(item.get("maxTokens") or 0),
            "reasoningEfforts": [e for e in VALID_LEVELS if e in (item.get("efforts") or [])],
        })
        added += 1

    if not merged:
        return {"ok": False, "error": "过滤后一个模型都不剩了，已放弃写入"}

    result = write_wb_models(path, merged)
    result["path"] = str(path)
    result["added"] = added
    result["dropped"] = dropped
    return result


def _win_quote(arg: str) -> str:
    """Quote one argv element the way CreateProcess expects."""
    if arg and not any(ch in arg for ch in ' \t"'):
        return arg
    out = ['"']
    backslashes = 0
    for ch in arg:
        if ch == "\\":
            backslashes += 1
        elif ch == '"':
            out.append("\\" * (backslashes * 2 + 1))
            out.append('"')
            backslashes = 0
        else:
            out.append("\\" * backslashes)
            out.append(ch)
            backslashes = 0
    out.append("\\" * (backslashes * 2))
    out.append('"')
    return "".join(out)


def _ps_quote(text: str) -> str:
    """Single-quote a literal for PowerShell."""
    return "'" + text.replace("'", "''") + "'"


def launch_outside_job(argv: list, cwd: Path) -> tuple:
    """Start a process that is NOT a member of this process's Job object.

    dsh 用私有 Job 托管它启动的进程，并且这个 Job 带 KILL_ON_JOB_CLOSE：
    实测 limitFlags=0x00002000、BREAKAWAY_OK 未授予。后果有两层——

      1. 从这里 Popen 出去的网关一定加入同一个 Job，dsh 一退出、Job 句柄关闭，
         网关就被系统杀掉（没有崩溃记录，因为它收到的是终止而不是异常）。
      2. CREATE_BREAKAWAY_FROM_JOB 被拒（WinError 5），代码层面逃不出去。

    唯一的出路是让**别的进程**去创建它。Win32_Process.Create 由 WmiPrvSE.exe
    执行，WmiPrvSE 不在这个 Job 里，所以新建的进程谁也不继承 —— 实测这样起的
    监视器在 dsh 关掉后依然存活。返回 (pid, 说明) 或 (None, 失败原因)。
    """
    if os.name != "nt":
        return None, "非 Windows"
    command_line = " ".join(_win_quote(a) for a in argv)
    script = (
        "$ErrorActionPreference='Stop';"
        "$r=Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        "-Arguments @{CommandLine=" + _ps_quote(command_line) +
        ";CurrentDirectory=" + _ps_quote(str(cwd)) + "};"
        "if($r.ReturnValue -eq 0){$r.ProcessId}else{-1}"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, encoding=WIN_ENC, errors="replace",
            timeout=40, creationflags=NO_WINDOW,
        )
    except OSError as exc:
        return None, f"调不动 WMI（{exc.strerror or exc}）"
    except subprocess.TimeoutExpired:
        return None, "WMI 建进程超时"
    text = (proc.stdout or "").strip().splitlines()
    new_pid = 0
    if text:
        try:
            new_pid = int(text[-1].strip())
        except ValueError:
            new_pid = 0
    if new_pid > 0:
        return new_pid, "wmi"
    detail = (proc.stderr or proc.stdout or "").strip().splitlines()
    return None, detail[0] if detail else f"WMI 返回 {proc.returncode}"


def _venv_python(windowless: bool = True):
    """Path to the gateway's own interpreter, or None when the venv is missing."""
    base = ROOT / "codebuddy2api" / ".venv" / "Scripts"
    names = ("pythonw.exe", "python.exe") if windowless else ("python.exe",)
    for name in names:
        candidate = base / name
        if candidate.exists():
            return candidate
    return None


def gateway_start() -> dict:
    """Start the gateway; shared by the toolbar button, autostart and the watchdog."""
    with START_LOCK:
        # 拿到锁之后再判一次：等锁的这段时间里别人可能已经起好了。
        if gateway_alive():
            return {"ok": True, "already": True}
        return _spawn_gateway()


def _spawn_gateway() -> dict:
    """Fork the gateway and wait for /health. The caller holds START_LOCK."""

    # 首选直接调 venv 的解释器，不经 powershell。
    # 实测：Popen(powershell -File start.ps1) 在 DETACHED 模式下起不来
    # （日志一个字都不写），而 Popen(pythonw converter.py) 两秒就监听。
    # start.ps1 的价值只在首次部署（找 Python、建 venv、装依赖），
    # 运行期没必要每次绕一层 shell。
    py = _venv_python()
    if py is not None:
        argv = [str(py), "converter.py"]
        cwd = ROOT / "codebuddy2api"
        via = "pythonw"
    else:
        script = ROOT / "start.ps1"
        if not script.exists():
            return {"ok": False, "error": "找不到 codebuddy2api\\.venv 和 start.ps1，无法启动"}
        argv = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(script), "-SkipInstall"]
        cwd = ROOT
        via = "start.ps1"

    log(f"starting gateway via {via}")
    # pythonw 无控制台，但仍然给它一个真实句柄，避免 sys.stdout 为 None；
    # 追加模式，别把上一次的启动记录截断掉。
    try:
        sink = open(APP_DIR / "gateway.log", "ab")
        sink.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} console 启动网关 =====\n".encode("utf-8"))
        sink.flush()
    except OSError as exc:
        log(f"打不开 gateway.log：{exc}")
        sink = subprocess.DEVNULL

    flags = DETACHED | NEW_GROUP
    try:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), creationflags=flags,
            stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        )
    except OSError:
        log("detached launch refused, falling back to attached")
        try:
            proc = subprocess.Popen(
                argv, cwd=str(cwd), creationflags=NO_WINDOW,
                stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            )
        except OSError as exc:
            log(f"launch failed: {exc!r}")
            return {"ok": False,
                    "error": f"启动器起不来：{exc.strerror or exc}。"
                             "常见原因是安全软件拦了子进程，或当前进程权限不足。"}
    if hasattr(sink, "close"):
        sink.close()   # 子进程已继承句柄，父进程这边可以放手
    log(f"gateway launcher pid={proc.pid} (via {via})")
    if not wait_gateway(ATTACHED_WAIT_S):
        log(f"gateway did not answer on 8787 within {ATTACHED_WAIT_S:.0f}s")
        return {"ok": False, "pid": proc.pid,
                "error": "启动器已拉起，但 8787 在预期时间内没有应答；看 app/gateway.log 的尾部"}
    return {"ok": True, "pid": proc.pid, "detached": True, "via": via}


def api_gateway(body: dict) -> dict:
    action = body.get("action")
    if action == "stop":
        _WD_PAUSED["on"] = True      # 手动停的，守护线程别再拉起来
        pid = gateway_pid()
        if not pid:
            return {"ok": False, "error": "找不到监听进程"}
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=15, creationflags=NO_WINDOW)
        except OSError as exc:
            return {"ok": False, "error": f"停不掉（{exc.strerror}）"}
        time.sleep(1)
        return {"ok": not gateway_alive()}

    if action == "start":
        _WD_PAUSED["on"] = False     # 手动启动等于重新接管
        return gateway_start()
    return {"ok": False, "error": "未知动作"}


def api_autostart(body: dict) -> dict:
    on = bool(body.get("on"))
    if on:
        script = ROOT / "start.ps1"
        cmd = [
            "schtasks", "/create", "/tn", TASK_NAME, "/f",
            "/tr", f'powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{script}"',
            "/sc", "onlogon",
        ]
    else:
        cmd = ["schtasks", "/delete", "/tn", TASK_NAME, "/f"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding=WIN_ENC, errors="replace", timeout=30,
                           creationflags=NO_WINDOW)
    except OSError as exc:
        return {"ok": False, "on": not on,
                "error": f"调不动计划任务（{exc.strerror or exc}）。"
                         "如果是权限问题，用管理员身份开一次电源选项，或手动在任务计划程序里建。"}
    if r.returncode == 0:
        return {"ok": True, "on": on}
    detail = (r.stderr or r.stdout or "").strip().splitlines()
    return {"ok": False, "on": not on,
            "error": detail[0] if detail else f"退出码 {r.returncode}"}


def api_login() -> dict:
    """弹一个带控制台的窗口跑 login.cmd，浏览器会自己打开扫码页。

    单独开窗口是刻意的：扫码要等几十秒，还要让用户看到"登录成功"的提示，
    塞进这个无窗口进程里就看不见了。
    """
    script = ROOT / "login.cmd"
    if not script.exists():
        return {"ok": False, "error": "login.cmd 不存在，重新拉一次项目文件"}
    if auth_state()["loggedIn"]:
        return {"ok": True, "already": True,
                "message": "已经有凭证了，直接点启动网关即可"}
    try:
        subprocess.Popen(
            ["cmd.exe", "/c", str(script)],
            cwd=str(ROOT),
            creationflags=CREATE_NEW_CONSOLE,
            close_fds=True,
        )
    except OSError as exc:
        log(f"login: 拉起失败 {exc}")
        return {"ok": False,
                "error": f"拉不起扫码窗口（{exc.strerror or exc}）。"
                         "可以直接双击项目里的 login.cmd。"}
    log("login: 已打开扫码窗口")
    return {"ok": True, "message": "扫码窗口已打开，用手机扫码后等它提示成功"}


# ---------------------------------------------------------------- 账号池
#
# codebuddy2api 本身就是号池：凭证目录里每个 *.info 是一个账号，请求时按
# 账号令牌里的 domain/issuer 自动路由到对应的上游（见 app/site_routing.py）：
#
#   cn-cli    -> https://copilot.tencent.com    国内 CodeBuddy
#   cn-work   -> https://www.workbuddy.cn       国内 WorkBuddy
#   intl-cli  -> https://www.codebuddy.ai       国际 CodeBuddy
#   intl-work -> https://www.workbuddy.ai       国际 WorkBuddy
#
# 所以国内号和国际号可以混在一个池子里，选号时 region=None 不按区域过滤。
# 调度策略（converter.py pick）：零费率优先 -> 同 key 粘性 -> 轮询 -> 积分快过期优先。

SITE_LABELS = {
    "cn-cli": "国内 CodeBuddy",
    "cn-work": "国内 WorkBuddy",
    "intl-cli": "国际 CodeBuddy",
    "intl-work": "国际 WorkBuddy",
}

LOGIN_SITES = {
    "cn": "国内 CodeBuddy",
    "intl": "国际 WorkBuddy",
    "intl-codebuddy": "国际 CodeBuddy",
}

_csrf = {"token": "", "at": 0.0}


def admin_token(force: bool = False) -> str:
    """管理会话的 csrf，10 分钟内复用。"""
    now = time.time()
    if not force and _csrf["token"] and now - _csrf["at"] < 600:
        return _csrf["token"]
    token = login_admin()
    _csrf["token"] = token
    _csrf["at"] = now
    return token


def _admin_headers(csrf: str) -> dict:
    return {
        "Origin": BASE_URL,
        "Referer": BASE_URL + "/dashboard",
        "X-CSRF-Token": csrf,
    }


def _preferred_identity() -> str:
    """当前被指定为消耗来源的账号指纹；读不到就当作自动。"""
    try:
        csrf = admin_token()
        r = session().get(
            BASE_URL + "/admin/routing-preference",
            headers=_admin_headers(csrf), timeout=10,
        )
        if r.status_code in (401, 403):
            r = session().get(
                BASE_URL + "/admin/routing-preference",
                headers=_admin_headers(admin_token(force=True)), timeout=10,
            )
        if r.status_code != 200:
            return ""
        return str(r.json().get("identity") or "")
    except Exception:
        return ""


def _cooldown_rows(raw) -> list:
    """把网关的 per-model 冷却明细整理成前端能直接显示的行。

    网关 `admin_credential_inventory()` 返回的 `cooldowns` 是
    `[{"model": "...", "until": epoch, "remaining_seconds": N}]`，是上游回 429 / 模型
    限制码之后记的倒计时，不是额度。到点自动解除，所以这里只保留还没过期的行，
    并把秒数压成「N 分钟后」这种人话，前端不必再算一次。
    """
    rows = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        seconds = int(item.get("remaining_seconds") or 0)
        if seconds <= 0:
            # 网关已经算过 deadline > now，这里再挡一道：倒计时走完的别留在界面上。
            continue
        model = str(item.get("model") or "未知模型")
        wait = (f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"
                if seconds >= 3600 else
                f"{seconds // 60}m" if seconds >= 60 else f"{seconds}s")
        rows.append({"model": model, "seconds": seconds, "wait": wait})
    rows.sort(key=lambda r: r["seconds"])
    return rows


def _travel_row(t: dict) -> dict:
    """把网关的 travel 快照压成前端能直接显示的一句话。

    猫猫派遣有四种正常形态（还没领 / 旅行中 / 今日已派完 / 出错了），
    前端只知道 message 是不够的——它还要决定显示成灰字提示还是红色告警。

    注意顺序：`buddy_blocked` 的响应也带 `ok: false`，但它是"还没领猫猫"
    这个可解释的状态，不是维护故障，所以必须先于通用失败分支判断。
    """
    if not t:
        return {"state": "unknown", "label": "未查询", "message": "", "bad": False}
    if t.get("buddy_blocked"):
        return {"state": "blocked", "label": "猫猫未领取",
                "message": str(t.get("message") or "新手任务未完成，领不到猫猫"), "bad": True}
    if not t.get("ok"):
        return {"state": "error", "label": "派遣异常",
                "message": str(t.get("message") or t.get("reason") or "未知原因"), "bad": True}
    if t.get("departed"):
        where = str(t.get("location_name") or "路上")
        back = int(t.get("remaining_seconds") or 0)
        reward = t.get("reward_credit") or 0
        parts = [f"已派出·{where}"]
        if back:
            parts.append(f"{back // 3600}h{(back % 3600) // 60:02d}m 后回" if back >= 3600 else f"{back // 60}m 后回")
        if reward:
            parts.append(f"+{reward} 分")
        return {"state": "traveling", "label": "猫猫派遣中",
                "message": "，".join(parts), "bad": False}
    if t.get("daily_limit_reached"):
        return {"state": "done", "label": "今日已派完",
                "message": str(t.get("message") or "今日派遣已达上限"), "bad": False}
    return {"state": "idle", "label": "待派遣",
            "message": str(t.get("message") or ""), "bad": False}


def api_accounts() -> dict:
    """账号池概览。"""
    if not gateway_alive():
        return {"ok": False, "error": "网关没在跑，读不到账号池", "accounts": []}

    try:
        csrf = admin_token()
        r = session().get(
            BASE_URL + "/admin/credentials",
            headers=_admin_headers(csrf), timeout=20,
        )
        if r.status_code in (401, 403):
            csrf = admin_token(force=True)
            r = session().get(
                BASE_URL + "/admin/credentials",
                headers=_admin_headers(csrf), timeout=20,
            )
        r.raise_for_status()
        raw = r.json().get("credentials") or []
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "accounts": []}

    preferred = _preferred_identity()
    rows = []
    for c in raw:
        credit = c.get("credits") or {}
        segments = credit.get("segments") or []
        stamps = [s.get("expires_at") for s in segments if s.get("expires_at")]
        # `0 分` 和「还没探过」是两回事，别让前端靠 `!credits && !segments` 去猜。
        # 账本探过一次就会留下 fetched_at / count；上限用完时 credits=0、segments=[]
        # 但这两个标记仍在。以前后端把两者都压成 0.0，前端就把「真没额度」误显示成
        # 「探额中…」，还会一直轮询。现在显式给一个布尔，前端照着渲染即可。
        probed = bool(credit.get("fetched_at")) or bool(credit.get("count"))
        profile = str(c.get("profile") or "")
        checkin = c.get("checkin") or {}
        rows.append({
            "id": c.get("id") or "",
            "name": c.get("name") or "",
            # 网关从上游拿得到昵称，界面上拿它当标题，比 UUID 前缀好认得多。
            "nickname": str(c.get("nickname") or ""),
            "profile": profile,
            "site": c.get("site") or "",
            "siteLabel": SITE_LABELS.get(profile, profile or "未知"),
            "enabled": bool(c.get("enabled")),
            "credits": round(float(credit.get("credits") or 0), 2),
            # True = 网关已经向上游探过一次；False = 刚进池子、还没探，前端显示「探额中…」。
            # 额度真实为 0 时 probed 仍是 True，会照常显示「0 分」。
            "probed": probed,
            "segments": len(segments),
            "expiresAt": int(min(stamps)) if stamps else 0,
            "autoCheckin": bool(c.get("auto_checkin")),
            "checkinState": str(checkin.get("state") or "unknown"),
            "checkinMessage": str(checkin.get("message") or ""),
            # 健康度是网关对上游的判定，受限标记来自风控回执，两者都直接影响能不能被选中。
            "health": str(c.get("health") or ""),
            "restricted": bool(c.get("restricted")),
            "autoDisabled": bool(c.get("auto_disabled")),
            # 冷却剩余秒数：health=circuit_open 时前端要显示"还要等多久"。
            "cooldownRemaining": int(c.get("cooldown_remaining") or 0),
            # 按模型的 429 / 限制码冷却。网关已经带在 /admin/credentials 里，
            # 以前没往前端送，用户只能翻日志才知道"为什么这个号不用 glm-5.3"。
            "modelCooldowns": _cooldown_rows(c.get("cooldowns")),
            # 猫猫派遣是签到之后自动跑的一步，失败时额度照常入账但猫猫领不到，
            # 界面上必须看得见，否则只能翻日志才知道为什么"今天没派遣"。
            "travel": _travel_row(c.get("travel") or {}),
            "preferred": bool(preferred) and c.get("id") == preferred,
        })

    rows.sort(key=lambda r: (not r["enabled"], r["profile"], r["name"]))
    return {
        "ok": True,
        "accounts": rows,
        "total": len(rows),
        "enabledCount": sum(1 for r in rows if r["enabled"]),
        "credits": round(sum(r["credits"] for r in rows if r["enabled"]), 2),
        "preferredId": preferred,
        "sites": LOGIN_SITES,
    }


def api_prefer(body: dict) -> dict:
    """把消耗固定到某个账号；传空 id 就是恢复自动分配。"""
    identity = str(body.get("id") or "").strip()
    if identity == "":
        identity = None
    if not gateway_alive():
        return {"ok": False, "error": "网关没在跑，改不了消耗来源"}
    try:
        csrf = admin_token()
        payload = {"identity": identity}
        r = session().post(
            BASE_URL + "/admin/routing-preference", json=payload,
            headers=_admin_headers(csrf), timeout=15,
        )
        if r.status_code in (401, 403):
            r = session().post(
                BASE_URL + "/admin/routing-preference", json=payload,
                headers=_admin_headers(admin_token(force=True)), timeout=15,
            )
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    applied = data.get("identity")
    if identity and not applied:
        return {"ok": False, "error": "网关没有保存下来，请重试"}
    log(f"routing: 消耗来源 -> {identity or 'auto'}")
    return {"ok": True, "identity": applied or "", "auto": not applied}


def _refresh_travel(csrf: str) -> dict:
    """刷新每个账号的猫猫派遣状态。

    派遣状态原本只在「一键领取」时更新，但它会自己变化：派出去的那一趟几小时后回来、
    每日次数跨点重置。用户点刷新想看的是"现在什么样"，不是几小时前的快照。

    走 `/admin/credentials/{identity}/travel-status`，它是 read_only 的——只读不写，
    不会误派也不会误领，所以可以放心对每个账号都跑一遍。单个账号失败不算整体失败。
    """
    try:
        r = session().get(BASE_URL + "/admin/credentials",
                          headers=_admin_headers(csrf), timeout=20)
        if r.status_code in (401, 403):
            csrf = admin_token(force=True)
            r = session().get(BASE_URL + "/admin/credentials",
                              headers=_admin_headers(csrf), timeout=20)
        r.raise_for_status()
        identities = [str(c.get("id") or "") for c in (r.json().get("credentials") or [])]
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "refreshed": 0}

    refreshed, errors = 0, []
    for identity in [i for i in identities if i]:
        try:
            r = session().post(
                BASE_URL + "/admin/credentials/" + identity + "/travel-status",
                json={}, headers=_admin_headers(csrf), timeout=60)
            if r.status_code in (401, 403):
                csrf = admin_token(force=True)
                r = session().post(
                    BASE_URL + "/admin/credentials/" + identity + "/travel-status",
                    json={}, headers=_admin_headers(csrf), timeout=60)
            r.raise_for_status()
            refreshed += 1
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
    return {"ok": not errors, "refreshed": refreshed,
            "error": "；".join(errors) if errors else None}


def _refresh_congestion() -> dict:
    """点一次刷新，把模型拥挤度也一并拉到最新。

    以前「刷新额度」只打 /admin/sync，拥挤度不动 —— 而界面上余额和拥挤度就摆在
    一起，用户点完刷新看到拥挤度完全没变，会合理地认为按钮只工作了一半。

    这里走 /admin/model-busy?refresh=1（强制绕过缓存）。失败不算整体失败：余额那次
    才是主操作，拥挤度拉不到最多是这一栏保持旧值，不该把整次刷新判死。
    """
    try:
        csrf = admin_token()
        r = session().get(BASE_URL + "/admin/model-busy?refresh=1",
                          headers=_admin_headers(csrf), timeout=40)
        if r.status_code in (401, 403):
            csrf = admin_token(force=True)
            r = session().get(BASE_URL + "/admin/model-busy?refresh=1",
                              headers=_admin_headers(csrf), timeout=40)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    rows = data.get("models") or []
    counts = {}
    for row in rows:
        level = str(row.get("busy_level") or "unknown")
        counts[level] = counts.get(level, 0) + 1
    return {"ok": bool(data.get("ok")), "error": data.get("error"),
            "total": len(rows), "counts": counts}


def api_refresh() -> dict:
    """刷新额度账本，顺带把模型拥挤度也更新一遍。

    余额是网关后台异步去上游探的，账本里的数字只在同步时更新，所以界面上看到的
    可能落后一个节拍。这里直接打 /admin/sync 让它重新对账；带上 identity 就只刷
    这一个账号，不带就全刷。

    网关的维护巡检和手动刷新共用一把锁，巡检正在跑时手动请求会立刻拿到 409。
    以前这里把它当失败报出去（用户看到的就是一串状态码），但其实巡检几秒就结束，
    等它一下就能成 —— 所以撞锁时短暂重试，而不是让用户自己再点一次。
    """
    if not gateway_alive():
        return {"ok": False, "error": "网关没在跑，刷不了额度"}
    identity = None
    csrf = admin_token()
    attempts = 12
    last = ""
    for attempt in range(attempts):
        try:
            r = session().post(BASE_URL + "/admin/sync", json={},
                               headers=_admin_headers(csrf), timeout=300)
            if r.status_code in (401, 403):
                csrf = admin_token(force=True)
                r = session().post(BASE_URL + "/admin/sync", json={},
                                   headers=_admin_headers(csrf), timeout=300)
            if r.status_code == 409:
                # 锁在别人手里：这是暂时的，等一下再来，别打扰用户。
                last = r.error_detail()
                time.sleep(min(0.4 + attempt * 0.3, 2.0))
                continue
            r.raise_for_status()
            data = r.json()
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        log("refresh: 已同步额度账本")
        # 余额到手之后再刷另外两块：余额是主操作，它失败了就不必再花时间问上游。
        # 顺序有讲究——猫猫状态先刷，因为它会影响签到行的结论。
        travel = _refresh_travel(csrf)
        congestion = _refresh_congestion()
        return {"ok": True, "synced": data, "identity": identity,
                "travel": travel, "congestion": congestion}
    return {"ok": False,
            "error": f"网关后台维护一直没收手，暂时刷不了额度（{last or '409'}）。稍后再点一次就行"}


def _checkin_row(item: dict) -> dict:
    """把网关返回的单账号结果整理成控制台能直接展示的一行。

    网关的 `state` 只有 success/already/... 几个值，用户看不出「为什么没领到」。
    真正的原因是 `message`：签到与派遣（猫猫）是两条独立的活动，签到成功不代表派
    遣成功。这里把两者拆开，前端才能分别给出结论。
    """
    row = {
        "name": str(item.get("name") or ""),
        "state": str(item.get("state") or ""),
        "ok": bool(item.get("ok")),
        "message": str(item.get("message") or ""),
        "skipped": bool(item.get("skipped")),
    }
    travel = item.get("travel")
    if isinstance(travel, dict):
        row["travel"] = {
            "ok": bool(travel.get("ok")),
            "state": str(travel.get("state") or ""),
            "claimed": bool(travel.get("claimed")),
            "departed": bool(travel.get("departed")),
            "message": str(travel.get("message") or ""),
            "blocked": bool(travel.get("buddy_blocked")),
        }
    # 单个账号的结论：签到到手才算「今日已领」，否则如实说是已签过。
    if row["state"] == "success":
        row["verdict"] = "今日已领"
    elif row["state"] == "already":
        row["verdict"] = "今日已签过"
    elif row["state"] in ("inactive", "not_eligible"):
        row["verdict"] = "无领取资格"
    elif row["state"] == "changed":
        row["verdict"] = "账号状态已变"
    elif row["state"] == "cancelled":
        row["verdict"] = "已取消"
    elif not row["ok"]:
        row["verdict"] = "领取失败"
    else:
        row["verdict"] = "已处理"
    return row


def api_checkin() -> dict:
    """一键领取今日额度：逐号签到（官方幂等），顺带派遣猫猫，再同步余额。

    网关侧签到成功后会自动跑一次 travel（猫猫派遣），两条消息用「；」拼在一起。
    以前这里只统计 success，导致「全都领过」时前端一片安静，看着像按钮坏了。
    """
    if not gateway_alive():
        return {"ok": False, "error": "网关没在跑，领不了额度", "results": []}
    try:
        csrf = admin_token()
        r = session().post(BASE_URL + "/admin/checkin", json={},
                           headers=_admin_headers(csrf), timeout=300)
        if r.status_code in (401, 403):
            r = session().post(BASE_URL + "/admin/checkin", json={},
                               headers=_admin_headers(admin_token(force=True)), timeout=300)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "results": []}

    rows = [_checkin_row(item) for item in data.get("results") or []]
    claimed = sum(1 for row in rows if row["state"] == "success")
    already = sum(1 for row in rows if row["state"] == "already")
    failed = sum(1 for row in rows if row["verdict"] in ("领取失败", "无领取资格", "账号状态已变"))

    # 签到只加额度，账本要再同步一次才会显示新数字。
    synced = False
    try:
        rs = session().post(BASE_URL + "/admin/sync", json={},
                            headers=_admin_headers(admin_token()), timeout=300)
        synced = rs.status_code == 200
    except Exception:
        synced = False

    if claimed:
        summary = f"{claimed} 个账号领到今日额度"
    elif rows and already == len(rows):
        summary = f"{already} 个账号今天都已签过，无需重复领取"
    elif rows:
        summary = "没有账号领到额度"
    else:
        summary = "没有可领取的账号"
    if failed:
        summary += f"，{failed} 个账号没领成"

    log(f"checkin: {len(rows)} 个账号，新领 {claimed}，已签 {already}，失败 {failed}"
        + ("" if synced else "（余额未同步）"))
    for row in rows:
        log(f"  [{row['verdict']}] {row['name']}: {row['message']}")
    return {"ok": bool(rows) and not failed,
            "results": rows, "claimed": claimed, "already": already, "failed": failed,
            "summary": summary, "synced": synced}



def api_account_login(body: dict) -> dict:
    """按站点开一个扫码窗口。"""
    site = str(body.get("site") or "cn").strip()
    if site not in LOGIN_SITES:
        return {"ok": False, "error": f"不支持的站点：{site}"}
    script = ROOT / "login.cmd"
    if not script.exists():
        return {"ok": False, "error": "login.cmd 不存在"}
    try:
        subprocess.Popen(
            ["cmd.exe", "/c", str(script), site],
            cwd=str(ROOT),
            creationflags=CREATE_NEW_CONSOLE,
            close_fds=True,
        )
    except OSError as exc:
        return {"ok": False, "error": f"拉不起扫码窗口（{exc.strerror or exc}）"}
    log(f"account: 打开扫码窗口 site={site}")
    return {"ok": True, "site": site,
            "message": f"{LOGIN_SITES[site]} 扫码窗口已打开，扫完刷新一下"}


def api_account_toggle(body: dict) -> dict:
    cid = str(body.get("id") or "")
    enabled = bool(body.get("enabled"))
    if not cid:
        return {"ok": False, "error": "缺少账号 id"}
    try:
        csrf = admin_token()
        r = session().patch(
            BASE_URL + "/admin/credentials/" + urllib.parse.quote(cid),
            headers=_admin_headers(csrf), json={"enabled": enabled}, timeout=20,
        )
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if r.status_code >= 400:
        return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:120]}"}
    return {"ok": True, "id": cid, "enabled": enabled}


def api_account_clear_cooldowns(body: dict) -> dict:
    """提前解除某账号的所有模型冷却（只是本地倒计时，不动上游）。

    上游 429 / 模型限制触发后网关会记一个倒计时，到点自动解除。用户排查时常常
    不想等（比如上游其实已经恢复了），网关有现成的 `reset-cooldown` 动作，这里
    透传过去。注意：解除后如果上游仍在限流，下一次请求会立刻重新记上冷却。
    """
    cid = str(body.get("id") or "")
    if not cid:
        return {"ok": False, "error": "缺少账号 id"}
    try:
        csrf = admin_token()
        r = session().post(
            BASE_URL + "/admin/credentials/" + urllib.parse.quote(cid) + "/reset-cooldown",
            json={}, headers=_admin_headers(csrf), timeout=30,
        )
        if r.status_code in (401, 403):
            r = session().post(
                BASE_URL + "/admin/credentials/" + urllib.parse.quote(cid) + "/reset-cooldown",
                json={}, headers=_admin_headers(admin_token(force=True)), timeout=30,
            )
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if data.get("ok") is False:
        return {"ok": False, "error": str(data.get("message") or "网关没能解除冷却")}
    log("cooldown: 已提前解除模型冷却")
    return {"ok": True, "id": cid}


def api_account_delete(body: dict) -> dict:
    name = str(body.get("name") or "")
    if not name:
        return {"ok": False, "error": "缺少文件名"}
    try:
        csrf = admin_token()
        r = session().delete(
            BASE_URL + "/admin/credentials/" + urllib.parse.quote(name),
            headers=_admin_headers(csrf), params={"unbind": "1"}, timeout=20,
        )
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if r.status_code >= 400:
        return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:160]}"}
    return {"ok": True, "name": name}


# ---------------------------------------------------------------- HTTP 层

class Handler(BaseHTTPRequestHandler):
    server_version = "WBConsole/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, payload, content_type="application/json; charset=utf-8"):
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, bytes):
            body = payload
        else:
            body = str(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _static(self, name: str):
        target = (WEB_DIR / name).resolve()
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.exists():
            self._send(404, {"error": "not found"})
            return
        suffix = target.suffix.lower()
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".ico": "image/x-icon",
        }.get(suffix, "application/octet-stream")
        self._send(200, target.read_bytes(), ctype)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if route in ("/", "/index.html"):
                return self._static("index.html")
            if route == "/api/status":
                return self._send(200, api_status())
            if route == "/api/usage":
                days = int((query.get("days") or ["1"])[0])
                return self._send(200, api_usage(days))
            if route == "/api/models":
                return self._send(200, api_models())
            if route == "/api/accounts":
                return self._send(200, api_accounts())
            if route.startswith("/assets/"):
                return self._static(route.lstrip("/"))
            self._send(404, {"error": "not found"})
        except Exception as exc:
            self._send(500, {"error": str(exc), "trace": traceback.format_exc()})

    def do_POST(self):
        route = urllib.parse.urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}

        try:
            if route == "/api/sync":
                return self._send(200, api_sync(body))
            if route == "/api/gateway":
                return self._send(200, api_gateway(body))
            if route == "/api/autostart":
                return self._send(200, api_autostart(body))
            if route == "/api/login":
                return self._send(200, api_login())
            if route == "/api/accounts/login":
                return self._send(200, api_account_login(body))
            if route == "/api/accounts/toggle":
                return self._send(200, api_account_toggle(body))
            if route == "/api/accounts/prefer":
                return self._send(200, api_prefer(body))
            if route == "/api/accounts/delete":
                return self._send(200, api_account_delete(body))
            if route == "/api/accounts/clear-cooldowns":
                return self._send(200, api_account_clear_cooldowns(body))
            if route == "/api/checkin":
                return self._send(200, api_checkin())
            if route == "/api/refresh":
                return self._send(200, api_refresh())
            self._send(404, {"error": "not found"})
        except Exception as exc:
            self._send(500, {"error": str(exc), "trace": traceback.format_exc()})


# ---------------------------------------------------------------- 启动

def find_browser() -> str | None:
    candidates = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def open_window(port: int):
    url = f"http://127.0.0.1:{port}/"
    browser = find_browser()
    if browser:
        profile = Path(os.environ.get("LOCALAPPDATA", str(APP_DIR))) / "WBConsole" / "browser"
        subprocess.Popen([
            browser, f"--app={url}",
            "--window-size=1180,820",
            "--user-data-dir=" + str(profile),
            "--no-first-run", "--no-default-browser-check",
            "--disable-features=Translate,msEdgeSidebarV2",
        ])
        log("opened app window via " + Path(browser).name)
    else:
        webbrowser.open(url)
        log("opened default browser")


def port_in_use(port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _autostart_gateway():
    """Bring the gateway up in the background so the console is never a dead shell."""
    try:
        time.sleep(1.0)   # 先把 8790 让出来，窗口能立刻打开
        if gateway_alive():
            return
        result = gateway_start()
        log("autostart gateway: " + ("ok" if result.get("ok") else str(result.get("error") or result)))
    except Exception as exc:
        log("autostart gateway failed: " + repr(exc))


# 用户在控制台点了「停止网关」就置位，守护线程不许再把它拉起来。
_WD_PAUSED = {"on": False}


def _watchdog_gateway():
    """Keep the gateway alive for as long as the console lives.

    为什么需要：网关是唯一被客户端直接连的进程，它一没，dsh 那边就是
    「一连接就断」，而界面上只显示一个红点，没人知道是进程没了还是配置错了。
    """
    fails = 0
    time.sleep(WATCHDOG_EVERY_S)      # 先给开机自启留出时间，别一上来就抢锁
    while True:
        try:
            if not _WD_PAUSED["on"] and not gateway_alive():
                result = gateway_start()
                if result.get("ok"):
                    log("watchdog: 网关不在，已重新拉起" if not fails
                        else f"watchdog: 网关已恢复（此前连续失败 {fails} 次）")
                    fails = 0
                else:
                    fails += 1
                    log(f"watchdog: 第 {fails} 次拉起失败 - {result.get('error')}")
                    if fails == WATCHDOG_MAX_TRIES:
                        log(f"watchdog: 连续 {WATCHDOG_MAX_TRIES} 次失败，"
                            f"改为每 {WATCHDOG_COOLDOWN_S:.0f} 秒试一次，不再刷屏")
        except Exception as exc:
            log("watchdog error: " + repr(exc))
            fails += 1
        time.sleep(WATCHDOG_COOLDOWN_S if fails >= WATCHDOG_MAX_TRIES
                   else WATCHDOG_RETRY_S if fails else WATCHDOG_EVERY_S)


def main():
    open_after = "--open" in sys.argv
    port = PORT

    if port_in_use(port):
        log(f"console already running on {port}, opening window only")
        if open_after:
            open_window(port)
        return

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    log(f"WB Console listening on http://127.0.0.1:{port}/")
    if open_after:
        threading.Thread(target=lambda: (time.sleep(0.6), open_window(port)),
                         daemon=True).start()

    # 控制台一起来就把网关拉起来：否则界面能开、但一点对话就「连上就断」，
    # 而失败原因只写在 gateway.log 里，没人会想到去点那个按钮。
    threading.Thread(target=_autostart_gateway, daemon=True).start()
    threading.Thread(target=_watchdog_gateway, daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        log("server crashed: " + repr(exc))
        raise
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log("fatal: " + traceback.format_exc())
        raise
