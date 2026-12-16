"""Front door to gsm/: 2G.

    import gsm.api as GSM

    GSM.neighbours(raw_si_frame)          -> (message, format, [ARFCNs], ext_ind) for SI2 / SI2bis / SI2ter
    GSM.frequency_list(octets)            -> (format, [ARFCNs]) of a 16-octet frequency list
    GSM.decode_samples(x, fs, freq, arfcn)   -> gr-gsm decoding of recorded samples (needs GNU Radio + gr-gsm)

The scanner and tracker are the gsm/scan.py program. Needs Python 3 (and GNU Radio + gr-gsm for decoding)."""
from gsm.freqlist import decode as frequency_list, neighbours   # noqa: F401


def decode_samples(x, fs, freq, arfcn):
    """Decode 2G bursts in recorded samples with gr-gsm (imported only when used: GNU Radio is large)."""
    from gsm.scan import decode_samples as _d
    return _d(x, fs, freq, arfcn)

__all__ = [
    "decode_samples", "frequency_list", "neighbours",
]
