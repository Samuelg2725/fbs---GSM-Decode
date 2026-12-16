"""Front door to lte/: 4G cell search and identity, from samples (no radio needed).

    import lte.api as LTE

    LTE.earfcn_to_mhz(6300), LTE.mhz_to_earfcn(806.0)       -> 806.0, (6300, 20)
    x = LTE.resample(samples, rate)                         -> 1.92 Msps, what the search expects
    hits = LTE.find_pci(x)                                  -> [{pci, cfo_hz, ratio, ...}] strongest first
    cell = LTE.decode_mib(samples, pci, cfo_hz, rate)       -> MIB (bandwidth, SFN, ports) and, for 1.4 MHz cells,
                                                               the identity (Cell ID, TAC, MCC-MNC)
    ident = LTE.decode_sib1(samples, rate, pci, mib, cfo)   -> SIB1 from a wide capture
    LTE.neighbours_from_text(srsran_output)                 -> neighbour lists from pdsch_ue's SI lines
    LTE.test_cell(pci, cell_id)                             -> a synthetic 10 ms frame (for tests)

The full scanner with srsRAN (every cell on a carrier, all bandwidths) is the lte/decode.py program. Needs numpy."""
from lte.cellid import decode_cell_identity as decode_mib, synthesize_cell as test_cell   # noqa: F401
from lte.decode import earfcn_to_mhz, mhz_to_earfcn      # noqa: F401
from lte.neighbours import from_text as neighbours_from_text   # noqa: F401
from lte.pci_search import resample_to_lte as resample   # noqa: F401
from lte.sib1 import decode_wideband_sib1 as decode_sib1, parse_sib1_uper   # noqa: F401
from lte.sync import FS, find_pci                        # noqa: F401

__all__ = [
    "FS", "decode_mib", "decode_sib1", "earfcn_to_mhz", "find_pci", "mhz_to_earfcn", "neighbours_from_text",
    "parse_sib1_uper", "resample", "test_cell",
]
