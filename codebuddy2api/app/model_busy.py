"""Model congestion levels, as reported by the official WorkBuddy client.

The desktop client renders a 拥挤程度 badge next to every model in its picker. That
signal is not part of the model catalog: it comes from a separate, undocumented route,
which the client polls on its own schedule:

    POST {host}/v2/chat/busy
    {"models": ["id", ...]}                      # client chunks at 50 ids

    {"code": 0, "msg": "OK",
     "data": [{"model": "glm-5.4", "busy_level": "congested"}, ...]}

`busy_level` is one of `idle` / `normal` / `busy` / `congested` / `unavailable` /
`unknown`. The catalog itself (`/v1/models`, `/v3/config`, the personal model table) has
no congestion field at all, so this endpoint is the only source.

Congestion is a property of the *model on the upstream service*, not of any one account,
so one healthy credential is enough to answer for the whole pool. We deliberately query
with a single credential rather than merging per-account answers: they would mostly agree,
and disagreeing answers would need a merge rule with no obvious correct choice.

Values are cached briefly because the console and `/v1/models` both ask for the same data
and the upstream reading changes on a scale of minutes. `unknown` is never cached, so a
transient upstream hiccup cannot pin a model to "unknown" for the whole TTL.
"""

import time

import httpx

# Matches the desktop client's own poll interval.
BUSY_PATH = "/v2/chat/busy"
BUSY_TIMEOUT = 6.0
BUSY_TTL = 60.0
BUSY_CHUNK = 50          # upstream rejects larger batches; the client chunks identically
LEVELS = frozenset({"idle", "normal", "busy", "congested", "unavailable", "unknown"})

_CACHE: dict = {}        # host -> {"at": float, "levels": {model: level}}


def normalize_level(value) -> str:
    """Coerce an upstream value into the known vocabulary."""
    return value if isinstance(value, str) and value in LEVELS else "unknown"


def parse_response(payload: dict) -> dict:
    """Extract {model: level} from a `/v2/chat/busy` payload.

    Raises on anything that is not a successful response, so callers can distinguish
    "upstream said unknown" from "upstream did not answer".
    """
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise ValueError("上游未返回有效的拥挤度数据")
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("上游拥挤度数据格式不正确")
    levels = {}
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("model"), str):
            levels[item["model"]] = normalize_level(item.get("busy_level"))
    return levels


def chunked(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def fetch_levels(access_token: str, model_ids, *, domain: str = "", uid: str = "",
                 host: str | None = None) -> dict:
    """Ask the upstream for the congestion level of each model id.

    `host` lets the caller pin the origin; otherwise it is resolved from the token, which
    keeps domestic and international accounts on their own site.
    """
    from . import credits

    ids = [str(m) for m in model_ids if m]
    if not ids or not access_token:
        return {}
    if host is None:
        hosts = credits.hosts_for_token(access_token, domain)
        if not hosts:
            return {}
        host = hosts[0]

    headers = credits._web_headers(host, access_token, uid, domain)
    levels = {}
    with httpx.Client(timeout=BUSY_TIMEOUT) as client:
        for batch in chunked(ids, BUSY_CHUNK):
            response = client.post(host + BUSY_PATH, headers=headers, json={"models": batch})
            response.raise_for_status()
            levels.update(parse_response(response.json()))
    return levels


def _cache_get(host: str, model_ids):
    entry = _CACHE.get(host)
    if not entry or time.time() - entry["at"] >= BUSY_TTL:
        return None
    known = entry["levels"]
    if not all(model in known for model in model_ids):
        return None
    return {model: known[model] for model in model_ids}


def _cache_peek(host: str, model_ids):
    """Whatever the cache holds for `model_ids`, fresh or stale, without any network call.

    `/v1/models` is a catalog read and must stay offline, but "no congestion data" is a
    much worse answer than "slightly stale congestion data" -- so a stale entry is served
    here and left for the background refresher to update.
    """
    entry = _CACHE.get(host)
    if not entry:
        return {}
    known = entry["levels"]
    return {model: known[model] for model in model_ids if model in known}


def _cache_put(host: str, levels: dict) -> None:
    entry = _CACHE.setdefault(host, {"at": 0.0, "levels": {}})
    entry["levels"].update({k: v for k, v in levels.items() if v != "unknown"})
    entry["at"] = time.time()


def _token_of(entry):
    """Return (token, domain, uid) for a pool entry, or (None, "", "").

    `CredentialManager` deliberately does not expose the raw token as a field; the only
    supported way in is `get_headers()`, which also refreshes an expired token. `uid` must
    be the real account uid (not the credential uuid): upstream echoes it back in
    `x-user-id`, and a uuid there gets a valid-looking but empty answer.
    """
    manager = entry.get("cm")
    if manager is None:
        return None, "", ""
    token = domain = uid = ""
    try:
        headers = manager.get_headers()
    except Exception:
        return None, "", ""
    token = headers.get("Authorization") or headers.get("authorization") or ""
    if token.lower().startswith("bearer "):
        token = token[7:]
    if not token:
        return None, "", ""
    domain = str(headers.get("X-Domain") or headers.get("x-domain") or "")
    uid = str(headers.get("X-User-Id") or headers.get("x-user-id") or "")
    if not domain or not uid:
        try:
            info = manager.summary()
        except Exception:
            info = {}
        domain = domain or str(info.get("domain") or "")
        uid = uid or str(info.get("uid") or "")
    return token, domain, uid


def _candidates(pool, profile=None):
    """Pool credentials that can answer for `profile`, as (uid, token, domain, host)."""
    from . import credits

    out = []
    try:
        pool_entries = pool.entries() if pool is not None else []
    except Exception:
        pool_entries = []
    for entry in pool_entries:
        if profile and pool_pick_profile(pool, entry) != profile:
            continue
        token, domain, uid = _token_of(entry)
        if not token:
            continue
        try:
            hosts = credits.hosts_for_token(token, domain)
        except Exception:
            continue
        if hosts:
            out.append((uid, token, domain, hosts[0]))
    return out


def cached_for_pool(pool, model_ids, *, profile: str | None = None) -> dict:
    """Congestion from cache only -- never touches the network.

    `/v1/models` must stay a pure catalog read, so it uses this. Warming the cache is the
    background refresher's job; the admin route can also force a live read.
    """
    ids = [str(m) for m in model_ids if m]
    if not ids:
        return {}
    levels = {}
    for _, _, _, host in _candidates(pool, profile):
        found = _cache_peek(host, ids)
        if found:
            levels.update(found)
            if all(model in levels for model in ids):
                break
    return levels


def levels_for_pool(pool, model_ids, *, profile: str | None = None, force: bool = False) -> dict:
    """Read congestion for `model_ids` using one healthy credential from the pool.

    Returns {} when no credential can answer, which callers treat as "no data" rather
    than as every model being unknown.

    `force=True` skips the fresh-cache short-circuit and always asks upstream. That is what
    the console's refresh button needs: the cache is at most `BUSY_TTL` old, so without it
    a user who clicks refresh twice inside a minute would be shown the very same numbers and
    would reasonably conclude the button does nothing.
    """
    ids = [str(m) for m in model_ids if m]
    if not ids or pool is None:
        return {}

    # Only credentials of the requested profile can answer for the requested catalog:
    # an intl token queries workbuddy.ai, whose levels say nothing about cn-cli models.
    candidates = _candidates(pool, profile)
    if not candidates:
        return {}

    # A fresh cache answer short-circuits the walk entirely -- unless a live read was asked
    # for, in which case the whole point is to go past it.
    if not force:
        for _, _, _, host in candidates:
            cached = _cache_get(host, ids)
            if cached is not None:
                return cached

    last_error = None
    for uid, token, domain, host in candidates:
        try:
            levels = fetch_levels(token, ids, domain=domain, uid=uid, host=host)
        except Exception as exc:  # noqa: BLE001 - fall through to the next credential
            last_error = exc
            continue
        if levels:
            _cache_put(host, levels)
            return levels
    if last_error is not None:
        raise last_error
    return {}


def pool_pick_profile(pool, entry) -> str:
    """Read an entry's effective profile through the pool's own resolver."""
    try:
        return pool._entry_profile(entry)
    except Exception:
        return str(entry.get("profile") or "")


def detail(pool, model_ids, *, profile: str | None = None, live: bool = True,
           force: bool = False) -> dict:
    """Console-facing view: levels plus a stable label for each model.

    `live=False` answers from cache only, for callers that must not open a connection.
    `force=True` bypasses a fresh cache and asks upstream, for the explicit refresh action.
    """
    try:
        levels = (levels_for_pool(pool, model_ids, profile=profile, force=force) if live
                  else cached_for_pool(pool, model_ids, profile=profile))
        error = None
    except Exception as exc:  # noqa: BLE001 - the console degrades to "no data"
        levels, error = {}, "%s: %s" % (type(exc).__name__, exc)
    return {"levels": {m: normalize_level(levels.get(m, "unknown")) for m in model_ids},
            "labels": {m: label(levels.get(m)) for m in model_ids},
            "error": error}


def warm(pool, model_ids, *, profile: str | None = None) -> dict:
    """Refresh the cache in the background; never raises.

    Called from a maintenance thread so `/v1/models` can serve congestion without ever
    making an outbound request itself.
    """
    try:
        return levels_for_pool(pool, model_ids, profile=profile)
    except Exception:  # noqa: BLE001 - a failed warm-up just leaves the previous levels
        return {}


def label(level) -> str:
    """Chinese label, matching the wording the desktop client uses."""
    return {
        "idle": "空闲",
        "normal": "正常",
        "busy": "轻微拥堵",
        "congested": "极度拥堵",
        "unavailable": "不可用",
    }.get(normalize_level(level), "未知")


def annotate(models: list, levels: dict) -> list:
    """Attach `busy_level` / `busy_label` to each model detail dict, in place."""
    for item in models:
        level = normalize_level(levels.get(item.get("id")))
        item["busy_level"] = level
        item["busy_label"] = label(level)
    return models
