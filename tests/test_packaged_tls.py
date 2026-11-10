import json
import shutil
import ssl
from pathlib import Path

import pytest

from memorymap_pipeline.desktop import smoke_test


def test_tls_initialization_keeps_certificate_and_hostname_verification():
    assert smoke_test._check_tls() == {
        "initialized": True, "certificate_verification": True, "hostname_verification": True,
    }


def test_missing_runtime_policy_reproduces_frozen_failure(tmp_path, monkeypatch):
    policy = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
    if not policy.is_file():
        pytest.skip("This Python runtime has no supplemental TLS policy")
    monkeypatch.setattr(ssl, "__file__", str(tmp_path / "ssl.pyc"))
    with pytest.raises(FileNotFoundError):
        smoke_test._check_tls()
    shutil.copy2(policy, tmp_path / policy.name)
    assert smoke_test._check_tls()["initialized"]


def test_smoke_records_tls_failure_before_importing_qt(tmp_path, monkeypatch):
    def fail():
        raise FileNotFoundError("missing TLS policy")

    monkeypatch.setattr(smoke_test, "_check_tls", fail)
    # run() sets isolated smoke-only cache locations; restore them after this test.
    for key in ("QT_QPA_PLATFORM", "LOCALAPPDATA", "MPLCONFIGDIR"):
        monkeypatch.setenv(key, "test")
    report_path = tmp_path / "smoke.json"
    assert smoke_test.run(str(report_path)) == 1
    report = json.loads(report_path.read_text())
    assert not report["passed"]
    assert report["stage"] == "TLS initialization"
    assert "FileNotFoundError: missing TLS policy" in report["error"]
