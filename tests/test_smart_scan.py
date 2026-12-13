import sys
import types

import pytest

from scripts import smart_scan
from scripts.smart_scan import (
    normalize_repo, safe_count, send_report_email, validate_client,
    read_scan_document, write_scan_document, sanitize_scan_value,
)


def test_normalize_repo_accepts_owner_repo_and_canonical_https_url():
    assert normalize_repo("lra-cloud-ops/lra-ai-platform") == "lra-cloud-ops/lra-ai-platform"
    assert normalize_repo("https://github.com/lra-cloud-ops/lra-ai-platform.git") == "lra-cloud-ops/lra-ai-platform"


@pytest.mark.parametrize(
    "value",
    [
        "http://github.com/org/repo",
        "https://github.com.evil.example/org/repo",
        "https://user:token@github.com/org/repo",
        "https://github.com/org/repo?download=1",
        "https://github.com/org/../other",
        "../repo",
        "org/..",
        "org/repo/extra",
    ],
)
def test_normalize_repo_rejects_noncanonical_or_unsafe_values(value):
    with pytest.raises(ValueError):
        normalize_repo(value)


def test_validate_client_checks_name_and_email():
    assert validate_client("  Ruben  ", "ruben@example.com") == ("Ruben", "ruben@example.com")
    with pytest.raises(ValueError):
        validate_client("", "ruben@example.com")
    with pytest.raises(ValueError):
        validate_client("Ruben", "not-an-email")
    with pytest.raises(ValueError):
        validate_client("x" * 121, "ruben@example.com")


def test_safe_count_clamps_invalid_and_negative_values():
    assert safe_count(12) == 12
    assert safe_count(-1) == 0
    assert safe_count("not-a-number") == 0
    assert safe_count(999999999) == 1_000_000



def test_generate_executive_report_uses_text_blocks_after_thinking(monkeypatch):
    captured = {}

    class FakeMessages:
        @staticmethod
        def create(**kwargs):
            captured.update(kwargs)
            return types.SimpleNamespace(content=[
                types.SimpleNamespace(type="thinking", thinking="internal reasoning"),
                types.SimpleNamespace(type="text", text="Executive summary"),
                types.SimpleNamespace(type="text", text="Recommendations"),
            ])

    class FakeAnthropic:
        def __init__(self, api_key):
            self.messages = FakeMessages()

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=FakeAnthropic))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")

    report = smart_scan.generate_executive_report(
        {"verdict": "PASS", "trivy": {}, "checkov": {}},
        "Client",
        "client@example.com",
    )

    assert report == "Executive summary\nRecommendations"
    assert captured["model"] == "claude-haiku-4-5-20251001"
    assert "client@example.com" not in captured["messages"][0]["content"]


def test_generate_executive_report_rejects_responses_without_text(monkeypatch):
    class FakeMessages:
        @staticmethod
        def create(**kwargs):
            return types.SimpleNamespace(content=[
                types.SimpleNamespace(type="thinking", thinking="internal reasoning"),
            ])

    class FakeAnthropic:
        def __init__(self, api_key):
            self.messages = FakeMessages()

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=FakeAnthropic))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")

    with pytest.raises(RuntimeError, match="no text content"):
        smart_scan.generate_executive_report(
            {"verdict": "PASS", "trivy": {}, "checkov": {}},
            "Client",
            "client@example.com",
        )

def test_report_email_escapes_all_untrusted_html(monkeypatch):
    captured = {}

    class FakeEmails:
        @staticmethod
        def send(params):
            captured.update(params)
            return {"id": "test-id"}

    fake_resend = types.SimpleNamespace(api_key=None, Emails=FakeEmails)
    monkeypatch.setitem(sys.modules, "resend", fake_resend)
    monkeypatch.setenv("RESEND_API_KEY", "test-resend-key")

    success = send_report_email(
        client_name='<img src=x onerror="alert(1)">',
        client_email="client@example.com",
        repo_url="owner/repo",
        executive_report='<script>alert("x")</script>',
        scan_results={
            "verdict": "PASS",
            "trivy": {"critical": 0, "high": 1},
            "checkov": {"terraform": {"passed": 3}},
        },
    )

    assert success is True
    assert captured["to"] == ["client@example.com"]
    html = captured["html"]
    assert "<img" not in html
    assert "<script>" not in html
    assert "&lt;img" in html
    assert "&lt;script&gt;" in html


def test_scan_document_round_trip_and_repository_binding(tmp_path):
    scan_results = {
        "verdict": "FAIL",
        "trivy": {"critical": 1, "high": 0},
        "checkov": {"terraform": {"passed": 4}},
    }
    artifact = tmp_path / "scan-results.json"
    write_scan_document(str(artifact), "owner/repo", scan_results)
    assert read_scan_document(str(artifact), "owner/repo") == scan_results
    with pytest.raises(ValueError):
        read_scan_document(str(artifact), "owner/other")


def test_scan_document_rejects_invalid_verdict(tmp_path):
    artifact = tmp_path / "scan-results.json"
    with pytest.raises(ValueError):
        write_scan_document(str(artifact), "owner/repo", {"verdict": "UNKNOWN"})


def test_scan_only_does_not_require_report_secrets(monkeypatch, tmp_path):
    artifact = tmp_path / "scan-results.json"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.setattr(smart_scan, "run_lra_scan", lambda repo, org: {
        "verdict": "PASS",
        "trivy": {"critical": 0, "high": 0},
        "checkov": {"terraform": {"passed": 2}},
    })
    monkeypatch.setattr(sys, "argv", [
        "smart_scan.py", "--scan-only", "--repo", "owner/repo",
        "--output", str(artifact),
    ])
    smart_scan.main()
    assert read_scan_document(str(artifact), "owner/repo")["verdict"] == "PASS"


def test_report_only_does_not_execute_scanner(monkeypatch, tmp_path):
    artifact = tmp_path / "scan-results.json"
    write_scan_document(str(artifact), "owner/repo", {
        "verdict": "PASS",
        "trivy": {"critical": 0, "high": 0},
        "checkov": {"terraform": {"passed": 2}},
    })
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    monkeypatch.setenv("RESEND_API_KEY", "test-resend-key")
    monkeypatch.setattr(smart_scan, "run_lra_scan", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("scanner must not run in report mode")))
    monkeypatch.setattr(smart_scan, "generate_executive_report", lambda *args: "Validated report")
    monkeypatch.setattr(smart_scan, "send_report_email", lambda *args: True)
    monkeypatch.setattr(sys, "argv", [
        "smart_scan.py", "--report-only", "--repo", "owner/repo",
        "--email", "client@example.com", "--name", "Client",
        "--input", str(artifact),
    ])
    smart_scan.main()


def test_scan_artifact_redacts_secret_fields_and_secret_patterns():
    cleaned = sanitize_scan_value({
        "secret_value": "do-not-export-this",
        "secret_count": 3,
        "code_block": "private source snippet",
        "description": "Found AWS key AKIA1234567890ABCDEF and token=ghp_abcdefghijklmnopqrstuvwxyz123456",
        "provider": "sk-ant-abcdefghijklmnopqrstuvwxyz123456",
        "header": "Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456",
    })
    assert cleaned["secret_value"] == "[REDACTED]"
    assert cleaned["secret_count"] == 3
    assert cleaned["code_block"] == "[REDACTED]"
    assert "AKIA1234567890ABCDEF" not in cleaned["description"]
    assert "ghp_abcdefghijklmnopqrstuvwxyz123456" not in cleaned["description"]
    assert cleaned["provider"] == "[REDACTED]"
    assert "abcdefghijklmnopqrstuvwxyz123456" not in cleaned["header"]


def test_scan_document_rejects_oversized_artifact(tmp_path):
    artifact = tmp_path / "large-scan.json"
    with pytest.raises(ValueError):
        write_scan_document(str(artifact), "owner/repo", {
            "verdict": "PASS",
            "details": "x" * 1_000_100,
        })
