"""Shared India (NSE) market module for the paper-trading assistant.

Standard library only. Nothing in this package opens a network connection,
holds a credential or can place a real order: it is a calculator, a calendar
and a local paper ledger. See README.md in this folder.
"""

__version__ = "0.1.0"

# A constant, not a switch: there is no code path in this package that can
# leave paper mode. Tests assert that no setting for it exists.
PAPER_ONLY = True
