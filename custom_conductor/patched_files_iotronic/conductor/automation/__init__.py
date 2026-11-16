"""Automated actions: rules that react to digital-twin changes.

Design: docs/Automated_Actions.md in the s4t repository.

    engine.py    pure rule logic (validation, conditions, trigger state,
                 templates, targets). No I/O: imported by the API for
                 validation and unit tested without a conductor.
    service.py   the conductor runtime: event listener, timers, sweep,
                 approvals, run bookkeeping.
    executor.py  carries out one run's actions on the boards.
"""
