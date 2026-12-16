"""Front door to sdr/: the radios.

    import sdr.api as SDR

    SDR.devices()                               -> every BladeRF and LimeSDR plugged in (nothing is opened)
    SDR.open(dual=True)                         -> keep the radio open between captures (quicker)
    raw = SDR.capture(806e6, 7.68e6, 0.05, gain=30, dual=True)
    x1, x2 = SDR.to_iq(raw, 0), SDR.to_iq(raw, 2)          -> complex64, full scale 1.0
    st = SDR.stream(806e6, 7.68e6, gain=30)     -> nonstop receive into a rolling buffer (st.ring), st.close()
    SDR.close()
    SDR.radio_name()                            -> "BladeRF" or "LimeSDR"

Which radio: a BladeRF, or a LimeSDR when the environment has SDR=lime (set it before this is imported).
Which BladeRF: FBS_BLADE=<serial>; which Lime: LIME_ARGS=serial=<serial>.
Needs: libbladeRF (BladeRF) or python3-soapysdr + the Lime module (LimeSDR), numpy."""
import core.common as _C
import sdr.iq_stream as _Q
import sdr.radio as _R


def devices():
    from sdr.lime import list_limes
    return [dict(d, kind="blade") for d in _C.list_blades()] + list_limes()


def radio_name():
    return _R.SDR_NAME


def open(dual=True):                                    # noqa: A001 - mirrors the radio's own vocabulary
    close()
    _R.RADIO[0] = _R.LibRadio(dual)
    return _R.RADIO[0]


def close():
    if _R.RADIO[0] is not None:
        try:
            _R.RADIO[0].close()
        finally:
            _R.RADIO[0] = None


def capture(freq_hz, rate, secs, gain, dual=False, gain2=None):
    """One capture -> int16 rows [I1, Q1(, I2, Q2)] (2048 = full scale), tuning transient removed; None on failure.
    Uses the open radio, else opens it just for this capture."""
    return _R.capture_raw(freq_hz, rate, secs, gain, dual, gain2)


def capture_time():
    """Host time of the first sample of the last capture (seconds), or None."""
    return _R.CAPTURE_T[0]


to_iq = _R.to_iq
stream = _Q.open_stream
StreamRadio = _Q.StreamRadio
RingBuffer = _Q.RingBuffer

__all__ = [
    "RingBuffer", "StreamRadio", "capture", "capture_time", "close", "devices", "open", "radio_name",
    "stream", "to_iq",
]
