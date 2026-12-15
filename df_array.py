"""Three blades, four antennas: direction finding with MUSIC / Capon, calibrated through a 4-way splitter.

NEW AND SEPARATE: nothing here changes the running dashboard, decode or 2-antenna DF. Run it by hand
(array_check.py / array_df.py) once the extra blades are plugged in.

The set-up (docs/HANDOVER.md section 9d):
  blade A  - decode (as today) + the calibration transmitter (TX1) + the master clock (CLK OUT)
  blade B  - RX1, RX2 = array channels 1, 2      clock from A  (U.FL lead A CLK OUT -> B CLK IN)
  blade C  - RX1, RX2 = array channels 3, 4      clock from B  (U.FL lead B CLK OUT -> C CLK IN)

Calibration by hand (no RF switches): the 4 array cables come off the antennas onto the 4 splitter outputs, A TX1 goes
into the splitter input (TX at its lowest level), a wideband test signal measures each channel's delay, phase and gain
against B-RX1, then the cables go back onto the SAME antennas. The streams are never stopped or retuned in between -
a retune, a gain change or a restart loses the calibration (each blade's tuner lands on a new random phase).

Blade A can stay on decode: the calibration only borrows it for ~2 s (if the decode is holding it, stop the decode for
the calibration, or use --cal-tx none and feed any steady signal into the splitter).

Bearings: target-gated (only the wanted cell's own sync bursts feed the covariance) then MUSIC (or Capon) over the
4-antenna array. Square array: 0 deg = FRONT (the B-RX1 / B-RX2 edge), 90 = right, full 360 degrees.
Line array: -90..+90 like the 2-antenna DF (front/back ambiguous).

    python3 df_array.py --selftest          # no hardware: calibration maths, MUSIC, 2G/3G/4G/5G gating, full workflow
"""
import argparse
import sys

# The code lives in the df/ library (see df/__init__.py); this file keeps the command line and every old
# name, so `python3 df_array.py ...` and `import df_array` work exactly as before.
from df.array.cal import (LIMITS, _inband, _wrap, apply_cal, cal_burst, cal_from, correct_splitter, fractional_delay,
    judge, load_splitter, measure, save_splitter, solve_splitter, splitter_path)
from df.array.config import (_short, config_path, load_config, pick_roles, save_config)
from df.array.control import (ask, go_path, set_state, state_path, take_go)
from df.array.doa import (_peaks, bearing, covariance, spectrum)
from df.array.gating import (_mf, gate, target_freq, tech_rate)
from df.array.geometry import (CH_NAMES, az_grid, positions, spacing_warning, steering)
from df.array.workflow import (add_common_args, cal_step, capture_cal, df_once, open_radio, print_meas, print_rows,
    resolve_target, setup, write_live)
from df.consts import (C_LIGHT)
from df.radio.array import (ArrayRadio, CHANS)
from df.radio.bladerf import (Blade, Lib)
from df.radio.sim import (FakeLibBladeRF, SimRadio)
from df.radio.stream import (RxThread, TxThread)
from df.tests.array import (demo_scene_lte, selftest)

__all__ = ["ArrayRadio", "Blade", "CHANS", "CH_NAMES", "C_LIGHT", "FakeLibBladeRF", "LIMITS", "Lib", "RxThread",
           "SimRadio", "TxThread", "_inband", "_mf", "_peaks", "_short", "_wrap", "add_common_args", "apply_cal",
           "ask", "az_grid", "bearing", "cal_burst", "cal_from", "cal_step", "capture_cal", "config_path",
           "correct_splitter", "covariance", "demo_scene_lte", "df_once", "fractional_delay", "gate", "go_path",
           "judge", "load_config", "load_splitter", "measure", "open_radio", "pick_roles", "positions", "print_meas",
           "print_rows", "resolve_target", "save_config", "save_splitter", "selftest", "set_state", "setup",
           "solve_splitter", "spacing_warning", "spectrum", "splitter_path", "state_path", "steering", "take_go",
           "target_freq", "tech_rate", "write_live"]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    print(__doc__)
    print("Use array_check.py (check the array) or array_df.py (bearings).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
