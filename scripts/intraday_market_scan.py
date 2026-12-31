from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, time as clock_time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

TZ = ZoneInfo("Asia/Shanghai")
EASTMONEY_URL = "https://82.push2.eastmoney.com/api/qt/clist/get"
TENCENT_URL = "https://qt.gtimg.cn/q="
SINA_URL = "https://hq.sinajs.cn/list="
BOARDS = (
    ("上海主板", "m:1 t:2", "sh"),
    ("深圳主板", "m:0 t:6", "sz"),
    ("创业板", "m:0 t:80", "sz"),
)
FIELDS = "f2,f3,f5,f6,f8,f10,f12,f14,f15,f16,f17,f18,f100"


class ScanBlocked(RuntimeError):
    pass


def as_float(value):
    try:
        if value in (None, "", "-"):
            return None
        number = float(value)
        return number if number == number and abs(number) != float("inf") else None
    except (TypeError, ValueError):
        return None


def stock_symbol(code: str, prefix: str) -> str:
    return prefix + code


def fetch_universe(session: requests.Session) -> list[dict]:
    stocks: list[dict] = []
    seen: set[str] = set()
    for board, fs, prefix in BOARDS:
        page = 1
        while True:
            response = session.get(
                EASTMONEY_URL,
                params={
                    "pn": page, "pz": 200, "po": 1, "np": 1,
                    "ut": "bd1d9ddb04089700cf9c27f6f7426281",
                    "fltt": 2, "invt": 2, "fid": "f3", "fs": fs,
                    "fields": FIELDS,
                },
                timeout=12,
            )
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("diff"), (list, dict)):
                raise ScanBlocked(f"东方财富股票池返回结构异常：{board}")
            rows = data["diff"]
            if isinstance(rows, dict):
                rows = list(rows.values())
            if not rows and page == 1:
                raise ScanBlocked(f"东方财富股票池为空：{board}")
            for row in rows:
                code = str(row.get("f12") or "").zfill(6)
                name = str(row.get("f14") or "")
                normalized_name = name.replace(" ", "").upper()
                # Hard exclusion: ST/*ST and delisting-risk names never enter the pool.
                if (not code or code in seen
                        or normalized_name.startswith(("ST", "*ST", "退"))
                        or "退市" in normalized_name):
                    continue
                seen.add(code)
                stocks.append({
                    "code": code, "name": name, "board": board, "prefix": prefix,
                    "industry": str(row.get("f100") or "未知"),
                    "price": as_float(row.get("f2")),
                    "change_pct": as_float(row.get("f3")),
                    "volume": as_float(row.get("f5")),
                    "amount": as_float(row.get("f6")),
                    "turnover_pct": as_float(row.get("f8")),
                    "volume_ratio": as_float(row.get("f10")),
                    "high": as_float(row.get("f15")),
                    "low": as_float(row.get("f16")),
                    "open": as_float(row.get("f17")),
                    "pre_close": as_float(row.get("f18")),
                })
            if len(rows) < 200:
                break
            page += 1
            if page > 30:
                raise ScanBlocked(f"股票池分页异常，超过30页：{board}")
    if len(stocks) < 1000:
        raise ScanBlocked(f"股票池覆盖不足，仅取得 {len(stocks)} 只；拒绝生成候选")
    return stocks


def parse_tencent(text: str) -> dict | None:
    try:
        payload = text.split('="', 1)[1].rsplit('"', 1)[0]
        fields = payload.split("~")
        if len(fields) < 33:
            return None
        price, previous = as_float(fields[3]), as_float(fields[4])
        pct = as_float(fields[32])
        if not fields[2] or price is None or previous is None or previous <= 0 or pct is None:
            return None
        return {"name": fields[1], "price": price, "pre_close": previous, "change_pct": pct, "source": "腾讯"}
    except (IndexError, ValueError):
        return None


def parse_sina(text: str) -> dict | None:
    try:
        payload = text.split('="', 1)[1].rsplit('"', 1)[0]
        fields = payload.split(",")
        if len(fields) < 32:
            return None
        price, previous = as_float(fields[3]), as_float(fields[2])
        if not fields[0] or price is None or previous is None or previous <= 0:
            return None
        return {"name": fields[0], "price": price, "pre_close": previous,
                "change_pct": (price / previous - 1) * 100, "source": "新浪"}
    except (IndexError, ValueError):
        return None


def verify_quote(session: requests.Session, stock: dict) -> dict | None:
    symbol = stock_symbol(stock["code"], stock["prefix"])
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.qq.com/"}
    try:
        response = session.get(TENCENT_URL + symbol, headers=headers, timeout=8)
        response.raise_for_status()
        quote = parse_tencent(response.content.decode("gbk", errors="replace"))
        if quote:
            return quote
    except requests.RequestException:
        pass
    headers["Referer"] = "https://finance.sina.com.cn/"
    try:
        response = session.get(SINA_URL + symbol, headers=headers, timeout=8)
        response.raise_for_status()
        return parse_sina(response.content.decode("gbk", errors="replace"))
    except requests.RequestException:
        return None


def build_report(stocks: list[dict], verified: dict[str, dict], now: datetime) -> dict:
    local_time = now.astimezone(TZ).time().replace(tzinfo=None)
    auction_mode = clock_time(9, 20) <= local_time < clock_time(9, 30)
    industry = defaultdict(list)
    for stock in stocks:
        if stock["change_pct"] is not None:
            industry[stock["industry"]].append(stock)
    industry_stats = {}
    for name, members in industry.items():
        if name == "未知" or len(members) < 3:
            continue
        values = [x["change_pct"] for x in members if x["change_pct"] is not None]
        industry_stats[name] = {
            "count": len(values),
            "avg_change_pct": round(sum(values) / len(values), 3),
            "up_count": sum(v > 0 for v in values),
            "up_ratio": round(sum(v > 0 for v in values) / len(values), 3),
            "amount": round(sum(x["amount"] or 0 for x in members), 2),
        }
    positive = [x for x in stocks if x["change_pct"] is not None and x["change_pct"] > 0]
    negative = [x for x in stocks if x["change_pct"] is not None and x["change_pct"] < 0]
    limit_up = [x for x in stocks if x["change_pct"] is not None and x["change_pct"] >= 9.7]
    limit_down = [x for x in stocks if x["change_pct"] is not None and x["change_pct"] <= -9.7]
    ranked_industries = sorted(industry_stats.items(), key=lambda item: (
        item[1]["avg_change_pct"], item[1]["up_ratio"], item[1]["amount"]), reverse=True)
    candidates = []
    for stock in stocks:
        pct = stock["change_pct"]
        amount = stock["amount"] or 0
        vr = stock["volume_ratio"]
        turnover = stock["turnover_pct"]
        sector = industry_stats.get(stock["industry"])
        if not sector or pct is None or stock["price"] is None:
            continue
        # Auction snapshots often have no meaningful intraday volume-ratio/turnover.
        # Use auction-specific ranking rather than applying continuous-session filters.
        if auction_mode:
            if not (0.5 <= pct <= 7.0 and amount >= 10_000_000
                    and sector["avg_change_pct"] >= 0.3 and sector["up_ratio"] >= 0.50):
                continue
            score = pct + sector["avg_change_pct"] * 0.8 + min(amount / 100_000_000, 5) * 0.25
        else:
            if not (1.5 <= pct <= 7.5 and amount >= 50_000_000 and vr is not None and vr >= 1.2
                    and turnover is not None and turnover >= 1.0
                    and sector["avg_change_pct"] >= 1.0 and sector["up_ratio"] >= 0.55):
                continue
            score = pct + sector["avg_change_pct"] * 0.8 + min(vr, 5) * 0.3
        candidates.append((score, stock, sector))
    candidates.sort(key=lambda x: x[0], reverse=True)
    output = []
    for score, stock, sector in candidates:
        quote = verified.get(stock["code"])
        if auction_mode and quote is None:
            # Auction output is explicitly marked single-source; never present it as cross-verified.
            quote = {"price": stock["price"], "change_pct": stock["change_pct"],
                     "source": "东方财富竞价快照（单源，未交叉验证）"}
        if not quote:
            continue
        # Cross-source guard applies to continuous-session quotes only.
        if not auction_mode and abs(quote["change_pct"] - stock["change_pct"]) > 1.5:
            continue
        output.append({
            "code": stock["code"], "name": stock["name"], "board": stock["board"],
            "industry": stock["industry"], "price": quote["price"],
            "change_pct": round(quote["change_pct"], 2), "quote_source": quote["source"],
            "eastmoney_change_pct": round(stock["change_pct"], 2),
            "amount_yuan": stock["amount"], "volume_ratio": stock["volume_ratio"],
            "turnover_pct": stock["turnover_pct"], "industry_avg_change_pct": sector["avg_change_pct"],
            "score": round(score, 3),
            "entry_status": ("竞价观察候选；9:30后确认承接，不是自动买入指令"
                             if auction_mode else "盘中观察候选；必须人工确认分时承接，不是自动买入指令"),
            "invalid_if": "板块转弱、竞价撤单/开盘承接不足、放量冲高回落或行情源明显冲突",
        })
        if len(output) == 3:
            break
    if auction_mode:
        quality = "good" if len(stocks) >= 1000 and all(x["change_pct"] is not None for x in stocks[:min(100, len(stocks))]) else "warning"
    else:
        quality = "good" if len(stocks) >= 1000 and len(verified) >= min(3, len(candidates)) else "warning"
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "timezone": "Asia/Shanghai",
        "market_window": "auction" if auction_mode else "intraday",
        "universe_count": len(stocks),
        "quote_verified_count": len(verified),
        "quote_validation": "single_source_auction_snapshot" if auction_mode else "cross_source_intraday",
        "advancers": len(positive), "decliners": len(negative),
        "limit_up_count": len(limit_up), "limit_down_count": len(limit_down),
        "industry_leaders": [{"industry": k, **v} for k, v in ranked_industries[:10]],
        "candidate_count": len(output), "candidates": output,
        "quality": quality,
        "note": "免费公开行情接口可能延迟或限流；只有覆盖、时间和跨源校验通过才允许出票。该脚本不下单。",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="集合竞价/盘中主线与候选股扫描（不自动交易）")
    parser.add_argument("--output", type=Path, default=Path("latest/intraday_report.json"))
    parser.add_argument("--allow-outside-hours", action="store_true", help="仅供接口调试；输出不得视为实盘信号")
    args = parser.parse_args()
    now = datetime.now(TZ)
    local_time = now.time().replace(tzinfo=None)
    auction_time = clock_time(9, 20) <= local_time < clock_time(9, 30)
    trading_time = clock_time(9, 30) <= local_time <= clock_time(11, 30) or clock_time(13, 0) <= local_time <= clock_time(15, 0)
    if not args.allow_outside_hours and (now.weekday() >= 5 or not (auction_time or trading_time)):
        print(json.dumps({"status": "blocked", "reason": "当前不在集合竞价或连续竞价采集窗口；拒绝把收盘快照当成实时数据", "time": now.isoformat()}, ensure_ascii=False))
        return 3
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"})
    try:
        stocks = fetch_universe(session)
        sector_stats = defaultdict(list)
        for s in stocks:
            if s["change_pct"] is not None:
                sector_stats[s["industry"]].append(s)
        provisional = []
        auction_mode = auction_time
        for s in stocks:
            sector = sector_stats.get(s["industry"], [])
            if len(sector) < 3 or s["change_pct"] is None:
                continue
            avg = sum(x["change_pct"] for x in sector if x["change_pct"] is not None) / len(sector)
            if auction_mode:
                if 0.5 <= s["change_pct"] <= 7.0 and (s["amount"] or 0) >= 10_000_000 and avg >= 0.3:
                    provisional.append(s)
            elif 1.5 <= s["change_pct"] <= 7.5 and (s["amount"] or 0) >= 50_000_000 and (s["volume_ratio"] or 0) >= 1.2 and avg >= 1.0:
                provisional.append(s)
        provisional.sort(key=lambda s: (s["change_pct"] or -999, s["amount"] or 0), reverse=True)
        verified = {}
        if not auction_mode:
            for stock in provisional[:30]:
                quote = verify_quote(session, stock)
                if quote:
                    verified[stock["code"]] = quote
                time.sleep(0.15)
        report = build_report(stocks, verified, now)
        report["status"] = "published" if report["quality"] == "good" else "warning"
        if auction_mode:
            report["note"] = "集合竞价候选基于东方财富单一快照，未做跨源验证；9:30后必须确认承接，不是自动买入指令。GitHub定时任务可能延迟，不能保证精确在9:25执行。"
        else:
            report["note"] = "盘中候选需满足跨源校验；免费公开行情可能延迟或限流。该脚本不下单。"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["quality"] == "good" else 3
    except (requests.RequestException, ValueError, ScanBlocked) as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc), "time": now.isoformat()}, ensure_ascii=False), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
