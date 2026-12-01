"""Drive one or more Tuya strips from the screen or from whatever audio is playing.

Usage:
  .venv\\Scripts\\python.exe sync.py                 mode from config.json
  .venv\\Scripts\\python.exe sync.py --mode music    react to the PC's audio output
  .venv\\Scripts\\python.exe sync.py --mode screen   follow the average screen colour
Ctrl+C to stop. --seconds N stops by itself (for testing).

Settings live in config.json:
  strips            names or ids from devices.json to drive (one or many)
  mode              "screen" or "music"
  fps               colour updates per second
  monitor           screen mode: 1 = primary display, 2 = second, ...
  smoothing         screen mode: 0 = jump to each new colour, 0.9 = very slow fade
  min_change        screen mode: skip updates smaller than this (0-255)
  saturation_boost  screen mode: >1 makes colours more vivid than the raw average
  music_mode        use the strip's fast "music" channel when it has one
  music.colour          null = changing colours; "#rrggbb" = pulse that one colour;
                        "current" = pulse whatever colour each strip is already set to
  music.min_brightness  brightness between beats (0-1)
  music.decay           how slowly a beat fades (0 = instantly, 0.95 = long glow)
  music.beat_hue_step   how far the colour jumps on each beat (0-1 around the wheel)
  music.hue_drift       how fast the colour wanders between beats (per update)
"""
import argparse
import colorsys
import json
import socket
import threading
import time
import warnings

import numpy as np
import tinytuya

from strips import ROOT, connect, find_devices


class StripWorker(threading.Thread):
    """Sends the latest colour to one strip; stale colours are dropped, so a
    slow strip never delays the others."""

    def __init__(self, dev, use_music, transition, keep_colour=False):
        super().__init__(daemon=True)
        self.keep_colour = keep_colour  # pulse the strip's own colour, not the one sent
        self.own = None
        self.name = dev["name"]
        self.dev = dev
        self.use_music = use_music
        self.transition = transition
        self.pending = None
        self.wake = threading.Event()
        self.running = True

    def submit(self, rgb):
        self.pending = rgb
        self.wake.set()

    def run(self):
        bulb = None
        while self.running:
            self.wake.wait()
            self.wake.clear()
            rgb, self.pending = self.pending, None
            if rgb is None:
                continue
            try:
                if bulb is None:
                    bulb = connect(self.dev)
                    music = self.use_music and bulb.bulb_has_capability("music")
                    if self.keep_colour and self.own is None:
                        self.own = bulb.colour_hsv()[:2]
                    bulb.turn_on()
                    bulb.set_mode("music" if music else "colour")
                    print(f"[{self.name}] connected ({'music' if music else 'colour'} channel)")
                if self.own:
                    rgb = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(*self.own, max(rgb) / 255))
                if music:
                    bulb.set_music_colour(self.transition, *rgb, nowait=True)
                else:
                    bulb.set_colour(*rgb, nowait=True)
            except Exception as e:  # drop the connection and retry on the next colour
                print(f"[{self.name}] {e}; reconnecting")
                bulb = None
                time.sleep(1)
        if bulb is not None:
            bulb.set_mode("colour")
            bulb.close()

    def stop(self):
        self.running = False
        self.wake.set()
        self.join(timeout=3)


def screen_colours(cfg):
    """Yield the smoothed average screen colour, paced to cfg['fps']."""
    import mss

    interval = 1 / cfg["fps"]
    current = sent = None
    with mss.MSS() as sct:
        monitor = sct.monitors[cfg["monitor"]]
        while True:
            tick = time.perf_counter()
            frame = np.frombuffer(sct.grab(monitor).bgra, dtype=np.uint8).reshape(-1, 4)[::97]
            b, g, r = frame[:, :3].mean(axis=0) / 255
            h, s, v = colorsys.rgb_to_hsv(r, g, b)
            target = np.array(colorsys.hsv_to_rgb(h, min(1.0, s * cfg["saturation_boost"]), v)) * 255
            a = cfg["smoothing"]
            current = target if current is None else current * a + target * (1 - a)
            if sent is None or np.abs(current - sent).max() >= cfg["min_change"]:
                sent = current.copy()
                yield tuple(int(x) for x in sent)
            else:
                yield None  # nothing new to send
            time.sleep(max(0, interval - (time.perf_counter() - tick)))


def music_colours(cfg):
    """Yield a colour per audio block: brightness pulses with the bass, and the
    hue drifts slowly and jumps on each beat. Paced by the audio capture."""
    import soundcard as sc

    warnings.filterwarnings("ignore", category=sc.SoundcardRuntimeWarning)
    m = cfg["music"]
    fixed = None  # (hue, saturation) when a single colour is set
    if m.get("colour") == "current":
        fixed = (0.0, 0.0)  # brightness only; each strip applies its own colour
    elif m.get("colour"):
        r, g, b = (int(m["colour"].lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))
        fixed = colorsys.rgb_to_hsv(r, g, b)[:2]
    rate = 48000
    frames = rate // cfg["fps"]
    window = np.hanning(frames)
    freqs = np.fft.rfftfreq(frames, 1 / rate)
    bass_bins = (freqs >= 30) & (freqs <= 180)

    speaker = sc.default_speaker()
    print(f"Listening to: {speaker.name}")
    loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
    peak = 1e-6      # recent loudest bass, so the effect adapts to the volume
    average = 0.0    # recent typical bass, to spot beats standing out from it
    glow = 0.0
    hue = 0.0
    was_beat = False
    with loopback.recorder(samplerate=rate, channels=2) as rec:
        while True:
            mono = rec.record(numframes=frames).mean(axis=1)
            bass = float(np.abs(np.fft.rfft(mono * window))[bass_bins].mean())
            peak = max(peak * 0.999, bass)
            level = bass / peak if peak > 1e-4 else 0.0  # silence stays dark
            is_beat = level > 0.5 and bass > average * 1.5
            if is_beat and not was_beat:
                hue += m["beat_hue_step"]
            was_beat = is_beat
            average = average * 0.9 + bass * 0.1
            glow = max(level ** 2, glow * m["decay"])
            hue = (hue + m["hue_drift"]) % 1.0
            value = m["min_brightness"] + (1 - m["min_brightness"]) * glow
            h, s = fixed if fixed else (hue, 1.0)
            yield tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h, s, value))


def acquire_lock():
    """Two copies driving the same strip fight each other and make it flicker,
    so only one process (sync.py or app.py) may run at a time."""
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 47812))
    except OSError:
        raise SystemExit("Home Lighting is already running (sync.py or app.py). Stop it first.")
    return lock


def run(cfg, mode, should_stop=lambda: False):
    """Drive the configured strips in `mode` until should_stop() is true or
    Ctrl+C. Must run on the main thread (audio capture needs it on Windows).
    Returns the number of colour updates sent."""
    bulb = tinytuya.BulbDevice
    # Beats should snap; screen colours should glide.
    transition = bulb.MUSIC_TRANSITION_JUMP if mode == "music" else bulb.MUSIC_TRANSITION_FADE
    keep = mode == "music" and cfg["music"].get("colour") == "current"
    workers = [StripWorker(d, cfg["music_mode"], transition, keep) for d in find_devices(cfg["strips"])]
    for w in workers:
        w.start()
    colours = music_colours(cfg) if mode == "music" else screen_colours(cfg)
    updates = 0
    try:
        for rgb in colours:
            if rgb is not None:
                for w in workers:
                    w.submit(rgb)
                updates += 1
            if should_stop():
                break
    except KeyboardInterrupt:
        pass
    finally:
        colours.close()
        for w in workers:
            w.stop()
    return updates


def main():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description="Sync Tuya strips to the screen or to music.")
    parser.add_argument("--mode", choices=["screen", "music"], default=cfg["mode"])
    parser.add_argument("--seconds", type=float, default=float("inf"))
    parser.add_argument("--colour", help='music mode: pulse one colour, e.g. "#ff2200", or "current"')
    parser.add_argument("--strips", nargs="+", help="strip names to use instead of config.json's")
    args = parser.parse_args()
    if args.strips:
        cfg["strips"] = args.strips
    if args.colour:
        cfg["music"]["colour"] = args.colour
    if not cfg["strips"]:
        raise SystemExit('Add at least one strip name to "strips" in config.json '
                         "(run test_strip.py with no arguments to list them).")

    lock = acquire_lock()  # held until the process exits
    print(f"{args.mode} mode on {len(cfg['strips'])} strip(s). Ctrl+C to stop.")
    deadline = time.perf_counter() + args.seconds
    updates = run(cfg, args.mode, lambda: time.perf_counter() >= deadline)
    print(f"Stopped after {updates} colour updates.")


if __name__ == "__main__":
    main()
