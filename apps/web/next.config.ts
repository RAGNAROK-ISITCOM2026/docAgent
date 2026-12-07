import { fileURLToPath } from "node:url";
import path from "node:path";
import type { NextConfig } from "next";

const here = path.dirname(fileURLToPath(import.meta.url));
// infra/docker/web.Dockerfile ships only .next/standalone; the trace root must be the repo
// root or the workspace symlink of @docagent/contracts is left behind.
const repoRoot = path.join(here, "..", "..");

// Public edge URL for WebSocket connections (browser -> edge).
// In development this defaults to http://localhost:8080.
// In production it must be set via the NEXT_PUBLIC_EDGE_URL environment variable.
const edgePublicUrl = process.env.NEXT_PUBLIC_EDGE_URL ?? (process.env.NODE_ENV === "development" ? "http://localhost:8080" : "");

const nextConfig: NextConfig = {
  output: "standalone",
  outputFileTracingRoot: repoRoot,
  // @docagent/contracts publishes TypeScript source and is linked under node_modules, which
  // Next excludes from compilation by default. It is the only workspace package — `packages/`
  // holds nothing else — and the design system lives in ./ds, so it needs no entry here.
  transpilePackages: ["@docagent/contracts"],
  // `/evaluation` reads `evaluation/baselines/*.md` off disk at request time. Next's tracer
  // follows imports, and these files are opened by path, so it would leave them out of
  // .next/standalone: the dashboard would work in dev and be empty in the image. That is the
  // failure mode `lib/evaluation/baselines.ts` walks up the tree to survive, and this is the
  // other half of it. Markdown only — nothing else in that directory is shipped.
  outputFileTracingIncludes: {
    "/evaluation": ["../../evaluation/baselines/*.md"],
    "/evaluation/[metric]": ["../../evaluation/baselines/*.md"],
  },
  // @docagent/contracts ships TypeScript source written for NodeNext, where a relative import
  // carries the emitted ".js" extension. Nothing emits here, so the bundler must map that
  // specifier back to the source file it names.
  webpack(config) {
    config.resolve.extensionAlias = {
      ".js": [".ts", ".tsx", ".js"],
      ".mjs": [".mts", ".mjs"],
    };
    return config;
  },
  reactStrictMode: true,
  poweredByHeader: false,
  // No browser source map in production: a map re-exposes server-adjacent module paths.
  productionBrowserSourceMaps: false,
  generateEtags: true,
  compress: true,
  eslint: { ignoreDuringBuilds: false },
  typescript: { ignoreBuildErrors: false },
  // Inject NEXT_PUBLIC_EDGE_URL into the client bundle
  env: {
    NEXT_PUBLIC_EDGE_URL: edgePublicUrl,
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
          { key: "Cross-Origin-Resource-Policy", value: "same-origin" },
          { key: "Cross-Origin-Embedder-Policy", value: "require-corp" },
          { key: "Origin-Agent-Cluster", value: "?1" },
          {
            key: "Permissions-Policy",
            value: [
              "accelerometer=()",
              "camera=()",
              "geolocation=()",
              "gyroscope=()",
              "magnetometer=()",
              "microphone=()",
              "payment=()",
              "usb=()",
            ].join(", "),
          },
        ],
      },
      {
        // A document surface is never cached by a shared cache: the same URL renders
        // different content per identity.
        source: "/api/:path*",
        headers: [
          { key: "Cache-Control", value: "no-store, private" },
          { key: "Vary", value: "Remote-User, Remote-Groups, Accept-Language" },
        ],
      },
    ];
  },
};

export default nextConfig;
