"""Engine that drives each Tuya strip in its own mode: off, a solid colour,
following the screen, reacting to the PC's audio, or flickering like a fire.

Normally started through app.py (the web panel). From the command line:
  .venv\\Scripts\\python.exe sync.py                              run the saved settings
  .venv\\Scripts\\python.exe sync.py --mode music --strips "Work table"
Ctrl+C to stop. --seconds N stops by itself (for testing).

Settings: config.json holds the defaults (in git); the panel saves what you
change to settings.json (git-ignored), which is laid over the defaults.
  fps               colour updates per second
  monitor           screen mode: 1 = primary display, 2 = second, ...
  smoothing         screen mode: 0 = jump to each new colour, 0.9 = very slow fade
  min_change        screen mode: skip updates smaller than this (0-255)
  saturation_boost  screen mode: >1 makes colours more vivid than the raw average
  screen_look       screen mode: "natural" = the scene's own colours; "horror" = keep
                    everything between deep red and orange, shifting with the scene
  ignore_black_bars screen mode: leave letterbox / pillarbox bars out of the colour
  music_mode        use the strip's fast "music" channel when it has one
  music.colour          "strip" = each strip's own colour; null = changing colours;
                        "#rrggbb" = that colour on every strip
  music.min_brightness  brightness between beats (0-1)
  music.decay           how slowly a beat fades (0 = instantly, 0.95 = long glow)
  music.beat_hue_step   changing colours: how far the colour jumps on each beat
  music.hue_drift       changing colours: how fast the colour wanders between beats
  strips.<name>.mode        "off", "solid", "screen", "music" or "fire" (a made-up
                            fireplace flicker; needs no screen or sound)
  strips.<name>.colour      "#rrggbb" used by solid mode (and music with "strip")
  strips.<name>.brightness  0-1, scales every mode
  strips.<name>.edge        screen mode: "all", "top", "bottom", "left" or "right" -
                            the part of the picture this strip sits next to
"""
import argparse
import colorsys
import random
import socket
import threading
import time
import warnings

import numpy as np
import tinytuya

from strips import connect, load_config, load_devices

MODES = ("off", "solid", "screen", "music", "fire")
STRIP_DEFAULTS = {"mode": "off", "colour": "#ffb347", "brightness": 1.0, "edge": "all"}
EDGES = ("all", "top", "bottom", "left", "right")
FADE = tinytuya.BulbDevice.MUSIC_TRANSITION_FADE  # screen colours glide
JUMP = tinytuya.BulbDevice.MUSIC_TRANSITION_JUMP  # beats snap


def strip_settings(cfg, name):
    return {**STRIP_DEFAULTS, **cfg.get("strips", {}).get(name, {})}


def hex_to_hs(colour):
    r, g, b = (int(colour.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return colorsys.rgb_to_hsv(r, g, b)[:2]


def hsv_rgb(h, s, v):
    return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h, s, max(0.0, min(1.0, v))))


def check(result):
    """tinytuya reports failures as a dict instead of raising."""
    if isinstance(result, dict) and result.get("Error"):
        raise RuntimeError(result["Error"])
    return result


class StripWorker(threading.Thread):
    """Owns the connection to one strip and carries out the latest command for
    it. Newer commands replace unsent ones, so a slow strip never delays the
    others. Commands:
      ("stream", rgb, transition, min_change)  one colour of a live stream
      ("solid", rgb)                           set a steady colour
      ("off",)                                 switch the strip off
    """

    def __init__(self, dev, use_music):
        super().__init__(daemon=True)
        self.name = dev["name"]
        self.dev = dev
        self.use_music = use_music
        self.status = "idle"
        self.pending = None
        self.guard = threading.Lock()
        self.wake = threading.Event()
        self.running = True

    def submit(self, command):
        with self.guard:
            self.pending = command
        self.wake.set()

    def run(self):
        bulb = None
        streaming = False  # strip is on its music channel, connection kept open
        music = False
        last = None
        retries = 0
        while self.running:
            self.wake.wait()
            self.wake.clear()
            with self.guard:  # so a command arriving right now is not dropped
                command, self.pending = self.pending, None
            if command is None:
                continue
            try:
                bulb = bulb or connect(self.dev)
                if command[0] == "stream":
                    _, rgb, transition, min_change = command
                    if not streaming:
                        music = self.use_music and bulb.bulb_has_capability("music")
                        check(bulb.turn_on())
                        check(bulb.set_mode("music" if music else "colour"))
                        streaming, last = True, None
                    if last is None or max(abs(a - b) for a, b in zip(rgb, last)) >= min_change:
                        if music:
                            check(bulb.set_music_colour(transition, *rgb, nowait=True))
                        else:
                            check(bulb.set_colour(*rgb, nowait=True))
                        last = rgb
                else:
                    if streaming:
                        bulb = self.fresh(bulb)
                    if command[0] == "solid":
                        check(bulb.set_colour(*command[1]))  # also switches on, colour mode
                    else:
                        if streaming:
                            check(bulb.set_mode("colour"))
                        check(bulb.turn_off())
                    bulb.close()
                    bulb, streaming = None, False
                self.status = "ok"
                retries = 0
            except Exception as e:
                self.status = f"not reachable ({e})"
                bulb, streaming = None, False
                time.sleep(2)
                # A one-off command must not be lost; a stream sends another anyway.
                if command[0] != "stream" and self.pending is None and retries < 3:
                    retries += 1
                    self.submit(command)
        if bulb is not None:
            if streaming:
                bulb = self.fresh(bulb)
                bulb.set_mode("colour")
            bulb.close()

    def fresh(self, bulb):
        """After a burst of unacknowledged stream colours the strip ignores
        ordinary commands on that connection, so open a new one for them."""
        bulb.close()
        return connect(self.dev)

    def stop(self):
        self.running = False
        self.wake.set()
        self.join(timeout=3)


class ScreenSource:
    """Average colour of the picture, or of the band along one of its edges."""

    def __init__(self):
        import mss

        self.sct = mss.MSS()
        self.smoothed = {}

    def read(self, cfg, edges):
        """Return {edge: (r, g, b) floats 0-255} for the requested edges."""
        monitor = self.sct.monitors[min(cfg["monitor"], len(self.sct.monitors) - 1)]
        shot = self.sct.grab(monitor)
        frame = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        frame = frame[::8, ::8, 2::-1].astype(np.float32)  # subsample, BGRA -> RGB
        if cfg.get("ignore_black_bars", True):
            frame = self.crop_bars(frame)
        h, w = frame.shape[:2]
        band_h, band_w = max(1, h // 4), max(1, w // 4)
        regions = {
            "all": frame,
            "top": frame[:band_h],
            "bottom": frame[h - band_h:],
            "left": frame[:, :band_w],
            "right": frame[:, w - band_w:],
        }
        out = {}
        a = cfg["smoothing"]
        for edge in edges:
            r, g, b = regions[edge].reshape(-1, 3).mean(axis=0) / 255
            hue, sat, val = colorsys.rgb_to_hsv(r, g, b)
            if cfg.get("screen_look") == "horror":
                hue, sat = self.horror(hue, sat)
            else:
                sat = min(1.0, sat * cfg["saturation_boost"])
            target = np.array(colorsys.hsv_to_rgb(hue, sat, val)) * 255
            previous = self.smoothed.get(edge)
            self.smoothed[edge] = target if previous is None else previous * a + target * (1 - a)
            out[edge] = self.smoothed[edge]
        return out

    @staticmethod
    def horror(hue, sat):
        """Squeeze any scene colour into deep red .. orange. Red stays red, yellow
        and green scenes come out orange, cold ones blood red; brightness still
        follows the scene."""
        degrees = hue * 360
        if degrees <= 60:        # red .. yellow  ->  red .. orange
            warmth = degrees / 60
        elif degrees <= 180:     # yellow .. cyan ->  orange fading back to red
            warmth = 1 - (degrees - 60) / 120
        else:                    # blue, purple, pink -> red
            warmth = 0.0
        warmth = 0.45 + (warmth - 0.45) * min(1.0, sat * 2)  # grey scenes sit mid-range
        return warmth * 35 / 360, 0.85 + 0.15 * sat

    @staticmethod
    def crop_bars(frame, dark=20):
        """Drop black bars at the top/bottom (letterbox) and sides (pillarbox)."""
        lit = frame.max(axis=2) > dark
        rows, cols = np.flatnonzero(lit.any(axis=1)), np.flatnonzero(lit.any(axis=0))
        if rows.size == 0:  # whole picture is black: nothing to crop to
            return frame
        return frame[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]

    def close(self):
        self.sct.close()


class MusicSource:
    """Listens to the PC's audio output. Each read() blocks for one update
    interval and returns (hue, brightness): brightness pulses with the bass,
    and the hue drifts slowly and jumps on each beat."""

    RATE = 48000

    def __init__(self, fps):
        import soundcard as sc

        warnings.filterwarnings("ignore", category=sc.SoundcardRuntimeWarning)
        self.fps = fps
        self.frames = self.RATE // fps
        self.window = np.hanning(self.frames)
        freqs = np.fft.rfftfreq(self.frames, 1 / self.RATE)
        self.bass_bins = (freqs >= 30) & (freqs <= 180)
        speaker = sc.default_speaker()
        print(f"Listening to: {speaker.name}")
        loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
        self.recorder = loopback.recorder(samplerate=self.RATE, channels=2)
        self.recorder.__enter__()
        self.peak = 1e-6     # recent loudest bass, so the effect adapts to the volume
        self.average = 0.0   # recent typical bass, to spot beats standing out from it
        self.glow = 0.0
        self.hue = 0.0
        self.was_beat = False

    def read(self, m):
        mono = self.recorder.record(numframes=self.frames).mean(axis=1)
        bass = float(np.abs(np.fft.rfft(mono * self.window))[self.bass_bins].mean())
        self.peak = max(self.peak * 0.999, bass)
        level = bass / self.peak if self.peak > 1e-4 else 0.0  # silence stays dark
        is_beat = level > 0.5 and bass > self.average * 1.5
        if is_beat and not self.was_beat:
            self.hue += m["beat_hue_step"]
        self.was_beat = is_beat
        self.average = self.average * 0.9 + bass * 0.1
        self.glow = max(level ** 2, self.glow * m["decay"])
        self.hue = (self.hue + m["hue_drift"]) % 1.0
        return self.hue, m["min_brightness"] + (1 - m["min_brightness"]) * self.glow

    def close(self):
        self.recorder.__exit__(None, None, None)


class Fire:
    """One strip's fireplace: a glow that wanders like a flame, crackles
    brighter now and then, and is redder when low and more golden when high.
    Made up as it goes, nothing is captured from the screen."""

    def __init__(self):
        self.flame = self.target = 0.6

    def step(self, dt):
        """Advance by dt seconds and return (hue, saturation, brightness)."""
        if random.random() < 3 * dt:       # the flame settles at a new height
            self.target = random.uniform(0.4, 0.85)
        if random.random() < 0.5 * dt:     # a log crackles
            self.flame = min(1.0, self.flame + random.uniform(0.2, 0.4))
        self.flame += (self.target - self.flame) * min(1.0, 5 * dt)
        glow = max(0.2, min(1.0, self.flame + random.uniform(-0.06, 0.06)))
        return (6 + 24 * glow) / 360, 1.0 - 0.12 * glow, glow


def acquire_lock():
    """Two copies driving the same strip fight each other and make it flicker,
    so only one process (sync.py or app.py) may run at a time."""
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 47812))
    except OSError:
        raise SystemExit("Home Lighting is already running (sync.py or app.py). Stop it first.")
    return lock


class Engine:
    """Runs every strip in its configured mode, picking up config changes as
    they happen. Must run on the main thread (audio capture needs it on Windows)."""

    def __init__(self, apply_on_start=False):
        self.devices = {d["name"]: d for d in load_devices()}
        self.workers = {}
        self.apply_on_start = apply_on_start
        self.updates = 0

    def statuses(self):
        return {name: w.status for name, w in list(self.workers.items())}

    def worker(self, name, cfg):
        if name not in self.workers:
            self.workers[name] = StripWorker(self.devices[name], cfg["music_mode"])
            self.workers[name].start()
        return self.workers[name]

    def run(self, get_cfg, should_stop=lambda: False):
        screen = music = None
        fires = {}     # one flame per strip in fire mode, so they flicker apart
        applied = {}   # last steady state sent to each strip that is not streaming
        first = True
        try:
            while not should_stop():
                tick = time.perf_counter()
                cfg = get_cfg()
                strips = {n: strip_settings(cfg, n) for n in self.devices}
                screen_edges = {s["edge"] for s in strips.values() if s["mode"] == "screen"}
                wants_music = any(s["mode"] == "music" for s in strips.values())
                wants_fire = any(s["mode"] == "fire" for s in strips.values())

                if music and (not wants_music or music.fps != cfg["fps"]):
                    music.close()
                    music = None
                if wants_music and not music:
                    music = MusicSource(cfg["fps"])
                if screen and not screen_edges:
                    screen.close()
                    screen = None
                if screen_edges and not screen:
                    screen = ScreenSource()

                beat = music.read(cfg["music"]) if music else None   # blocks one interval
                picture = screen.read(cfg, screen_edges) if screen else {}

                for name, s in strips.items():
                    level = max(0.01, float(s["brightness"]))
                    if s["mode"] == "screen":
                        rgb = tuple(int(c * level) for c in picture[s["edge"]])
                        self.worker(name, cfg).submit(("stream", rgb, FADE, cfg["min_change"]))
                    elif s["mode"] == "music":
                        hue, value = beat
                        style = cfg["music"].get("colour")
                        if style == "strip":
                            rgb = hsv_rgb(*hex_to_hs(s["colour"]), value * level)
                        elif style:
                            rgb = hsv_rgb(*hex_to_hs(style), value * level)
                        else:
                            rgb = hsv_rgb(hue, 1.0, value * level)
                        self.worker(name, cfg).submit(("stream", rgb, JUMP, 0))
                    elif s["mode"] == "fire":
                        hue, sat, value = fires.setdefault(name, Fire()).step(1 / cfg["fps"])
                        self.worker(name, cfg).submit(("stream", hsv_rgb(hue, sat, value * level), FADE, 0))
                    else:
                        state = (s["mode"], s["colour"], level)
                        if applied.get(name) != state:
                            applied[name] = state
                            # On start-up, leave idle strips as they are.
                            if not first or self.apply_on_start:
                                command = ("off",) if s["mode"] == "off" else \
                                    ("solid", hsv_rgb(*hex_to_hs(s["colour"]), level))
                                self.worker(name, cfg).submit(command)
                        continue
                    applied.pop(name, None)
                    self.updates += 1
                first = False

                if not music:  # the audio read paces the loop; otherwise sleep
                    interval = 1 / cfg["fps"] if screen or wants_fire else 0.2
                    time.sleep(max(0, interval - (time.perf_counter() - tick)))
        except KeyboardInterrupt:
            pass
        finally:
            for source in (screen, music):
                if source:
                    source.close()
            for w in self.workers.values():
                w.stop()


def main():
    cfg = load_config()
    parser = argparse.ArgumentParser(description="Drive Tuya strips from the screen or from music.")
    parser.add_argument("--mode", choices=MODES,
                        help="override the mode of --strips (default: every strip in config.json)")
    parser.add_argument("--strips", nargs="+", help="strip names --mode applies to")
    parser.add_argument("--seconds", type=float, default=float("inf"))
    args = parser.parse_args()
    if args.mode:
        for name in args.strips or list(cfg.get("strips", {})):
            cfg.setdefault("strips", {}).setdefault(name, {})["mode"] = args.mode

    lock = acquire_lock()  # held until the process exits
    engine = Engine(apply_on_start=True)
    unknown = [n for n in cfg.get("strips", {}) if n not in engine.devices]
    if unknown:
        raise SystemExit(f"Not in devices.json: {', '.join(unknown)}")
    print("Running. Ctrl+C to stop.")
    deadline = time.perf_counter() + args.seconds
    engine.run(lambda: cfg, lambda: time.perf_counter() >= deadline)
    print(f"Stopped after {engine.updates} colour updates.")


if __name__ == "__main__":
    main()
