"""One small exception family so callers can catch IndiaMarketError."""


class IndiaMarketError(Exception):
    """Base class for every error raised by this package."""


class ClockError(IndiaMarketError):
    pass


class ClockConfigError(ClockError, ValueError):
    """A clock that is missing or unusable where the code needs one (a gate or a gated ledger being built)."""


class MoneyError(IndiaMarketError):
    pass


class SymbolError(IndiaMarketError):
    """A ticker that cannot be used. `code` says why (BAD_SYMBOL, DERIVATIVE)."""

    def __init__(self, message, code="BAD_SYMBOL"):
        IndiaMarketError.__init__(self, message)
        self.code = code


class CalendarError(IndiaMarketError):
    pass


class InstrumentError(IndiaMarketError):
    pass


class UnknownInstrument(InstrumentError):
    pass


class ChargesError(IndiaMarketError):
    pass


class LedgerError(IndiaMarketError):
    pass


class LedgerIntegrityError(LedgerError):
    """The ledger file is internally inconsistent, malformed or edited. It is refused, never repaired silently."""


class LegacyLedgerError(LedgerError):
    """A change was attempted on a legacy (pre-integrity) ledger file, which is read-only until it is migrated."""


class UngatedHistoryError(LedgerError):
    """The ledger holds trades that were recorded without the risk gate and the authoritative clock."""


class ReadOnlySessionError(IndiaMarketError):
    """A file write was attempted in a read-only session (one started with --now). Nothing was written."""


class ReadOnlyLedgerError(LedgerError):
    """A change was attempted on a read-only ledger (a session started with --now). Nothing was changed."""


class OrderRejected(LedgerError):
    """A simulated order the ledger refused. Nothing was changed.

    `code` is a stable machine-readable reason, `reason` the plain-English one.
    """

    def __init__(self, code, reason):
        LedgerError.__init__(self, "%s: %s" % (code, reason))
        self.code = code
        self.reason = reason


class SettingsError(IndiaMarketError):
    pass


class StoreError(IndiaMarketError):
    pass


class SizingRefused(IndiaMarketError):
    """A trade the budget will not size. `code` is stable, `reason` is plain English."""

    def __init__(self, code, reason, detail=None):
        IndiaMarketError.__init__(self, "%s: %s" % (code, reason))
        self.code = code
        self.reason = reason
        self.detail = detail      # the sizing worked out so far, when there is something to show


class ChainlessLedgerError(LegacyLedgerError):
    """A change was attempted on a ledger file with integrity records but no hash chain and journal (written
    before Phase B). It is read-only until it is migrated explicitly."""


class JournalCorruptError(LedgerIntegrityError):
    """The journal is malformed, edited, reordered or its hash chain does not hold. Never repaired silently."""


class JournalMismatchError(LedgerIntegrityError):
    """The snapshot and the journal disagree (snapshot ahead of the journal, edited, journal missing...)."""


class StaleLedgerError(LedgerError):
    """The ledger changed on disk since this session loaded it. Nothing was written; reload and try again."""


class LedgerBusyError(LedgerError):
    """Another session holds the ledger's commit lock and did not release it in time. Nothing was written."""


class RecoveryRequiredError(LedgerError):
    """The journal and snapshot are in a documented crash state that needs the explicit `recover` command."""


class LedgerCommitError(LedgerError, OSError):
    """A save did not complete. The message says whether anything reached the journal."""
