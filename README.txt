===============================================================================
                    FrostByte  —  Weather Visualization Suite
                              Version 0.4.1 (Beta)
                                  README.txt
===============================================================================

Thank you for installing FrostByte. Please read this file BEFORE first use.
FrostByte is a desktop application that renders live meteorological, oceanic,
tropical-cyclone, aviation, radar/satellite, and space-weather graphics from
official public data sources. A full illustrated overview and how-to is the
User Guide, which the app opens from the Jobs bar on any tab (button
"User Guide"); on disk it is docs/userguide/frostbyte_userguide.pdf.


-------------------------------------------------------------------------------
1. WHAT YOU NEED TO KNOW FIRST  (the short version)
-------------------------------------------------------------------------------

  * AN ACTIVE INTERNET CONNECTION IS REQUIRED. FrostByte does not ship with
    weather data. Every product is built on demand by downloading the latest
    model, satellite, radar, or observation data at the moment you click
    "Generate". With no connection, renders will fail or time out.

  * THE FIRST RENDER OF ANY PRODUCT IS SLOW. The initial run downloads the raw
    data (this can be tens or hundreds of megabytes for a model field or a
    satellite scan) and caches it. Repeat renders that reuse cached data are
    much faster.

  * IT IS CPU- AND MEMORY-INTENSIVE. Rendering high-resolution maps and
    animation loops is demanding. Each job is sandboxed with its own CPU and
    memory ceiling so a single render cannot freeze or crash your machine, but
    running several heavy jobs at once will still load the system. A modern
    multi-core CPU and 16 GB+ of RAM are recommended.

  * IT USES DISK SPACE FOR CACHING. Downloaded data and finished images are
    cached locally and can grow to several gigabytes, especially with heavy
    satellite/radar use. The cache is pruned automatically (once per reboot);
    you may also clear it manually (see Section 6).

  * THIS IS NOT AN OFFICIAL WARNING PRODUCT. See the DISCLAIMER at the bottom.


-------------------------------------------------------------------------------
2. SYSTEM REQUIREMENTS
-------------------------------------------------------------------------------

  Operating system : Windows 10/11 (64-bit) or a modern 64-bit Linux desktop
  CPU              : 4+ physical cores recommended (renders scale with cores)
  Memory           : 8 GB minimum, 16 GB or more recommended
  Disk             : ~6 GB for the application; several GB more for the data
                     cache during active use
  Display          : 1920x1080 or larger recommended (the interface is dense)
  Network          : Broadband internet (unmetered preferred — some products
                     pull large model/satellite files)

  Everything the app needs to run — the Python runtime, all scientific
  libraries, and the bundled command-line helpers (image conversion, data
  download, and video encoding) — is included in the installer. You do NOT
  need to install Python or anything else separately.


-------------------------------------------------------------------------------
3. FIRST LAUNCH
-------------------------------------------------------------------------------

  Windows : Launch "FrostByte" from the Start Menu (or its desktop shortcut).
            The first launch may take a little longer while the runtime warms
            up. No console window will appear — this is normal.

  Linux   : Launch "FrostByte" from your applications menu, or run the
            "frostbyte" command that the installer places on your PATH.

  On first launch the main window opens on the STATE MAPS tab. Pick a product,
  press Generate, and watch its progress in the Jobs panel at the bottom. When
  it finishes, the image (or animation) appears on the PREVIEW tab.

  IMPORTANT: allow the first render to finish. Because it is downloading data,
  it may sit for a while before the progress bar moves. This is expected.


-------------------------------------------------------------------------------
4. WHAT'S INSIDE  (tour of the interface)
-------------------------------------------------------------------------------

  The window is organized into tabs:

  STATE MAPS      Detailed single-state weather packages for 24 states —
                  detailed conditions, forecast highs/lows, SPC severe outlook
                  overlays, and NWS watch/warning/advisory maps. The daily
                  climate report card covers every state.

  REGIONAL MAPS   Analysis and forecast maps for large domains: CONUS, the
                  Atlantic, West Pacific, Australia, Europe, the Middle East,
                  and Antarctica. Includes surface and upper-air fields, CAPE /
                  shear / severe parameters, precipitation and cloud forecasts,
                  SPC/CPC outlooks, plus SATELLITE imagery (GOES, Himawari,
                  Meteosat — visible/IR/water-vapor and multi-band RGBs) and
                  self-rendered MRMS RADAR with warning overlays.

  SPECIALTY PLOTS Grouped into sub-tabs:
                    - Tropical : hurricane/typhoon spaghetti-track forecasts,
                      cones, wind radii, storm-surge, TC diagnostics, recon
                      (Hurricane Hunter) data, and marine key messages for the
                      Atlantic, East Pacific, and West Pacific basins. Includes
                      FBYT, FrostByte's own experimental track/intensity aid.
                    - Aviation : Skew-T soundings (observed & forecast) and
                      vertical cross-sections along custom routes.
                    - Meteograms : time-series plots for a station.
                    - Windrose : wind climatology roses.
                    - Polar : Arctic/Antarctic polar-stereographic products.
                    - Space & Astro : aurora/space-weather dashboards, HF radio
                      propagation, and astronomy/sky products.

  PREVIEW         Where finished images and animation loops are displayed. Each
                  finished job becomes its own slide, paged with the < > bar, so
                  concurrent jobs don't overwrite each other. Animations have
                  play/pause and can be exported to MP4.

  UTILITIES       Quick text lookups: METAR, TAF, AIRMET/SIGMET, NWS alerts,
                  NWS point forecast, world clock, and unit conversion.

  SETTINGS        Application preferences (saved between sessions).

  Many map products offer a "Map" picker button that lets you choose the exact
  region or station by clicking on a locator map instead of typing codes.


-------------------------------------------------------------------------------
5. DATA SOURCES
-------------------------------------------------------------------------------

  FrostByte pulls exclusively from official / public providers, including:

    - NOAA/NWS numerical models: GFS, NAM, HRRR, RAP, GEFS (and ECMWF open data)
    - NOAA satellites: GOES-East/West; JMA Himawari; EUMETSAT Meteosat
    - NOAA MRMS radar mosaics
    - NWS/SPC/CPC/WPC outlooks, watches, warnings, and advisories
    - NHC / CPHC / JTWC tropical-cyclone products and aircraft recon
    - NOAA SWPC space-weather data
    - NOAA RTOFS / OISST ocean data; NDBC buoys and METAR observations

  A few optional products (the Meteosat / SEVIRI satellite views over Europe,
  Africa, and the Middle East) can use a free EUMETSAT account. This is OPTIONAL
  — without credentials those specific products are simply skipped; GOES,
  Himawari, and the rest of the app are unaffected. For a step-by-step guide to
  creating the account and finding your key (including the easy-to-miss license
  step), see "Getting a free EUMETSAT key" in the Settings chapter of the
  User Guide (Jobs bar -> "User Guide"), then enter the key on the app's
  Settings tab.

  Data providers may occasionally be slow, throttle requests, or have outages.
  When that happens a product may fail or fall back to slightly older data —
  retrying a few minutes later usually resolves it.


-------------------------------------------------------------------------------
6. FILES, OUTPUT, AND CACHE
-------------------------------------------------------------------------------

  * Finished images (PNG) and animations (MP4) are saved automatically so you
    can reuse them outside the app. The Preview tab shows where each result was
    written; you can also open the output folder from your file manager.

  * Downloaded raw data is kept in a local cache to speed up repeat renders.
    The cache is pruned automatically once per system reboot. If you are low on
    disk space, you can safely delete the cache folder while the app is closed —
    it will be rebuilt on demand (the next renders will just be slower again).


-------------------------------------------------------------------------------
7. TROUBLESHOOTING
-------------------------------------------------------------------------------

  A render fails or times out
      - Confirm you are online. Try the product again in a few minutes; the
        upstream data server may have been busy or briefly offline.
      - Very recent model runs may not be posted yet. Older runs render fine.

  Everything is slow the first time
      - Expected. The first render of each product downloads and caches data.
        Subsequent renders are faster.

  The app feels heavy / fans spin up
      - Rendering is CPU-intensive by design. Avoid launching many heavy jobs
        simultaneously. Each job is capped so it cannot take over the machine.

  Disk filling up
      - Clear the data cache while the app is closed (see Section 6).

  A satellite/European product is skipped or blank
      - It may need an optional free provider account, or that provider may be
        having an outage. Other products are unaffected.


-------------------------------------------------------------------------------
8. DISCLAIMER
-------------------------------------------------------------------------------

  FrostByte is provided for INFORMATIONAL, EDUCATIONAL, AND ENTHUSIAST USE ONLY.
  It is NOT an official source of weather warnings and must NOT be relied upon
  for safety-of-life, navigation, aviation, or emergency decisions.

  For official forecasts, watches, and warnings ALWAYS defer to your national
  weather service — in the United States, the National Weather Service
  (weather.gov) and, for tropical systems, the National Hurricane Center
  (nhc.noaa.gov).

  Products derived from experimental or in-house guidance (including FBYT, the
  FrostByte tropical-cyclone aid) are EXPERIMENTAL and are not official forecast
  guidance.

  Weather data is provided by third parties "as is"; FrostByte makes no warranty
  as to its accuracy, timeliness, or availability. Data remains subject to the
  terms and attribution requirements of its original providers.

===============================================================================
