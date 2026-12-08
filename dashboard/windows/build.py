"""Build TraderDash-windows.zip on Linux: no Windows machine needed.

    python3 dashboard/windows/build.py [output folder]     (default: dist/)

Needs: internet access to api.nuget.org, x86_64-w64-mingw32-gcc and -windres (apt: gcc-mingw-w64-x86-64,
binutils-mingw-w64-x86-64) and Pillow for the icon. The zip holds:
    TraderDash/TraderDash.exe        small starter (launcher.c)
    TraderDash/app/launch.py         starts the dashboard in phone mode, opens the QR code page
    TraderDash/app/dashboard/...     server.py, static/ and its data files
    TraderDash/python/...            the official Windows Python from NuGet, trimmed
"""

import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

PY_VERSION = "3.13.16"
PY_SHA256 = "95fad176338f1d6a799e45946488063f4aa61764e6cff2f132ddeffbf7a04c34"  # python.3.13.16.nupkg on nuget.org
PY_URL = "https://api.nuget.org/v3-flatcontainer/python/%s/python.%s.nupkg" % (PY_VERSION, PY_VERSION)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repository root (this file: dashboard/windows/build.py)
SRC = os.path.join(ROOT, "dashboard", "windows")
DASH = os.path.join(ROOT, "dashboard")
# parts of Python the dashboard never uses (GUI toolkits, tests, pip, headers)
DROP = ("Lib/test", "Lib/idlelib", "Lib/tkinter", "Lib/turtledemo", "Lib/ensurepip", "Lib/site-packages", "Lib/lib2to3",
        "Lib/pydoc_data", "include", "libs", "Tools", "tcl", "Scripts")
DROP_FILES = ("DLLs/_tkinter.pyd", "DLLs/tcl86t.dll", "DLLs/tk86t.dll", "Lib/turtle.py")
DASH_FILES = ("server.py", "universe.json", "world.json", "etf_lookthrough.json", "README.md")


def fetch_python(cache):
    os.makedirs(cache, exist_ok=True)
    path = os.path.join(cache, "python.%s.nupkg" % PY_VERSION)
    if not os.path.exists(path):
        print("downloading Python %s from NuGet..." % PY_VERSION)
        urllib.request.urlretrieve(PY_URL, path)
    digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
    if digest != PY_SHA256:
        raise SystemExit("Python package checksum mismatch: %s" % digest)
    return path


def main():
    out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "dist"))
    work = os.path.join(out, "build")
    app = os.path.join(work, "TraderDash")
    if os.path.isdir(work):
        shutil.rmtree(work)
    os.makedirs(os.path.join(app, "app", "dashboard"))

    # 1. Python: the tools/ folder of the NuGet package, trimmed
    nupkg = fetch_python(os.path.join(out, "cache"))
    with zipfile.ZipFile(nupkg) as z:
        for m in z.infolist():
            if not m.filename.startswith("tools/") or m.is_dir():
                continue
            rel = m.filename[len("tools/"):]
            if any(rel == d or rel.startswith(d + "/") for d in DROP) or rel in DROP_FILES or "/__pycache__/" in "/" + rel:
                continue
            dst = os.path.join(app, "python", *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with z.open(m) as fsrc, open(dst, "wb") as fdst:
                shutil.copyfileobj(fsrc, fdst)

    # 2. the dashboard (no caches, keys or tests)
    for f in DASH_FILES:
        shutil.copy2(os.path.join(DASH, f), os.path.join(app, "app", "dashboard", f))
    shutil.copytree(os.path.join(DASH, "static"), os.path.join(app, "app", "dashboard", "static"),
                    ignore=shutil.ignore_patterns(".*", "__pycache__"))
    shutil.copy2(os.path.join(SRC, "launch.py"), os.path.join(app, "app", "launch.py"))
    shutil.copy2(os.path.join(SRC, "README.txt"), os.path.join(app, "README.txt"))

    # 3. the starter exe with the app icon
    from PIL import Image
    ico = os.path.join(work, "traderdash.ico")
    Image.open(os.path.join(DASH, "static", "icon-512.png")).convert("RGBA").save(
        ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    rc = os.path.join(work, "icon.rc")
    with open(rc, "w") as f:
        f.write('1 ICON "%s"\n' % ico.replace("\\", "/"))
    obj = os.path.join(work, "icon.o")
    subprocess.check_call(["x86_64-w64-mingw32-windres", rc, "-O", "coff", "-o", obj])
    subprocess.check_call(["x86_64-w64-mingw32-gcc", "-municode", "-O2", "-s", "-Wall", os.path.join(SRC, "launcher.c"), obj,
                           "-o", os.path.join(app, "TraderDash.exe")])

    # 4. the zip
    zpath = os.path.join(out, "TraderDash-windows.zip")
    if os.path.exists(zpath):
        os.remove(zpath)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for base, _, files in os.walk(app):
            for f in sorted(files):
                full = os.path.join(base, f)
                z.write(full, os.path.relpath(full, work))
    print("built %s (%.1f MB)" % (zpath, os.path.getsize(zpath) / 1e6))


if __name__ == "__main__":
    main()
