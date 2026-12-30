from __future__ import annotations

import os
import sys

import requests


BASE_URL = "http://api.xtick.top"
TIMEOUT_SECONDS = 10


def _records(payload: object) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "rows", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        if payload.get("code") in (401, 403, "401", "403") or payload.get("success") is False:
            return []
    return []


def main() -> int:
    token = os.environ.get("XTICK_TOKEN", "").strip()
    if not token:
        print("XTICK_PREFLIGHT_FAIL: XTICK_TOKEN is missing.")
        return 2

    try:
        response = requests.get(
            f"{BASE_URL}/doc/stockinfo",
            params={"symbol": "sh", "token": token},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        # Do not print request exceptions: they may include a URL containing the token.
        print("XTICK_PREFLIGHT_FAIL: request failed; details withheld to protect credentials.")
        return 3

    if response.status_code != 200:
        print(f"XTICK_PREFLIGHT_FAIL: HTTP status {response.status_code}; response body withheld.")
        return 4

    try:
        payload = response.json()
    except ValueError:
        print("XTICK_PREFLIGHT_FAIL: response was not valid JSON; body withheld.")
        return 5

    rows = _records(payload)
    if not rows or not any(row.get("code") and row.get("name") for row in rows):
        print("XTICK_PREFLIGHT_FAIL: no recognizable stock records; token, permissions, or response format may be invalid.")
        return 6

    print(f"XTICK_PREFLIGHT_PASS: stock-list API returned {len(rows)} records; token was not printed.")
    print("NOTE: this validates API authentication/reachability only, not live auction data access.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
