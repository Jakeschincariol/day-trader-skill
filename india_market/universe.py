"""Read NSE/BSE cash-equity security master files.
Candidate extraction only. No broker connection or order execution.
"""
import csv
import gzip
import re


class UniverseError(ValueError):
    pass


def normalize_header(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def read_master(path):
    opener = gzip.open if str(path).lower().endswith(".gz") else open
    try:
        with opener(path, "rt", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                raise UniverseError("CSV has no header: " + str(path))

            rows = [
                {
                    normalize_header(k): (v or "").strip()
                    for k, v in raw.items() if k
                }
                for raw in reader
            ]
            headers = {normalize_header(x) for x in reader.fieldnames if x}
            return headers, rows
    except (OSError, UnicodeError, csv.Error) as exc:
        raise UniverseError("Could not read %s: %s" % (path, exc))


def get_field(row, *names):
    for name in names:
        value = row.get(normalize_header(name), "")
        if value:
            return value.strip()
    return ""


def require_columns(headers, *alternatives):
    missing = []
    for choices in alternatives:
        if not any(normalize_header(x) in headers for x in choices):
            missing.append(" / ".join(choices))
    if missing:
        raise UniverseError(
            "Security master missing required columns: " + "; ".join(missing)
        )


def valid_symbol(value):
    symbol = str(value).strip().upper()
    return bool(re.fullmatch(r"[A-Z0-9&.$_-]+", symbol))


def load_nse_security_master(path):
    """Read NSE CM MII security master; retain normal-market EQ equities."""
    headers, rows = read_master(path)

    require_columns(
        headers,
        ("TckrSymb",),
        ("SctySrs",),
        ("FinInstrmNm",),
        ("ISIN",),
        ("SctyTpFlg",),
        ("PrtdToTrad",),
        ("SctyStsNrmlMkt",),
        ("ElgbItyNrmlMkt",),
        ("DelFlg",),
    )

    candidates = []
    seen = set()

    for row in rows:
        symbol = get_field(row, "TckrSymb").upper()
        series = get_field(row, "SctySrs").upper()
        instrument_type = get_field(row, "SctyTpFlg")
        permitted = get_field(row, "PrtdToTrad")
        status = get_field(row, "SctyStsNrmlMkt")
        eligible = get_field(row, "ElgbItyNrmlMkt")
        deleted = get_field(row, "DelFlg").upper()

        if series != "EQ" or instrument_type != "0":
            continue
        if permitted != "1" or eligible != "1":
            continue
        if status not in {"2", "5"} or deleted != "N":
            continue
        if not valid_symbol(symbol) or symbol in seen:
            continue

        name = get_field(row, "FinInstrmNm")
        isin = get_field(row, "ISIN")
        if not name or not isin:
            continue

        candidates.append({
            "exchange": "NSE",
            "symbol": symbol,
            "name": name,
            "isin": isin,
            "series": series,
            "master_eligible": True,
            "requires_live_eligibility_check": True,
            "paper_only": True,
        })
        seen.add(symbol)

    if not candidates:
        raise UniverseError(
            "No eligible NSE EQ equities found. Check master date and format."
        )
    return candidates


def load_bse_security_master(path):
    """Read BSE equity scrip master; retain EQ securities as candidates."""
    headers, rows = read_master(path)

    require_columns(
        headers,
        ("Scrip Code", "FinInstrmId"),
        ("Security ID", "Instrument Code", "TckrSymb"),
        ("Group Name", "SctySrs"),
        ("Scrip Name", "FinInstrmNm"),
        ("ISIN CODE", "ISIN"),
        ("Security Type Flag", "SctyTpFlg"),
    )

    candidates = []
    seen = set()

    for row in rows:
        security_type = get_field(
            row, "Security Type Flag", "SctyTpFlg"
        ).upper()
        if security_type != "EQ":
            continue

        symbol = get_field(
            row, "Security ID", "Instrument Code", "TckrSymb"
        ).upper()
        code = get_field(row, "Scrip Code", "FinInstrmId")
        name = get_field(row, "Scrip Name", "FinInstrmNm")
        isin = get_field(row, "ISIN CODE", "ISIN")
        group = get_field(row, "Group Name", "SctySrs").upper()

        if not valid_symbol(symbol) or not code or not isin or not name:
            continue
        if code in seen:
            continue

        candidates.append({
            "exchange": "BSE",
            "symbol": symbol,
            "scrip_code": code,
            "name": name,
            "isin": isin,
            "series": group,
            "master_eligible": None,
            "requires_live_eligibility_check": True,
            "paper_only": True,
        })
        seen.add(code)

    if not candidates:
        raise UniverseError(
            "No BSE EQ candidates found. Check master date and format."
        )
    return candidates

