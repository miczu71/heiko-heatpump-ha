"""Writable ranges must stay inside the limits the controller enforces.

Home Assistant modules are inspected as source with ``ast``, not imported.
"""

import ast
import importlib.util
import os
import re

_DIR = os.path.join(os.path.dirname(__file__), "..", "custom_components", "heiko_heatpump")

_spec = importlib.util.spec_from_file_location("heiko_const", os.path.join(_DIR, "const.py"))
_const = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_const)
LIMITS = _const.LIMITS

# key -> (controller min, controller max). Ranges may be narrower, never wider.
PANEL_LIMITS = {
    "curve_parallel": (-3, 3),
    "dhw_restart_dt": (2, 15),
    "anti_leg_setpoint": (60, 80),
    "anti_leg_duration": (5, 60),
    "anti_leg_finish": (10, 240),
    "circ_pump_run_time": (1, 10),
    "circ_pump_stop_time": (5, 60),
    "low_freq_run_duration": (5, 60),
    "backup_start_delay": (5, 120),
    # The parameter list says 25, but pumps run with points at 23-24.
    "curve_water": (20, 55),
}


def _read(name):
    with open(os.path.join(_DIR, name), encoding="utf-8") as file:
        return file.read()


def test_every_range_is_valid():
    for key, (lo, hi) in LIMITS.items():
        assert lo < hi, key


def test_ranges_within_controller_limits():
    for key, (pmin, pmax) in PANEL_LIMITS.items():
        lo, hi = LIMITS[key]
        assert pmin <= lo and hi <= pmax, f"{key}: {lo}..{hi} outside {pmin}..{pmax}"


def test_every_number_uses_its_own_limits():
    seen = set()
    for node in ast.walk(ast.parse(_read("number.py"))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "HeikoNumberEntityDescription":
            kw = {k.arg: ast.unparse(k.value) for k in node.keywords}
            key = re.sub(r"^f?'|_\{pt\}|'$", "", kw["key"])
            assert kw["limits"] == f"LIMITS['{key}']"
            seen.add(key)
    assert seen == set(LIMITS)


def test_services_yaml_matches_limits():
    used = re.findall(
        r'DOMAIN, "(\w+)",(?:(?!DOMAIN).)*?vol\.Required\("(\w+)"\): _in_limits\("(\w+)"\)',
        _read("__init__.py"), re.S,
    )
    assert len(used) == 14
    yaml_text = _read("services.yaml")
    for service, field, key in used:
        block = re.search(rf"^{service}:\n((?:  .*\n|\n)*)", yaml_text, re.M).group(1)
        selector = block[block.index(f"    {field}:\n"):]
        lo, hi = re.search(r"min: (-?\d+)\n\s+max: (\d+)", selector).groups()
        assert (int(lo), int(hi)) == tuple(LIMITS[key]), service
