"""Numbers the direction-finding code shares: speed of light, sample rates, thresholds."""
import numpy as np


C_LIGHT = 299792458.0

RATE = 2e6                   # 2 Msps is plenty: we only need the carrier's phase, not to decode it

SWITCH = "switch"            # run_cell_gated returns this when the watched handover target changed

STOP = "stop"               # ...and this when the user pressed Ctrl-C while watching

# ------------------------------------------------------- MAC-gated Wi-Fi DF (bearing to ONE device) ----
NDBPS = {6: 24, 9: 36, 12: 48, 18: 72, 24: 96, 36: 144, 48: 192, 54: 216}

WIFI_RATE = 20e6                 # capture at the OFDM rate so frame sample indices map straight onto the capture

LTE_FS = 1920000.0               # LTE sync sample rate (central 1.08 MHz carries PSS/SSS)

# A real cloned/fake cell transmits at comparable power to look legitimate. A reflection of the ONE real tower
# (off a wall, a building, furniture) arrives much weaker and from an apparent second direction - that is normal
# multipath, not a clone. So a second PCI instance is only treated as a possible clone when it is a solid
# fraction of the strongest instance's power AND reasonably coherent; weaker echoes are ignored, which also lets
# the CRS refinement (single-target only) kick in on the real tower.
CLONE_MIN_FRAC = 0.30            # second instance must be >= this fraction of the strongest's strength

CLONE_MIN_COH = 0.50             # ...and at least this coherent, before it counts as a possible clone

CRS_MIN_COH = 0.30               # use the CRS-pilot bearing (the better estimator) whenever it locks this well

# Capture rate for CRS-pilot DF, by the cell's bandwidth (resource blocks, from the decoded MIB). Wider capture
# = the cell's pilots run across more subcarriers = far more reference energy for the bearing. Capped at 15.36
# Msps (a 10 MHz / 50 RB cell); 75/100 RB cells are captured at that cap too (still vastly more pilots than the
# 6 RB central default). The PSS fold and clone separation always run at the 1.92 Msps centre, as before.
_CAP_RATE = {6: 1.92e6, 15: 3.84e6, 25: 7.68e6, 50: 15.36e6, 75: 15.36e6, 100: 15.36e6}

_RATE_NRB = {1.92e6: 6, 3.84e6: 15, 7.68e6: 25, 15.36e6: 50}

# ------------------------------------------------------- PCI-gated 5G NR DF (bearing to ONE gNB) -------
NR_PSS_THR = 18.0                # sync peak threshold x average (nr_decode's default: noise alone peaks ~14)

# ------------------------------------------------------- BSIC-gated 2G GSM DF (bearing to ONE BTS) ------
GSM_SPS = 4

GSM_RS = 1625000.0 / 6                           # 270.833 ksym/s

GSM_FS = GSM_RS * GSM_SPS                        # 1.0833 Msps: exactly 4 samples a symbol

GSM_FRAME = 1250 * GSM_SPS                       # one TDMA frame (8 timeslots x 156.25 symbols) in samples

# SCH extended training sequence (TS 45.002 5.2.5): the same 64 bits in every GSM cell's sync burst
GSM_ETS = np.array([1, 0, 1, 1, 1, 0, 0, 1, 0, 1, 1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1,
                    0, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 0, 0, 1, 0, 1, 0, 1, 1, 1, 0, 1, 1, 0, 0, 0, 0, 1, 1, 0, 1, 1])

GSM_SCH_THR = 0.55                               # training-sequence match (0..1) needed to try a burst

# ------------------------------------------------------------------------------------------ 3G (UMTS) PSC-gated DF
UMTS_TARGET_MIN = 3.0            # the target code's best frame position must stand this far above the others

C_LIGHT = 299792458.0
