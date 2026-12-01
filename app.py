"""Web control panel for the strips, reachable from devices on the local network.

Usage:  .venv\\Scripts\\python.exe app.py     then open the printed address.
"""
import ipaddress
import json
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sync
from strips import ROOT, connect, find_devices, load_devices

PORT = 8765
CONFIG = ROOT / "config.json"
PAGE = ROOT / "web" / "index.html"


def clamp(value, low, high, kind=float):
    return max(low, min(high, kind(value)))


class Controller:
    """Holds the current mode and settings. The HTTP threads change them; the
    main thread runs the sync and restarts it whenever something changes."""

    def __init__(self):
        self.cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        self.mode = "off"
        self.error = None
        self.guard = threading.Lock()
        self.changed = threading.Event()
        self.idle = threading.Event()
        self.idle.set()

    def state(self):
        import mss

        with mss.MSS() as sct:
            monitors = len(sct.monitors) - 1
        with self.guard:
            return {
                "mode": self.mode,
                "error": self.error,
                "config": self.cfg,
                "strips": [d["name"] for d in load_devices()],
                "monitors": monitors,
            }

    def apply(self, patch):
        """Merge validated settings from the page, save them, restart the sync."""
        known = {d["name"] for d in load_devices()}
        with self.guard:
            c, m = self.cfg, self.cfg["music"]
            if "strips" in patch:
                c["strips"] = [s for s in patch["strips"] if s in known]
            if "fps" in patch:
                c["fps"] = clamp(patch["fps"], 1, 15, int)
            if "monitor" in patch:
                c["monitor"] = clamp(patch["monitor"], 1, 8, int)
            if "smoothing" in patch:
                c["smoothing"] = clamp(patch["smoothing"], 0, 0.95)
            if "saturation_boost" in patch:
                c["saturation_boost"] = clamp(patch["saturation_boost"], 0.5, 3)
            pm = patch.get("music", {})
            if "colour" in pm:
                colour = pm["colour"]
                if colour in (None, "current") or re.fullmatch(r"#[0-9a-fA-F]{6}", str(colour)):
                    m["colour"] = colour
            if "min_brightness" in pm:
                m["min_brightness"] = clamp(pm["min_brightness"], 0, 1)
            if "decay" in pm:
                m["decay"] = clamp(pm["decay"], 0, 0.95)
            if patch.get("mode") in ("off", "screen", "music"):
                self.mode = patch["mode"]
            self.error = None
            CONFIG.write_text(json.dumps(c, indent=2) + "\n", encoding="utf-8")
        self.changed.set()

    def power(self, on):
        """Stop syncing, then switch the selected strips on or off."""
        self.apply({"mode": "off"})
        self.idle.wait(6)
        for dev in find_devices(self.cfg["strips"]):
            bulb = connect(dev)
            bulb.turn_on() if on else bulb.turn_off()
            bulb.close()

    def run_forever(self):
        while True:
            if not self.changed.wait(0.5):  # short waits keep Ctrl+C responsive
                continue
            self.changed.clear()
            with self.guard:
                mode, cfg = self.mode, json.loads(json.dumps(self.cfg))
            if mode == "off":
                continue
            self.idle.clear()
            try:
                if not cfg["strips"]:
                    raise ValueError("Select at least one strip.")
                sync.run(cfg, mode, self.changed.is_set)
            except (Exception, SystemExit) as e:
                with self.guard:
                    self.error, self.mode = str(e), "off"
            finally:
                self.idle.set()


controller = Controller()


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def local_only(self):
        """Refuse anything that is not on this machine or the home network."""
        ip = ipaddress.ip_address(self.client_address[0])
        if ip.is_loopback or ip.is_private:
            return True
        self.reply(403, {"error": "Local network only."})
        return False

    def do_GET(self):
        if not self.local_only():
            return
        if self.path == "/":
            self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/state":
            self.reply(200, controller.state())
        else:
            self.reply(404, {"error": "Not found."})

    def do_POST(self):
        if not self.local_only():
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            if self.path == "/api/state":
                controller.apply(body)
            elif self.path == "/api/power":
                controller.power(bool(body.get("on")))
            else:
                return self.reply(404, {"error": "Not found."})
            self.reply(200, controller.state())
        except (Exception, SystemExit) as e:
            self.reply(400, {"error": str(e)})

    def log_message(self, *args):
        pass


def lan_address():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))  # picks the LAN interface; sends nothing
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def main():
    lock = sync.acquire_lock()  # held until the process exits
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Home Lighting is running.\n  This PC:        http://localhost:{PORT}"
          f"\n  Phone / others: http://{lan_address()}:{PORT}\nCtrl+C to stop.")
    try:
        controller.run_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
