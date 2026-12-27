"""Fresh rule-test target for saga.swallowed-error-return-ok. Never executed; only scanned."""

import sys


def gate_returns_true():
    try:
        return run_gate()
    # ruleid: saga.swallowed-error-return-ok
    except RuntimeError:
        return True


def gate_exits_zero():
    try:
        run_gate()
    # ruleid: saga.swallowed-error-return-ok
    except ValueError:
        sys.exit(0)


def gate_returns_ok_dict():
    try:
        return run_gate()
    # ruleid: saga.swallowed-error-return-ok
    except OSError:
        return {"passed": True}


def gate_returns_false():
    try:
        return run_gate()
    # ok: saga.swallowed-error-return-ok
    except RuntimeError:
        return False


def gate_logs_and_returns_default():
    try:
        return run_gate()
    # ok: saga.swallowed-error-return-ok
    except RuntimeError as exc:
        log("gate failed", exc)
        return True


def gate_exits_nonzero():
    try:
        run_gate()
    # ok: saga.swallowed-error-return-ok
    except ValueError:
        sys.exit(1)
