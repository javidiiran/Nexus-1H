"""NEXUS FUTURES Engine 2 coin-discovery sub-engine.

This module selects and ranks candidates only. Engine 3 remains responsible for
15m/5m/1m entry timing and final signal confirmation.
"""
from __future__ import annotations

import time
from math import log1p
from typing import Any

from .technical_ratings import TV_INTERVAL_COLUMNS

SCHEMA_VERSION = "nexus.engine2.trend-rank.v1"
MAX_CANDIDATES = 20
PIVOT_ZONE_TOLERANCE_ATR = 0.20


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _directional(value: Any) -> bool:
    return value in ("bullish", "bearish")


# Engine 2 owns its discovery indicators. These calculations are deliberately
# local to this sub-engine so its eligibility/ranking cannot silently change
# when Engine 1's reporting indicators are modified.
def _e2_true_ranges(candles: list[dict[str, Any]]) -> list[float]:
    ranges = []
    for index in range(1, len(candles)):
        current, previous = candles[index], candles[index - 1]
        ranges.append(max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"]),
        ))
    return ranges


def _e2_atr(candles: list[dict[str, Any]], period: int = 14) -> float | None:
    ranges = _e2_true_ranges(candles)
    return sum(ranges[-period:]) / period if len(ranges) >= period else None


def _e2_dmi_adx(candles: list[dict[str, Any]], period: int = 14) -> dict[str, float | None]:
    if len(candles) < period * 2 + 1:
        return {"plus_di": None, "minus_di": None, "adx": None}
    plus_dm, minus_dm, true_ranges = [], [], []
    for index in range(1, len(candles)):
        current, previous = candles[index], candles[index - 1]
        upward = current["high"] - previous["high"]
        downward = previous["low"] - current["low"]
        plus_dm.append(upward if upward > downward and upward > 0 else 0.0)
        minus_dm.append(downward if downward > upward and downward > 0 else 0.0)
        true_ranges.append(max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"]),
        ))
    plus_smoothed = sum(plus_dm[:period])
    minus_smoothed = sum(minus_dm[:period])
    tr_smoothed = sum(true_ranges[:period])
    dx_values = []
    for index in range(period, len(true_ranges)):
        plus_smoothed += plus_dm[index] - plus_smoothed / period
        minus_smoothed += minus_dm[index] - minus_smoothed / period
        tr_smoothed += true_ranges[index] - tr_smoothed / period
        plus_di = 100.0 * plus_smoothed / tr_smoothed if tr_smoothed else 0.0
        minus_di = 100.0 * minus_smoothed / tr_smoothed if tr_smoothed else 0.0
        denominator = plus_di + minus_di
        dx_values.append(100.0 * abs(plus_di - minus_di) / denominator if denominator else 0.0)
    if len(dx_values) < period:
        return {"plus_di": None, "minus_di": None, "adx": None}
    adx = sum(dx_values[:period]) / period
    for value in dx_values[period:]:
        adx = (adx * (period - 1) + value) / period
    final_plus = 100.0 * plus_smoothed / tr_smoothed if tr_smoothed else 0.0
    final_minus = 100.0 * minus_smoothed / tr_smoothed if tr_smoothed else 0.0
    return {"plus_di": final_plus, "minus_di": final_minus, "adx": adx}


def _e2_efficiency_ratio(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    window = closes[-period - 1:]
    path = sum(abs(window[index] - window[index - 1]) for index in range(1, len(window)))
    return abs(window[-1] - window[0]) / path if path > 0 else 0.0


def _e2_rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    changes = [closes[index] - closes[index - 1] for index in range(1, len(closes))]
    gains = [max(value, 0.0) for value in changes]
    losses = [max(-value, 0.0) for value in changes]
    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period
    for index in range(period, len(gains)):
        average_gain = (average_gain * (period - 1) + gains[index]) / period
        average_loss = (average_loss * (period - 1) + losses[index]) / period
    if average_loss == 0:
        return 100.0 if average_gain > 0 else 50.0
    relative_strength = average_gain / average_loss
    return 100.0 - 100.0 / (1.0 + relative_strength)


def _e2_ema_series(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    previous = sum(values[:period]) / period
    output = [previous]
    for value in values[period:]:
        previous = alpha * value + (1.0 - alpha) * previous
        output.append(previous)
    return output


def _e2_macd(closes: list[float]) -> dict[str, float | None]:
    if len(closes) < 35:
        return {"line": None, "signal": None, "histogram": None, "histogram_previous": None}
    fast = _e2_ema_series(closes, 12)
    slow = _e2_ema_series(closes, 26)
    fast_aligned = fast[-len(slow):]
    line_series = [left - right for left, right in zip(fast_aligned, slow)]
    signal_series = _e2_ema_series(line_series, 9)
    if not signal_series:
        return {"line": None, "signal": None, "histogram": None, "histogram_previous": None}
    histogram = line_series[-1] - signal_series[-1]
    previous_histogram = (
        line_series[-2] - signal_series[-2]
        if len(line_series) >= 2 and len(signal_series) >= 2 else None
    )
    return {
        "line": line_series[-1], "signal": signal_series[-1],
        "histogram": histogram, "histogram_previous": previous_histogram,
    }


def _aligned(direction: str, plus_di: Any, minus_di: Any) -> bool | None:
    plus, minus = _number(plus_di), _number(minus_di)
    if plus is None or minus is None:
        return None
    return plus > minus if direction == "bullish" else minus > plus


def _hourly_candles(asset: dict[str, Any]) -> list[dict[str, Any]]:
    """Return only validated, closed 1h OHLCV bars passed by Engine 1."""
    raw = asset.get("discovery_1h_candles")
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw[-240:]:
        if not isinstance(item, dict):
            continue
        row = {key: _number(item.get(key)) for key in ("time", "open", "high", "low", "close", "volume")}
        if any(row[key] is None for key in ("time", "open", "high", "low", "close")):
            continue
        if row["high"] < max(row["open"], row["close"], row["low"]):
            continue
        if row["low"] > min(row["open"], row["close"], row["high"]):
            continue
        row["time"] = int(row["time"])
        rows.append(row)
    rows.sort(key=lambda item: item["time"])
    # Remove duplicate timestamps, then keep only the latest uninterrupted
    # hourly sequence. A missing bar must not make an 8-row correction window
    # silently span more than eight hours or distort ATR/ADX/ER calculations.
    unique = {row["time"]: row for row in rows}
    ordered = [unique[key] for key in sorted(unique)][-240:]
    if not ordered:
        return []
    contiguous_reversed = [ordered[-1]]
    one_hour_ms = 60 * 60 * 1000
    for row in reversed(ordered[:-1]):
        if contiguous_reversed[-1]["time"] - row["time"] != one_hour_ms:
            break
        contiguous_reversed.append(row)
    return list(reversed(contiguous_reversed))


def _aggregate_1h_to_6h(candles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate six consecutive, closed 1h candles into genuine 6h OHLCV bars."""
    buckets: dict[int, list[dict[str, Any]]] = {}
    six_hours_ms = 6 * 60 * 60 * 1000
    one_hour_ms = 60 * 60 * 1000
    for candle in candles:
        stamp = int(candle["time"])
        bucket = stamp // six_hours_ms
        buckets.setdefault(bucket, []).append(candle)
    result = []
    for bucket, rows in sorted(buckets.items()):
        rows.sort(key=lambda item: item["time"])
        if len(rows) != 6:
            continue
        if any(rows[i]["time"] - rows[i - 1]["time"] != one_hour_ms for i in range(1, 6)):
            continue
        result.append({
            "time": bucket * six_hours_ms,
            "open": rows[0]["open"],
            "high": max(row["high"] for row in rows),
            "low": min(row["low"] for row in rows),
            "close": rows[-1]["close"],
            "volume": sum(_number(row.get("volume")) or 0.0 for row in rows),
        })
    return result



def _hourly_swing_zone(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    """Multi-factor 1h support/resistance discovery using independent evidence groups.

    Structural pivots create candidate zones. Supply/demand displacement, an
    approximate OHLCV volume profile, anchored VWAP and Fibonacci retracement
    add confluence. Oscillators and channel position are diagnostics only;
    they do not cast duplicate votes or become entry triggers.
    """
    if direction not in ("bullish", "bearish"):
        return {"qualified": False, "reason": "no_directional_hourly_trend"}
    candles = _hourly_candles(asset)
    price = _number(asset.get("last_price")) or _number(asset.get("last_closed_price"))
    atr = _e2_atr(candles, 14) if candles else None
    if len(candles) < 72 or price is None or price <= 0 or atr is None or atr <= 0:
        return {"qualified": False, "reason": "insufficient_multi_day_1h_ohlcv_or_atr"}

    window_start = max(0, len(candles) - 168)
    window = candles[window_start:]
    highs = [row["high"] for row in window]
    lows = [row["low"] for row in window]
    closes = [row["close"] for row in window]
    volumes = [_number(row.get("volume")) or 0.0 for row in window]
    side = "low" if direction == "bullish" else "high"

    # Confirmed pivots at several radii; duplicate radii around one extreme
    # are merged, so one swing cannot masquerade as several independent tests.
    raw_pivots: list[dict[str, Any]] = []
    for radius in (2, 3, 4):
        for index in range(radius, len(window) - radius):
            bar = window[index]
            left, right = window[index-radius:index], window[index+1:index+radius+1]
            for pivot_type in ("low", "high"):
                is_pivot = (
                    bar["low"] <= min(row["low"] for row in left + right)
                    and bar["low"] < min(row["low"] for row in left)
                    if pivot_type == "low" else
                    bar["high"] >= max(row["high"] for row in left + right)
                    and bar["high"] > max(row["high"] for row in left)
                )
                if not is_pivot:
                    continue
                future = window[index+1:min(len(window), index+9)]
                if len(future) < 3:
                    continue
                pivot_atr = _e2_atr(candles[:window_start+index+1], 14) or atr
                reaction = (
                    (max(row["high"] for row in future) - bar["low"]) / pivot_atr
                    if pivot_type == "low" else
                    (bar["high"] - min(row["low"] for row in future)) / pivot_atr
                )
                raw_pivots.append({
                    "type": pivot_type, "index": index,
                    "price": bar["low"] if pivot_type == "low" else bar["high"],
                    "reaction_atr": max(0.0, reaction), "radius": radius,
                })

    pivots: list[dict[str, Any]] = []
    for pivot in sorted(raw_pivots, key=lambda row: row["index"]):
        duplicate = next((row for row in reversed(pivots)
                          if row["type"] == pivot["type"]
                          and abs(row["index"] - pivot["index"]) <= 2
                          and abs(row["price"] - pivot["price"]) <= 0.25 * atr), None)
        if duplicate:
            duplicate["reaction_atr"] = max(duplicate["reaction_atr"], pivot["reaction_atr"])
            duplicate["radius"] = max(duplicate["radius"], pivot["radius"])
        else:
            pivots.append(pivot)

    # Candidate structural zones are clusters of independently separated pivots.
    clusters: list[dict[str, Any]] = []
    for pivot in (row for row in pivots if row["type"] == side):
        cluster = next((item for item in clusters
                        if abs(item["level"] - pivot["price"]) <= 0.55 * atr), None)
        if cluster is None:
            cluster = {"level": pivot["price"], "pivots": [], "reaction_sum": 0.0}
            clusters.append(cluster)
        if cluster["pivots"] and pivot["index"] - cluster["pivots"][-1]["index"] < 5:
            continue
        cluster["pivots"].append(pivot)
        cluster["level"] = sum(row["price"] for row in cluster["pivots"]) / len(cluster["pivots"])
        cluster["reaction_sum"] += pivot["reaction_atr"]

    candidates: list[dict[str, Any]] = []
    for cluster in clusters:
        count = len(cluster["pivots"])
        avg_reaction = cluster["reaction_sum"] / max(1, count)
        last_index = cluster["pivots"][-1]["index"]
        age = len(window) - 1 - last_index
        if age < 1 or age > 144:
            continue
        level = cluster["level"]
        # The zone is a volatility-scaled price area, not a single exact tick.
        half_width = max(0.18 * atr, min(0.38 * atr, 0.12 * level))
        zone_low, zone_high = level - half_width, level + half_width
        if direction == "bullish":
            invalidated = any(row["close"] < zone_low - 0.25 * atr
                              for row in window[last_index+1:])
            distance_atr = max(0.0, (price - zone_high) / atr)
            location = "1h_multi_factor_support"
        else:
            invalidated = any(row["close"] > zone_high + 0.25 * atr
                              for row in window[last_index+1:])
            distance_atr = max(0.0, (zone_low - price) / atr)
            location = "1h_multi_factor_resistance"
        # Admit a real test or an approach close enough to be actionable;
        # do not require a same-bar reversal or a lower-timeframe trigger.
        wrong_side_of_zone = (
            price < zone_low - 0.25*atr if direction == "bullish"
            else price > zone_high + 0.25*atr
        )
        if invalidated or wrong_side_of_zone or distance_atr > 0.55:
            continue

        # Structural score: independent touches and actual post-pivot reaction.
        structure_score = min(20.0, 9.0 + 5.0 * min(2, count-1)
                              + 2.5 * min(2.0, avg_reaction))
        # Supply/demand displacement: last opposite candle before a 3-bar impulse.
        displacement_best = 0.0
        block_low = block_high = None
        global_offset = window_start
        for local_index in range(max(2, last_index-18), min(len(window)-3, last_index+2)):
            base = window[local_index]
            reaction_rows = window[local_index+1:local_index+4]
            base_atr = _e2_atr(candles[:global_offset+local_index+1], 14) or atr
            if direction == "bullish":
                if base["close"] >= base["open"]:
                    continue
                displacement = (max(row["close"] for row in reaction_rows) - base["high"]) / base_atr
                zlo, zhi = base["low"], max(base["open"], base["close"])
            else:
                if base["close"] <= base["open"]:
                    continue
                displacement = (base["low"] - min(row["close"] for row in reaction_rows)) / base_atr
                zlo, zhi = min(base["open"], base["close"]), base["high"]
            overlaps = zlo <= zone_high + 0.35*atr and zhi >= zone_low - 0.35*atr
            if overlaps and displacement > displacement_best:
                displacement_best, block_low, block_high = displacement, zlo, zhi
        supply_demand_score = min(20.0, 20.0 * _clamp(displacement_best / 1.25))

        # Approximate volume profile: distribute each candle's volume over the
        # price bins it spans. OHLCV cannot reproduce trade-level volume-at-price.
        profile_low, profile_high = min(lows), max(highs)
        poc = None
        hvn_prices: list[float] = []
        if profile_high > profile_low:
            bin_count = 32
            bin_size = (profile_high - profile_low) / bin_count
            bins = [0.0] * bin_count
            for row, vol in zip(window, volumes):
                lo_i = max(0, min(bin_count-1, int((row["low"]-profile_low)/bin_size)))
                hi_i = max(0, min(bin_count-1, int((row["high"]-profile_low)/bin_size)))
                span = max(1, hi_i-lo_i+1)
                for bin_index in range(lo_i, hi_i+1):
                    bins[bin_index] += vol / span
            if max(bins) > 0:
                poc_i = bins.index(max(bins))
                poc = profile_low + (poc_i+0.5)*bin_size
                threshold = max(bins) * 0.72
                hvn_prices = [profile_low+(i+0.5)*bin_size for i,value in enumerate(bins) if value >= threshold]
        profile_distance = min((abs(level-value)/atr for value in ([poc] if poc is not None else [])+hvn_prices), default=None)
        volume_score = 15.0 * _clamp(1.0 - profile_distance/1.0) if profile_distance is not None else 0.0

        # Anchored VWAP from the latest pivot and a single Fibonacci retracement
        # cluster from the latest completed directional swing leg.
        anchor_global = global_offset + last_index
        anchored_rows = candles[anchor_global:]
        anchor_volume = sum(_number(row.get("volume")) or 0.0 for row in anchored_rows)
        anchored_vwap = (
            sum(((row["high"]+row["low"]+row["close"])/3.0)*(_number(row.get("volume")) or 0.0)
                for row in anchored_rows)/anchor_volume if anchor_volume > 0 else None
        )
        vwap_distance = abs(level-anchored_vwap)/atr if anchored_vwap is not None else None
        vwap_score = 7.5 * _clamp(1.0-(vwap_distance or 99.0)/0.75) if vwap_distance is not None else 0.0

        fib_level = None
        if side == "low":
            prior_highs = [p for p in pivots if p["type"] == "high" and p["index"] < last_index]
            if prior_highs:
                swing_high = max(prior_highs[-3:], key=lambda row: row["price"])
                swing_low = cluster["pivots"][-1]["price"]
                fib_level = swing_high["price"] - 0.618*(swing_high["price"]-swing_low)
        else:
            prior_lows = [p for p in pivots if p["type"] == "low" and p["index"] < last_index]
            if prior_lows:
                swing_low = min(prior_lows[-3:], key=lambda row: row["price"])
                swing_high = cluster["pivots"][-1]["price"]
                fib_level = swing_low["price"] + 0.618*(swing_high["price"]-swing_low["price"])
        fib_distance = abs(level-fib_level)/atr if fib_level is not None else None
        fib_score = 7.5 * _clamp(1.0-(fib_distance or 99.0)/0.75) if fib_distance is not None else 0.0
        confluence_score = volume_score + vwap_score + fib_score

        # Reaction/volume behaviour is one validation group; RSI/MACD/DI do not
        # duplicate the structural evidence and are not hard admission gates.
        rejection_score = 5.0 * _clamp(avg_reaction/1.5)
        recent_volume = sum(volumes[-3:])/max(1,len(volumes[-3:]))
        baseline_volume = sum(volumes[-23:-3])/max(1,len(volumes[-23:-3]))
        relative_volume = recent_volume/baseline_volume if baseline_volume > 0 else None
        activity_score = 5.0 * _clamp((relative_volume or 0.0)/1.8)
        reaction_score = rejection_score + activity_score

        total_zone_score = structure_score + supply_demand_score + confluence_score + reaction_score
        # Score is normalized to 100. A zone needs structural evidence and at
        # least moderate independent confluence; trend/momentum cannot create it.
        total_zone_score = min(100.0, total_zone_score)
        if total_zone_score < 28.0:
            continue

        # Detect equal lows/highs as a liquidity pool, but count it only as a
        # label/diagnostic within the structural group (not an extra score).
        equal_pool = count >= 2 and max(row["price"] for row in cluster["pivots"]) - min(
            row["price"] for row in cluster["pivots"]) <= 0.55*atr
        same_side = sorted((row for row in pivots if row["type"] == side), key=lambda row: row["index"])
        shape = "first_or_unconfirmed_sequence"
        if len(same_side) >= 2:
            previous, latest = same_side[-2], same_side[-1]
            shape = (
                "higher_low" if direction == "bullish" and latest["price"] > previous["price"] else
                "lower_low" if direction == "bullish" else
                "lower_high" if latest["price"] < previous["price"] else "higher_high"
            )
        rsi_divergence = False
        same_side = sorted((row for row in pivots if row["type"] == side), key=lambda row: row["index"])
        if len(same_side) >= 2:
            previous_pivot, latest_pivot = same_side[-2], same_side[-1]
            previous_rsi = _e2_rsi(closes[:previous_pivot["index"]+1], 14)
            latest_rsi = _e2_rsi(closes[:latest_pivot["index"]+1], 14)
            if previous_rsi is not None and latest_rsi is not None:
                rsi_divergence = (
                    latest_pivot["price"] < previous_pivot["price"] and latest_rsi > previous_rsi
                    if direction == "bullish" else
                    latest_pivot["price"] > previous_pivot["price"] and latest_rsi < previous_rsi
                )
        last_bar = window[-1]
        liquidity_sweep = (
            last_bar["low"] < level - 0.05*atr and last_bar["close"] > level
            if direction == "bullish" else
            last_bar["high"] > level + 0.05*atr and last_bar["close"] < level
        )
        reaction_score = min(10.0, reaction_score + (2.0 if liquidity_sweep else 0.0))
        total_zone_score = min(100.0, total_zone_score + (2.0 if liquidity_sweep else 0.0))
        recency = 1.0 - min(1.0, age/144.0)
        candidates.append({
            "qualified": True, "timeframe": "1h", "location": location,
            "zone_low": zone_low, "zone_high": zone_high, "level": level,
            "pivot_price": level, "pivot_type": side, "pivot_shape": shape,
            "age_bars": age, "age_minutes": age*60, "distance_atr": distance_atr,
            "atr": atr, "price": price, "touch_count": count,
            "average_rejection_atr": avg_reaction, "zone_strength": round(total_zone_score,3),
            "zone_score": round(total_zone_score,3),
            "selection_score": round(total_zone_score + 4.0*recency - 5.0*distance_atr,3),
            "last_pivot_index": anchor_global, "pivot_sequence_in_selected_zone": True,
            "pivot_sequence_latest_price": cluster["pivots"][-1]["price"],
            "equal_high_low_liquidity_pool": bool(equal_pool),
            "supply_demand_zone": {"low": block_low, "high": block_high,
                                   "displacement_atr": round(displacement_best,3)},
            "reason": None,
            "market_indicators": {
                "approx_volume_profile_poc": poc,
                "approx_volume_profile_hvn_count": len(hvn_prices),
                "zone_to_profile_distance_atr": round(profile_distance,4) if profile_distance is not None else None,
                "anchored_vwap": anchored_vwap,
                "zone_to_anchored_vwap_atr": round(vwap_distance,4) if vwap_distance is not None else None,
                "fibonacci_0_618_level": fib_level,
                "zone_to_fibonacci_atr": round(fib_distance,4) if fib_distance is not None else None,
                "relative_volume_3_vs_previous_20": round(relative_volume,4) if relative_volume is not None else None,
                "average_rejection_atr": round(avg_reaction,4),
                "equal_high_low_liquidity_pool": bool(equal_pool),
                "liquidity_sweep_rejection": bool(liquidity_sweep),
                "donchian_24_position": round(
                    (price-min(lows[-24:]))/max(1e-12,max(highs[-24:])-min(lows[-24:])),4),
                "bollinger_20_2_position": round(
                    (price-(sum(closes[-20:])/20-2*(sum((v-sum(closes[-20:])/20)**2 for v in closes[-20:])/20)**0.5)) /
                    max(1e-12,4*(sum((v-sum(closes[-20:])/20)**2 for v in closes[-20:])/20)**0.5),4),
                "rsi_pivot_divergence": bool(rsi_divergence),
                "pivot_sequence": shape,
                "pivot_count_7d": len(pivots),
                "lookback_hours": len(window),
                "zone_score_groups": {
                    "structure": round(structure_score,3),
                    "supply_demand": round(supply_demand_score,3),
                    "volume_profile": round(volume_score,3),
                    "anchored_vwap": round(vwap_score,3),
                    "fibonacci": round(fib_score,3),
                    "reaction_and_volume": round(reaction_score,3),
                },
            },
        })

    if not candidates:
        return {"qualified": False, "reason": "no_quality_directional_1h_zone_near_price"}
    return max(candidates, key=lambda row: row["selection_score"])

def _intraday_swing_zone(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    """Select a confirmed 15m/30m support or resistance swing for discovery."""
    if direction not in ("bullish", "bearish"):
        return {"qualified": False, "reason": "no_directional_hourly_trend"}
    tfs = asset.get("timeframes") or {}
    price = _number(asset.get("last_price")) or _number(asset.get("last_closed_price"))
    if price is None or price <= 0:
        return {"qualified": False, "reason": "live_price_unavailable"}
    expected_pivot = "low" if direction == "bullish" else "high"
    choices = []
    for tf in ("15m", "30m"):
        frame = tfs.get(tf) or {}
        swing = frame.get("swing_trigger") or {}
        atr = _number(frame.get("atr14"))
        pivot = _number(swing.get("pivot_price"))
        distance = _number(swing.get("distance_to_pivot_atr"))
        age = _number(swing.get("pivot_age_minutes"))
        if frame.get("status") != "ok" or swing.get("qualified") is not True:
            continue
        if atr is None or atr <= 0 or pivot is None or distance is None or age is None:
            continue
        # Engine 1 already confirms the pivot type, age and distance. Engine 2
        # must not add a second trigger/momentum gate; Engine 3 owns entry timing.
        max_distance = _number(swing.get("max_distance_atr")) or 1.5
        max_age = _number(swing.get("max_pivot_age_minutes")) or 180.0
        if (swing.get("pivot_type") != expected_pivot
                or distance < 0 or distance > max_distance or age > max_age):
            continue
        # The live price must remain on the trend side of the pivot:
        # resistance for SELL, support for BUY.
        if direction == "bearish":
            zone_low, zone_high = pivot - max_distance * atr, pivot
            location = f"{tf}_resistance"
            if not (zone_low <= price < pivot):
                continue
        else:
            zone_low, zone_high = pivot, pivot + max_distance * atr
            location = f"{tf}_support"
            if not (pivot < price <= zone_high):
                continue
        choices.append({
            "qualified": True, "timeframe": tf, "location": location,
            "zone_low": zone_low, "zone_high": zone_high, "level": pivot,
            "pivot_price": pivot, "pivot_type": expected_pivot,
            "age_bars": swing.get("pivot_age_bars"),
            "age_minutes": age, "distance_atr": distance, "atr": atr,
            "price": price, "near_edge": True,
            "pivot_shape": swing.get("pivot_shape"),
            "trigger_confirmation_count": swing.get("trigger_confirmation_count"),
            "momentum_confirmations": swing.get("momentum_confirmations"),
            "smc_break": swing.get("smc_break"),
            "reason": None,
        })
    if not choices:
        return {"qualified": False, "reason": "no_valid_15m_or_30m_swing_at_directional_support_resistance"}
    # Prefer the closer, fresher swing; use 30m as a small tie-breaker against noise.
    return max(choices, key=lambda zone: (
        1.0 - zone["distance_atr"],
        1.0 - zone["age_minutes"] / 180.0,
        0.05 if zone["timeframe"] == "30m" else 0.0,
    ))


def _hourly_zone(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    """Build a real 1h supply/demand zone from a base candle and confirmed displacement."""
    h1 = ((asset.get("timeframes") or {}).get("1h") or {})
    candles = _hourly_candles(asset)
    price = _number(asset.get("last_price")) or _number(asset.get("last_closed_price"))
    atr = _number(h1.get("atr14"))
    if atr is None or atr <= 0 or price is None or price <= 0 or len(candles) < 60:
        return {"qualified": False, "reason": "raw_hourly_ohlcv_or_atr_unavailable"}

    candidates = []
    start = max(20, len(candles) - 96)
    for index in range(start, len(candles) - 3):
        base = candles[index]
        formation_atr = _e2_atr(candles[max(0, index - 20):index + 1], 14)
        if formation_atr is None or formation_atr <= 0:
            continue
        reaction = candles[index + 1:index + 4]
        if direction == "bearish":
            # Supply: last bullish/base candle before a decisive bearish displacement.
            if base["close"] < base["open"]:
                continue
            displacement = (base["low"] - min(row["close"] for row in reaction)) / formation_atr
            zone_low, zone_high = min(base["open"], base["close"]), base["high"]
            invalidated = any(row["close"] > zone_high + 0.15 * formation_atr
                              for row in candles[index + 4:])
            near = price <= zone_high + 0.05 * atr and price >= zone_low - 0.60 * atr
            distance = max(0.0, (zone_low - price) / atr)
            location = "1h_supply_resistance"
        else:
            # Demand: last bearish/base candle before a decisive bullish displacement.
            if base["close"] > base["open"]:
                continue
            displacement = (max(row["close"] for row in reaction) - base["high"]) / formation_atr
            zone_low, zone_high = base["low"], max(base["open"], base["close"])
            invalidated = any(row["close"] < zone_low - 0.15 * formation_atr
                              for row in candles[index + 4:])
            near = price >= zone_low - 0.05 * atr and price <= zone_high + 0.60 * atr
            distance = max(0.0, (price - zone_high) / atr)
            location = "1h_demand_support"
        if displacement < 0.80 or invalidated or not near:
            continue
        age = len(candles) - 1 - index
        if age < 3 or age > 96:
            continue
        retests = sum(
            1 for row in candles[index + 4:]
            if row["low"] <= zone_high and row["high"] >= zone_low
        )
        candidates.append({
            "qualified": True, "location": location,
            "zone_low": zone_low, "zone_high": zone_high,
            "level": zone_high if direction == "bearish" else zone_low,
            "age_bars": age, "distance_atr": distance, "atr": atr,
            "price": price, "near_edge": True,
            "displacement_atr": round(displacement, 3),
            "retest_count": retests, "base_time": base.get("time"),
            "structure_state": (h1.get("structure") or {}).get("state"),
            "reason": None,
        })
    if not candidates:
        return {"qualified": False, "reason": "no_valid_unbroken_1h_supply_demand_zone"}
    # Prefer the freshest, strongest zone that price is currently approaching.
    chosen = max(candidates, key=lambda zone: (
        1.0 - zone["age_bars"] / 100.0,
        zone["displacement_atr"],
        -zone["distance_atr"],
        -zone["retest_count"],
    ))
    return chosen


def _confirmed_correction_swing(candles: list[dict[str, Any]], direction: str,
                                zone: dict[str, Any] | None = None) -> dict[str, Any]:
    """Require a confirmed 1h correction pivot in the zone and in sequence.

    SELL needs a confirmed lower-high pivot; BUY needs a confirmed higher-low
    pivot. The final closed trigger candle confirms the pivot from its right
    side, so a still-forming extreme or an unconfirmed first pivot is rejected.
    """
    if len(candles) < 34 or direction not in ("bullish", "bearish"):
        return {"qualified": False, "reason": "insufficient_hourly_swing_history"}

    correction = candles[-9:-1]
    prior = candles[-33:-9]
    if len(correction) != 8 or len(prior) < 20:
        return {"qualified": False, "reason": "insufficient_hourly_swing_history"}

    trigger = candles[-1]
    pivots = []
    for index in range(1, len(correction) - 1):
        left, pivot, right = correction[index - 1:index + 2]
        if direction == "bearish":
            confirmed = pivot["high"] > left["high"] and pivot["high"] > right["high"]
            if confirmed:
                pivots.append((index, pivot["high"]))
        else:
            confirmed = pivot["low"] < left["low"] and pivot["low"] < right["low"]
            if confirmed:
                pivots.append((index, pivot["low"]))

    if not pivots:
        # The final candle of the correction window can itself be the pivot:
        # the separate latest closed trigger candle is its right-side
        # confirmation. This is essential for a monotonic pullback/rally that
        # turns immediately after printing its extreme.
        left, pivot = correction[-2], correction[-1]
        terminal_pivot = (
            pivot["high"] > left["high"] if direction == "bearish"
            else pivot["low"] < left["low"]
        )
        if terminal_pivot:
            pivots.append((len(correction) - 1,
                           pivot["high"] if direction == "bearish" else pivot["low"]))
    if not pivots:
        return {"qualified": False, "reason": "correction_swing_pivot_not_confirmed"}

    # Use the latest confirmed pivot in the correction; the final closed
    # trigger candle confirms it from the right.
    pivot_index, pivot_price = pivots[-1]
    if direction == "bearish":
        prior_reference = max(row["high"] for row in prior)
        sequence_ok = pivot_price < prior_reference
        trigger_confirms = trigger["high"] < pivot_price
        location_ok = (
            zone is None or (
                _number(zone.get("zone_low")) is not None
                and _number(zone.get("zone_high")) is not None
                and pivot_price >= float(zone["zone_low"]) - 0.60 * float(zone.get("atr") or 0.0)
                and pivot_price <= float(zone["zone_high"]) + 0.05 * float(zone.get("atr") or 0.0)
            )
        )
        swing_type = "lower_high"
    else:
        prior_reference = min(row["low"] for row in prior)
        sequence_ok = pivot_price > prior_reference
        trigger_confirms = trigger["low"] > pivot_price
        location_ok = (
            zone is None or (
                _number(zone.get("zone_low")) is not None
                and _number(zone.get("zone_high")) is not None
                and pivot_price >= float(zone["zone_low"]) - 0.05 * float(zone.get("atr") or 0.0)
                and pivot_price <= float(zone["zone_high"]) + 0.60 * float(zone.get("atr") or 0.0)
            )
        )
        swing_type = "higher_low"

    qualified = bool(sequence_ok and trigger_confirms and location_ok)
    return {
        "qualified": qualified,
        "type": swing_type,
        "pivot_price": pivot_price,
        "pivot_time": correction[pivot_index].get("time"),
        "pivot_age_bars": len(correction) - 1 - pivot_index + 1,
        "prior_swing_reference": prior_reference,
        "sequence_confirmed": bool(sequence_ok),
        "trigger_confirms_pivot": bool(trigger_confirms),
        "pivot_in_zone": bool(location_ok),
        "reason": None if qualified else (
            "correction_pivot_not_a_confirmed_lower_high" if direction == "bearish"
            else "correction_pivot_not_a_confirmed_higher_low"
        ),
    }


def _hourly_reversal(asset: dict[str, Any], direction: str,
                     zone: dict[str, Any] | None = None) -> dict[str, Any]:
    """Measure 1h continuation evidence at an already-qualified S/R zone.

    The multi-day 1h zone is the discovery gate. Continuation evidence is
    diagnostic/ranking-only: Engine 2 must not discard a valid support or
    resistance level because a 1h candle, MACD, RSI or DI has not turned yet.
    Engine 3 owns the actual entry trigger and confirmation sequence.
    """
    candles = _hourly_candles(asset)
    if len(candles) < 60 or direction not in ("bullish", "bearish"):
        return {"qualified": False, "reason": "raw_hourly_ohlcv_unavailable"}
    if zone is not None and zone.get("qualified") is not True:
        return {"qualified": False, "reason": "hourly_support_resistance_zone_not_qualified"}

    closes = [row["close"] for row in candles]
    atr = _e2_atr(candles, 14)
    if atr is None or atr <= 0:
        return {"qualified": False, "reason": "hourly_atr_unavailable"}

    last, previous = candles[-1], candles[-2]
    body = abs(last["close"] - last["open"])
    price_confirmation = (
        last["close"] > last["open"] and last["close"] > previous["close"]
        and body >= 0.08 * atr
        if direction == "bullish"
        else last["close"] < last["open"] and last["close"] < previous["close"]
        and body >= 0.08 * atr
    )

    macd_now = _e2_macd(closes)
    macd_prev = _e2_macd(closes[:-1])
    hist_now = _number(macd_now.get("histogram"))
    hist_prev = _number(macd_prev.get("histogram"))
    macd_confirmation = (
        hist_now is not None and hist_prev is not None
        and (hist_now > hist_prev if direction == "bullish" else hist_now < hist_prev)
    )

    rsi_now = _e2_rsi(closes, 14)
    rsi_prev = _e2_rsi(closes[:-1], 14)
    rsi_confirmation = (
        rsi_now is not None and rsi_prev is not None
        and (rsi_now > rsi_prev and rsi_now >= 45.0
             if direction == "bullish"
             else rsi_now < rsi_prev and rsi_now <= 55.0)
    )

    dmi = _e2_dmi_adx(candles, 14)
    di_confirmation = _aligned(direction, dmi.get("plus_di"), dmi.get("minus_di")) is True

    confirmations = {
        "closed_1h_price_continuation": bool(price_confirmation),
        "macd_histogram_directional_expansion": bool(macd_confirmation),
        "rsi_directional_slope": bool(rsi_confirmation),
        "hourly_di_alignment": bool(di_confirmation),
    }
    confirmation_count = sum(confirmations.values())
    # Avoid a signal based only on lagging oscillators: price or MACD must
    # participate, while any second independent confirmation may complete it.
    momentum_present = bool(price_confirmation or macd_confirmation)
    continuation_confirmed = confirmation_count >= 2 and momentum_present

    return {
        # "qualified" means the diagnostic ran on valid hourly data. It is
        # deliberately not an admission gate; only the 1h S/R zone is.
        "qualified": True,
        "continuation_confirmed": bool(continuation_confirmed),
        "trigger_model": "1h_zone_with_continuation_evidence_for_ranking_only",
        "confirmation_count": confirmation_count,
        "required_confirmation_count": 2,
        "confirmations": confirmations,
        "momentum_present": momentum_present,
        "correction_qualified": None,
        "correction_swing_confirmed": None,
        "correction_swing": {
            "qualified": False,
            "type": None,
            "reason": "no_local_1h_trigger_required_engine3_owns_entry",
        },
        "closed_1h_reversal_candle": bool(price_confirmation),
        "indicator_turn": bool(macd_confirmation or rsi_confirmation),
        "turn_confirmation": bool(continuation_confirmed),
        "macd_histogram_turn": bool(macd_confirmation),
        "rsi_signal_turn": bool(rsi_confirmation),
        "rsi14": rsi_now,
        "histogram": hist_now,
        "histogram_previous": hist_prev,
        "trigger_candle_time": last.get("time"),
        "trigger_candle_close": last.get("close"),
        "trigger_candle_high": last.get("high"),
        "trigger_candle_low": last.get("low"),
        "reason": None,
    }



def _timeframe_quality(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    """Calculate daily, native 1h and genuinely aggregated 6h quality for ranking only."""
    daily = asset.get("daily_trend") or {}
    h1 = ((asset.get("timeframes") or {}).get("1h") or {})
    raw_1h = _hourly_candles(asset)
    h1_closes = [row["close"] for row in raw_1h]
    h1_dmi = _e2_dmi_adx(raw_1h, 14) if raw_1h else (h1.get("dmi_adx14") or {})
    h1_adx = _number(h1_dmi.get("adx"))
    # A 14-hour ER is too short to describe multi-day trend continuity. Blend
    # 24h, 72h and 168h ER so smooth multi-day movement is visible in ranking.
    h1_er_windows = {
        "24h": _e2_efficiency_ratio(h1_closes, 24) if h1_closes else None,
        "72h": _e2_efficiency_ratio(h1_closes, 72) if h1_closes else None,
        "168h": _e2_efficiency_ratio(h1_closes, 168) if h1_closes else None,
    }
    h1_er_weights = {"24h": 0.20, "72h": 0.35, "168h": 0.45}
    h1_er_available = [(value, h1_er_weights[key]) for key, value in h1_er_windows.items()
                       if value is not None]
    h1_er = (
        sum(value * weight for value, weight in h1_er_available)
        / sum(weight for _, weight in h1_er_available)
        if h1_er_available else None
    )
    h1_atr = _e2_atr(raw_1h, 14) if raw_1h else _number(h1.get("atr14"))
    h1_last = h1_closes[-1] if h1_closes else None
    h1_atr_pct = h1_atr / h1_last * 100 if h1_atr and h1_last else _number(h1.get("atr_pct"))

    h6_bars = _aggregate_1h_to_6h(raw_1h)
    h6_closes = [row["close"] for row in h6_bars]
    h6_dmi = _e2_dmi_adx(h6_bars, 14) if h6_bars else {}
    h6_adx = _number(h6_dmi.get("adx"))
    h6_er = _e2_efficiency_ratio(h6_closes, 14) if h6_closes else None
    h6_atr = _e2_atr(h6_bars, 14) if h6_bars else None
    h6_last = h6_closes[-1] if h6_closes else None
    h6_atr_pct = h6_atr / h6_last * 100 if h6_atr and h6_last else None

    daily_adx = _number(daily.get("adx14"))
    daily_er_values = [
        value for value in (_number(daily.get("efficiency_ratio_7d")),
                            _number(daily.get("efficiency_ratio_14d"))) if value is not None
    ]
    daily_er = sum(daily_er_values) / len(daily_er_values) if daily_er_values else None

    def di_factor(plus: Any, minus: Any) -> float:
        aligned = _aligned(direction, plus, minus)
        return 0.35 if aligned is False else 0.70 if aligned is None else 1.0

    def trend_quality(adx: float | None, er: float | None,
                      atr_pct: float | None, factor: float) -> float:
        adx_part = _clamp((adx or 0.0) / 35.0)
        er_part = _clamp(er or 0.0)
        volatility_part = 1.0 - _clamp((atr_pct or 0.0) / 12.0)
        return factor * (0.35 * adx_part + 0.45 * er_part + 0.20 * volatility_part)

    daily_quality = trend_quality(        daily_adx, daily_er, _number(daily.get("atr_pct")),
        di_factor(daily.get("plus_di14"), daily.get("minus_di14")),
    )
    h1_quality = trend_quality(
        h1_adx, h1_er, h1_atr_pct,
        di_factor(h1_dmi.get("plus_di"), h1_dmi.get("minus_di")),
    )
    h6_available = h6_adx is not None and h6_er is not None and h6_atr_pct is not None
    h6_quality = trend_quality(
        h6_adx, h6_er, h6_atr_pct,
        di_factor(h6_dmi.get("plus_di"), h6_dmi.get("minus_di")),
    ) if h6_available else 0.0
    total = 100.0 * (daily_quality + h6_quality + h1_quality) / 3.0
    return {
        "score": round(total, 3),
        "daily": {"adx": daily_adx, "er": daily_er, "atr_pct": _number(daily.get("atr_pct")),
                  "quality": round(daily_quality, 4), "source": "daily_profile"},
        "6h": {"adx": h6_adx, "er": h6_er, "atr_pct": h6_atr_pct,
               "quality": round(h6_quality, 4),
               "source": "aggregated_from_six_consecutive_closed_1h_ohlcv_bars" if h6_available else "unavailable_insufficient_1h_history",
               "aggregated_bar_count": len(h6_bars)},
        "1h": {"adx": h1_adx, "er": h1_er, "er_24h": h1_er_windows["24h"],
               "er_72h": h1_er_windows["72h"], "er_168h": h1_er_windows["168h"],
               "atr_pct": h1_atr_pct, "quality": round(h1_quality, 4),
               "source": "computed_from_raw_1h_ohlcv_24h_72h_168h_continuity"},
        "policy": "ranking_only_after_all_discovery_conditions_pass",
    }


def _asset_score(asset: dict[str, Any], max_quote_volume: float,
                 daily_leader: bool = False,
                 btc_timing: dict[str, Any] | None = None,
                 direction_override: str | None = None) -> dict[str, Any]:
    """Discover assets at a qualified multi-day 1h S/R test.

    BTC 1h direction and the asset's 4h alignment define the permitted
    continuation regime. A local 1h reversal trigger is deliberately not an
    Engine 2 admission gate; Engine 3 owns entry timing and confirmation.
    """
    symbol = asset.get("symbol", "unknown")
    daily = asset.get("daily_trend") or {}
    tfs = asset.get("timeframes") or {}
    h1, h4 = tfs.get("1h") or {}, tfs.get("4h") or {}
    # Discovery direction comes from BTC 1H permission. The asset's 1h
    # direction is allowed to be countertrend: that is often the correction
    # leg we need to see reach its own S/R before reversing. Its 4h direction
    # is considered only as soft ranking confluence.
    direction = (
        direction_override if _directional(direction_override)
        else h1.get("direction", "unknown")
    )
    price = _number(asset.get("last_price")) or _number(asset.get("last_closed_price"))
    quote_volume = _number((asset.get("derivatives") or {}).get("quote_volume_24h"))
    rejects: list[str] = []
    evidence: list[str] = []

    if asset.get("data_status") != "ok":
        rejects.append("asset_hourly_data_unavailable")
    if h1.get("status") != "ok":
        rejects.append("insufficient_1h_discovery_data")
    if not _directional(direction):
        rejects.append("no_permitted_btc_1h_market_direction")
    # Asset 4h direction is deliberately not an eligibility gate. It is
    # reflected below as soft ranking confluence only.
    if price is None or price <= 0:
        rejects.append("live_price_unavailable")

    # The multi-day 1h support/resistance zone is the hard discovery gate.
    # 15m/30m swings are retained only as secondary confluence, not as the
    # source of the main resistance/support level.
    zone = _hourly_swing_zone(asset, direction) if _directional(direction) else {"qualified": False}
    micro_zone = _intraday_swing_zone(asset, direction) if _directional(direction) else {"qualified": False}

    # A clustered 1h zone is the sole price-location gate. 1h price/MACD/RSI/DI
    # continuation readings are ranking evidence only: waiting for them here
    # duplicated Engine 3's entry trigger and rejected valid levels.
    # Engine 2 discovers location only. No local reversal/pivot-sequence trigger
    # is allowed to reject an already-qualified 1h zone; Engine 3 owns entry timing.
    reversal = {"qualified": False, "continuation_confirmed": False, "confirmation_count": 0,
                "reason": "entry_confirmation_reserved_for_engine3"}
    correction_swing = {}
    zone_ok = zone.get("qualified") is True
    trigger = {
        "qualified": bool(zone_ok), "timeframe": "1h" if zone_ok else None,
        "continuation_confirmed": False, "pivot_type": zone.get("pivot_type"),
        "pivot_price": zone.get("pivot_price"), "pivot_shape": zone.get("pivot_shape"),
        "correction_swing": correction_swing, "reversal_confirmation": reversal,
        "age_minutes": zone.get("age_minutes"), "distance_atr": zone.get("distance_atr"),
        "touch_count": zone.get("touch_count"),
        "average_rejection_atr": zone.get("average_rejection_atr"),
        "market_indicators": zone.get("market_indicators"),
        "micro_timeframe_confirmation": bool(micro_zone.get("qualified")),
        "micro_timeframe": micro_zone.get("timeframe"),
        "reason": zone.get("reason") if not zone_ok else None,
    }
    if not zone.get("qualified"):
        rejects.append(zone.get("reason") or "no_confirmed_1h_support_resistance_zone_near_price")
    quality = _timeframe_quality(asset, direction) if _directional(direction) else {
        "score": 0.0, "daily": {}, "6h": {}, "1h": {},
        "policy": "ranking_only_after_all_discovery_conditions_pass",
    }
    swing = ((h1.get("structure") or {}).get("swing") or {})
    dmi = h1.get("dmi_adx14") or {}
    di_aligned = _aligned(direction, dmi.get("plus_di"), dmi.get("minus_di")) if _directional(direction) else None
    trend_strength = abs(_number(h1.get("trend_score")) or 0.0)
    h4_strength = abs(_number(h4.get("trend_score")) or 0.0)
    zone_distance_value = _number(zone.get("distance_atr"))
    zone_distance = zone_distance_value if zone_distance_value is not None else 99.0
    zone_age = _number(zone.get("age_minutes")) or 7200.0

    # Quality, freshness, continuation evidence and distance rank only assets
    # that passed the 1h zone and 1h data and 1h zone gates.
    zone_score = _number(zone.get("zone_score")) or 0.0
    zone_quality = 12.0 * _clamp(zone_score / 100.0) * _clamp(1.0 - zone_distance / 1.0)
    continuation_count = int(reversal.get("confirmation_count") or 0)
    freshness = 6.0 * _clamp(1.0 - max(0.0, zone_age) / 7200.0)
    h4_alignment_factor = (1.0 if h4.get("direction") == direction else
                           0.5 if not _directional(h4.get("direction")) else 0.0)
    h4_confluence_points = 3.0 * _clamp(h4_strength / 100.0) * h4_alignment_factor
    trend_alignment = 5.0 * _clamp(trend_strength / 100.0) + h4_confluence_points
    di_points = 3.0 if di_aligned is True else 1.0 if di_aligned is None else 0.0

    market = zone.get("market_indicators") or {}
    shape = zone.get("pivot_shape") if zone_ok else None
    trigger_data = market
    swing_points = 0.0
    if shape in ("higher_low", "lower_high"):
        swing_points += 2.0
    if _number(zone.get("touch_count")) is not None:
        swing_points += min(2.0, float(zone.get("touch_count")) * 0.5)
    if micro_zone.get("qualified"):
        swing_points += 1.0
    if market.get("rsi_pivot_divergence") is True:
        swing_points += 1.0
    swing_points = min(6.0, swing_points)

    # In the 20-symbol hourly sample, RSI pivot divergence added modest value;
    # Donchian/Bollinger extremes were weaker than the confirmed-zone gate.
    # Keep them as diagnostics rather than letting them inflate candidate ranks.
    structure_points = 0.0
    relative_volume = _number(market.get("relative_volume_3_vs_previous_20"))
    if relative_volume is not None and relative_volume >= 1.30:
        structure_points += 0.5
    if market.get("rsi_pivot_divergence") is True:
        structure_points += 1.5
    if _number(zone.get("average_rejection_atr")) is not None:
        structure_points += min(2.0, max(0.0, float(zone["average_rejection_atr"])) * 0.8)
    if zone.get("touch_count", 0) >= 2:
        structure_points += 1.0
    zone_poc_distance = _number(market.get("zone_vs_volume_poc_atr"))
    if zone_poc_distance is not None and abs(zone_poc_distance) <= 0.50:
        structure_points += 0.5
    structure_points = min(8.0, structure_points)

    liquidity_points = (
        2.0 * log1p(max(0.0, quote_volume)) / log1p(max_quote_volume)
        if quote_volume is not None and max_quote_volume > 0 else 0.0
    )
    rating_map = ((asset.get("technical_rating") or {}).get("ratings") or {})
    expected = "BULLISH" if direction == "bullish" else "BEARISH"
    opposite = "BEARISH" if direction == "bullish" else "BULLISH"
    rating_points = 0.0
    for tf, weight in (("1h", 1.5), ("4h", 1.0), ("1d", 0.5)):
        value = str(rating_map.get(tf) or "").upper()
        rating_points += weight if value == expected else 0.0 if value == opposite else weight / 2.0

    # BTC is a timing alarm, not a discovery gate. A BTC test of its own
    # directional 1h level adds a small ranking preference; a confirmed BTC
    # reversal adds a little more. Asset-level S/R + trigger remain mandatory.
    btc_timing = btc_timing if isinstance(btc_timing, dict) else {}
    btc_near_level = btc_timing.get("near_level") is True
    btc_triggered = btc_timing.get("trigger_confirmed") is True
    btc_timing_points = (2.0 if btc_near_level else 0.0) + (3.0 if btc_triggered else 0.0)
    daily_adx = _number((quality.get("daily") or {}).get("adx"))
    daily_er = _number((quality.get("daily") or {}).get("er"))
    daily_dmi = daily.get("dmi_adx14") or {}
    daily_alignment = _aligned(
        direction, daily_dmi.get("plus_di", daily.get("plus_di14")),
        daily_dmi.get("minus_di", daily.get("minus_di14")),
    )
    aligned_daily_er = (daily_er or 0.0) * (
        1.0 if daily_alignment is True else 0.0 if daily_alignment is False else 0.5
    )
    # Daily ADX + directionally aligned ER is the primary ranking key.
    # This key is considered only after all hard discovery gates pass.
    daily_adx_er_priority = (
        50.0 * _clamp((daily_adx or 0.0) / 40.0)
        + 50.0 * _clamp(aligned_daily_er)
    )
    total = min(100.0, quality["score"] * 0.47 + zone_quality + freshness
                + trend_alignment + di_points + liquidity_points + rating_points
                + swing_points + structure_points + btc_timing_points)
    if btc_near_level:
        evidence.append("btc_1h_directional_level_test_timing_alarm")
    if btc_triggered:
        evidence.append("btc_1h_reversal_timing_confirmation")
    if continuation_count:
        evidence.append("1h_continuation_diagnostic_only")
    if zone.get("qualified"):
        evidence.append("multi_day_1h_clustered_resistance_for_sell" if direction == "bearish"
                        else "multi_day_1h_clustered_support_for_buy")
    if shape in ("higher_low", "lower_high"):
        evidence.append(f"confirmed_1h_{shape}")
    if micro_zone.get("qualified"):
        evidence.append("15m_or_30m_swing_secondary_confluence")
    if market.get("rsi_pivot_divergence"):
        evidence.append("rsi_pivot_divergence")
    if relative_volume is not None and relative_volume >= 1.15:
        evidence.append("relative_volume_expansion")
    if di_aligned is True:
        evidence.append("1h_directional_DI_confirmation")
    if daily_leader:
        evidence.append("daily_mover_top10_same_direction_gold_priority")

    phase = "bearish_correction_near_resistance" if direction == "bearish" else "bullish_correction_near_support"
    return {
        "symbol": symbol,
        "direction": direction,
        "phase": phase,
        "score": round(total, 2),
        "eligible": not rejects,
        "rejection_reasons": list(dict.fromkeys(rejects)),
        "evidence": evidence,
        "components": {
            "daily_adx_er_priority": round(daily_adx_er_priority, 3),
            "daily_adx": daily_adx,
            "daily_er": daily_er,
            "daily_di_alignment": daily_alignment,
            "directionally_aligned_daily_er": round(aligned_daily_er, 4),
            "multi_timeframe_adx_er_smoothness": quality["score"],
            "zone_quality": round(zone_quality, 3),
            "zone_score": round(zone_score, 3),
            "1h_continuation_confirmation_count": continuation_count,
            "zone_freshness": round(freshness, 3),
            "1h_4h_trend_alignment": round(trend_alignment, 3),
            "4h_directional_confluence": round(h4_confluence_points, 3),
            "1h_di_confirmation": di_points,
            "liquidity": round(liquidity_points, 3),
            "technical_rating_confluence": round(rating_points, 3),
            "swing_structure_confluence": round(swing_points, 3),
            "market_indicator_confluence": round(structure_points, 3),
            "btc_1h_timing_alarm": round(btc_timing_points, 3),
        },
        "btc_timing_context": {
            "near_directional_level": btc_near_level,
            "reversal_trigger_confirmed": btc_triggered,
            "direction": btc_timing.get("direction"),
            "level": btc_timing.get("level"),
            "distance_atr": btc_timing.get("distance_atr"),
            "role": "soft_ranking_and_alert_only_never_an_asset_eligibility_gate",
        },
        "trend_quality": quality,
        "daily": {key: daily.get(key) for key in (
            "adx14", "efficiency_ratio_7d", "efficiency_ratio_14d",
            "directional_consistency_7d", "return_3d_pct", "return_5d_pct",
            "return_7d_pct", "atr_pct", "trend_stage", "rsi14")},
        "hourly": {
            "direction": direction,
            "asset_1h_trend_direction": h1.get("direction", "unknown"),
            "trend_score": h1.get("trend_score") or 0,
            "return_1h_pct": (h1.get("momentum_pct") or {}).get("1bar"),
            "four_hour_direction": h4.get("direction", "unknown"),
            "four_hour_trend_score": h4.get("trend_score") or 0,
        },
        "discovery_setup": {
            "timeframe": "1h" if zone.get("qualified") else None,
            "zone": zone,
            "swing_trigger": trigger,
            "micro_timeframe_confirmation": micro_zone,
            "requires_4h_confirmation": False,
            "entry_timeframe_owner": "engine3",
        },
        "entry_setup": {
            "ready": False,
            "watchlist_only_until_engine3_trigger": True,
            "type": "1h_resistance_sell" if direction == "bearish" else "1h_support_buy",
        },
        "quote_volume_24h": quote_volume,
        "daily_return_24h_pct": daily.get("return_24h_pct"),
        "technical_rating": {tf: rating_map.get(tf) for tf in TV_INTERVAL_COLUMNS},
        "daily_leader": daily_leader,
        "wave2_review": False,
        "swing_setup": {
            "qualified": bool(zone.get("qualified")),
            "timeframe": "1h" if zone.get("qualified") else None,
            "pivot_timeframe": "1h",
            "price_box_atr_timeframe": "1h",
            "price_box_rule": "multi_factor_1h_zone_until_live_price_exit",
            "location": zone.get("location"),
            "pivot_price": zone.get("level"),
            "supply_demand_zone_low": zone.get("zone_low"),
            "supply_demand_zone_high": zone.get("zone_high"),
            "pivot_age_bars": zone.get("age_bars"),
            "distance_atr": zone.get("distance_atr"),
            "trend_state": swing.get("trend_state"),
            "allowed_price_box_low": (
                round(float(zone["zone_low"]), 10)
                if _number(zone.get("zone_low")) is not None
                else None
            ),
            "allowed_price_box_high": (
                round(float(zone["zone_high"]), 10)
                if _number(zone.get("zone_high")) is not None
                else None
            ),
            "current_price": price,
        },
    }


class TrendIntelligenceEngine:
    """Engine 2 discovery: BTC 1h gate, asset 1h/4h trend and multi-day 1h S/R zones."""

    @staticmethod
    def _btc_gate(context: dict[str, Any]) -> dict[str, Any]:
        """Use BTC's closed 1H regime direction and lifecycle as market permission."""
        btc = context.get("btc") or {}
        regime = btc.get("regime_analysis") or {}
        hourly = (regime.get("timeframes") or {}).get("1h") or {}
        direction = str(hourly.get("direction") or "unknown").lower()
        stage = str(hourly.get("stage") or "unknown").lower()
        reasons: list[str] = []

        if regime.get("status") != "ok" or hourly.get("status") != "ok":
            reasons.append("btc_1h_data_unavailable")
        if direction not in ("bullish", "bearish"):
            reasons.append("btc_1h_has_no_directional_trend")

        last_closed = hourly.get("last_closed_candle_time")
        try:
            stamp = float(last_closed)
            if stamp < 10_000_000_000:
                stamp *= 1000
            age_ms = int(time.time() * 1000) - int(stamp)
        except (TypeError, ValueError, OverflowError):
            age_ms = None
        if age_ms is None or age_ms < -5 * 60 * 1000 or age_ms > 2 * 3600 * 1000:
            reasons.append("btc_1h_data_stale")

        if stage == "late":
            reasons.append("btc_1h_trend_is_late")
        elif stage == "range":
            reasons.append("btc_1h_is_neutral_or_range")
        elif stage not in ("early", "middle"):
            reasons.append("btc_1h_trend_stage_unavailable")

        reasons = list(dict.fromkeys(reasons))
        stage_fa = {
            "early": "ابتدای روند",
            "middle": "وسط روند",
            "late": "انتهای روند",
            "range": "رنج",
            "transition": "گذار",
        }.get(stage, "نامشخص")
        confidence = _number(hourly.get("confidence"))
        return {
            "active": not reasons,
            "direction": direction if direction in ("bullish", "bearish") else None,
            "stage": stage,
            "stage_fa": stage_fa,
            "confidence": round(confidence, 1) if confidence is not None else None,
            "timeframe": "1h",
            "last_closed_candle_time": last_closed,
            "rejection_reasons": reasons,
        }

    def run(self, engine1_context: dict[str, Any]) -> dict[str, Any]:
        assets = engine1_context.get("assets") or {}
        btc_gate = self._btc_gate(engine1_context)
        btc_direction = btc_gate.get("direction")
        gate_active = bool(btc_gate.get("active"))

        def preliminary_direction(asset: dict[str, Any]) -> str:
            tfs = asset.get("timeframes") or {}
            h1 = tfs.get("1h") or {}
            # BTC 1H direction alone defines the permitted side.
            # Candidate 1h OHLCV is required for swing-zone discovery; candidate
            # 4h direction is not used to pre-exclude an otherwise valid asset.
            if h1.get("status") != "ok":
                return "unknown"
            return btc_direction if _directional(btc_direction) else "unknown"

        # Keep evaluating the full available universe on every Engine 1
        # handoff. BTC 1h direction still defines the permitted side, but
        # BTC's 1h level/timing state never pauses or throttles the coin scan.
        scoring_assets = {
            key: asset for key, asset in assets.items()
            if gate_active and preliminary_direction(asset) == btc_direction
        }

        btc_asset = engine1_context.get("btc") or {}
        btc_zone = (
            _hourly_swing_zone(btc_asset, btc_direction)
            if gate_active and _directional(btc_direction)
            else {"qualified": False, "reason": "btc_1h_direction_unavailable"}
        )
        btc_reversal = (
            _hourly_reversal(btc_asset, btc_direction, btc_zone)
            if btc_zone.get("qualified") and _directional(btc_direction)
            else {"qualified": False, "reason": btc_zone.get("reason") or "btc_level_not_active"}
        )
        btc_timing = {
            "direction": btc_direction,
            "near_level": btc_zone.get("qualified") is True,
            "trigger_confirmed": btc_reversal.get("continuation_confirmed") is True,
            "level": btc_zone.get("level"),
            "distance_atr": btc_zone.get("distance_atr"),
            "zone": btc_zone,
            "reversal": btc_reversal,
            "role": "soft_timing_alarm_only",
        }
        skipped = []
        for key, asset in assets.items():
            if key in scoring_assets:
                continue
            skipped.append({                "symbol": asset.get("symbol", key),
                "source_key": str(key),
                "direction": preliminary_direction(asset),
                "phase": "skipped_by_btc_regime_gate",
                "score": None,
                "eligible": False,
                "evaluation_status": "not_scored",
                "rejection_reasons": list(btc_gate.get("rejection_reasons") or ["asset_1h_data_unavailable"]),
                "evidence": [],
                "daily": {},
                "hourly": {},
                "quote_volume_24h": (asset.get("derivatives") or {}).get("quote_volume_24h"),
                "daily_leader": False,
                "wave2_review": False,
            })

        volumes = [
            _number((asset.get("derivatives") or {}).get("quote_volume_24h"))
            for asset in scoring_assets.values()
        ]
        max_volume = max((value for value in volumes if value is not None and value > 0), default=0.0)
        movers = [
            (key, _number((asset.get("daily_trend") or {}).get("return_24h_pct")))
            for key, asset in scoring_assets.items()
        ]
        valid_movers = [(key, value) for key, value in movers if value is not None]
        top_gainers = sorted((x for x in valid_movers if x[1] > 0), key=lambda x: x[1], reverse=True)[:10]
        top_losers = sorted((x for x in valid_movers if x[1] < 0), key=lambda x: x[1])[:10]
        # Gold priority is direction-sensitive: BUY only matches top gainers;
        # SELL only matches top losers. The opposite-side top-10 is not a bonus.
        daily_leaders = {
            key for key, _ in (top_gainers if btc_direction == "bullish" else top_losers)
        }

        evaluations = []
        for source_key, asset in scoring_assets.items():
            item = _asset_score(
                asset, max_volume, source_key in daily_leaders,
                btc_timing=btc_timing, direction_override=btc_direction,
            )
            item["source_key"] = str(source_key)
            item["evaluation_status"] = "scored"
            item["btc_direction"] = btc_direction
            evaluations.append(item)
        evaluations.extend(skipped)

        for item in evaluations:
            symbol = str(item.get("symbol") or "").strip().upper()
            if not symbol or symbol == "UNKNOWN":
                item["eligible"] = False
                item.setdefault("rejection_reasons", []).append("invalid_or_unknown_symbol")
            else:
                item["symbol"] = symbol

        eligible = [item for item in evaluations if item.get("eligible") is True]
        # Purple marker identifies the ten strongest daily ADX+ER candidates
        # after all discovery gates; it never changes eligibility.
        daily_adx_er_top10 = {
            id(item) for item in sorted(
                eligible,
                key=lambda row: float((row.get("components") or {}).get("daily_adx_er_priority") or 0.0),
                reverse=True,
            )[:10]
        }
        for item in eligible:
            gold = bool(item.get("daily_leader"))
            purple = id(item) in daily_adx_er_top10
            base_score = float(item.get("score") or 0.0)
            bonus = (10.0 if gold else 0.0) + (5.0 if purple else 0.0)
            item["daily_mover_top10_aligned"] = gold
            item["daily_adx_er_top10"] = purple
            item["score_before_priority_bonus"] = round(base_score, 2)
            item["priority_bonus"] = bonus
            item["score"] = round(min(100.0, base_score + bonus), 2)
            components = item.setdefault("components", {})
            components["daily_mover_top10_aligned"] = gold
            components["daily_adx_er_top10"] = purple
            components["daily_priority_bonus"] = bonus
        # Gold daily-mover membership is the first ranking key. Daily ADX+ER
        # strength follows it; the remaining existing ranking order is preserved.
        eligible.sort(key=lambda item: (
            bool(item.get("daily_mover_top10_aligned")),
            (item.get("components") or {}).get("daily_adx_er_priority", 0.0),
            item.get("score", 0.0),
            (item.get("trend_quality") or {}).get("6h", {}).get("quality", 0.0),
            (item.get("trend_quality") or {}).get("1h", {}).get("quality", 0.0),
            (item.get("components") or {}).get("zone_quality", 0.0),
            (item.get("components") or {}).get("zone_freshness", 0.0),
            item.get("quote_volume_24h") or 0.0,
        ), reverse=True)
        rejection_counts: dict[str, int] = {}
        zone_rejection_counts: dict[str, int] = {}
        trigger_checks = {
            "zone_qualified": 0,
            "price_confirmation": 0,
            "macd_confirmation": 0,
            "rsi_confirmation": 0,
            "di_confirmation": 0,
            "qualified": 0,
        }
        zone_qualified_trigger_checks = {key: 0 for key in trigger_checks}
        zone_qualified_count = 0
        for item in evaluations:
            for reason in item.get("rejection_reasons") or []:
                rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
            if item.get("evaluation_status") != "scored":
                continue
            zone = ((item.get("discovery_setup") or {}).get("zone") or {})
            if not zone.get("qualified"):
                reason = str(zone.get("reason") or "unknown_zone_failure")
                zone_rejection_counts[reason] = zone_rejection_counts.get(reason, 0) + 1
            trigger = ((item.get("discovery_setup") or {}).get("swing_trigger") or {})
            zone_is_qualified = bool(zone.get("qualified"))
            if zone_is_qualified:
                zone_qualified_count += 1
                trigger_checks["zone_qualified"] += 1
                confirmations = ((trigger.get("reversal_confirmation") or {}).get("confirmations") or {})
                trigger_checks["price_confirmation"] += int(confirmations.get("closed_1h_price_continuation") is True)
                trigger_checks["macd_confirmation"] += int(confirmations.get("macd_histogram_directional_expansion") is True)
                trigger_checks["rsi_confirmation"] += int(confirmations.get("rsi_directional_slope") is True)
                trigger_checks["di_confirmation"] += int(confirmations.get("hourly_di_alignment") is True)
                trigger_checks["qualified"] += int(trigger.get("qualified") is True)
                zone_qualified_trigger_checks.update(trigger_checks)

        selected = eligible[:MAX_CANDIDATES]
        for rank, item in enumerate(selected, 1):
            item["rank"] = rank
            item["btc_direction"] = btc_direction

        return {
            "schema_version": SCHEMA_VERSION,
            "engine": "btc_gated_multi_day_1h_swing_zone_discovery",
            "generated_at": engine1_context.get("generated_at"),
            "source_schema": engine1_context.get("schema_version"),
            "btc_gate": btc_gate,
            "btc_timing_alarm": {
                "role": "soft_timing_and_ranking_only",
                "blocks_coin_scanning": False,
                "direction": btc_timing.get("direction"),
                "near_level": btc_timing.get("near_level"),
                "trigger_confirmed": btc_timing.get("trigger_confirmed"),
                "level": btc_timing.get("level"),
                "distance_atr": btc_timing.get("distance_atr"),
                "zone": btc_timing.get("zone"),
                "reversal": btc_timing.get("reversal"),
            },
            "market_direction_gate": {
                "active": gate_active,
                "market_state": "btc_bullish_directional" if btc_direction == "bullish" and gate_active else
                                "btc_bearish_directional" if btc_direction == "bearish" and gate_active else "btc_gate_closed",
                "dominant_direction": btc_direction if gate_active else None,
                "excluded_before_scoring_count": len(skipped),
                "policy": "BTC 1h direction/stage is the sole market permission. Candidate 4h direction is soft ranking confluence only and cannot exclude an asset. The hard location gate is a multi-factor 1h resistance zone for SELL or support zone for BUY, qualified by structural pivots and independent confluence groups. No local 1h reversal trigger is required for discovery: price, MACD histogram, RSI slope and DI are diagnostics; 4h direction contributes soft trend confluence and Engine 3 owns entry timing. 15m/30m swings and the remaining market indicators add ranking confluence only. Daily, aggregated 6h and 1h ADX/ER/smoothness rank eligible candidates only.",
            },
            "selection_policy": {
                "max_selected": MAX_CANDIDATES,
                "discovery_timeframe": "multi_factor_1h_support_resistance_zone",
                "confirmation_timeframe": "1h_swing_zone",
                "asset_4h_role": "soft_ranking_confluence_only",
                "entry_timeframe_owner": "engine3",
                "ranking_priority": [
                    "BTC_1H_direction_and_stage_market_permission_only",
                    "mandatory_multi_factor_1h_support_or_resistance_zone_and_price_location",
                    "same_direction_daily_return_24h_top10_priority",
                    "daily_ADX_ER_top10_priority",
                    "multi_factor_zone_quality_and_confluence_score",
                    "6h_ADX_ER_then_1h_multi_day_ER_24h_72h_168h",
                    "4h_and_1h_trend_confluence_soft_score",
                    "anchored_VWAP_volume_profile_fibonacci_supply_demand_and_reaction_diagnostics",
                    "liquidity_and_technical_rating_tiebreakers",
                    "BTC_1h_level_and_reversal_timing_alarm_soft_rank_only_never_blocks_scan",
                    "1h_price_MACD_RSI_DI_continuation_readings_diagnostic_only",
                ],
                "excluded_conditions": [
                    "btc_1h_gate_closed", "missing_active_multi_day_1h_support_resistance_zone",

                    "insufficient_1h_data", "missing_live_price",
                ],
                "timeframe_15m_policy": "15m_30m swings are secondary ranking confluence only; engine3 owns final entry trigger and 5m/1m confirmation",
                "score_weights": {
                    "same_direction_daily_mover_top10_rank_key": "lexicographic_first",
                    "daily_adx_plus_directionally_aligned_er_top10_rank_key": "lexicographic_second",
                    "6h_adx_er_secondary_rank_key": "lexicographic_second",
                    "1h_multi_day_er_third_rank_key": "lexicographic_third",
                    "daily_6h_1h_adx_and_multi_day_er_24h_72h_168h": 47,
                    "multi_factor_1h_zone_quality": 12,
                    "multi_day_1h_zone_freshness": 6,
                    "1h_4h_trend_alignment": 8,
                    "directional_di_confirmation": 3,
                    "liquidity": 2,
                    "technical_rating_confluence": 3,
                    "swing_structure_confluence": 6,
                    "market_indicator_confluence": 8,
                    "btc_1h_level_and_reversal_timing_soft_alarm": 5,
                },
                "note": "New candidates require BTC 1H direction/stage permission and a multi-factor 1h support/resistance zone within 0.55 ATR with zone score >=28. Structural pivots, supply/demand displacement, approximate OHLCV volume profile, anchored VWAP, Fibonacci and reaction/volume are separate evidence groups. Candidate 4h direction and local 1h reversal are ranking/diagnostic only; Engine 3 owns entry confirmation. Same-direction top-10 daily movers rank first, daily ADX+ER top-10 rank second, after zone eligibility.",
            },
            "universe_count": len(assets),
            "scored_count": len(scoring_assets),
            "eligible_count": len(eligible),
            "selected_count": len(selected),
            "selection_diagnostics": {
                "scored_count": len(scoring_assets),
                "eligible_count": len(eligible),
                "rejection_counts": rejection_counts,
                "zone_rejection_counts": zone_rejection_counts,
                "continuation_trigger_checks": trigger_checks,
                "zone_qualified_count": zone_qualified_count,
                "zone_qualified_continuation_trigger_checks": zone_qualified_trigger_checks,
                "selection_cap": MAX_CANDIDATES,
                "selection_note": "Fewer than 20 means fewer assets passed BTC 1h permission, an active multi-day 1h support/resistance cluster. No local 1h reversal trigger is required; ADX/ER and smoothness only rank eligible assets.",
            },
            "selected_top_20": selected,
            "daily_leader_review": {
                "policy": "Same-direction top-10 daily movers receive first ranking priority and a gold marker; top-10 daily ADX+ER receive the next ranking priority and a purple marker. Neither bypasses discovery conditions.",
                "gainers": [{"symbol": key, "return_24h_pct": value} for key, value in top_gainers],
                "losers": [{"symbol": key, "return_24h_pct": value} for key, value in top_losers],
                "wave2_watchlist": [],
            },
            "all_asset_evaluations": evaluations,
            "handoff_to_engine3": {
                "instruction": "Engine 2 supplies candidates in the BTC-1H permitted direction only at an active multi-day 1h resistance/support zone; asset 4h direction is soft confluence. It does not wait for a local 1h reversal trigger; Engine 3 owns final 15m trigger and 5m/1m entry confirmation.",
                "candidate_symbols": [item["symbol"] for item in selected],
                "wave2_review_symbols": [],
            },
        }