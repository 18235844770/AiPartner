"""读取供应商用量并按公开牌价估算费用。

牌价表在 data/deepseek_prices.json，键必须与型号完全一致。
请求别名不在表里时，只在响应带回表内型号后才估算；两边都对不上则不估算。
缓存写入 Token 只有响应里明确给出时才记录，不用未命中 Token 代替。
推理 Token 若已含在 completion_tokens 中，估算时不再加一次。
actual_cost 留给账单校准，这里不把估算值写成实际费用。
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path

from app.modules.infrastructure.domain.enums import ModelProvider

_MILLION = Decimal("1000000")
_QUANTUM = Decimal("0.00000001")
_PRICE_FILE = Path(__file__).resolve().parents[1] / "data" / "deepseek_prices.json"
LOCAL_PRICE_VERSION = "local-zero"


@lru_cache(maxsize=1)
def _price_table() -> tuple[str, dict[str, tuple[tuple[Decimal, Decimal, Decimal], tuple[Decimal, Decimal, Decimal]]]]:
    raw = json.loads(_PRICE_FILE.read_text(encoding="utf-8"))
    version = str(raw["price_version"])
    cards: dict[str, tuple[tuple[Decimal, Decimal, Decimal], tuple[Decimal, Decimal, Decimal]]] = {}
    for name, card in raw["cards"].items():
        cards[str(name).strip().lower()] = (_triple(card["off_peak"]), _triple(card["peak"]))
    return version, cards


def _triple(row: dict[str, str]) -> tuple[Decimal, Decimal, Decimal]:
    return (Decimal(row["miss"]), Decimal(row["hit"]), Decimal(row["output"]))


def price_version() -> str:
    return _price_table()[0]


def _inclusive(start: date, end: date) -> set[date]:
    days: set[date] = set()
    current = start
    while current <= end:
        days.add(current)
        current += timedelta(days=1)
    return days


# 国办发明电〔2025〕7号。放假日全天低谷；调休上班日按工作日计高峰窗口。
_HOLIDAYS_2026 = _inclusive(date(2026, 1, 1), date(2026, 1, 3)) | _inclusive(
    date(2026, 2, 15), date(2026, 2, 23)
) | _inclusive(date(2026, 4, 4), date(2026, 4, 6)) | _inclusive(
    date(2026, 5, 1), date(2026, 5, 5)
) | _inclusive(date(2026, 6, 19), date(2026, 6, 21)) | _inclusive(
    date(2026, 9, 25), date(2026, 9, 27)
) | _inclusive(date(2026, 10, 1), date(2026, 10, 7))
_MAKEUP_WORKDAYS_2026 = {
    date(2026, 1, 4),
    date(2026, 2, 14),
    date(2026, 2, 28),
    date(2026, 5, 9),
    date(2026, 9, 20),
    date(2026, 10, 10),
}


@dataclass(frozen=True)
class CostEstimate:
    amount: Decimal | None
    pricing_model_name: str | None
    price_version: str | None


@dataclass(frozen=True)
class ProviderUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cache_miss_tokens: int | None = None
    reasoning_tokens: int | None = None
    provider_request_id: str | None = None


def parse_provider_usage(body: dict[str, object]) -> ProviderUsage:
    request_id = _text(body.get("id"))
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return ProviderUsage(provider_request_id=request_id)
    prompt_details = usage.get("prompt_tokens_details")
    completion_details = usage.get("completion_tokens_details")
    cache_read = _optional_int(usage.get("prompt_cache_hit_tokens"))
    if cache_read is None and isinstance(prompt_details, dict):
        cache_read = _optional_int(prompt_details.get("cached_tokens"))
    cache_write = _optional_int(usage.get("prompt_cache_write_tokens"))
    if cache_write is None:
        cache_write = _optional_int(usage.get("cache_creation_input_tokens"))
    reasoning = _optional_int(usage.get("reasoning_tokens"))
    if reasoning is None and isinstance(completion_details, dict):
        reasoning = _optional_int(completion_details.get("reasoning_tokens"))
    return ProviderUsage(
        input_tokens=_optional_int(usage.get("prompt_tokens")),
        output_tokens=_optional_int(usage.get("completion_tokens")),
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        cache_miss_tokens=_optional_int(usage.get("prompt_cache_miss_tokens")),
        reasoning_tokens=reasoning,
        provider_request_id=request_id,
    )


def estimate_call_cost(
    *,
    provider: ModelProvider,
    configured_model_name: str,
    returned_model_name: str | None,
    at: datetime,
    usage: ProviderUsage,
) -> CostEstimate:
    """本地模型费用为 0。未知云端型号不估算，避免把牌价套到对不上的名字上。"""
    if provider == ModelProvider.LOCAL:
        name = configured_model_name.strip() or None
        return CostEstimate(Decimal("0"), name, LOCAL_PRICE_VERSION)
    if provider != ModelProvider.DEEPSEEK:
        return CostEstimate(None, None, None)
    card = _price_card(returned_model_name)
    if card is None and _blank(returned_model_name):
        card = _price_card(configured_model_name)
    if card is None:
        return CostEstimate(None, None, None)
    version, cards = _price_table()
    prices = cards[card][1] if is_peak_hour(at) else cards[card][0]
    split = _input_split(usage)
    if split is None:
        return CostEstimate(None, None, None)
    miss, hit = split
    output = usage.output_tokens if usage.output_tokens is not None else 0
    miss_price, hit_price, output_price = prices
    raw = (Decimal(miss) * miss_price + Decimal(hit) * hit_price + Decimal(output) * output_price) / _MILLION
    amount = raw.quantize(_QUANTUM, rounding=ROUND_HALF_UP)
    return CostEstimate(amount, card, version)


def is_peak_hour(moment: datetime) -> bool:
    """工作日 UTC 01:00–04:00 与 06:00–10:00 为高峰。周末、2026 法定假日为低谷。"""
    utc = moment.astimezone(UTC) if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    day = utc.date()
    if day in _HOLIDAYS_2026:
        return False
    weekend = utc.weekday() >= 5
    if weekend and day not in _MAKEUP_WORKDAYS_2026:
        return False
    return (1 <= utc.hour < 4) or (6 <= utc.hour < 10)


def _price_card(model_name: str | None) -> str | None:
    if _blank(model_name):
        return None
    assert model_name is not None
    key = model_name.strip().lower()
    if key not in _price_table()[1]:
        return None
    return key


def _blank(value: str | None) -> bool:
    return value is None or not value.strip()


def _input_split(usage: ProviderUsage) -> tuple[int, int] | None:
    """返回 (未缓存输入, 缓存命中)。对不上的统计不硬凑。"""
    hit = usage.cache_read_tokens
    miss = usage.cache_miss_tokens
    prompt = usage.input_tokens
    if hit is not None and miss is not None:
        return miss, hit
    if hit is not None and prompt is not None and prompt >= hit:
        return prompt - hit, hit
    if miss is not None and prompt is not None and prompt >= miss:
        return miss, prompt - miss
    if prompt is not None and hit is None and miss is None:
        return prompt, 0
    return None


def _optional_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return stripped[:128]
