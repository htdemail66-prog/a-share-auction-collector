from __future__ import annotations

import os

import requests

BASE_URL = "http://api.xtick.top"
TIMEOUT_SECONDS = 10


def request_json(path: str, params: dict[str, object]) -> tuple[int, object | None]:
    token = os.environ.get("XTICK_TOKEN", "").strip()
    if not token:
        print("XTICK_PREFLIGHT_FAIL: XTICK_TOKEN is missing.")
        raise SystemExit(2)
    safe_params = {**params, "token": token}
    try:
        response = requests.get(f"{BASE_URL}{path}", params=safe_params, timeout=TIMEOUT_SECONDS)
    except requests.RequestException:
        # Never print exception text: it may contain the URL and token.
        print(f"XTICK_PREFLIGHT_FAIL: request to {path} failed; details withheld.")
        raise SystemExit(3)
    if response.status_code != 200:
        print(f"XTICK_PREFLIGHT_FAIL: {path} returned HTTP {response.status_code}; body withheld.")
        raise SystemExit(4)
    try:
        return response.status_code, response.json()
    except ValueError:
        print(f"XTICK_PREFLIGHT_FAIL: {path} did not return JSON; body withheld.")
        raise SystemExit(5)


def records(payload: object) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "rows", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def looks_like_api_error(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    code = payload.get("code")
    message = str(payload.get("msg", payload.get("message", ""))).lower()
    return code in (401, 403, "401", "403") or any(
        word in message for word in ("token invalid", "invalid token", "unauthorized", "未授权", "token无效")
    )


def main() -> int:
    if not os.environ.get("XTICK_TOKEN", "").strip():
        print("XTICK_PREFLIGHT_FAIL: XTICK_TOKEN is missing.")
        return 2

    _, stock_payload = request_json("/doc/stockinfo", {"symbol": "sh"})
    if looks_like_api_error(stock_payload):
        print("XTICK_PREFLIGHT_FAIL: stock-list API reported an authentication/API error; body withheld.")
        return 6
    stock_rows = records(stock_payload)
    if not any(row.get("code") and row.get("name") for row in stock_rows):
        print("XTICK_PREFLIGHT_FAIL: stock-list response had no recognizable records; body withheld.")
        return 7
    print(f"XTICK_STOCKLIST_PASS: received {len(stock_rows)} recognizable stock records.")

    # A single symbol keeps the preflight small. Outside 09:15–09:25 on a trading day,
    # an empty auction payload is expected and is not treated as a transport failure.
    _, auction_payload = request_json("/doc/core/bidtime", {"type": 1, "code": "000001"})
    if looks_like_api_error(auction_payload):
        print("XTICK_PREFLIGHT_FAIL: auction API reported an authentication/API error; body withheld.")
        return 8
    auction_rows = records(auction_payload)
    print("XTICK_AUCTION_ENDPOINT_PASS: endpoint returned JSON without a recognized API error.")
    if auction_rows:
        print(f"XTICK_AUCTION_DATA_PRESENT: response contains {len(auction_rows)} record(s).")
    else:
        print("XTICK_AUCTION_DATA_EMPTY: no records now; test during 09:15–09:25 on a trading day.")
    print("NOTE: this is an API preflight only; it does not run or publish the existing collector.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
