/**
 * Error-to-copy mapping shared by every surface that shows a failure to the
 * user. Raw `error.message` leaks implementation detail ("TypeError: Failed
 * to fetch", "[object Object]"); this keeps server-provided messages, which
 * are written for users, and translates the technical ones.
 */

const NETWORK_RE = /failed to fetch|network ?error|fetch failed|load failed|ECONNREFUSED|ERR_CONNECTION/i;
const ABORT_RE = /\baborted?\b|abort ?error/i;

export const DEFAULT_ERROR_MESSAGE = "Something went wrong. Please try again.";

export function toFriendlyMessage(
  error: unknown,
  fallback: string = DEFAULT_ERROR_MESSAGE,
): string {
  // Anything message-shaped counts (DOMException is not an Error everywhere).
  const raw =
    typeof error === "string"
      ? error
      : typeof (error as { message?: unknown } | null)?.message === "string"
        ? (error as { message: string }).message
        : "";
  if (!raw || raw === "[object Object]") return fallback;
  if (NETWORK_RE.test(raw)) {
    return "Could not reach the server. Check that it is running and try again.";
  }
  if (ABORT_RE.test(raw)) return "The request was cancelled.";
  // Drop a leaked error-class or status prefix; the message itself is usually usable.
  const cleaned = raw.replace(/^(?:[A-Z][a-zA-Z]*Error|Error|API error \d+):\s*/, "").trim();
  return cleaned || fallback;
}

/** Whether a request failed because the server has no such thing (HTTP 404). */
export function isNotFound(error: unknown): boolean {
  return (error as { status?: unknown } | null | undefined)?.status === 404;
}
