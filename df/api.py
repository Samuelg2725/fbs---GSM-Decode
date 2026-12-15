"""Simple front door to the DF library.

Other programs (the dashboard, decode service, scripts) should only need these few calls. They hide which file
inside df/ does the work, so the inside can change without breaking callers.

    import df.api as DF

    DF.frequency("lte", 1300)                         -> 1815.0e6 Hz
    DF.sample_rate("gsm", 947.6e6)                    -> sample rate the gating code expects
    DF.pair_bearing(x1, x2, 0.08, f)                  -> 2 antennas: (bearing, confidence, phase)
    meas = DF.calibrate(X, rate)                      -> 4-channel calibration measurement
    ok, rows = DF.check(meas)                         -> pass / fail of the calibration limits
    cal = DF.make_cal(meas, rate, f, gain_db)         -> the calibration to apply
    DF.array_bearings(X, cal, "lte", 21, f, spacing=0.05)
                                                      -> 4 channels: bearing of every copy of the target cell
"""
from df.consts import C_LIGHT
from df.bearing import bearing as _pair_bearing
from df.array.gating import target_freq as _target_freq, tech_rate as _tech_rate, gate as _gate
from df.array.cal import measure as _measure, judge as _judge, cal_from as _cal_from, apply_cal as _apply_cal
from df.array.geometry import positions as _positions
from df.array.doa import bearing as _array_bearing

TECHS = ("lte", "gsm", "nr", "umts")
GEOMETRIES = ("square", "line")
METHODS = ("music", "capon", "bartlett")


def frequency(tech, channel):
    """Downlink frequency in Hz for a channel number (EARFCN, ARFCN, NR-ARFCN or UARFCN)."""
    tech = tech.lower()
    if tech not in TECHS:
        raise ValueError("tech must be one of %s" % (TECHS,))
    return _target_freq(tech, int(channel))


def sample_rate(tech, freq_hz):
    """Sample rate (Hz) the burst-finding code wants for this technology."""
    return _tech_rate(tech.lower(), freq_hz)


def pair_bearing(x1, x2, spacing_m, freq_hz, cal_phase=0.0):
    """Two antennas -> (bearing deg off broadside, confidence 0..1, phase difference rad)."""
    return _pair_bearing(x1, x2, spacing_m, freq_hz, cal_phase)


def calibrate(X, rate, blocks=10):
    """Four channels of the calibration tone [4, n] -> measurement (lags, delays, phases, gains, drift...)."""
    return _measure(X, rate, blocks=blocks)


def check(meas, repeats=None, clip=None):
    """Measurement -> (all ok, rows [(check, channel, value text, ok, why)]) against the array limits."""
    rows = _judge(meas, repeats, clip)
    return all(r[3] for r in rows), rows


def make_cal(meas, rate, freq_hz, gain_db):
    """Measurement -> calibration dict to save and to pass to array_bearings()."""
    return _cal_from(meas, rate, freq_hz, gain_db)


def find_bursts(tech, X, ident, freq_hz):
    """Calibrated four channels -> bursts of the target cell, one entry per copy seen (strongest first)."""
    return _gate(tech.lower(), X, ident, freq_hz)


def array_bearings(X, cal, tech, ident, freq_hz, spacing=0.05, geometry="square", method="music", calibrated=False):
    """Four channels [4, n] at sample_rate(), read at the calibration lags (radio.read(start, n, cal["lag"]))
    -> list of readings for the target cell.

    Each reading: bearing (0 = front, clockwise), confidence, label (sync, sync#2 ...), bursts.
    A second copy of the same identity from another direction is the fake / clone warning.
    Pass calibrated=True when the phase / gain / delay fixes are already applied."""
    Y = X if calibrated else _apply_cal(X, cal)
    pos = _positions(geometry, spacing)
    lam = C_LIGHT / freq_hz
    out = []
    for g in _gate(tech.lower(), Y, ident, freq_hz):
        b = _array_bearing(g["R"], pos, lam, geometry, method)
        b.update({"inst": g["inst"], "label": g["label"], "bursts": g["n"]})
        out.append(b)
    return out


def open_array(roles, freq_hz, rate, gain_db=30, clock="chain", sim=False, scene=None, **sim_options):
    """Open and start the three blades (roles = {"A": serial, "B": serial, "C": serial}), or the simulator
    (sim=True; scene = [(bearing, samples), ...], see df.tests.array; sim_options e.g. spacing=, snr_db=).
    Call .close() when done."""
    if sim:
        from df.radio.sim import SimRadio
        return SimRadio(freq_hz, rate, scene, **sim_options).start()
    from df.radio.array import ArrayRadio
    return ArrayRadio(roles, freq_hz, rate, gain_db, clock).start()
