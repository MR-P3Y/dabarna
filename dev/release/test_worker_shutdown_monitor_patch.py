import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "monitor", Path(__file__).with_name("prepare-worker-shutdown-monitor-patch.py")
)
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)
SOURCE = (b"#!/bin/bash\npython3 - <<'PY'\n  " + monitor.OLD + b"\nPY\n"
          b"echo 'ALERT COLLECTION_FAILED'\n" + monitor.CRITICAL.encode() + b"\n")


def test_only_disabled_rule_changes_and_critical_dry_run_passes():
    result = monitor.patch_source(SOURCE, monitor.digest(SOURCE))
    assert result == SOURCE.replace(monitor.OLD, monitor.NEW)
    monitor.dry_run(result)


@pytest.mark.parametrize("source,wrong_sha", [
    (SOURCE, True),
    (SOURCE.replace(monitor.OLD, b"pass"), False),
    (SOURCE + monitor.OLD + b"\n", False),
    (SOURCE.replace(b"Traceback", b"unreviewed"), False),
])
def test_source_drift_fails_closed(source, wrong_sha):
    with pytest.raises(ValueError):
        monitor.patch_source(source, "0" * 64 if wrong_sha else monitor.digest(source))
