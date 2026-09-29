<div align="center">

<img src="icons/app/frostbyte_256.png" width="150" alt="FrostByte logo">

# FrostByte

**Weather Visualization Suite (Beta)**

A desktop app that renders live meteorological, oceanic, tropical-cyclone,
aviation, radar/satellite, and space-weather graphics from official public
data sources.

</div>

---

## What it is

FrostByte builds professional-grade weather graphics **on demand** — analysis
and forecast maps, satellite and radar imagery, hurricane/typhoon guidance,
Skew-T soundings, ocean and space-weather products, and more — all drawn from
official public data (NOAA/NWS, GOES/Himawari/Meteosat, MRMS, NHC/CPHC/JTWC,
SWPC, and others) when you ask for them. Some, such as the globe and the
tropical products, the app also keeps building in the background, so they are
ready when you look.

Everything the app needs — the Python runtime, the scientific stack, and the
bundled helper tools — ships **inside the installer**. Nothing else to install.

## Install

Prebuilt installers bundle the whole runtime. Grab the newest one from the
[**Releases page**](https://github.com/cardboardsinxoverx/frostbyte-releases/releases/latest) — that link always points at the
current build, so nothing here goes stale between releases. The
**[User Guide](docs/userguide/frostbyte_userguide.pdf)** has the illustrated,
step-by-step version in its *Installing* section.

### Windows 10/11 (64-bit)

1. Download **`FrostByte-<version>-Setup.exe`** from the latest release.
2. Double-click. This beta is **not code-signed**, so Windows SmartScreen shows
   *"Windows protected your PC"* — click **More info → Run anyway** (expected;
   your antivirus may flag it for the same reason — see
   [Known issues](#known-issues-beta) if it removes the app).
3. Follow the wizard (per-user install, no admin needed), then launch
   **FrostByte** from the Start Menu.

### Linux (64-bit, Debian/Ubuntu family)

```bash
sudo dpkg -i frostbyte_*_amd64.deb
```

Then launch **FrostByte** from your applications menu, or run `frostbyte`.
Uninstall with `sudo dpkg -r frostbyte`.

> Both installers set up the bundled runtime once at the end of installation
> (about a minute) — let that step finish.

## Where your maps go

Every finished render shows up on the **Preview** tab first. With **Preview
before saving** on (the default, under Settings → General), it waits in a
scratch area until you press **Save this** (or **Save all**) on the Preview tab,
which copies it into:

```
Documents/FrostByte/<product>/<YYYYMMDD>/
```

— one folder per product, split by date. Anything you don't save is swept after
3 days. Turn the switch off to send every render straight to that folder, or
point the output folder somewhere else in the same Settings page. In the ribbon's
**Folders** group, **This product** opens the folder for the product on screen
and **Output tree** opens the whole output folder.

## Setting a product up once

**Presets** (the ★ button beside the search bar) save how every picker is set —
station, level, model, region, switches — under a name, and put it all back in
one click.

**Scheduled batches** (Settings → System → Scheduled batches) go further: run a
product the way you want it, add that run to a batch, give the batch a time, and
your machine renders the whole set daily with nobody at the keyboard. Results
land in the normal output folder and you get a notification when it's done. The
same batches run from a terminal:

```bash
python fb_batch.py --batch "Morning brief"
```

`--list` shows what's saved and when each one runs; `--dry-run` prints the steps
without rendering. The computer has to be on and awake at the scheduled time — a
run it sleeps through is skipped, not deferred.

## Reporting a problem

**Settings → System → Export diagnostics** collects your version, this machine's
setup, the app's own log, and the logs of the jobs open in the app into one
zip. API keys are replaced with a note that a key was present. Nothing is
uploaded — you choose where the file goes and who sees it.

If FrostByte closes while its loading screen is up, start it again: the next
launch says where the last one stopped and offers **Save a Diagnostics File…**
before it gets that far. The same files are in `%APPDATA%\frostbyte\logs` and
`%APPDATA%\frostbyte\crash-reports` (Linux: `~/.config/frostbyte/…`) if the
box never appears.

## Known issues (beta)

- **Your antivirus may quarantine or remove FrostByte — it's a false positive.**
  Because this beta is **not code-signed** and the app legitimately downloads
  weather data, spawns many helper processes, and writes lots of files, some
  antivirus tools (Windows Defender and third-party suites) flag that behavior
  and may delete the app after install. FrostByte is not malware. To recover:
  **restore it from your antivirus's quarantine**, then **add an exclusion** for
  the install folder — `C:\Users\<you>\AppData\Local\FrostByte\` — and for the
  setup `.exe` itself, and reinstall if needed. Signing the installer (which
  removes these warnings) is planned for a later release.
- **Satellite & radar loops: set the animation speed to ~5 FPS** for smooth
  playback in this build. The speed control on the Satellite and Radar pages
  (**−** / **+** under *Choose Animation Speed*) starts at 10 FPS; 5 FPS is the
  recommended setting for now.

## Documentation

| Document | What's in it |
| --- | --- |
| **[User Guide](docs/userguide/frostbyte_userguide.pdf)** | The complete manual: installing and getting started, the field-by-field interface tour, and a walkthrough of every product family with real screenshots. The app opens it from the ribbon's Reference group (**User Guide**) on any tab. |
| **[Theory & Math](docs/theory/frostbyte_theory.pdf)** | The physics and numerics behind the products — what each diagnostic actually computes. Also in the Reference group (**Theory & Math**). |
| **[README.txt](README.txt)** | Post-install essentials: internet requirement, first-render-is-slow, caching, disk use, troubleshooting. |

## System requirements

- Windows 10/11 (64-bit) or a modern 64-bit Linux desktop
- 4+ CPU cores recommended
- **16 GB RAM minimum, 32 GB recommended** — the app itself holds roughly
  2–4.5 GB in steady use, and the products it builds in the background come on
  top of that (on default settings the whole app peaked near 10 GB in testing)
- ~6 GB free disk for the app, plus several GB for the data cache in active use
- An **active internet connection** (products are built from live data on demand)

## Disclaimer

FrostByte is for **informational, educational, and enthusiast use only.** It is
**not** an official source of weather warnings and must not be relied on for
safety-of-life, navigation, aviation, or emergency decisions. Always defer to
your national weather service — in the U.S., the National Weather Service
([weather.gov](https://www.weather.gov)) and, for tropical systems, the National
Hurricane Center ([nhc.noaa.gov](https://www.nhc.noaa.gov)). Products derived
from experimental in-house guidance (including **FBYT**) are experimental.
Weather data is provided by third parties "as is."

## License

Copyright © 2026 Evan James Lane. Released under the **GNU General Public
License v3.0** — see [LICENSE.txt](LICENSE.txt). (FrostByte bundles PyQt6, which
is GPL/commercial dual-licensed; the distributed combined work is therefore
GPLv3.) Bundled libraries and weather data remain under their own licenses.
