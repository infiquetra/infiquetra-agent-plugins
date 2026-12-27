// Fresh rule-test target for saga.silent-skip-return-empty. Never executed; only scanned.

function detectLedgersDropsArray(): string[] {
  try {
    return parseLedgers();
  // ruleid: saga.silent-skip-return-empty
  } catch (err) {
    return [];
  }
}

function detectLedgersDropsObject(): Record<string, string> {
  try {
    return loadIndex();
  // ruleid: saga.silent-skip-return-empty
  } catch {
    return {};
  }
}

function detectLedgersLogsFailure(): string[] {
  try {
    return parseLedgers();
  // ok: saga.silent-skip-return-empty
  } catch (err) {
    console.warn("malformed ledger", err);
    return [];
  }
}

function detectLedgersRethrows(): string[] {
  try {
    return parseLedgers();
  // ok: saga.silent-skip-return-empty
  } catch (err) {
    throw err;
  }
}
