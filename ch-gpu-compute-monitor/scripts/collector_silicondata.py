"""Silicon Data 官方只读 MCP。租金基准按 GPU 家族和市场分组，独立于单一 SKU 成交价。"""

from __future__ import annotations

import json
import math
import os
from datetime import date, timedelta
from urllib.parse import urlencode
from uuid import uuid4

import requests

from collector_base import CollectResult, CollectorError, price_row, query_fingerprint, save_raw

SOURCE = "silicondata"
URL = "https://mcp.silicondata.com/mcp"
TOOL = "get_gpu_index"
MARKETS = {"neo": "neocloud", "hs": "hyperscaler"}
PROTOCOL = "2025-06-18"


class AuthError(CollectorError):
    """登录或账号授权失败。"""


def _reply(response, request_id):
    if "text/event-stream" in response.headers.get("Content-Type", ""):
        data = []
        for line in response.iter_lines(chunk_size=1024):
            if line.startswith(b"data:"):
                data.append(line[5:].lstrip())
            elif not line and data:
                msg = json.loads(b"\n".join(data))
                if msg.get("id") == request_id:
                    return msg
                data.clear()
        raise CollectorError("MCP 事件流缺少对应响应")
    return response.json()


class IndexClient:
    """只允许连接官方端点。OAuth 令牌和会话标识不进入日志、异常与原始存档。"""

    def __init__(self, token, timeout):
        self.timeout = timeout
        self.headers = {"Authorization": f"Bearer {token}",
                        "Accept": "application/json, text/event-stream"}
        self.request_id = 0
        self.gpus = {}

    def rpc(self, method, params, *, notification=False):
        self.request_id += 1
        request = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            request["id"] = self.request_id
        try:
            with requests.post(URL, json=request, headers=self.headers, timeout=self.timeout,
                               stream=True, allow_redirects=False) as resp:
                if resp.status_code in (401, 403):
                    raise AuthError(f"Silicon Data HTTP {resp.status_code}，检查 OAuth 及账号权限")
                if resp.status_code not in (200, 202, 204):
                    raise CollectorError(f"Silicon Data {method} HTTP {resp.status_code}")
                if notification:
                    return
                msg = _reply(resp, self.request_id)
                if method == "initialize" and resp.headers.get("Mcp-Session-Id"):
                    self.headers["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]
        except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            raise CollectorError(f"MCP {method} 请求或响应异常 {type(exc).__name__}") from None
        if (not isinstance(msg, dict) or msg.get("id") != self.request_id
                or msg.get("error") or not isinstance(msg.get("result"), dict)):
            raise CollectorError(f"MCP {method} 响应无效")
        return msg["result"]

    def connect(self):
        hello = self.rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "ch-gpu-compute-monitor", "version": "1.1"}})
        self.headers["MCP-Protocol-Version"] = hello["protocolVersion"]
        self.rpc("notifications/initialized", {}, notification=True)
        listing = self.rpc("tools/list", {})
        while True:
            tool = next((t for t in listing["tools"] if t["name"] == TOOL), None)
            if tool:
                schema = tool["inputSchema"]
                fields = {"gpu", "starting_date", "ending_date", "index_version"}
                if (fields <= set(schema.get("properties", {}))
                        and set(schema.get("required", [])) <= fields):
                    allowed = schema["properties"]["gpu"].get("enum") or []
                    self.gpus = {s.upper(): s for s in allowed if isinstance(s, str)}
                    return
                raise CollectorError("get_gpu_index 入参已变，停止采集以免混淆市场")
            if not listing.get("nextCursor"):
                raise AuthError("账号未开放 get_gpu_index")
            listing = self.rpc("tools/list", {"cursor": listing["nextCursor"]})

    def get_index(self, arguments):
        if self.gpus:
            gpu = arguments["gpu"].upper()
            if gpu not in self.gpus:
                raise CollectorError("MCP 工具未列出该型号")
            arguments["gpu"] = self.gpus[gpu]
        result = self.rpc("tools/call", {"name": TOOL, "arguments": arguments})
        if result.get("isError"):
            raise CollectorError("get_gpu_index 拒绝查询，检查订阅和日期范围")
        payload = result.get("structuredContent")
        if not payload:
            try:
                payload = json.loads(next(item["text"] for item in result.get("content", [])
                                          if item.get("type") == "text"))
            except (StopIteration, ValueError, TypeError, KeyError):
                raise CollectorError("get_gpu_index 没有可核验的结构化价格") from None
        if isinstance(payload, dict) and set(payload) == {"result"}:
            payload = payload["result"]
        if not isinstance(payload, dict) or (payload.get("meta") or {}).get("code", 0) != 0:
            raise CollectorError("get_gpu_index 返回业务错误")
        return payload.get("data", payload)


def normalize(data, args):
    """按官网指数契约验证回显。负值为尚未生成，不能入价或替代零值。"""
    family, version = args["gpu"].upper(), args["index_version"]
    if (not isinstance(data, dict) or str(data.get("gpu")).upper() != family
            or data.get("index_version") != version or not isinstance(data.get("indexes"), dict)):
        raise CollectorError("指数型号或市场回显缺失、错配")
    fp = query_fingerprint({"source": SOURCE, "family": family, "version": version,
                            "unit": "USD/GPU-hour", "tool": TOOL})
    rows = []
    for day, raw in data["indexes"].items():
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
            if raw is None:
                continue
            price = float(raw)
        except (TypeError, ValueError):
            raise CollectorError("指数日期或价格格式异常") from None
        if not args["starting_date"] <= day <= args["ending_date"]:
            raise CollectorError("指数日期超出请求区间")
        if isinstance(raw, bool) or not math.isfinite(price) or price == 0:
            raise CollectorError("指数价格无效")
        if price < 0:
            continue
        rows.append(price_row(obs_date=day, source=SOURCE, gpu_model=family,
                              price_type="rental_index", market_segment=MARKETS[version],
                              price=price, price_scope="standardized_rental",
                              query_fingerprint_=fp, raw_ref=f"{URL}#{TOOL}?{urlencode(args)}"))
    if not rows:
        raise CollectorError("窗口内没有已发布的指数")
    return rows


def collect(cfg, catalog, obs_date, history_days=30, defaults=None, *, persist=False, token=None):
    """按实际 Basic 窗口读取，各市场独立校验，不请求网页版或备用行情源。"""
    token = token or os.environ.get(cfg["token_env"], "").strip()
    if not token:
        raise AuthError(f"未配置 {cfg['token_env']}，需要 Silicon Data OAuth 只读授权")
    days = min(history_days, int(cfg["history_days"]), 30)
    if days <= 0:
        raise CollectorError("历史窗口必须为正数")
    end = date.fromisoformat(obs_date)
    start = (end - timedelta(days=days - 1)).isoformat()
    # 官网按工作日发布。没有交易日历时只提示缺少的平日，节假日也可能未发布。
    weekdays = {d.isoformat() for d in (end - timedelta(days=i) for i in range(days))
                if d.weekday() < 5}
    client = IndexClient(token, (defaults or {}).get("timeout_seconds", 30))
    client.connect()
    bundle, result = {}, CollectResult(source=SOURCE)
    for version, models in cfg["segments"].items():
        for model in models:
            args = {"gpu": model.upper(), "index_version": version,
                    "starting_date": start, "ending_date": obs_date}
            key = f"{model}@{version}"
            try:
                data = client.get_index(args)
                rows = normalize(data, args)
            except AuthError:
                raise
            except CollectorError as exc:
                result.notes.append(f"{key} {exc}")
                continue
            result.prices.extend(rows)
            missing = weekdays.difference(r["obs_date"] for r in rows)
            if missing:
                result.notes.append(f"{key} 有 {len(missing)} 个平日无值，可能含节假日或未发布日")
            bundle[key] = {"arguments": args, "indexes": data["indexes"]}
    if not result.prices:
        raise CollectorError("Silicon Data 无可用数据，" + "，".join(result.notes[:2]))
    if persist:
        result.raw_path = save_raw(f"{SOURCE}-{uuid4().hex}", obs_date, bundle)
    return result
