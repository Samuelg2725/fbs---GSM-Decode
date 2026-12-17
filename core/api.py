"""Front door to core/: what the rest of the project (and other projects) should call.

    import core.api as CORE

    CORE.resolve("EARFCN 6300")                 -> which cell / band / frequency a typed target means
    CORE.lte_downlink_mhz(6300)                 -> 806.0
    CORE.umts_band(10612), CORE.nr_band(3500.0) -> "I", "n78"
    CORE.field_dir()                            -> ~/field, where every tool writes (also under sudo)
    CORE.read_df_target(path) / CORE.write_df_targets(path, cells)   -> the "DF this cell" file
    CORE.PcapWriter(path)                       -> pcapng writer for decoded messages (Wireshark)
    CORE.suggest_gain("LTE", 6300, cid)         -> (gain, how) learned from earlier decodes
    CORE.info / CORE.warn / CORE.heading        -> console output in the house style

Needs only Python 3.10+ and numpy."""
import core.common as _C
import core.df_target as _T
import core.gain_learn as _G
from core.cell_freq import (gsm_carriers, lte_carrier, nr_arfcn_to_mhz, nr_band_of_mhz,  # noqa: F401
                            resolve, umts_band_of_uarfcn, utra_carrier)
from core.pcap import PcapWriter                         # noqa: F401

info, warn, heading = _C.info, _C.warn, _C.heading
field_dir, utc_iso, cpu_temp = _C.field_dir, _C.utc_iso, _C.cpu_temp
list_blades = _C.list_blades


def lte_downlink_mhz(earfcn):
    """4G downlink centre frequency (MHz) of an EARFCN, or None."""
    c = lte_carrier(int(earfcn))
    return None if c is None else c.downlink_tenths / 10.0


def umts_band(uarfcn):
    return umts_band_of_uarfcn(int(uarfcn))


def nr_band(mhz):
    return nr_band_of_mhz(float(mhz))


# the decoder -> DF handover file ("which cell to point at")
read_df_target = _T.read_target
write_df_targets = _T.write_targets
df_fingerprint = _T.fingerprint

# learned receive gain per cell / carrier / band
suggest_gain = _G.suggest
modem_scale = _G.modem_scale
remember_gain = _G.remember

__all__ = [
    "PcapWriter", "cpu_temp", "df_fingerprint", "field_dir", "gsm_carriers", "heading", "info",
    "list_blades", "lte_carrier", "lte_downlink_mhz", "nr_arfcn_to_mhz", "nr_band", "nr_band_of_mhz",
    "modem_scale", "read_df_target", "remember_gain", "resolve", "suggest_gain", "umts_band", "umts_band_of_uarfcn",
    "utc_iso", "utra_carrier", "warn", "write_df_targets",
]
