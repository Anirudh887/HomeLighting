"""Check one strip works locally and measure how fast it accepts colour updates.

Usage:
  .venv\\Scripts\\python.exe test_strip.py            list strips
  .venv\\Scripts\\python.exe test_strip.py "<name>"   test that strip
"""
import sys
import time

from strips import connect, find_devices, load_devices


def main():
    if len(sys.argv) < 2:
        for d in load_devices():
            print(f'{d["name"]!r:30} id={d["id"]} ip={d.get("ip") or "?"}')
        return

    dev = find_devices([sys.argv[1]])[0]
    bulb = connect(dev)
    print("Status:", bulb.status())
    print("Supports music mode:", bulb.bulb_has_capability("music"))

    for name, rgb in [("red", (255, 0, 0)), ("green", (0, 255, 0)), ("blue", (0, 0, 255))]:
        print("Setting", name, "->", bulb.set_colour(*rgb))
        time.sleep(1)

    n = 30
    start = time.perf_counter()
    for i in range(n):
        bulb.set_colour(255 if i % 2 else 0, 80, 0 if i % 2 else 255)
    elapsed = time.perf_counter() - start
    print(f"{n} acknowledged updates in {elapsed:.2f}s = {n / elapsed:.1f} updates/s")
    bulb.close()


if __name__ == "__main__":
    main()
