/**
 * Configures the shared @repowise-dev/api-client package with this app's
 * base URL and auth token resolution, then re-exports what the rest of the
 * app still imports from "@/lib/api/client" (ApiClientError).
 *
 * Runs as a side effect the first time any "@/lib/api/*" module is imported
 * (every domain module below imports this file first), which matches the
 * timing of the module-level singleton this replaced.
 *
 * Base URL: NEXT_PUBLIC_REPOWISE_API_URL (default: empty string, meaning
 * requests go to the same origin, proxied by the Next.js rewrite).
 *
 * API key: read from localStorage in the browser (set by the settings page).
 * On the server, the bearer of the request being rendered, else
 * REPOWISE_API_KEY. Never a NEXT_PUBLIC_ variable: Next.js inlines those into
 * browser bundles.
 */

import { configureApiClient } from "@repowise-dev/api-client";
import { asCaller, callerBearer } from "./caller-credential";

// Client-side: empty string → relative requests proxied via Next.js rewrites.
// Server-side: use REPOWISE_API_URL (the backend) since server `fetch` bypasses rewrites.
const BASE_URL =
  typeof window !== "undefined"
    ? (process.env.NEXT_PUBLIC_REPOWISE_API_URL ?? "")
    : (process.env.REPOWISE_API_URL || process.env.NEXT_PUBLIC_REPOWISE_API_URL || "http://localhost:7337");

function getApiKey(): string | null {
  // In browser: check localStorage (set by settings page)
  if (typeof window !== "undefined") {
    return localStorage.getItem("repowise_api_key") ?? null;
  }
  // In server components: use env var
  return process.env.REPOWISE_API_KEY ?? null;
}

// A request that arrived with its own bearer is answered with that bearer, not
// the server's key. `next/headers` exists only on the server, so it is loaded
// behind the `window` check, which the client build drops.
const serverFetch: typeof fetch = async (input, init) => {
  const { headers } = await import("next/headers");
  const bearer = callerBearer(await headers());
  return fetch(input, bearer ? asCaller(init, bearer) : init);
};

configureApiClient({
  baseUrl: BASE_URL,
  token: getApiKey,
  ...(typeof window === "undefined" ? { fetch: serverFetch } : {}),
});

export { ApiClientError } from "@repowise-dev/api-client";
