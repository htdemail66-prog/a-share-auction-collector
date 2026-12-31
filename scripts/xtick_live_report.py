from __future__ import annotations

import json
import math
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests

BASE = "http://api.xtick.top"
TZ = ZoneInfo("Asia/Shanghai")
ROOT = Path.cwd()
OUT = ROOT / "latest" / "xtick-auction-report.json"
TIMEOUT = 12
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "a-share-auction-collector/xtick-live-report"})


class DataError(RuntimeError):
    pass


def api(path: str, params: dict) -> object:
    token = os.environ.get("XTICK_TOKEN", "").strip()
    if not token:
        raise DataError("XTICK_TOKEN secret is missing")
    response = SESSION.get(
        BASE + path, params={**params, "token": token}, timeout=TIMEOUT
    )
    response.raise_for_status()
    payload = response.json()
    # Never print request URLs: the token is a query parameter.
    if isinstance(payload, dict):
        message = str(payload.get("msg") or payload.get("message") or "").lower()
        if payload.get("code") not in (None, 0, 200, "0", "200") and (
            "error" in message or "token" in message or "权限" in message
        ):
            raise DataError(f"XTick API error: {message[:120]}")
    return payload


def rows(payload: object) -> list[dict]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("data", "list", "rows", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
            if isinstance(value, dict):
                for nested in ("data", "list", "rows"):
                    if isinstance(value.get(nested), list):
                        return [x for x in value[nested] if isinstance(x, dict)]
    raise DataError("Unexpected API response shape; refusing to rank unparsed data")


def code6(value: object) -> str:
    text = str(value or "").strip()
    return text.zfill(6) if text.isdigit() and len(text) <= 6 else text


def board_for(code: str) -> str | None:
    if code.startswith(("600", "601", "603", "605", "609")):
        return "上海主板"
    if code.startswith(("000", "001", "002", "003")):
        return "深圳主板"
    if code.startswith(("300", "301")):
        return "创业板"
    return None


def number(value: object) -> float | None:
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def timestamp_local(value: object) -> str | None:
    ts = number(value)
    if ts is None:
        return None
    # XTick examples use Unix milliseconds.
    if ts > 10_000_000_000:
        ts /= 1000
    try:
        return datetime.fromtimestamp(ts, TZ).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def safe_optional(path: str, params: dict) -> list[dict]:
    try:
        return rows(api(path, params))
    except Exception as exc:
        print(f"OPTIONAL_API_UNAVAILABLE {path}: {type(exc).__name__}", file=sys.stderr)
        return []


def main() -> int:
    now = datetime.now(TZ)
    if now.weekday() >= 5:
        print("SKIP: weekend")
        return 0
    # Final auction API is documented as live from 09:15 to 09:25.
    if not (now.hour == 9 and 15 <= now.minute <= 29):
        raise DataError(f"outside auction collection window; current China time={now.isoformat()}")

    pool_payload = []
    for exchange in ("sh", "sz"):
        pool_payload.extend(rows(api("/doc/stockinfo", {"symbol": exchange})))
    pool = {}
    for item in pool_payload:
        code = code6(item.get("code"))
        board = board_for(code)
        if board:
            pool[code] = {"code": code, "name": str(item.get("name") or ""), "board": board}
    if len(pool) < 2500:
        raise DataError(f"stock pool unexpectedly small ({len(pool)}); no report will be published")

    auction = rows(api("/doc/core/bidtime", {"type": 1, "code": "all"}))
    by_code = {}
    stale = 0
    for item in auction:
        code = code6(item.get("code"))
        board = board_for(code)
        if not board or code not in pool:
            continue
        price = number(item.get("price"))
        close = number(item.get("close"))
        change = number(item.get("jjzf"))
        amount = number(item.get("jje"))
        unmatched_amount = number(item.get("noe"))
        source_time = timestamp_local(item.get("time"))
        if source_time is None:
            stale += 1
            continue
        try:
            source_dt = datetime.fromisoformat(source_time)
        except ValueError:
            stale += 1
            continue
        if source_dt.date() != now.date() or source_dt.hour != 9 or source_dt.minute < 15 or source_dt.minute > 29:
            stale += 1
            continue
        if price is None or price <= 0 or close is None or close <= 0 or amount is None or amount <= 0:
            continue
        if change is None:
            change = (price / close - 1) * 100
        by_code[code] = {
            **pool[code],
            "auction_price": price,
            "previous_close": close,
            "auction_change_pct": round(change, 3),
            "auction_volume": number(item.get("jjl")),
            "auction_amount": amount,
            "unmatched_amount": unmatched_amount,
            "source_time": source_time,
            "trend": item.get("trend"),
        }

    coverage = len(by_code) / max(len(pool), 1)
    if len(by_code) < 1200 or coverage < 0.35:
        raise DataError(
            f"coverage gate failed: valid={len(by_code)}, pool={len(pool)}, coverage={coverage:.1%}; "
            "refusing to publish picks"
        )

    # Optional market temperature / limit-up ladder context. These do not replace auction fields.
    emotion = safe_optional("/doc/hot/emotion", {"type": 1, "tradeDate": now.date().isoformat()})
    limit_up = safe_optional("/doc/hot/board", {"type": 1, "flag": 1, "tradeDate": now.date().isoformat()})
    limit_codes = {code6(x.get("code")) for x in limit_up}

    # Transparent, deterministic screening score; not a guarantee or an instruction to buy.
    # Bound the impact of amount and unmatched amount to avoid raw-scale domination.
    for item in by_code.values():
        change = item["auction_change_pct"]
        amount = max(item["auction_amount"], 1)
        unmatched = max(item["unmatched_amount"] or 0, 0)
        item["score"] = round(
            0.50 * max(-10, min(change, 10))
            + 0.25 * min(math.log10(amount / 1_000_000 + 1) * 2, 12)
            + 0.15 * min(math.log10(unmatched / 1_000_000 + 1) * 2, 8)
            + (1.0 if item["code"] in limit_codes else 0.0),
            4,
        )

    ranked = sorted(by_code.values(), key=lambda x: (x["score"], x["auction_amount"]), reverse=True)
    top = ranked[:3]
    for item in top:
        item["concepts"] = []
        for group in safe_optional("/doc/hot/gainian", {"code": item["code"]}):
            names = group.get("bknames")
            if isinstance(names, list):
                item["concepts"].extend(str(n) for n in names[:8] if n)
        item["concepts"] = list(dict.fromkeys(item["concepts"]))[:12]

    report = {
        "schema_version": 1,
        "report_type": "XTick live auction trial",
        "trade_date": now.date().isoformat(),
        "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "source": "XTick /doc/core/bidtime?type=1&code=all",
        "source_time_semantics": "Each candidate retains XTick record time; only current-day 09:15–09:29 rows accepted.",
        "status": "candidate_report_not_buy_instruction",
        "quality": {
            "stock_pool_count": len(pool),
            "valid_auction_count": len(by_code),
            "coverage_pct": round(coverage * 100, 2),
            "stale_or_invalid_time_rows": stale,
            "market_emotion_available": bool(emotion),
            "limit_up_ladder_available": bool(limit_up),
            "gate": "passed",
        },
        "market_emotion": emotion[:3],
        "ranking_method": "Trial score: auction change 50%, log auction amount 25%, log unmatched amount 15%, limit-up ladder bonus 1 point. Must be backtested before live use.",
        "top3": top,
        "top20": ranked[:20],
        "warnings": [
            "This is a trial ranking, not validated against the user's full v1.2 execution manual.",
            "Missing/failed optional hot-theme APIs are reported as unavailable, not fabricated.",
            "No report is published if the required market coverage gate fails.",
        ],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    temp = OUT.with_suffix(".tmp")
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(OUT)
    day_dir = ROOT / "data" / now.date().isoformat()
    day_dir.mkdir(parents=True, exist_ok=True)
    (day_dir / "xtick-auction-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"XTICK_AUCTION_REPORT_READY date={report['trade_date']} "
        f"pool={len(pool)} valid={len(by_code)} coverage={coverage:.1%} top3={len(top)}"
    )
    for i, item in enumerate(top, 1):
        print(
            f"TOP{i} {item['code']} {item['name']} board={item['board']} "
            f"jjzf={item['auction_change_pct']} jje={int(item['auction_amount'])} score={item['score']}"
        )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Do not expose URLs, request parameters, or the token.
        print(f"XTICK_AUCTION_REPORT_BLOCKED: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(2)
