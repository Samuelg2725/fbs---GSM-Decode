"""Front door to umts/: 3G (UMTS FDD) cell search and identity, from samples at 7.68 Msps.

    import umts.api as UMTS

    UMTS.uarfcn_mhz(10612), UMTS.band_of(10612)       -> 2122.4, "I"
    args = UMTS.options()                              -> default settings (same as the command line)
    cells = UMTS.detect_cells(y, args)                 -> [{psc, t, k, cfo, ecio, score}]
    found = UMTS.identify(y, cells, args)              -> PLMN, LAC, Cell ID ... per PSC (BCH / SIBs)
    y = UMTS.test_cell(psc, frames, sfn0, rng, mcc, mnc, lac, cid)   -> a synthetic cell (for tests)

The full scanner (tuning, gain, CSV) is the umts/decode.py program. Needs numpy (and pycrate, bundled in
third_party/, for the system information messages)."""
from umts.decode import detect_cells, identify, make_args as options, synth_cell as test_cell   # noqa: F401
from umts.phy import FS, band_of_uarfcn as band_of, mhz_to_uarfcn, uarfcn_mhz   # noqa: F401

__all__ = [
    "FS", "band_of", "detect_cells", "identify", "mhz_to_uarfcn", "options", "test_cell", "uarfcn_mhz",
]
