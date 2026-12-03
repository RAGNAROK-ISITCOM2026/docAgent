import { fileURLToPath } from "node:url";
import path from "node:path";
import type { NextConfig } from "next";

const here = path.dirname(fileURLToPath(import.meta.url));
// infra/docker/web.Dockerfile ships only .next/standalone; the trace root must be the repo
// root or the workspace symlinks of @docagent/ui and @docagent/contracts are left behind.
const repoRoot = path.join(here, "..", "..");

const nextConfig: NextConfig = {
  output: "standalone",
  outputFileTracingRoot: repoRoot,
  // @docagent/contracts publishes TypeScript source and is linked under node_modules, which
  // Next excludes from compilation by default. The design system now lives in ./ds and needs
  // no entry here.
  transpilePackages: ["@docagent/contracts"],
  // @docagent/ui and @docagent/contracts ship TypeScript source written for NodeNext, where a
  // relative import carries the emitted ".js" extension. Nothing emits here, so the bundler must
  // map that specifier back to the source file it names.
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
