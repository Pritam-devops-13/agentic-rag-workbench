import { withSentryConfig } from "@sentry/nextjs/config";
import type { NextConfig } from "next";

const apiBaseUrl = process.env.API_BASE_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  // The floating "N" badge of `next dev` (route and bundler info) sits on top of the sidebar footer; it never ships in a build.
  devIndicators: false,
  // `next dev` otherwise writes an AGENTS.md into the project on every start, which then turns up in commits.
  agentRules: false,
  // Set by `next upgrade --agent=security`: `next dev` and `next build` print security-upgrade reminders for coding agents.
  experimental: { agentUpgrade: "security" },
  // Next's own gzip (the `compression` middleware) also wraps the /backend rewrite below. It writes through a gzip
  // stream that only emits when its buffer fills, so a chat answer (text/event-stream) and its keep-alive pings were
  // held until the stream ended and every browser, which asks for gzip, saw the whole answer at once. Off, the stream
  // reaches the browser chunk by chunk; the cost is that Next stops gzipping its own pages and scripts.
  compress: false,
  async rewrites() {
    return [{ source: "/backend/:path*", destination: `${apiBaseUrl}/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" }
        ]
      }
    ];
  }
};

export default withSentryConfig(nextConfig, {
  silent: !process.env.CI,
  telemetry: false,
  sourcemaps: {
    disable: !process.env.SENTRY_AUTH_TOKEN
  },
  suppressOnRouterTransitionStartWarning: true
});
