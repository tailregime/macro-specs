"""Scope legacy script imports to their owning suite during collection and execution."""
from contextlib import contextmanager
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).parent
SUITES = ("usd_liquidity", "dealer_plumbing", "bank_cre_stress")
ALIASES = {p.stem for suite in SUITES for p in (ROOT / suite).glob("*.py")}
CACHE = {suite: {} for suite in SUITES}


@contextmanager
def script_imports(node):
    suite = node.path.relative_to(ROOT).parts[0] if node.path != ROOT else None
    if suite not in CACHE:
        yield
        return
    saved = {k: sys.modules.pop(k) for k in ALIASES if k in sys.modules}
    sys.modules.update(CACHE[suite])
    path = str(ROOT / suite)
    sys.path.insert(0, path)
    try:
        yield
    finally:
        sys.path.remove(path)
        CACHE[suite].update({k: sys.modules.pop(k) for k in ALIASES if k in sys.modules})
        sys.modules.update(saved)


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    if isinstance(collector, pytest.Module):
        with script_imports(collector):
            yield
    else:
        yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item):
    with script_imports(item):
        yield
