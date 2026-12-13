"""Состав и арендный ICR импортируются первыми, без цикла через covenant."""

from __future__ import annotations

import subprocess
import sys


def test_composed_ratio_and_icr_lease_import_first():
    code = (
        "import finance_analysis.domain.composed_ratio as composed\n"
        "import finance_analysis.domain.icr_lease as lease\n"
        "assert composed.composed_ratio.__module__ == 'finance_analysis.domain.composed_ratio'\n"
        "assert lease.lease_interest_coverage.__module__ == 'finance_analysis.domain.icr_lease'\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
