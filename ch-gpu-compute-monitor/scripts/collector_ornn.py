"""只读入退役前的 OCPI 日结存档。离线重放，不访问 Ornn，也不生成实时价。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from collector_base import CollectResult, CollectorError, price_row, query_fingerprint


def read_archive(path: Path, catalog, start: str, end: str) -> CollectResult:
    pack = json.loads(path.read_text(encoding="utf-8"))
    if pack.get("source") != "ornn" or not pack.get("series"):
        raise CollectorError("需要原始 Ornn 日结存档")
    result = CollectResult(source="ornn", raw_path=str(path.resolve()))
    # 沿用退役前匿名日采口径，120 是当时配置的请求窗口，实际返回约 90 天。
    fp = query_fingerprint({"source": "ornn", "history_days": 120, "keyed": False})
    seen = set()
    for name, entry in pack["series"].items():
        model = catalog.resolve("ornn", name)
        response = entry["response"]
        url = urlsplit(entry["url"])
        if (not model or response.get("success") is not True
                or response.get("gpu_type") != name or not response.get("data")
                or response.get("access") != "public-3mo"
                or url.scheme != "https" or url.netloc != "api.ornnai.com"
                or url.path != f"/api/gpu/{quote(name, safe='')}/index-history"):
            raise CollectorError(f"OCPI 原始来源或型号不匹配 {name}")
        for point in response["data"]:
            dt = datetime.fromisoformat(point["timestamp"].replace("Z", "+00:00"))
            if dt.tzinfo is None:
                raise CollectorError("OCPI 时间戳缺少时区")
            day = dt.astimezone(timezone.utc).date().isoformat()
            if not pack["start"] <= day <= pack["end"] or (model, day) in seen:
                raise CollectorError(f"OCPI 日期重复或越界 {day} {model}")
            seen.add((model, day))
            if not start <= day <= end:
                continue
            value = point.get("index_value")
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value <= 0):
                raise CollectorError(f"OCPI 价格无效 {day} {model}")
            result.prices.append(price_row(
                obs_date=day, source="ornn", gpu_model=model,
                price_type="transaction_index", price=value,
                observed_at=point["timestamp"], query_fingerprint_=fp,
                raw_ref=entry["url"]))
    if not result.prices:
        raise CollectorError("OCPI 存档与回填区间无交集")
    return result
