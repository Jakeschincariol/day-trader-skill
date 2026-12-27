"""Small JSON state files (orders, risk verdicts, decisions): atomic writes, credentials refused."""

import json
import os
import tempfile

from .errors import LedgerError, StoreError
from .ledger import _encode, _scan_for_credentials


def read_json(path, what, missing_ok=False):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise StoreError("%s not found: %s" % (what, path))
    except (OSError, ValueError) as exc:
        raise StoreError("cannot read %s (%s): %s" % (what, path, exc))
    try:
        _scan_for_credentials(data)
    except LedgerError as exc:
        raise StoreError("%s: %s" % (what, exc))
    return data


def write_json(path, obj):
    """Atomic write, owner-only permissions. Decimals are written as strings."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".state-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(_encode(obj), fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def publish_file(path, data):
    """Atomic write of bytes, owner-only permissions: a temporary file, flushed, then renamed over `path`."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".import-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def jsonable(obj):
    """Decimals as strings, so a result can be printed or saved as JSON."""
    return _encode(obj)
