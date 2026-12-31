from datetime import datetime
from zoneinfo import ZoneInfo

from scripts.intraday_market_scan import build_report, parse_sina, parse_tencent


def test_parse_tencent_rejects_empty_or_malformed_payload():
    assert parse_tencent('v_sz300017=""') is None
    assert parse_tencent("nonsense") is None


def test_parse_sina_calculates_change_from_last_and_previous_close():
    fields = ["测试", "10.1", "10.0", "10.5", "10.6", "9.9", "10.4", "10.5"]
    fields += ["100", "1000"] + ["0"] * (32 - len(fields))
    parsed = parse_sina('var hq_str_sz300001="' + ",".join(fields) + '";')
    assert parsed is not None
    assert parsed["price"] == 10.5
    assert parsed["change_pct"] == 5.0
    assert parsed["source"] == "新浪"


def test_build_report_does_not_emit_candidate_without_cross_source_quote():
    now = datetime(2026, 12, 31, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    stocks = [
        {"code": "000001", "name": "候选", "board": "深圳主板", "industry": "软件",
         "price": 10.5, "change_pct": 4.0, "amount": 100_000_000, "volume_ratio": 2.0,
         "turnover_pct": 3.0},
        {"code": "000002", "name": "同板块1", "board": "深圳主板", "industry": "软件",
         "price": 5.0, "change_pct": 2.0, "amount": 80_000_000, "volume_ratio": 1.5,
         "turnover_pct": 2.0},
        {"code": "000003", "name": "同板块2", "board": "深圳主板", "industry": "软件",
         "price": 5.0, "change_pct": 1.5, "amount": 60_000_000, "volume_ratio": 1.3,
         "turnover_pct": 1.5},
    ]
    report = build_report(stocks, {}, now)
    assert report["candidate_count"] == 0
    assert report["candidates"] == []


def test_auction_report_can_rank_candidates_without_intraday_volume_ratio():
    now = datetime(2026, 12, 31, 9, 25, tzinfo=ZoneInfo("Asia/Shanghai"))
    stocks = [
        {"code": "000001", "name": "候选甲", "board": "深圳主板", "industry": "网络安全",
         "price": 10.5, "change_pct": 4.0, "amount": 30_000_000, "volume_ratio": None,
         "turnover_pct": None},
        {"code": "000002", "name": "候选乙", "board": "深圳主板", "industry": "网络安全",
         "price": 5.0, "change_pct": 2.0, "amount": 20_000_000, "volume_ratio": None,
         "turnover_pct": None},
        {"code": "000003", "name": "候选丙", "board": "深圳主板", "industry": "网络安全",
         "price": 5.0, "change_pct": 1.5, "amount": 15_000_000, "volume_ratio": None,
         "turnover_pct": None},
    ]
    report = build_report(stocks, {}, now)
    assert report["market_window"] == "auction"
    assert report["quote_validation"] == "single_source_auction_snapshot"
    assert report["candidate_count"] == 3
    assert all("未交叉验证" in x["quote_source"] for x in report["candidates"])
