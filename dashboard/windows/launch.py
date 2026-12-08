"""TraderDash for Windows: what TraderDash.exe runs.

Starts the dashboard in phone mode, keeps your keys in %LOCALAPPDATA%\\TraderDash (outside OneDrive, readable only
by your Windows account), brings over the keys saved by an older copy of the dashboard, and opens the page with the
iPhone QR code already showing. Nothing is installed; delete the folder to remove it.
"""

import glob
import os
import shutil
import socket
import sys
import threading
import time
import traceback
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8212
KEEP = (".t212.json", ".fmp.json", ".revolut.json", ".access.json", ".advice-log.json")


def data_dir():
    d = os.environ.get("TRADERDASH_DATA") or os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "TraderDash")
    os.makedirs(d, exist_ok=True)
    return d


def import_old_settings(data):
    """Copy keys saved by an earlier unzipped copy of the dashboard (start.bat), so nothing has to be typed again.
    Only files that don't exist yet are copied; the newest copy wins. The phone secret comes too: phones keep working."""
    if all(os.path.exists(os.path.join(data, f)) for f in (".t212.json", ".access.json")):
        return None
    home = os.path.expanduser("~")
    pats = ["TraderDash/dashboard", "TraderDash/*/dashboard", "Desktop/*/dashboard", "Downloads/*/dashboard",
            "Documents/*/dashboard", "OneDrive/*/dashboard", "OneDrive/*/*/dashboard", "*/dashboard"]
    cands = [os.path.join(home, p) for p in pats] + ["C:/TraderDash/dashboard", "C:/TraderDash/*/dashboard"]
    found = []
    for pat in cands:
        for d in glob.glob(pat):
            if os.path.abspath(d).startswith(HERE):
                continue
            if os.path.isfile(os.path.join(d, "server.py")) and any(os.path.isfile(os.path.join(d, f)) for f in KEEP):
                found.append(d)
    if not found:
        return None
    newest = max(found, key=lambda d: max(os.path.getmtime(os.path.join(d, f)) for f in KEEP if os.path.isfile(os.path.join(d, f))))
    copied = []
    for f in KEEP:
        src, dst = os.path.join(newest, f), os.path.join(data, f)
        if os.path.isfile(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)
            copied.append(f)
    return (newest, copied) if copied else None


def port_busy(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def open_when_ready(url, port):
    for _ in range(60):
        if port_busy(port):
            webbrowser.open(url)
            return
        time.sleep(0.25)


def main():
    data = data_dir()
    os.environ["TRADERDASH_DATA"] = data
    url = "http://127.0.0.1:%d/#/?phone=1" % PORT
    print("TraderDash  (keep this window open while you use it; close it to stop)")
    print("Your keys and settings: %s" % data)
    try:
        imp = import_old_settings(data)
        if imp:
            print("Brought over your saved settings from %s (%s)" % (imp[0], ", ".join(imp[1])))
    except OSError as e:
        print("Couldn't bring over older settings (%s). Link Trading 212 again on the Portfolio page." % e)
    if port_busy(PORT):
        print("TraderDash is already running. Opening it in your browser...")
        webbrowser.open(url)
        time.sleep(3)
        return
    print("Opening the page with the iPhone QR code. If Windows asks whether Python may use the network, allow Private networks.")
    threading.Thread(target=open_when_ready, args=(url, PORT), daemon=True).start()
    sys.path.insert(0, os.path.join(HERE, "dashboard"))
    import server  # noqa: E402 (after TRADERDASH_DATA is set: the server reads it when it loads)
    server.main(["--phone", "--port", str(PORT)])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
        print("\nTraderDash stopped because of the error above.")
        try:
            input("Press Enter to close this window.")
        except EOFError:
            pass
