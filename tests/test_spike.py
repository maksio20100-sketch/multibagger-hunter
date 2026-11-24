"""Tests for the M0 SEC-access spike script: failures are reported, secrets never printed."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import m0_sec_spike as spike  # noqa: E402
import sec_client  # noqa: E402

TICKERS = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "A"}, "1": {"cik_str": 789019, "ticker": "MSFT", "title": "M"},
           "2": {"cik_str": 1045810, "ticker": "NVDA", "title": "N"}, "3": {"cik_str": 1652044, "ticker": "GOOGL", "title": "G"},
           "4": {"cik_str": 1674101, "ticker": "VRT", "title": "V"}}


def good_fetch(url):
    body = json.dumps(TICKERS if url == sec_client.TICKERS_URL else {"ok": True}).encode()
    return body, 200, {}


def test_all_good_is_reported_as_pass_with_six_requests():
    probes = spike.run_probes(good_fetch)
    assert len(probes) == 6 and all(p.ok for p in probes)
    assert "PASS" in spike.render_report(probes, total_seconds=2.0)


def test_a_403_is_reported_as_a_failure_not_a_crash():
    def refusing(url):
        if url == sec_client.TICKERS_URL:
            return good_fetch(url)
        raise sec_client.SecError("SEC refused the request (HTTP 403).")
    probes = spike.run_probes(refusing)
    report = spike.render_report(probes, total_seconds=2.0)
    assert not all(p.ok for p in probes) and "FAIL" in report and "403" in report


def test_unexpected_errors_are_failed_probes():
    def broken(url):
        raise RuntimeError("boom")
    probes = spike.run_probes(broken)
    assert len(probes) == 1 and not probes[0].ok  # the ticker list failed, so nothing else was attempted


def test_the_report_never_contains_the_user_agent(monkeypatch):
    fake_contact = "MultibaggerHunter private.person@mail.example"
    monkeypatch.setenv("SEC_USER_AGENT", fake_contact)
    report = spike.render_report(spike.run_probes(good_fetch), total_seconds=1.0)
    assert fake_contact not in report and "private.person" not in report and "@" not in report


def test_missing_secret_stops_early_with_a_helpful_message(monkeypatch, capsys):
    monkeypatch.setattr(sec_client, "_read_configured_user_agent", lambda: None)
    assert spike.main() == 2
    assert "SEC_USER_AGENT is not set" in capsys.readouterr().out
