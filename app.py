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
from strips import ROOT, load_config, save_config

PORT = 8765
PAGE = ROOT / "web" / "index.html"
ICON = ROOT / "web" / "icon.svg"
HEX = re.compile(r"#[0-9a-fA-F]{6}")


def clamp(value, low, high, kind=float):
    return max(low, min(high, kind(value)))


class Controller:
    """Holds the settings. The HTTP threads change them; the engine on the main
    thread reads them on every update, so changes take effect at once."""

    def __init__(self):
        self.cfg = load_config()
        self.engine = sync.Engine()
        self.guard = threading.Lock()
        self.error = None

    def snapshot(self):
        with self.guard:
            return json.loads(json.dumps(self.cfg))

    def state(self):
        import mss

        with mss.MSS() as sct:
            monitors = len(sct.monitors) - 1
        cfg = self.snapshot()
        statuses = self.engine.statuses()
        return {
            "error": self.error,
            "config": cfg,
            "monitors": monitors,
            "strips": [
                {"name": name, "status": statuses.get(name, "idle"), **sync.strip_settings(cfg, name)}
                for name in self.engine.devices
            ],
        }

    def apply(self, patch):
        """Merge validated settings from the page and save them."""
        with self.guard:
            c, m = self.cfg, self.cfg["music"]
            if "fps" in patch:
                c["fps"] = clamp(patch["fps"], 1, 15, int)
            if "monitor" in patch:
                c["monitor"] = clamp(patch["monitor"], 1, 8, int)
            if "smoothing" in patch:
                c["smoothing"] = clamp(patch["smoothing"], 0, 0.95)
            if "saturation_boost" in patch:
                c["saturation_boost"] = clamp(patch["saturation_boost"], 0.5, 3)
            if patch.get("screen_look") in ("natural", "horror"):
                c["screen_look"] = patch["screen_look"]
            if "ignore_black_bars" in patch:
                c["ignore_black_bars"] = bool(patch["ignore_black_bars"])
            pm = patch.get("music", {})
            if "colour" in pm and (pm["colour"] in (None, "strip") or HEX.fullmatch(str(pm["colour"]))):
                m["colour"] = pm["colour"]
            if "min_brightness" in pm:
                m["min_brightness"] = clamp(pm["min_brightness"], 0, 1)
            if "decay" in pm:
                m["decay"] = clamp(pm["decay"], 0, 0.95)
            for name, ps in patch.get("strips", {}).items():
                if name not in self.engine.devices:
                    continue
                s = c.setdefault("strips", {}).setdefault(name, dict(sync.STRIP_DEFAULTS))
                if ps.get("mode") in sync.MODES:
                    s["mode"] = ps["mode"]
                if "colour" in ps and HEX.fullmatch(str(ps["colour"])):
                    s["colour"] = ps["colour"]
                if "brightness" in ps:
                    s["brightness"] = clamp(ps["brightness"], 0.01, 1)
                if ps.get("edge") in sync.EDGES:
                    s["edge"] = ps["edge"]
            self.error = None
            save_config(c)

    def run_forever(self):
        while True:
            try:
                self.engine.run(self.snapshot)
                return  # Ctrl+C
            except Exception as e:  # e.g. no audio device; show it and keep serving
                self.error = str(e)
                self.apply({"strips": {n: {"mode": "off"} for n in self.engine.devices}})
                self.error = f"Stopped: {e}"
                self.engine = sync.Engine()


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
        path = self.path.split("?")[0]  # the page reads ?theme= itself
        if path == "/":
            self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif path == "/icon.svg":
            self.reply(200, ICON.read_bytes(), "image/svg+xml")
        elif path == "/api/state":
            self.reply(200, controller.state())
        else:
            self.reply(404, {"error": "Not found."})

    def do_POST(self):
        if not self.local_only():
            return
        try:
            if self.path != "/api/state":
                return self.reply(404, {"error": "Not found."})
            controller.apply(json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}"))
            self.reply(200, controller.state())
        except Exception as e:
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
    controller.run_forever()


if __name__ == "__main__":
    main()
