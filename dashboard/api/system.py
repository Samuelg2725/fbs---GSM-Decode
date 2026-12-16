"""The System page: htop-style CPU, memory, temperatures, processes."""
import shutil

import dashboard.sysmon as sysmon
from dashboard.api.base import field
from dashboard.api.hardware import blades, uses_blade
from dashboard.stats import blade_temp


MON = sysmon.SysMon(2.0)



# ----------------------------------------------------------------------------------------------------- system
def _downsample(h, n=300):
    if len(h) <= n:
        return h
    step = len(h) / float(n)
    return [h[int(i * step)] for i in range(n)]



def jobs_with_tree(sup):
    jobs = sup.status()
    for name, j in jobs.items():
        if j.get("running") and j.get("pid"):
            t = MON.tree_cpu(j["pid"])
            if t:
                j["cpu_tree"] = t["cpu"]
                j["mem_mb"] = t["mem_mb"]
                j["nproc"] = t["n"]
                j["procs"] = t["procs"]
    return jobs



def system_state(sup, sort="cpu"):
    snap = MON.snapshot()
    try:
        du = shutil.disk_usage(field())
        disk = {"free_gb": round(du.free / 1e9, 1), "total_gb": round(du.total / 1e9, 1),
                "pct": round(100.0 * du.used / du.total)}
    except OSError:
        disk = None
    jobs = jobs_with_tree(sup)
    blade_busy = any(j.get("running") and uses_blade(k) for k, j in jobs.items())
    return {"snap": snap, "history": _downsample(MON.history()), "top": MON.top(80, sort), "jobs": jobs,
            "disk": disk, "blade_temp": blade_temp(probe=not blade_busy),
            "blades": blades(), "sample_s": MON.sample_s}



def system_action(b):
    if "boost" in b:
        return sysmon.set_boost(bool(b["boost"]))
    if "fan_full" in b:
        return sysmon.set_fans_full(bool(b["fan_full"]))
    if b.get("profile"):
        return sysmon.set_platform_profile(b["profile"])
    return "nothing to do"
