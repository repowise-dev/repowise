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
