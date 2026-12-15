"""The 4-antenna, 3-blade array as one namespace: `import df.array as A`, then A.positions, A.measure,
A.bearing (MUSIC), A.gate, A.ArrayRadio, A.SimRadio, ... - each lives in its own file (see df/__init__.py)."""
from df.array.cal import (LIMITS, apply_cal, cal_burst, cal_from, correct_splitter, fractional_delay, judge,
                          load_splitter, measure, save_splitter, solve_splitter, splitter_path)
from df.array.config import (config_path, load_config, pick_roles, save_config)
from df.array.control import (ask, go_path, set_state, state_path, take_go)
from df.array.doa import (bearing, covariance, spectrum)
from df.array.gating import (gate, target_freq, tech_rate)
from df.array.geometry import (CH_NAMES, az_grid, positions, spacing_warning, steering)
from df.array.workflow import (add_common_args, cal_step, capture_cal, df_once, open_radio, print_meas, print_rows,
                               resolve_target, setup, write_live)
from df.consts import (C_LIGHT)
from df.radio.array import (ArrayRadio, CHANS)
from df.radio.bladerf import (Blade, Lib)
from df.radio.sim import (FakeLibBladeRF, SimRadio)
from df.radio.stream import (RxThread, TxThread)

__all__ = ["ArrayRadio", "Blade", "CHANS", "CH_NAMES", "C_LIGHT", "FakeLibBladeRF", "LIMITS", "Lib", "RxThread",
           "SimRadio", "TxThread", "add_common_args", "apply_cal", "ask", "az_grid", "bearing", "cal_burst",
           "cal_from", "cal_step", "capture_cal", "config_path", "correct_splitter", "covariance", "df_once",
           "fractional_delay", "gate", "go_path", "judge", "load_config", "load_splitter", "measure", "open_radio",
           "pick_roles", "positions", "print_meas", "print_rows", "resolve_target", "save_config", "save_splitter",
           "set_state", "setup", "solve_splitter", "spacing_warning", "spectrum", "splitter_path", "state_path",
           "steering", "take_go", "target_freq", "tech_rate", "write_live"]
