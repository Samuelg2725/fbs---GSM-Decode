"""The dashboard's data and buttons, one file per page section (served under /api/v2/...):

  routes.py    live / part / post - what the page calls        base.py     field folder, JSON files, settings
  modems.py    modem slots and roles                           pi.py       the modem box (Pi)
  cells.py     the one table of every cell heard               channels.py channel -> MHz and band
  lists.py     decode watch list, target list (files)          decode.py   the decode service
  targets.py   targets and the one-line cell form              auto.py     auto-DF, watchdog, background loop
  array.py     the 3-blade array page                          hardware.py modems and blades plugged in
  jobs.py      rules for starting jobs (blade free, defaults)  system.py   htop-style System page
  files.py     Files page                                      wifi.py     Wi-Fi page
  rigcheck.py  Rig check page: every part green / amber / red  heal.py     self-healing fixes
  gps.py       GPS + heading (gps/reader.py), true bearings, locate

`import dashboard.api as W` then W.live(...), W.post(...): each name is loaded from its file on first use."""
import importlib

_WHERE = {
    "ARRAY": "dashboard.api.array", "ARRAY_JOBS": "dashboard.api.array", "_pid_alive": "dashboard.api.array",
    "array_action": "dashboard.api.array", "array_cmd": "dashboard.api.array",
    "array_conflict": "dashboard.api.array", "array_roles": "dashboard.api.array",
    "array_state": "dashboard.api.array", "array_tick": "dashboard.api.array",
    "WATCH": "dashboard.api.auto", "WATCHED": "dashboard.api.auto", "_track_wanted": "dashboard.api.auto",
    "auto_tick": "dashboard.api.auto", "start_auto_thread": "dashboard.api.auto",
    "plan_tick": "dashboard.api.auto", "plan_state": "dashboard.api.auto", "PLAN": "dashboard.api.auto",
    "watchdog_tick": "dashboard.api.auto",
    "AUTO": "dashboard.api.base", "DEFAULTS": "dashboard.api.base", "TSEEN": "dashboard.api.base",
    "HITS": "dashboard.api.base", "HIT_GAP_S": "dashboard.api.base",
    "_ANSI": "dashboard.api.base", "_CELL_CACHE": "dashboard.api.base", "_LOCK": "dashboard.api.base",
    "_auto_note": "dashboard.api.base", "_merge": "dashboard.api.base", "_read_json": "dashboard.api.base",
    "_write_json": "dashboard.api.base", "field": "dashboard.api.base", "fpath": "dashboard.api.base",
    "save_settings": "dashboard.api.base", "settings": "dashboard.api.base",
    "_quectel_lte": "dashboard.api.cells", "_seen_epoch": "dashboard.api.cells", "cells_rows": "dashboard.api.cells",
    "df_cell_key": "dashboard.api.cells",
    "UMTS_DL": "dashboard.api.channels", "_ident_text": "dashboard.api.channels", "_mhz": "dashboard.api.channels",
    "umts_band": "dashboard.api.channels",
    "_parse_cell": "dashboard.api.decode", "decode_action": "dashboard.api.decode",
    "decode_cmd": "dashboard.api.decode", "decode_log": "dashboard.api.decode",
    "decode_state": "dashboard.api.decode",
    "FILE_KINDS": "dashboard.api.files", "_list": "dashboard.api.files", "delete_file": "dashboard.api.files",
    "file_path": "dashboard.api.files", "files_state": "dashboard.api.files", "log_lines": "dashboard.api.files",
    "CALYX_VENDOR": "dashboard.api.hardware", "QUECTEL_VENDOR": "dashboard.api.hardware",
    "_usb_devices": "dashboard.api.hardware", "blade_for": "dashboard.api.hardware",
    "blades": "dashboard.api.hardware", "calyx_devices": "dashboard.api.hardware",
    "quectel_devices": "dashboard.api.hardware", "uses_blade": "dashboard.api.hardware",
    "limes": "dashboard.api.hardware", "radio_for": "dashboard.api.hardware", "radio_label": "dashboard.api.hardware",
    "blade_conflict": "dashboard.api.jobs", "df_gain_args": "dashboard.api.jobs", "extra_jobs": "dashboard.api.jobs",
    "region_default": "dashboard.api.jobs", "spec_extra": "dashboard.api.jobs",
    "_wkey": "dashboard.api.lists", "decode_status": "dashboard.api.lists", "match_targets": "dashboard.api.lists",
    "read_targets": "dashboard.api.lists", "read_watch": "dashboard.api.lists",
    "CALYX_ROLES": "dashboard.api.modems", "QUECTEL_ROLES": "dashboard.api.modems", "SLOTS": "dashboard.api.modems",
    "_remote_modems": "dashboard.api.modems", "modems_state": "dashboard.api.modems",
    "slot_cmd": "dashboard.api.modems", "slot_device": "dashboard.api.modems",
    "PI_ADDR": "dashboard.api.pi", "PI_FILES": "dashboard.api.pi", "PI_NAMES": "dashboard.api.pi",
    "REMOTE": "dashboard.api.pi", "_pi": "dashboard.api.pi", "_pi_find": "dashboard.api.pi",
    "pi_on": "dashboard.api.pi", "pi_state": "dashboard.api.pi", "pi_sync_once": "dashboard.api.pi",
    "live": "dashboard.api.routes", "part": "dashboard.api.routes", "post": "dashboard.api.routes",
    "MON": "dashboard.api.system", "_downsample": "dashboard.api.system", "jobs_with_tree": "dashboard.api.system",
    "system_action": "dashboard.api.system", "system_state": "dashboard.api.system",
    "_ID": "dashboard.api.targets", "_SPEC_KEYS": "dashboard.api.targets", "_TECH_WORDS": "dashboard.api.targets",
    "_norm_target": "dashboard.api.targets", "_spec_expect": "dashboard.api.targets",
    "df_cell": "dashboard.api.targets", "parse_specs": "dashboard.api.targets",
    "resolve_spec": "dashboard.api.targets", "spec_action": "dashboard.api.targets",
    "target_now": "dashboard.api.targets", "targets_action": "dashboard.api.targets",
    "targets_state": "dashboard.api.targets",
    "check": "dashboard.api.rigcheck", "summary": "dashboard.api.rigcheck",
    "probe_blades": "dashboard.api.rigcheck",
    "HEAL": "dashboard.api.heal", "heal_tick": "dashboard.api.heal", "heal_state": "dashboard.api.heal",
    "usb_replug": "dashboard.api.heal",
    "wifi_aps": "dashboard.api.wifi", "wifi_state": "dashboard.api.wifi"
}


def __getattr__(name):
    if name in _WHERE:
        value = getattr(importlib.import_module(_WHERE[name]), name)
        globals()[name] = value
        return value
    raise AttributeError("module 'dashboard.api' has no attribute %r" % name)


def __dir__():
    return sorted(set(globals()) | set(_WHERE))
