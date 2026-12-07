/** Client-safe environment variables.
 *
 * This module is safe to import from client components. It only reads variables
 * that are explicitly prefixed with NEXT_PUBLIC_ and are therefore safe to
 * include in the client bundle.
 */

import "./server-only";

// Read at call time, not at module load: the image is built without any value.
function read(name: string): string | undefined {
  if (typeof window !== "undefined") {
    // Client-side: read from window.__ENV__ injected by next.config.js
    return (window as any).__ENV__?.[name];
  }
  // Server-side (during SSR): read from process.env through lib/env.ts
  const value = process.env[name];
  return value && value.length > 0 ? value : undefined;
}

export class ConfigError extends Error {
  readonly variable: string;

  constructor(variable: string) {
    super(`missing_configuration:${variable}`);
    this.variable = variable;
  }
}

/** Public edge URL for WebSocket connections (browser -> edge). */
export function getEdgeUrl(): string {
  const raw = read("NEXT_PUBLIC_EDGE_URL") ?? (typeof window !== "undefined" ? "http://localhost:8080" : "");
  if (!raw) throw new ConfigError("NEXT_PUBLIC_EDGE_URL");
  const url = new URL(raw);
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new ConfigError("NEXT_PUBLIC_EDGE_URL");
  }
  return url.toString().replace(/\/+$/, "");
}
