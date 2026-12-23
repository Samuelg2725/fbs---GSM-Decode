"""ONE power number per cell: the modems' and the SDR's readings averaged together, and whether it is rising or falling.

Single readings jump by several dB (fading, separate antennas, two different modems), so:
  power  each source (Calyx, Quectel, SDR) is averaged with recent readings counting most (TAU_S), one-off jumps are
         held to CLIP_DB from that source's usual value, then the sources are averaged. A source that has gone quiet
         fades out instead of dropping out, so the number does not step.
  trend  the slope over WINDOW_S, taken WITHIN each source, so one source reading a few dB higher than another never
         looks like movement. "up" / "down" only when the change is clearly more than the wobble, else "steady".
The SDR is left out while it is more than SDR_MAX_DIFF away from the modems (its offset needs learning again).
"""
import math
import statistics
import threading
import time

WINDOW_S = 90.0          # readings older than this are forgotten
TAU_S = 20.0             # how fast old readings lose weight
CLIP_DB = 6.0
SDR_MAX_DIFF = 10.0
TREND_MIN_N, TREND_MIN_SPAN_S, TREND_MIN_DB, TREND_T = 5, 25.0, 3.0, 3.0
WOBBLE_DB = 1.5          # never trust a trend as if readings were steadier than this

_H = {}                  # cell key -> {source: [(t, value), ...]}; the SDR's value is without its learned offset
_L = threading.Lock()


def note(key, source, t, value):
    """Keep one reading (the same reading offered again is ignored)."""
    if t is None or value is None or time.time() - t > WINDOW_S:
        return
    with _L:
        h = _H.setdefault(key, {}).setdefault(source, [])
        if h and t <= h[-1][0]:
            return
        h.append((float(t), float(value)))
        del h[:-60]


def prune(now=None):
    now = now or time.time()
    with _L:
        for key in list(_H):
            for s in list(_H[key]):
                _H[key][s] = [x for x in _H[key][s] if now - x[0] <= WINDOW_S]
                if not _H[key][s]:
                    del _H[key][s]
            if not _H[key]:
                del _H[key]


def _smooth(h, now):
    """-> (value, weight 0..1) of one source's readings."""
    mid = statistics.median(v for _t, v in h[-5:]) if len(h) >= 3 else None
    sw = sv = 0.0
    for t, v in h:
        if mid is not None:
            v = max(mid - CLIP_DB, min(mid + CLIP_DB, v))
        w = math.exp(-max(0.0, now - t) / TAU_S)
        sw, sv = sw + w, sv + w * v
    return sv / sw, min(1.0, sw)


def _trend(srcs):
    """-> ("up" | "down" | "steady" | "", dB per minute or None): one slope shared by all sources, each with its own level."""
    pts = [(t - statistics.fmean(a for a, _ in h), v - statistics.fmean(b for _, b in h)) for h in srcs if len(h) >= 2
           for t, v in h]
    used = [h for h in srcs if len(h) >= 2]
    if len(pts) < TREND_MIN_N or max(h[-1][0] - h[0][0] for h in used) < TREND_MIN_SPAN_S:
        return "", None
    sxx = sum(x * x for x, _ in pts)
    if sxx <= 0:
        return "", None
    b = sum(x * y for x, y in pts) / sxx
    dof = max(1, len(pts) - len(used) - 1)
    s = max(WOBBLE_DB, math.sqrt(sum((y - b * x) ** 2 for x, y in pts) / dof))
    span = max(h[-1][0] for h in used) - min(h[0][0] for h in used)
    if abs(b) * span >= TREND_MIN_DB and abs(b) / (s / math.sqrt(sxx)) >= TREND_T:
        return ("up" if b > 0 else "down"), round(b * 60, 1)
    return "steady", round(b * 60, 1)


def combined(key, sdr_offset=None, now=None):
    """-> {"dbm", "trend", "db_min", "parts": {source: dBm}, "left_out": text} or None with no recent reading.
    sdr_offset: taken off the SDR's readings to put them on the modem's scale (None = not learned: SDR not used)."""
    now = now or time.time()
    with _L:
        srcs = {s: [x for x in h if now - x[0] <= WINDOW_S] for s, h in _H.get(key, {}).items()}
    srcs = {s: h for s, h in srcs.items() if h}
    if "SDR" in srcs:
        if sdr_offset is None:
            del srcs["SDR"]
        else:
            srcs["SDR"] = [(t, v - sdr_offset) for t, v in srcs["SDR"]]
    if not srcs:
        return None
    sm = {s: _smooth(h, now) for s, h in srcs.items()}

    def mean(names):
        return sum(sm[s][0] * sm[s][1] for s in names) / sum(sm[s][1] for s in names)
    use, left = list(sm), ""
    modems = [s for s in sm if s != "SDR"]
    if "SDR" in sm and modems and abs(sm["SDR"][0] - mean(modems)) > SDR_MAX_DIFF:
        use = modems
        left = "SDR left out: %+.0f dB from the modems - run the power test again" % (sm["SDR"][0] - mean(modems))
    trend, rate = _trend([srcs[s] for s in use])
    return {"dbm": round(mean(use)), "trend": trend, "db_min": rate, "left_out": left,
            "parts": {s: round(sm[s][0], 1) for s in sorted(sm)}}
