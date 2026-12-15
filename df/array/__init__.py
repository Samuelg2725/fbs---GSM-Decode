"""The 4-antenna, 3-blade array as one namespace: `import df.array as A`, then A.positions, A.measure,
A.bearing (MUSIC), A.gate, A.ArrayRadio, A.SimRadio, ... - each lives in its own file (see df/__init__.py).

Each name is loaded from its file the first time it is used, so the files can import each other freely
(the radio code uses the array maths, and the array workflow uses the radio code)."""
import importlib

_WHERE = {
    "LIMITS": "df.array.cal", "apply_cal": "df.array.cal", "cal_burst": "df.array.cal", "cal_from": "df.array.cal",
    "correct_splitter": "df.array.cal", "fractional_delay": "df.array.cal", "judge": "df.array.cal",
    "load_splitter": "df.array.cal", "measure": "df.array.cal", "save_splitter": "df.array.cal",
    "solve_splitter": "df.array.cal", "splitter_path": "df.array.cal",
    "config_path": "df.array.config", "load_config": "df.array.config", "pick_roles": "df.array.config",
    "save_config": "df.array.config",
    "ask": "df.array.control", "go_path": "df.array.control", "set_state": "df.array.control",
    "state_path": "df.array.control", "take_go": "df.array.control",
    "bearing": "df.array.doa", "covariance": "df.array.doa", "spectrum": "df.array.doa",
    "gate": "df.array.gating", "target_freq": "df.array.gating", "tech_rate": "df.array.gating",
    "CH_NAMES": "df.array.geometry", "az_grid": "df.array.geometry", "positions": "df.array.geometry",
    "spacing_warning": "df.array.geometry", "steering": "df.array.geometry",
    "add_common_args": "df.array.workflow", "cal_step": "df.array.workflow", "capture_cal": "df.array.workflow",
    "df_once": "df.array.workflow", "open_radio": "df.array.workflow", "print_meas": "df.array.workflow",
    "print_rows": "df.array.workflow", "resolve_target": "df.array.workflow", "setup": "df.array.workflow",
    "write_live": "df.array.workflow",
    "C_LIGHT": "df.consts",
    "ArrayRadio": "df.radio.array", "CHANS": "df.radio.array",
    "Blade": "df.radio.bladerf", "Lib": "df.radio.bladerf",
    "FakeLibBladeRF": "df.radio.sim", "SimRadio": "df.radio.sim",
    "RxThread": "df.radio.stream", "TxThread": "df.radio.stream"
}
__all__ = sorted(_WHERE)


def __getattr__(name):
    if name in _WHERE:
        value = getattr(importlib.import_module(_WHERE[name]), name)
        globals()[name] = value
        return value
    raise AttributeError("module 'df.array' has no attribute %r" % name)


def __dir__():
    return sorted(set(globals()) | set(_WHERE))
