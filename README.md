# Home Lighting

Control Smart Life (Tuya) LED strips from a Windows PC over the local network:
make them follow what's on screen, pulse with music, or hold a colour. A small
web panel lets any phone or computer on the same Wi-Fi switch modes.

Built for Lenovo Smart LED Lightstrips paired through the Smart Life app, and it
should work with other Tuya Wi-Fi RGB lights that speak the same local protocol.

## Screenshots

The control panel in its two themes, shown with example strips.

| Classic | Neon |
|---|---|
| <img src="docs/panel-classic.png" alt="Control panel in the classic theme: three strip cards in Screen, Music and Colour modes, with screen sync, music and speed settings below" width="320"> | <img src="docs/panel-neon.png" alt="The same control panel in the neon theme, where each strip card glows in the colour of its mode" width="320"> |

## What it does

Each strip has its own mode:

| Mode | Behaviour |
|---|---|
| Off | Switches the strip off |
| Colour | A fixed colour and brightness |
| Screen | Follows the average colour of the screen, or of one edge of it |
| Music | Brightness pulses with the bass of whatever the PC is playing |

Screen sync extras:

- **Ignore black bars** leaves letterbox and pillarbox bars out of the colour.
- **Edge sampling** makes a strip follow the top, bottom, left or right quarter
  of the picture instead of all of it.
- **Fire** flickers a strip like a fireplace, from deep red embers to golden
  flames. It is generated, so it needs nothing on screen and no sound.
- **Horror look** keeps every colour between deep red and orange while
  brightness still follows the scene.

Music can pulse each strip's own colour, one colour for all strips, or colours
that change on the beat.

The panel has a classic and a neon theme, remembered per device.

## Requirements

- Windows 10 or 11 (screen capture and audio loopback are Windows-specific here)
- Python 3.13
- Tuya Wi-Fi lights paired in the Smart Life app, on the same network as the PC
- A free Tuya developer account, needed once to fetch each light's local key

## Setup

1. Create the virtual environment and install the packages:

   ```powershell
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. Get the local keys. On [platform.tuya.com](https://platform.tuya.com), create
   a Cloud project with **Smart Home** as the development method and the data
   centre that matches your Smart Life account's region. Under
   **Devices → Link App Account**, scan the QR code with the Smart Life app
   (Me → scan icon). Then run the wizard with the project's Access ID and
   Secret, and answer **Y** to polling local devices:

   ```powershell
   .venv\Scripts\python.exe -m tinytuya wizard
   ```

   This writes `devices.json`, which holds the keys and is git-ignored.

3. Check a strip responds. With no argument this lists the strips; with a name
   it cycles red, green and blue and reports the update rate:

   ```powershell
   .venv\Scripts\python.exe test_strip.py "Strip name"
   ```

## Running

Double-click **Start Home Lighting.bat**, or run:

```powershell
.venv\Scripts\python.exe app.py
```

It prints two addresses: `http://localhost:8765` for this PC, and one for other
devices on the network. The app has to run on the PC whose screen and audio the
lights should follow.

`sync.py` runs the same engine without the panel, for example
`sync.py --mode music --strips "Strip name"`.

## Files

| File | Purpose |
|---|---|
| `app.py` | Web server and panel API |
| `sync.py` | The engine: screen and audio capture, one worker per strip |
| `strips.py` | Device list, connections, loading and saving settings |
| `web/index.html` | The control panel |
| `test_strip.py` | Checks one strip and measures its update rate |
| `tools/discover.js` | Finds Tuya devices on the LAN (Node, no dependencies) |
| `config.json` | Default settings, kept in git |
| `settings.json` | Your live settings, written by the panel, git-ignored |
| `devices.json`, `tinytuya.json`, `tuya-raw.json`, `snapshot.json` | Wizard output with keys and credentials, git-ignored |

## Security

- The panel has no password. Anyone on the same network can use it.
- The server refuses clients outside private address ranges, and nothing here
  opens a port on the router.
- Never commit the wizard output files. They contain the device keys and the
  Tuya API secret.

## Troubleshooting

**"The data center is suspended" (error 28841107) from the wizard.** In the Tuya
project's Overview, click Edit, remove the data centre, save, then add it back
and save again.

**Smart Life refuses the QR code with "Data centers inconsistency".** The
project is on the wrong data centre for the account's region. The free plan
allows one data centre, so recreate the project on the right one.

**A strip stopped responding after being re-paired.** Re-pairing changes its
local key. Run the wizard again.

**Lights flicker.** Two copies were driving the same strip. Only one of `app.py`
or `sync.py` can run at a time, and a second launch is refused.

**The panel doesn't load from a phone.** Allow Python through Windows Firewall
on private networks. The PC's address can also change if the router reassigns
it.

## Limits

- These strips show one colour along their whole length. They expose no
  per-segment control, so different parts of a strip can't show different
  colours.
- Expect around 12 colour updates per second, which gives a smooth ambient glow
  rather than frame-accurate sync.
- Music mode listens to the default Windows output device and keys off bass
  (30–180 Hz).

## License

[MIT](LICENSE)
