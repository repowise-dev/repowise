/**
 * The credential of whoever asked for the page being rendered.
 *
 * Behind a sign-in proxy every request carries the signed-in user's bearer.
 * The browser's own `/api/*` calls pass it on through the rewrite in
 * `middleware.ts`; reads made while rendering on the server do the same here,
 * so a page shows what its reader may see. Other schemes (a proxy's basic
 * auth) are not for the API and are left alone.
 */
export function callerBearer(headers: Pick<Headers, "get">): string | null {
  // The scheme is case-insensitive in HTTP; the API reads it as `Bearer `.
  const token = /^Bearer\s+(\S+)\s*$/i.exec(headers.get("authorization") ?? "")?.[1];
  return token ? `Bearer ${token}` : null;
}

/**
 * *init* carrying *bearer* in place of the server's own key. Never stored in
 * the fetch cache: one reader's answer must not render another's page.
 */
export function asCaller(init: RequestInit | undefined, bearer: string): RequestInit {
  const headers = new Headers(init?.headers);
  headers.set("Authorization", bearer);
  const { next: _next, ...rest } = init ?? {};
  return { ...rest, headers, cache: "no-store" };
}

/**
 * *init* naming the reader's `Host` in `X-Forwarded-Host`, as the `/api/*`
 * rewrite does for the browser's own calls. A keyless API refuses a name that
 * could be DNS-rebound, so a page rendered for such a name reads nothing. The
 * header is part of the fetch cache key, so one name's answer never serves
 * another's.
 */
export function asReaderHost(init: RequestInit | undefined, host: string | null): RequestInit {
  if (!host) return init ?? {};
  const headers = new Headers(init?.headers);
  headers.set("X-Forwarded-Host", host);
  return { ...init, headers };
}
