#!/usr/bin/env python3
"""Isolate why NOMADS 403s python-requests while curl gets 200.
Runs a handful of request variants against the same URL, 1 s apart, and prints
the status for each. Takes ~15 s total; well under NOMADS's rate limit."""
# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
# --- end FrostByte paths ---
import ssl
import sys
import time
import urllib.request

URL = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/hwrf/prod/"
UA = "Mozilla/5.0"
results = []


def report(name, code, note=""):
    results.append((name, code, note))
    print(f"  {name:<42} -> {code} {note}")
    time.sleep(1.0)


print(f"Target: {URL}\n")

# --- A. stdlib urllib (default ssl context ciphers; NOT urllib3's custom list) ---
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
for name, hdrs in [
    ("urllib, UA only", {"User-Agent": UA}),
    ("urllib, UA+Accept (meso headers)",
     {"User-Agent": UA, "Accept": "text/html,text/plain,*/*"}),
]:
    try:
        req = urllib.request.Request(URL, headers=hdrs)
        with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
            report(name, r.status)
    except urllib.error.HTTPError as e:
        report(name, e.code)
    except Exception as e:
        report(name, "ERR", type(e).__name__ + ": " + str(e)[:80])

# --- B. requests / urllib3 variants ---
try:
    import requests
    import urllib3
    urllib3.disable_warnings()

    def try_req(name, headers, **kw):
        try:
            r = requests.get(URL, headers=headers, timeout=15, verify=False, **kw)
            report(name, r.status_code)
        except Exception as e:
            report(name, "ERR", type(e).__name__ + ": " + str(e)[:80])

    try_req("requests, meso headers (baseline)",
            {"User-Agent": UA, "Accept": "text/html,text/plain,*/*"})
    try_req("requests, UA only", {"User-Agent": UA})
    try_req("requests, curl-mimic (Accept: */*)",
            {"User-Agent": UA, "Accept": "*/*"})
    try_req("requests, Accept-Encoding: identity",
            {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "identity"})
    try_req("requests, Connection: close",
            {"User-Agent": UA, "Accept": "*/*", "Connection": "close"})
    try_req("requests, real-browser UA",
            {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:127.0) "
                           "Gecko/20100101 Firefox/127.0",
             "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})

    # --- C. requests but with the DEFAULT ssl-module cipher list (different TLS
    #        fingerprint from urllib3's custom one) ---
    from requests.adapters import HTTPAdapter

    class DefaultCiphersAdapter(HTTPAdapter):
        def init_poolmanager(self, *a, **kw):
            c = ssl.create_default_context()
            c.check_hostname = False
            c.verify_mode = ssl.CERT_NONE
            kw["ssl_context"] = c
            return super().init_poolmanager(*a, **kw)

    s = requests.Session()
    s.mount("https://", DefaultCiphersAdapter())
    try:
        r = s.get(URL, headers={"User-Agent": UA, "Accept": "*/*"},
                  timeout=15, verify=False)
        report("requests + default-ssl-ctx TLS", r.status_code)
    except Exception as e:
        report("requests + default-ssl-ctx TLS", "ERR",
               type(e).__name__ + ": " + str(e)[:80])
except ImportError:
    print("  (requests not importable in this interpreter)")

print("\nSummary:")
ok = [n for n, c, _ in results if c == 200]
bad = [n for n, c, _ in results if c != 200]
print("  200:", "; ".join(ok) if ok else "none")
print("  not-200:", "; ".join(bad) if bad else "none")
if any(c == 200 for n, c, _ in results if n.startswith("urllib")) and \
   any(c == 403 for n, c, _ in results if n.startswith("requests, meso")):
    print("\n  => TLS-fingerprint or urllib3-specific blocking is likely: "
          "the fix is to route meso/tropical fetches through urllib or a "
          "default-ssl-context adapter.")
