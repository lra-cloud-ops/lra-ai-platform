import sys
import types

import pytest

from scripts.smart_scan import normalize_repo, safe_count, send_report_email, validate_client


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
