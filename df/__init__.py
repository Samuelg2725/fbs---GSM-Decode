"""Direction finding library. One job per file; the tools (df/blade.py, df/array/bearings.py, df/array/check.py) and the
dashboard are thin front doors onto it. Start with df/api.py: the few calls most code needs.

    df/blade.py          the 2-antenna DF command (one blade): python3 df/blade.py --help
    (the decoder -> DF handover file format is core/df_target.py, shared with the decoders and modem scans)
    df/api.py            THE API: frequency of a channel, find a cell's bursts, bearing (2 or 4 antennas),
                         calibrate the array, open a radio
    df/consts.py         shared numbers (speed of light, sample rates, thresholds)
    df/channels.py       channel number -> frequency (2G ARFCN, 5G GSCN / NR-ARFCN)
    df/dsp.py            small signal helpers (one channel out of a capture, DC notch)
    df/bearing.py        two-antenna bearing from the phase between the antennas
    df/cal.py            two-antenna zero offset per frequency
    df/output.py         per-burst CSV rows, stats lines
    df/gate/             "find ONE target in a capture", one file per technology:
        lte.py  nr.py  gsm.py  umts.py  wifi.py
    df/run/              the two-antenna DF loops (capture -> gate -> bearing -> output), per technology:
        freq.py  lte.py  nr.py  gsm.py  umts.py  wifi.py  watch.py (follow the dashboard's target)  target.py
    df/array/            the 4-antenna, 3-blade array:
        geometry.py  doa.py (MUSIC / Capon)  cal.py (calibration, checks, splitter)  gating.py  config.py
        control.py (cable steps: Enter or dashboard buttons)  workflow.py (steps the tools share)
        check.py (the array check command)  bearings.py (the array DF command)
    df/radio/            the hardware: bladerf.py (libbladeRF), stream.py (nonstop RX / looping TX),
                         array.py (blades B + C on a shared clock, A's TX), sim.py (no-hardware stand-ins)
    df/tests/            self-tests, one file per technology + array.py; run them all: python3 -m df.tests
"""
import os
import sys

# same thread limits the decoders set (before numpy loads) - leaves a core free for the radio's USB thread
os.environ.setdefault("OPENBLAS_NUM_THREADS", str(max(1, (os.cpu_count() or 4) - 1)))
os.environ.setdefault("OMP_NUM_THREADS", os.environ["OPENBLAS_NUM_THREADS"])

# the repository folder on the import path (the other packages: core, lte, nr, gsm, umts ...)
_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
