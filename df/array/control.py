"""4-antenna array: cable steps - Enter in a terminal, or the dashboard's buttons."""
import json
import os
import sys
import time

import core.common as C


def state_path():
    return os.path.join(C.field_dir(), "array_state.json")



def go_path():
    return os.path.join(C.field_dir(), "array_go.json")



def set_state(**kw):
    """What the array tool is doing now, for the dashboard's Array page (merged into ~/field/array_state.json)."""
    try:
        with open(state_path()) as f:
            st = json.load(f) or {}
    except (OSError, ValueError):
        st = {}
    if kw.pop("fresh", False):
        st = {}
    st.update(kw)
    st["pid"], st["t"] = os.getpid(), time.time()
    try:
        os.makedirs(C.field_dir(), exist_ok=True)
        tmp = state_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, default=float)
        os.replace(tmp, state_path())
    except OSError:
        pass



def take_go(step=None):
    """The dashboard's answer for `step` (or any step when None) -> answer text, or None if there is none yet."""
    try:
        with open(go_path()) as f:
            g = json.load(f) or {}
    except (OSError, ValueError):
        return None
    if step is not None and g.get("step") != step:
        return None
    try:
        os.remove(go_path())
    except OSError:
        pass
    return str(g.get("answer") or "ok")



def ask(args, text, step="go", choices=None, needs_a=False, **extra):
    """A cable step: wait for Enter (terminal) or the dashboard's button (--control). -> the answer ("ok" or one of
    choices)."""
    print()
    print(C.c(">>> " + text, "yellow"))
    if getattr(args, "control", False):
        try:
            os.remove(go_path())
        except OSError:
            pass
        set_state(step=step, text=text, choices=choices or ["ok"], needs_a=needs_a, **extra)
        print("    waiting for the dashboard (Array page)")
        while True:
            a = take_go(step)
            if a is not None:
                set_state(step=step + ":answered", text="", choices=[])
                return a
            time.sleep(0.25)
    if args.yes or args.sim:
        print("    (carrying on)")
        return (choices or ["ok"])[-1] if choices else "ok"
    if not sys.stdin.isatty():
        raise SystemExit("this step needs you at the keyboard (or give --yes)")
    if choices:
        while True:
            a = input("    %s: " % " / ".join(choices)).strip().lower()
            for c in choices:
                if a and c.startswith(a):
                    return c
    input("    press Enter when done ")
    return "ok"
