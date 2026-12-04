"""DataCrunch 公开实例目录 —— 标准云按需价与 spot 价。

`/v1/instance-types` 匿名返回实例级挂牌价，但不是库存接口。每个实例按 GPU 数
折算成 USD/GPU·hour；1/2/4/8 卡与 Confidential Computing 分别放进不同
market_segment，避免不同合同规格互相覆盖或混出假折价。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from collector_base import (
    CollectResult,
    CollectorError,
    price_row,
    query_fingerprint,
    request_json,
    save_raw,
)

SOURCE = "datacrunch"


def _positive(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def endpoint(cfg: Dict[str, Any]) -> str:
    return f"{cfg['base_url'].rstrip('/')}{cfg['endpoints']['instance_types']}"


def fingerprint(cfg: Dict[str, Any]) -> str:
    return query_fingerprint({
        "source": SOURCE, "endpoint": endpoint(cfg),
        "include_spot": bool(cfg.get("include_spot", True)),
        "include_confidential_compute": bool(cfg.get("include_confidential_compute", True)),
    })


def normalize_instances(payload: Any, cfg: Dict[str, Any], catalog, obs_date: str,
                        observed_at: Optional[str] = None,
                        raw_ref: Optional[str] = None,
                        quality_flag: str = "ok") -> CollectResult:
    """把实时或存档的 instance-types 响应标准化为同一价格口径。"""
    if not isinstance(payload, list):
        raise CollectorError(f"instance-types 返回结构异常（应为数组）: {str(payload)[:200]}")

    include_spot = bool(cfg.get("include_spot", True))
    include_cc = bool(cfg.get("include_confidential_compute", True))
    fp = fingerprint(cfg)
    result = CollectResult(source=SOURCE)
    matched = 0
    equal_spot = 0
    seen_prices = {}

    for entry in sorted(payload, key=lambda row: str(row.get("instance_type"))):
        gpu = entry.get("gpu") or {}
        gpu_count = gpu.get("number_of_gpus")
        if not isinstance(gpu_count, int) or gpu_count < 1:
            continue
        raw_model = entry.get("model")
        model = catalog.resolve(SOURCE, raw_model)
        if model is None:
            result.unmapped.append(str(raw_model or entry.get("name") or "unknown"))
            continue

        currency = str(entry.get("currency") or "").lower()
        if currency != "usd":
            raise CollectorError(
                f"{entry.get('instance_type')} 的货币是 {currency or '缺失'}，不能按 USD 入库")
        confidential = str(raw_model).strip().upper().endswith(" CC")
        if confidential and not include_cc:
            continue
        segment = f"{gpu_count}gpu"
        if confidential:
            segment = f"confidential_{segment}"

        on_demand = _positive(entry.get("price_per_hour"))
        spot = _positive(entry.get("spot_price")) if include_spot else None
        if on_demand is None and spot is None:
            result.notes.append(f"{entry.get('instance_type')}: 没有正数挂牌价，跳过")
            continue
        matched += 1
        if on_demand is not None and spot is not None and spot == on_demand:
            equal_spot += 1

        common = dict(obs_date=obs_date, source=SOURCE, gpu_model=model,
                      market_segment=segment, node_gpu_count=gpu_count,
                      unit_basis=f"instance_hour/{gpu_count}gpu",
                      price_scope="gpu_plus_cpu_ram", query_fingerprint_=fp,
                      observed_at=observed_at, quality_flag=quality_flag,
                      raw_ref=f"{raw_ref or endpoint(cfg)}#{entry.get('instance_type')}")
        for price_type, total in (("on_demand", on_demand), ("spot", spot)):
            if total is None:
                continue
            unit_price = total / gpu_count
            key = (model, segment, price_type)
            previous = seen_prices.get(key)
            if previous is not None:
                if abs(previous - unit_price) > 1e-9:
                    raise CollectorError(
                        f"{model}/{segment}/{price_type} 出现不同实例价，"
                        "需要拆分 segment，不能由主键随机覆盖")
                continue
            seen_prices[key] = unit_price
            result.prices.append(price_row(price_type=price_type,
                                           price=unit_price, **common))

    if matched == 0:
        raise CollectorError("instance-types 里没有任何已登记 GPU 的有效报价")
    if equal_spot:
        result.notes.append(
            f"{equal_spot} 个实例的公开 spot 与按需价相同；两个独立字段均按原值保留")
    return result


def collect(cfg: Dict[str, Any], catalog, obs_date: str,
            defaults: Optional[Dict] = None) -> CollectResult:
    defaults = defaults or {}
    url = endpoint(cfg)
    payload = request_json(
        url,
        timeout=defaults.get("timeout_seconds", 30),
        retries=defaults.get("retries", 3),
        backoff_base=defaults.get("backoff_base_seconds", 2),
        user_agent=defaults.get("user_agent", "ch-gpu-compute-monitor/1.0"),
    )
    result = normalize_instances(payload, cfg, catalog, obs_date)
    result.raw_path = save_raw(SOURCE, obs_date, payload)
    return result
