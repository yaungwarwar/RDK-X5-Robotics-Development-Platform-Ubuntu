// Dashboard connection-timing regression (REM-001). Runs with Node type stripping.
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  MIN_WATCHDOG_MS,
  isDiscontinuity,
  reconnectDelayMs,
  watchdogTimeoutMs,
} from "../../frontend/src/telemetryPolicy.ts";

test("watchdog covers the full permitted backend interval range", () => {
  const cases = [
    [0.2, 10000],
    [1, 10000],
    [2.5, 10000],
    [10, 25000],
    [30, 65000],
    [60, 125000],
  ];
  for (const [interval, expected] of cases) {
    const timeout = watchdogTimeoutMs(interval);
    assert.equal(timeout, expected, `interval ${interval}`);
    // At least two full quiet periods must elapse before declaring loss.
    assert.ok(timeout >= interval * 2000 + 5000 || timeout === MIN_WATCHDOG_MS);
    assert.ok(timeout > interval * 1000, `interval ${interval} must not loop`);
  }
});

test("unknown or invalid intervals keep bounded disconnect detection", () => {
  for (const value of [undefined, null, "30", NaN, Infinity, -1, 0, 0.1, 61, 1e9]) {
    assert.equal(watchdogTimeoutMs(value), MIN_WATCHDOG_MS, String(value));
  }
});

test("exponential reconnect backoff is preserved and capped", () => {
  assert.deepEqual(
    [0, 1, 2, 3, 4, 5, 20].map(reconnectDelayMs),
    [1000, 2000, 4000, 8000, 10000, 10000, 10000],
  );
});

test("history gaps are inserted for skips, restarts and late samples only", () => {
  const t = (s) => new Date(Date.UTC(2026, 0, 1, 0, 0, s)).toISOString();
  const prev = { sequence: 10, timestamp: t(10) };
  const sample = (sequence, second, interval = 1) => ({ sequence, timestamp: t(second), interval_seconds: interval });
  assert.equal(isDiscontinuity(null, sample(1, 0)), false);
  assert.equal(isDiscontinuity(prev, sample(11, 11)), false);
  assert.equal(isDiscontinuity(prev, sample(12, 12)), true, "skipped sequence");
  assert.equal(isDiscontinuity(prev, sample(1, 14)), true, "backend restart resets sequence");
  assert.equal(isDiscontinuity(prev, sample(10, 13)), true, "same sequence, new timestamp");
  assert.equal(isDiscontinuity(prev, sample(11, 9)), true, "time moved backwards");
  assert.equal(isDiscontinuity(prev, sample(11, 14)), true, "late sample at 1 s interval");
  assert.equal(isDiscontinuity(prev, sample(11, 40, 30)), false, "on-time 30 s sample");
  assert.equal(isDiscontinuity(prev, sample(11, 70, 60)), false, "on-time 60 s sample");
});
