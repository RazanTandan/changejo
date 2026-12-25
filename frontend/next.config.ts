import type { NextConfig } from "next";

const isDev = process.env.NODE_ENV === "development";

// Content-Security-Policy: the browser may only load code, styles, and data
// from this app itself. Page text from monitored sites is only ever shown as
// text, but this is a second line of defense. ('unsafe-inline' scripts are
// needed by Next.js without nonces; 'unsafe-eval' only for the dev server.)
const contentSecurityPolicy = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self'",
  `connect-src 'self'${isDev ? " ws: wss:" : ""}`,
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

const apiDocsPolicy = [
  "default-src 'self'",
  "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
  "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
  "img-src 'self' data: https://fastapi.tiangolo.com",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "frame-ancestors 'none'",
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: contentSecurityPolicy },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  // Opening a monitored page from here does not tell it where you came from.
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
];

const nextConfig: NextConfig = {
  // Docker builds (see Dockerfile) produce a minimal self-contained server in
  // .next/standalone. Normal builds stay as they are, so `next start` works.
  output: process.env.CHANGEJO_STANDALONE === "1" ? "standalone" : undefined,
  cacheComponents: true,
  partialPrefetching: true,
  poweredByHeader: false,
  async headers() {
    const rules = [{ source: "/:path*", headers: securityHeaders }];
    if (isDev) {
      // The backend's interactive API docs (development only) load Swagger UI from a
      // CDN. Later rules override earlier ones for the same header.
      rules.push({
        source: "/api/docs",
        headers: [{ key: "Content-Security-Policy", value: apiDocsPolicy }],
      });
    }
    return rules;
  },
};

export default nextConfig;
