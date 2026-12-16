"""Follow the dashboard's DF target file and run the right loop for it."""
import time

import core.common as C
from df.consts import STOP, SWITCH
from df.run.lte import run_cell_gated


def watch_targets(args):
    """Follow the modem's handover file: wait for a target, direction-find it, and switch automatically whenever
    the modem's pick changes (modems/calyx_scan.py --pick writes the file). This is the modem -> SDR -> DF chain: the
    modem finds and picks a cell, the DF blade points at it, and when the modem picks a different cell the DF
    blade re-targets without being restarted."""
    import core.df_target as df_target
    path = args.watch_target
    cur = None
    try:
        while True:
            try:
                fp, _allf = df_target.read_target(path)
            except (OSError, ValueError):
                fp = None
            if not fp or fp.get("earfcn") is None or fp.get("pci") is None:
                C.status("  waiting for a handover target in %s ... (run modems/calyx_scan.py --pick)" % path)
                time.sleep(args.poll)
                continue
            key = (fp["earfcn"], fp["pci"])
            if key != cur:
                cur = key
                C.clear_status()
                C.info("handover: pointing at %s%s" % (df_target.label(fp),
                       ("  CFO %+.0f Hz" % fp["cfo_hz"]) if fp.get("cfo_hz") is not None else ""))
            args.earfcn, args.pci, args._fp = fp["earfcn"], fp["pci"], fp
            args._watch, args._watch_key, args._watch_poll = path, key, args.poll
            rc = run_cell_gated(args)
            if rc == SWITCH:
                continue                                 # the pick changed - loop and re-target
            if rc == STOP:
                return 0                                 # Ctrl-C
            return rc
    except KeyboardInterrupt:
        C.clear_status()
        print("")
        return 0
