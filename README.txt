===============================================================================
                    FrostByte  —  Weather Visualization Suite
                              Version 0.6.4 (Beta)
                                  README.txt
===============================================================================

Thank you for installing FrostByte. Please read this file BEFORE first use.
FrostByte is a desktop application that renders live meteorological, oceanic,
tropical-cyclone, aviation, radar/satellite, and space-weather graphics from
official public data sources. A full illustrated overview and how-to is the
User Guide, which the app opens from the "?" menu at the right end of the
header row, on any tab ("User Guide", or F2); on disk it is
docs/userguide/frostbyte_userguide.pdf.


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
    animation loops is demanding, and the app also builds some products in
    the background (the globe, the tropical products). On Linux desktops
    running systemd, render jobs run at lower priority inside a hard memory
    and CPU ceiling, sized to what the machine has free when the job starts,
    so one runaway render is stopped before it takes the desktop down;
    Windows has no such ceiling yet. A local AI model's server is stopped
    after five idle minutes and reloaded on the next request. Either way, several heavy
    jobs at once will load the system. A modern multi-core CPU and at least
    16 GB of RAM are needed; 32 GB is recommended (see Section 2).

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
  Memory           : 16 GB minimum, 32 GB recommended. The app itself holds
                     roughly 2-4.5 GB in steady use, and the products it builds
                     in the background come on top of that (on default
                     settings the whole app peaked near 10 GB in testing).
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

  The main window opens on MESOANALYSIS > Global Analysis: a globe you can
  spin and click, showing the current analysis. To make a product, go to the
  tab it lives on (or find it with the search bar at the top, Ctrl+K), set its
  pickers, press Generate, and watch its progress in the Jobs dock at the
  bottom of the window. When it finishes, the image (or animation) appears on
  the PREVIEW tab, which comes to the front by itself.

  The loading window stays up while the app builds the globe's world
  satellite imagery and lays the live sky over it: about three to four
  minutes on a first launch, or the first of the day, with the line under
  the bar counting the world's tiles in. Let it finish; closing it cancels
  the launch.

  A relaunch is quicker than the first launch: when the world satellite
  imagery the last session left on disk is still whole and under two hours
  old, the app opens on it and refreshes it behind the window.

  The very first time, a short tour walks around the window, one control at
  a time (Next / Back, Esc to leave it). "Take the tour" on the ? menu brings
  it back.

  IMPORTANT: allow the first render to finish. Because it is downloading data,
  it may sit for a while before the progress bar moves. This is expected.


-------------------------------------------------------------------------------
4. WHAT'S INSIDE  (tour of the interface)
-------------------------------------------------------------------------------

  One header row runs across the top of the window, the same on every tab:
  the search bar (Ctrl+K) finds any product by keyword; chips beside it
  reopen your Recent products; "Folders" opens the product's own folder or
  the whole output tree; "Presets" saves and restores whole setups;
  "Products" brings your last results back up; "Jobs" folds the Jobs dock
  and counts what is running; and the "?" menu holds the keyboard shortcuts,
  the FrostByte School course, the User Guide and "Theory & Math".

  Below that, the window is organized into eight tabs, left to right:

  STATE MAPS      Weather packages for 24 states — current-conditions maps,
                  NDFD forecast highs/lows and rain chances, SPC outlook and
                  NWS watch/warning/advisory maps — plus a city 7-day forecast
                  poster. The Daily Climate Report card covers every state and
                  territory with NWS climate (CLI) sites.

  MESOANALYSIS    Two sub-tabs:
                    - Global Analysis : the globe the app opens on. Every
                      analysis parameter is one click away; a time rail
                      steps back through archived analyses to now, and
                      right-clicking a point opens its menu. Its surface
                      analysis draws the desks' own fronts, tropical waves
                      and ITCZ / monsoon trough (TAFB, and WFO Guam for the
                      west Pacific), and detects the rest from the GFS.
                    - Products : where maps are made (formerly the Regional
                      Maps tab). It opens on the Charts page: Analysis or
                      Forecast (on the sub-tab strip), the region, the model
                      and run, a parameter, and the forecast hours on a
                      timer bar you slide through; a lit hour is one
                      already built in the background, and idle time keeps
                      your last few products built on the Blend, GFS and
                      ECMWF. Every chart prints its contour numbers in
                      bold, stamps the fill's own values across the map,
                      and names each layer it draws in the key.
                      Analysis maps cover CONUS (with SPC sector zooms and an
                      archive), the Atlantic, East and Central Pacific,
                      Europe, the Middle East, West Pacific, Australia, the
                      Arctic and Antarctica (the round polar charts), and the
                      whole planet. Forecasts run on the FrostByte Blend and
                      22 models: GFS, NAM, NAM 3km, HRRR, RRFS and its
                      ensemble, NCEP's HREF and SREF, ECMWF IFS and AIFS with
                      both ECMWF ensembles, ICON, the Canadian GDPS, RDPS and
                      GEPS, the Met Office's UKMET, GEFS, NOAA's AI models
                      (AIGFS, AIGEFS), the NBM and the CFS. "My Products"
                      draws charts from formulas you write over model
                      fields. The "Rows" button brings back the older
                      per-region launcher rows for the few things the page
                      does not carry.

  SATELLITE &     Two sub-tabs, each a control rail beside a clickable sector
  RADAR           map (or a globe):
                    - Satellite : GOES-East, GOES-West, Himawari-9, and
                      Meteosat 0° and IODC imagery, cross-satellite
                      composites, storm floaters, loops, and passive-
                      microwave passes over tropical cyclones (FrostByte's
                      own renders beside NRL's gallery). The legends mark
                      the value under the cursor, on the maps, the radar
                      pane and the globe.
                    - Radar : NEXRAD single-site dual-pol scans, Level III
                      and Level II at every tilt, with dealiased and
                      storm-relative velocity, column products, cross-
                      sections, a 3D volume, a data probe, a nowcast, GLM
                      lightning, GR placefiles and a Smooth switch on the
                      pane. Warnings trail the loop, each scan wearing the
                      alerts in effect at its own time. The Storms layer
                      carries the radar's storm attributes and FrostByte's
                      own tornado vortex, rotation and debris detections
                      off Level II, with timing zones, rotation and hail
                      swaths, cell trends and alerts on your saved places.
                      US and world mosaics (NOAA MRMS inside the US,
                      severe-weather products included) are one mode
                      button away.

  SPECIALTY PLOTS Seven sub-tabs:
                    - Tropical : the storm tracker (spaghetti tracks, which
                      include FBYT, FrostByte's own experimental
                      track/intensity aid, and marine key messages), the storm
                      globe, TC diagnostics, tropical meso models (HAFS, HWRF,
                      HMON), TC discussions, aircraft recon, and basin
                      outlook, shear, SST and wave maps. While its "Auto"
                      switch is on, the tab builds these by itself in the
                      background for every live NHC and JTWC storm -- all
                      but the TC discussions, which are written when you
                      ask for one.
                    - Aviation : Skew-T soundings (analysis, observed and
                      forecast), cross-sections along a route you type or
                      draw on a map, the AIRMET/SIGMET hazard map, and one
                      station along the clock -- observed and forecast
                      meteograms, MOS guidance, the GEFS and ECMWF ensemble
                      plumes, and wind roses; the map carries the world's
                      airports, and a right-click reads a field's reports.
                    - Space & Astro : the live sky over any place
                      (Astronomy), a picture of the day there (Sky Poster),
                      the world daylight map (Sun Map), aurora, the
                      space-weather dashboard, and HF radio propagation.
                    - Climate : MJO, ENSO, AO/NAO/PNA, and anomaly maps.
                    - Hydrology : river flood status, streamflow, single-gauge
                      hydrographs, and seabed bathymetry.
                    - Snow : SNODAS snow depth and SWE, and GFS snowfall.
                    - Damage Reports : live NWS local storm reports, SPC's
                      filtered set, and the NWS and Canadian damage surveys,
                      on a globe (right-click a dot for the whole report) and
                      as report, density, EF-track and timeline charts.

  PREVIEW         Where every finished product lands; the tab comes to the
                  front when a run finishes, showing the newest result. Page
                  through earlier ones with the ‹ › buttons (the newest 12 are
                  kept). Loops play in place with a Speed slider; "Open MP4"
                  opens a loop's video when one was encoded, and "Save loop"
                  writes the loop as one self-contained web page. "Save this"
                  and "Save all" keep results (see Section 6).

  UTILITIES       Quick lookups and desk tools: METAR, TAF, AIRMET/SIGMET and
                  PIREPs; NWS alerts, point forecasts and office text products;
                  buoy and ship observations and marine forecasts; sounding and
                  data-feed status; weather, wind-component, navigation, time
                  and unit calculators; cache and output-folder housekeeping;
                  and threshold watches.

  GUIDES          The FrostByte Weather School course, and illustrated reading
                  guides: the satellite RGB products, each ABI band (1-16),
                  Skew-T, radio weather, bathymetry, and landfall wind impacts.

  SETTINGS        Application preferences, saved between sessions, on three
                  sub-tabs: General, Keys & AI, and System.

  Many map products offer a "Map" picker button that lets you choose the exact
  region or station by clicking on a locator map instead of typing codes.


-------------------------------------------------------------------------------
5. DATA SOURCES
-------------------------------------------------------------------------------

  FrostByte pulls exclusively from official / public providers, including:

    - NOAA/NWS numerical models: GFS, NAM, HRRR, RAP, RRFS, HREF, SREF, GEFS,
      NBM, CFS; ECMWF open data (IFS, AIFS and their ensembles); DWD ICON;
      Environment and Climate Change Canada (GDPS, RDPS, GEPS); the Met
      Office's UKMET open data (CC BY-SA 4.0, Crown copyright)
    - NOAA satellites: GOES-East/West; JMA Himawari; EUMETSAT Meteosat;
      polar-orbiter microwave from NOAA's open buckets, NASA PPS and NRL
    - NOAA MRMS radar mosaics; NEXRAD Level II and Level III
    - Surface observations: METARs, IEM mesonets, and CoCoRaHS gauges
    - NWS/SPC/CPC/WPC outlooks, watches, warnings, and advisories; the
      unified surface analysis; TAFB's and WFO Guam's tropical discussions
    - NHC / CPHC / JTWC tropical-cyclone products and aircraft recon (the
      newest recon messages via Iowa State's IEM mirror)
    - NOAA SWPC space-weather data
    - NOAA RTOFS / OISST ocean data; NDBC buoys and METAR observations

  A few optional products (the Meteosat / SEVIRI satellite views over Europe,
  Africa, and the Middle East) can use a free EUMETSAT account. This is OPTIONAL
  — without credentials those specific products are simply skipped; GOES,
  Himawari, and the rest of the app are unaffected. The EUMETSAT Data Store
  panel on the app's Settings > Keys & AI tab says where to get the free key;
  paste your Consumer Key and Consumer Secret there and press "Save". The
  Settings chapter of the User Guide ("?" menu > "User Guide") covers the
  panel too. The same key also gets ASCAT winds at 12.5 km instead of the
  keyless ~37 km grid.

  A free NASA PPS registration (also OPTIONAL, same tab) lets FrostByte
  Microwave draw the GMI, AMSR3, MWI, SSMIS and MHS passes itself. Without it,
  it draws ATMS passes, which need no account, and NRL's gallery shows the rest.

  Data providers may occasionally be slow, throttle requests, or have outages.
  When that happens a product may fail or fall back to slightly older data —
  retrying a few minutes later usually resolves it.


-------------------------------------------------------------------------------
6. FILES, OUTPUT, AND CACHE
-------------------------------------------------------------------------------

  * LOOK FIRST, THEN KEEP. With "Preview before saving" on (the default, on
    Settings > General), a finished render goes to a scratch area and is shown
    on the PREVIEW tab. To keep it, press "Save this" there (or "Save all" for
    every unsaved result on the tab); that copies it into your output folder
    as <output folder>/<product>/<YYYYMMDD>/, one folder per product, split by
    date. Anything you do not save is swept automatically after 3 days, and
    "Clear scratch now" on the same panel empties the scratch at once. Turn
    the switch off to send every render straight to the output folder.

  * The output folder is Documents/FrostByte unless you choose another under
    Settings > General ("Save maps to"). The "Folders" menu on the header
    row has "This product's folder" (Ctrl+Shift+O), the folder for the
    product on screen, and "The whole output tree" (Ctrl+O).

  * Downloaded raw data is kept in a local cache to speed up repeat renders.
    The cache is pruned automatically once per system reboot, and
    Utilities > Housekeeping has "Prune now" to do it on demand. If you are low
    on disk space, you can safely delete the cache folder while the app is
    closed — it will be rebuilt on demand (the next renders will just be
    slower again).


-------------------------------------------------------------------------------
7. TROUBLESHOOTING
-------------------------------------------------------------------------------

  FrostByte closes while the loading screen is up
      - Start it again. The next launch notices, says where the last one
        stopped, and offers "Save a Diagnostics File..." before it gets that
        far itself. Send that zip with your report: it holds how far the
        launch got, this computer's processor, memory and graphics, what
        Windows recorded about the crash, and the app's own log.
      - The same files are on disk if the box never appears:
            Windows : %APPDATA%\frostbyte\logs and ...\frostbyte\crash-reports
            Linux   : ~/.config/frostbyte/logs and .../frostbyte/crash-reports

  A render fails or times out
      - Confirm you are online. Try the product again in a few minutes; the
        upstream data server may have been busy or briefly offline.
      - Very recent model runs may not be posted yet. Older runs render fine.

  Everything is slow the first time
      - Expected. The first render of each product downloads and caches data.
        Subsequent renders are faster.

  The app feels heavy / fans spin up
      - Rendering is CPU-intensive by design. Avoid launching many heavy jobs
        simultaneously. On Linux each job is capped (see Section 1); on
        Windows it is not.
      - Background building adds to the load. Three switches stop it: "Auto"
        on Mesoanalysis > Global Analysis (the globes), "Auto" on the
        Tropical tab, and "Auto-update" in the Charts page's Feature settings
        on Mesoanalysis > Products (the forecast hours). A satellite or radar
        loop loading on screen already makes the background wait.

  Disk filling up
      - Clear the data cache while the app is closed (see Section 6).

  "N problems repeating" on the status bar
      - A background builder keeps failing the same way. Click the link for
        the list; "Export Diagnostics..." there saves a zip (logs and the
        error journal, keys removed) you can send with a report, and
        "Mark as seen" hides it until something repeats again.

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
