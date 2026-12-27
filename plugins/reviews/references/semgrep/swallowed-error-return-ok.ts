// Fresh rule-test target for saga.swallowed-error-return-ok. Never executed; only scanned.

function gateReturnsTrue(): boolean {
  try {
    return runGate();
  // ruleid: saga.swallowed-error-return-ok
  } catch (err) {
    return true;
  }
}

function gateExitsZero(): void {
  try {
    runGate();
  // ruleid: saga.swallowed-error-return-ok
  } catch {
    process.exit(0);
  }
}

function gateReturnsOkObject(): { passed: boolean } {
  try {
    return runGateObj();
  // ruleid: saga.swallowed-error-return-ok
  } catch (err) {
    return { passed: true };
  }
}

function gateReturnsFalse(): boolean {
  try {
    return runGate();
  // ok: saga.swallowed-error-return-ok
  } catch (err) {
    return false;
  }
}

function gateLogsBeforeFallback(): boolean {
  try {
    return runGate();
  // ok: saga.swallowed-error-return-ok
  } catch (err) {
    console.error(err);
    return true;
  }
}

function gateExitsNonZero(): void {
  try {
    runGate();
  // ok: saga.swallowed-error-return-ok
  } catch (err) {
    process.exit(1);
  }
}
