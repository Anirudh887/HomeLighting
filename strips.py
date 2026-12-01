"""Loads strips from devices.json (written by `python -m tinytuya wizard`)."""
import json
from pathlib import Path

import tinytuya

ROOT = Path(__file__).parent
DEVICES_FILE = ROOT / "devices.json"


def load_devices():
    if not DEVICES_FILE.exists():
        raise SystemExit(
            "devices.json not found. Run:  .venv\\Scripts\\python.exe -m tinytuya wizard"
        )
    return json.loads(DEVICES_FILE.read_text(encoding="utf-8"))


def find_devices(selectors):
    """Match each selector against device name or id (case-insensitive)."""
    devices = load_devices()
    picked = []
    for sel in selectors:
        match = [d for d in devices if sel.lower() in (d["name"].lower(), d["id"].lower())]
        if not match:
            names = ", ".join(f'"{d["name"]}"' for d in devices)
            raise SystemExit(f'No device named "{sel}". Available: {names}')
        picked.append(match[0])
    return picked


def connect(dev):
    """Open a persistent local connection to one strip."""
    ip = dev.get("ip") or "Auto"  # "Auto" makes tinytuya scan the LAN for it
    bulb = tinytuya.BulbDevice(
        dev["id"], address=ip, local_key=dev["key"], version=float(dev.get("version") or 3.3)
    )
    bulb.set_socketPersistent(True)
    bulb.set_socketTimeout(2)
    return bulb
