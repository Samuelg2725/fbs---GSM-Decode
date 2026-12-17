"""Front door to modems/: the Calyx (AT^NETSCAN) and Quectel (AT+QSCAN) cell scans.

    import modems.api as M

    fd = M.open_port("/dev/ttyUSB2")                        -> raw serial port to the modem's AT interface
    lines = M.calyx_netscan(fd, rat=2, band=0, timeout=120) -> the modem's answer lines
    cells = M.calyx_parse(lines)                            -> [{rat, freq, pci / bsic, tac / lac, cell_id, ...}]
    cells = M.quectel_parse(at_qscan_reply_text)            -> 4G / 5G cells from a Quectel
    plan = M.build_plan(targets)                            -> what each modem should scan for these targets

The full programs (port finding, USB recovery, saving, the dashboard's results) are modems/calyx_scan.py and
modems/quectel_scan.py. Needs only Python 3."""
from modems.calyx_scan import parse as calyx_parse, scan as calyx_netscan   # noqa: F401
from modems.probe import command, open_port              # noqa: F401
from modems.plan import build as build_plan               # noqa: F401
from modems.quectel_scan import parse as quectel_parse   # noqa: F401

__all__ = [
    "build_plan", "calyx_netscan", "calyx_parse", "command", "open_port", "quectel_parse",
]
