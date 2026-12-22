import { NextResponse } from 'next/server';
import type { NextRequest } from 'next/server';
import { asReaderHost, callerBearer } from './lib/api/caller-credential';

export async function middleware(request: NextRequest) {
  const apiUrl = process.env.REPOWISE_API_URL || "http://localhost:7337";

  if (request.nextUrl.pathname === "/") return homeRedirect(request);

  // Construct the destination URL using the runtime API base URL
  const destination = new URL(
    request.nextUrl.pathname + request.nextUrl.search,
    apiUrl
  );

  return NextResponse.rewrite(destination);
}

/**
 * Where `/` goes before any page renders: `/workspace` in workspace mode, the
 * one repository's overview when there is exactly one, else the dashboard.
 * The page keeps the same rule, but the root loading boundary has streamed by
 * the time it runs, so its redirect lands inside a rendered page, and the app
 * router threw React error #310 swapping it out on a dark-theme load of `/`.
 * A real redirect here never starts that page. It reads the same API the
 * page's server client does; a failure or a slow answer (over
 * HOME_LOOKUP_MS) falls through to the page and its own redirect.
 */
async function homeRedirect(request: NextRequest): Promise<NextResponse> {
  const base = (
    process.env.REPOWISE_API_URL || process.env.NEXT_PUBLIC_REPOWISE_API_URL || "http://localhost:7337"
  ).replace(/\/+$/, "");
  const key = process.env.REPOWISE_API_KEY;
  // The reader's own bearer first, as in the page's server client.
  const credential = callerBearer(request.headers) ?? (key ? `Bearer ${key}` : null);
  const read = async <T,>(path: string): Promise<T | null> => {
    // The reader's Host goes along, as on the /api rewrite, so a keyless API
    // refuses a rebound name here too rather than redirect it to a repo id.
    const init = asReaderHost(
      {
        cache: "no-store",
        signal: AbortSignal.timeout(HOME_LOOKUP_MS),
        ...(credential ? { headers: { Authorization: credential } } : {}),
      },
      request.headers.get("host") ?? request.nextUrl.host,
    );
    const res = await fetch(`${base}${path}`, init);
    return res.ok ? ((await res.json()) as T) : null;
  };
  const to = (pathname: string) => {
    // Cloned, so a configured basePath stays on the destination.
    const url = request.nextUrl.clone();
    url.pathname = pathname;
    url.search = "";
    return NextResponse.redirect(url, 307);
  };
  try {
    const workspace = await read<{ is_workspace?: boolean }>("/api/workspace");
    if (workspace?.is_workspace) return to("/workspace");
    const repos = await read<{ id: string }[]>("/api/repos");
    if (Array.isArray(repos) && repos.length === 1) return to(`/repos/${encodeURIComponent(repos[0]!.id)}/overview`);
  } catch {
    /* API unreachable or slow: the page decides */
  }
  return NextResponse.next();
}

/** How long `/` waits on each API read before leaving the redirect to the page. */
const HOME_LOOKUP_MS = 2000;

export const config = {
  matcher: [
    '/',
    '/api/:path*',
    '/health',
    '/metrics'
  ],
};
