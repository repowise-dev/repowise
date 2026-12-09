import { NextResponse } from 'next/server';
import type { NextRequest } from 'next/server';

export async function middleware(request: NextRequest) {
  const apiUrl = process.env.REPOWISE_API_URL || "http://localhost:7337";

  if (request.nextUrl.pathname === "/") return homeRedirect(request, apiUrl);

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
 * A real redirect here never starts that page. Any failure falls through to
 * the page and its own redirect.
 */
async function homeRedirect(request: NextRequest, apiUrl: string): Promise<NextResponse> {
  const key = process.env.REPOWISE_API_KEY;
  const init: RequestInit = {
    cache: "no-store",
    ...(key ? { headers: { Authorization: `Bearer ${key}` } } : {}),
  };
  try {
    const [ws, repos] = await Promise.all([
      fetch(new URL("/api/workspace", apiUrl), init),
      fetch(new URL("/api/repos", apiUrl), init),
    ]);
    const workspace = ws.ok ? ((await ws.json()) as { is_workspace?: boolean }) : null;
    if (workspace?.is_workspace) return NextResponse.redirect(new URL("/workspace", request.url), 307);
    const list = repos.ok ? ((await repos.json()) as { id: string }[]) : null;
    if (Array.isArray(list) && list.length === 1) {
      const id = encodeURIComponent(list[0]!.id);
      return NextResponse.redirect(new URL(`/repos/${id}/overview`, request.url), 307);
    }
  } catch {
    /* API unreachable: the page decides */
  }
  return NextResponse.next();
}

export const config = {
  matcher: [
    '/',
    '/api/:path*',
    '/health',
    '/metrics'
  ],
};
