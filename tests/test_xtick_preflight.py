from __future__ import annotations

import json

from scripts.xtick_preflight import _records, main


def test_records_accepts_list_and_wrapped_payloads() -> None:
    assert _records([{"code": "600000", "name": "浦发银行"}])
    assert _records({"data": [{"code": "600000", "name": "浦发银行"}]})
    assert not _records({"code": 401, "message": "unauthorized"})


def test_main_does_not_require_or_print_token_when_missing(monkeypatch, capsys) -> None:
    monkeypatch.delenv("XTICK_TOKEN", raising=False)
    assert main() == 2
    output = capsys.readouterr().out
    assert "XTICK_PREFLIGHT_FAIL" in output
    assert "token" not in output.lower() or "XTICK_TOKEN" in output
