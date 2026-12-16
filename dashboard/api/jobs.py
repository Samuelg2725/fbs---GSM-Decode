"""Rules for starting jobs: the blade must be free, region defaults, extra jobs, DF gain."""
import core.common as C
import core.gain_learn as G
import dashboard.terminal as DB
from dashboard.api.array import ARRAY_JOBS, array_cmd, array_conflict
from dashboard.api.base import settings
from dashboard.api.cells import cells_rows
from dashboard.api.decode import decode_cmd
from dashboard.api.hardware import limes, radio_for, uses_blade
from dashboard.api.modems import SLOTS, slot_cmd


def blade_conflict(sup, name):
    """Another running tool holding the blade this one would open -> its name, else None."""
    arr = array_conflict(sup, name)
    if arr or name in ARRAY_JOBS:
        return arr
    if not uses_blade(name):
        return None
    mine = radio_for(name)
    n_dev = {"blade": len(C.list_blades()), "lime": len(limes())}
    for other in list(sup.procs):
        if other == name or not sup.running(other) or not uses_blade(other):
            continue
        theirs = radio_for(other)
        if mine[0] != theirs[0]:
            continue                                     # one on a BladeRF, the other on a LimeSDR
        if mine == theirs or n_dev[mine[0]] <= 1:
            return other
    return None



def region_default(sup, name, dflt):
    """-> (default flags, error) for a scan tool started with an empty box. In the UK: the tool's own default.
    Elsewhere: 4G scans the EARFCNs the modems hear, 5G the bands they hear (else every band), 2G both bands,
    3G the UARFCNs the modems hear (else bands I II IV V VIII)."""
    if settings()["region"].get("uk", True):
        return dflt, None
    if name == "lte":
        ch = sorted({r["chan"] for r in cells_rows(sup, light=True) if r["tech"] == "LTE"})
        if not ch:
            return None, ("outside the UK the 4G scan needs channels: type EARFCNs in its box, or run a 4G modem "
                          "first so it can use what the modem hears")
        return ["--earfcn"] + [str(c) for c in ch], None
    if name == "nr":
        bands = set()
        for r in cells_rows(sup, light=True):
            b = str(r.get("band") or "").split()[-1:] if r["tech"] == "NR" else []
            if b and b[0] not in ("?", ""):
                bands.add(b[0] if b[0].startswith("n") else "n" + b[0])
        try:
            import nr.decode as N
            known = set(N.BANDS)
        except Exception:                                    # noqa: BLE001
            known = set()
        bands = sorted(b for b in bands if b in known) or sorted(known)
        return (["--bands"] + bands) if bands else None, None
    if name == "gsm":
        return ["--band", "all"], None
    if name == "umts":
        ch = sorted({r["chan"] for r in cells_rows(sup, light=True) if r["tech"] == "UMTS"})
        return (["--uarfcn"] + [str(c) for c in ch]) if ch else ["--bands", "I", "II", "IV", "V", "VIII"], None
    return dflt, None



def extra_jobs():
    return ["m_" + s for s in SLOTS] + ["decode"] + list(ARRAY_JOBS)



def spec_extra(sup, name):
    """Commands for the jobs this module adds; (None, None) for anything else."""
    if name.startswith("m_") and name[2:] in SLOTS:
        return slot_cmd(name[2:])
    if name == "decode":
        return decode_cmd()
    if name in ARRAY_JOBS:
        return array_cmd(name)
    return None, None



def df_gain_args(sup, cmd):
    """A learned starting gain for DF (this cell's last good gain, or the modem power through the band model)."""
    if "--gain" in cmd or not settings()["df"].get("use_learned_gain", True):
        return []
    tech = chan = cid = None
    try:
        if sup.df_mode == "freq" and sup.freq_target:
            f = sup.freq_target
            tech, chan, cid = f["tech"], int(f["chan"]), f.get("id")
        elif sup.df_mode in ("auto", "manual"):
            t = DB.read_target(sup.df_target_path()) or {}
            if t.get("earfcn") is not None:
                tech, chan, cid = "LTE", int(t["earfcn"]), t.get("pci")
    except (TypeError, ValueError):
        return []
    if tech is None:
        return []
    dbm = None
    for c in cells_rows(sup, light=True):
        if c["tech"] == tech and c["chan"] == chan and (cid is None or c["id"] == cid):
            dbm = c.get("rsrp")
            break
    g, how = G.suggest(tech, chan, cid, dbm)
    if g is None:
        return []
    sup.df_gain_note = "%g dB (%s)" % (g, how)
    return ["--gain", "%g" % g]
