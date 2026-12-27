"""Fresh rule-test target for saga.silent-skip-return-empty. Never executed; only scanned."""


def detect_ledgers_drops_list():
    try:
        return parse_ledgers()
    # ruleid: saga.silent-skip-return-empty
    except ValueError:
        return []


def detect_ledgers_drops_dict():
    try:
        return load_index()
    # ruleid: saga.silent-skip-return-empty
    except KeyError:
        return {}


def detect_ledgers_drops_inline():
    try:
        return load_set()
    # ruleid: saga.silent-skip-return-empty
    except OSError: return set()


def detect_ledgers_logs_failure():
    try:
        return parse_ledgers()
    # ok: saga.silent-skip-return-empty
    except ValueError as exc:
        log("malformed ledger", exc)
        return []


def detect_ledgers_reraises():
    try:
        return parse_ledgers()
    # ok: saga.silent-skip-return-empty
    except ValueError:
        raise


def detect_ledgers_returns_none():
    try:
        return parse_ledgers()
    # ok: saga.silent-skip-return-empty
    except ValueError:
        return None
