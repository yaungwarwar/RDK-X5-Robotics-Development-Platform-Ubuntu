"""REM-001: dashboard watchdog/backoff/gap policy, executed in Node."""

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_dashboard_telemetry_timing_policy():
    node = shutil.which("node")
    assert node is not None
    result = subprocess.run(
        [node, "--test", "--test-reporter=tap", str(ROOT / "tests/unit/test_telemetry_policy.mjs")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "# fail 0" in result.stdout
    assert "# pass 4" in result.stdout
