// Pure connection-timing policy, kept dependency-free so it can be unit tested.

// Backend Settings bound interval_seconds to 0.2–60 s (backend/app/config/settings.py).
export const MIN_INTERVAL_SECONDS = 0.2;
export const MAX_INTERVAL_SECONDS = 60;
// Floor preserves the historical 10 s detection for the default 1 s interval.
export const MIN_WATCHDOG_MS = 10000;
// Allow two missed server pushes plus scheduling/proxy margin before declaring loss.
export const WATCHDOG_INTERVAL_MULTIPLIER = 2;
export const WATCHDOG_MARGIN_MS = 5000;

// Interval used before any valid sample has been accepted on this page.
export function boundedInterval(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  if (value < MIN_INTERVAL_SECONDS || value > MAX_INTERVAL_SECONDS) return null;
  return value;
}

// Silence allowed on an open socket before it is closed as lost.
// Unknown or out-of-range intervals use the floor rather than an unbounded wait,
// so a malformed advertisement can never disable disconnect detection.
export function watchdogTimeoutMs(intervalSeconds: unknown): number {
  const interval = boundedInterval(intervalSeconds);
  if (interval === null) return MIN_WATCHDOG_MS;
  return Math.max(
    MIN_WATCHDOG_MS,
    Math.round(
      interval * 1000 * WATCHDOG_INTERVAL_MULTIPLIER + WATCHDOG_MARGIN_MS,
    ),
  );
}

export function reconnectDelayMs(attempt: number): number {
  return Math.min(1000 * 2 ** Math.max(0, attempt), 10000);
}

// A gap is genuine when sequences were skipped, the backend restarted
// (sequence moved backwards) or samples arrived too far apart.
export function isDiscontinuity(
  previous: { sequence: number; timestamp: string } | null,
  next: { sequence: number; timestamp: string; interval_seconds: number },
): boolean {
  if (previous === null) return false;
  const elapsed = Date.parse(next.timestamp) - Date.parse(previous.timestamp);
  return (
    next.sequence > previous.sequence + 1 ||
    next.sequence <= previous.sequence ||
    elapsed < 0 ||
    elapsed > Math.max(2500, next.interval_seconds * 2500)
  );
}
