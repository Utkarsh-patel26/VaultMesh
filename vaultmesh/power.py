"""Best-effort synchronous probes. Call off the engine loop."""

import ctypes
import re
import subprocess
import sys
from pathlib import Path


def _run(*args):
    return subprocess.check_output(args, text=True, timeout=4, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).strip()


def _battery(platform, root):
    if platform == "win32":
        status = (ctypes.c_ubyte * 12)()
        if ctypes.windll.kernel32.GetSystemPowerStatus(status):
            return {0: True, 1: False}.get(status[0]), status[2]
    elif platform == "darwin":
        text = _run("pmset", "-g", "batt")
        match = re.search(r"(\d+)%", text)
        return (True if "Battery Power" in text else False if "AC Power" in text else None,
                int(match[1]) if match else None)
    elif platform.startswith("linux"):
        for p in root.glob("*"):
            if (p / "type").read_text().strip() == "Battery":
                state = (p / "status").read_text().strip()
                capacity = p / "capacity"
                return ({"Discharging": True, "Charging": False, "Full": False}.get(state),
                        int(capacity.read_text()) if capacity.exists() else None)
    return None, None


def _metered(platform):
    if platform == "win32":
        result = _run("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                      "[Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,"
                      "ContentType=WindowsRuntime]::GetInternetConnectionProfile().GetConnectionCost().NetworkCostType")
        return {"Fixed": True, "Variable": True, "Unrestricted": False}.get(result)
    if platform == "darwin":
        script = """import Network
import Dispatch
let monitor = NWPathMonitor()
let done = DispatchSemaphore(value: 0)
monitor.pathUpdateHandler = { path in
    if path.status == .satisfied { print(path.isExpensive || path.isConstrained) }
    done.signal()
}
monitor.start(queue: DispatchQueue.global())
_ = done.wait(timeout: .now() + 1)
"""
        return {"true": True, "false": False}.get(_run("swift", "-e", script))
    if platform.startswith("linux"):
        value = _run("busctl", "--system", "get-property", "org.freedesktop.NetworkManager",
                     "/org/freedesktop/NetworkManager", "org.freedesktop.NetworkManager", "Metered")
        return {"u 1": True, "u 2": False, "u 3": True, "u 4": False}.get(value)
    return None


def status(platform=None, root=Path("/sys/class/power_supply")):
    platform = platform or sys.platform
    result = dict(on_battery=None, level=None, metered=None)
    try:
        active, level = _battery(platform, root)
        result["on_battery"] = active
        if level is not None and 0 <= level <= 100:
            result["level"] = level
    except Exception:
        pass
    try:
        result["metered"] = _metered(platform)
    except Exception:
        pass
    return result
