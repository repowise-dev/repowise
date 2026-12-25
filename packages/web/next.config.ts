import path from "path";
import type { NextConfig } from "next";
import createNextIntlPlugin from "next-intl/plugin";

// i18n. The request config resolves the locale from the `NEXT_LOCALE` cookie
// on every request; there is deliberately no `/{locale}/...` prefix routing, so
// existing links, bookmarks and uptime probes keep resolving unchanged.
const withNextIntl = createNextIntlPlugin("./src/i18n/request.ts");

// On Windows a shell can start the build with a lowercase drive in its cwd
// (`c:\...`, common in VS Code terminals), while the workspace packages resolve
// through node_modules junctions to their real path with an uppercase drive.
// Webpack keys modules by path string, so the same file becomes two modules and
// the bundle ships e.g. two swr copies with separate caches. Spelling every
// resolved path's drive the way Next spells the project dir (which it derives
// from the cwd, and matches paths against) makes each file one module again.
// `scripts/check-trace-drive-casing.mjs` checks a build for this.
const projectDrive = /^[A-Za-z]:[\\/]/.test(__dirname) ? __dirname[0] : undefined;
const matchProjectDrive = {
  apply(resolver: {
    getHook(name: "result"): {
      tap(name: string, fn: (request: { path?: string | false }) => void): void;
    };
  }) {
    resolver.getHook("result").tap("MatchProjectDrive", (request) => {
      const p = request.path;
      // Same drive, other casing only: `c:\x` -> `C:\x` (or back). Other drives are left alone.
      const otherCasing =
        typeof p === "string" &&
        p[1] === ":" &&
        p[0] !== projectDrive &&
        p[0].toUpperCase() === projectDrive?.toUpperCase();
      if (otherCasing) {
        request.path = projectDrive + p.slice(1);
      }
    });
  },
};

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  outputFileTracingRoot: path.join(__dirname, "../../"),
  transpilePackages: ["@repowise-dev/ui", "@repowise-dev/types", "@repowise-dev/api-client"],
  experimental: {
    optimizePackageImports: ["lucide-react", "recharts"],
    // middleware.ts rewrites /api/* to the API, and Next proxies that rewrite
    // with a 30 s socket idle timeout by default. A model call (report
    // rewrite, chat before its first token, decision mining) can stay silent
    // longer, and the proxy then hangs up while the API still finishes the
    // work. Ten minutes covers any one model call; it is an idle timeout, so
    // a stream that keeps sending is never cut. This config is serialized into
    // the standalone server.js that `repowise serve` runs.
    proxyTimeout: 10 * 60 * 1000,
  },
  // The workspace packages (@repowise-dev/types, @repowise-dev/ui,
  // @repowise-dev/api-client) are ESM
  // ("type": "module") and their barrel files re-export with explicit ".js"
  // specifiers (e.g. export * from "./graph.js") that point at ".ts" sources.
  // Webpack needs an extension alias to map those ".js" specifiers back to the
  // real ".ts"/".tsx" files when it transpiles these packages inline; without
  // it, any value import of a barrel entry fails to resolve at build time.
  webpack(config) {
    config.resolve.extensionAlias = {
      ...config.resolve.extensionAlias,
      ".js": [".ts", ".tsx", ".js", ".jsx"],
      ".jsx": [".tsx", ".jsx"],
    };
    if (projectDrive) {
      config.resolve.plugins = [...(config.resolve.plugins ?? []), matchProjectDrive];
    }
    return config;
  },
  // The workspace report's address before; kept for links people saved.
  async redirects() {
    return [{ source: "/workspace/estate", destination: "/workspace/report", permanent: false }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
        ],
      },
    ];
  },
  images: {
    unoptimized: true,
  },
};

export default withNextIntl(nextConfig);
