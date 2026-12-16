"""Front door to nr/: 5G frequencies and bands.

    import nr.api as NR

    NR.gscn_to_mhz(7929)            -> SSB centre frequency (MHz) of a sync raster point
    NR.nr_arfcn(3500.0)             -> NR-ARFCN of a frequency
    NR.band_of(3500.0)              -> "n78"
    NR.BANDS                        -> the bands searched, with their sync raster ranges

The search, MIB and SIB1 decoding run as the nr/decode.py program (nr/decode.py --selftest shows them on a
synthetic cell). The frequency calls above need only Python; decoding needs numpy and the nr_decode helper, which
is built against srsRAN by setup/ubuntu.sh (native/srsran/)."""
from nr.decode import BANDS, band_of, gscn_to_mhz, nr_arfcn   # noqa: F401

__all__ = [
    "BANDS", "band_of", "gscn_to_mhz", "nr_arfcn",
]
