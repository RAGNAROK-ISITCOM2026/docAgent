import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";

/**
 * Static audit of the boundaries that cannot be exercised at runtime without the framework.
 * These were verified by hand once; as tests they cannot silently regress.
 */

const ROOT = new URL("../", import.meta.url);

/**
 * Application source: everything the Next build can reach, and therefore everything that could
 * put a value into a server runtime or a client bundle. The exclusions are the toolchain's own
 * files, which no build ever includes — `tests/` and `e2e/` run under `bun test` and
 * `playwright test` respectively, and `playwright.config.ts` only configures the latter.
 *
 * This is a deny list, not an allow list, on purpose: a new application directory is scanned by
 * default. An allow list would have let new code join the tree without ever being audited.
 * `next.config.ts` stays IN — it shapes the bundle and could hand a value to the browser.
 */
const NOT_APPLICATION_SOURCE = ["node_modules/", "tests/", "e2e/", "playwright.config.ts"];

async function sources(pattern = "**/*.{ts,tsx}"): Promise<string[]> {
  const found: string[] = [];
  for await (const file of new Bun.Glob(pattern).scan({ cwd: Bun.fileURLToPath(ROOT) })) {
    if (NOT_APPLICATION_SOURCE.some((prefix) => file.startsWith(prefix))) continue;
    found.push(file);
  }
  return found;
}

function read(file: string): string {
  return readFileSync(new URL(file, ROOT), "utf8");
}

const SERVER_ONLY = [
  "@/lib/env",
  "@/lib/session",
  "@/lib/bff/client",
  "@/lib/bff/server",
  "@/lib/bff/headers",
  "@/lib/bff/route",
];

describe("no secret reaches the browser", () => {
  test("the source tree was actually scanned", async () => {
    const files = await sources();
    expect(files.length).toBeGreaterThan(50);
  });

  test("the scan still covers every file that can reach a runtime or a bundle", async () => {
    // Pins the deny list from being widened into a blanket exemption: these four are exactly
    // the places a secret would be read, and the route group and the design system are where
    // the bundle is built. If one of them stops being scanned, the gate below is theatre.
    const files = await sources();
    for (const required of ["middleware.ts", "next.config.ts", "lib/env.ts", "lib/session.ts"]) {
      expect(files).toContain(required);
    }
    for (const root of ["app/", "components/", "lib/", "ds/", "hooks/"]) {
      expect(files.filter((file) => file.startsWith(root)).length).toBeGreaterThan(0);
    }
  });

  test("process.env is read in lib/env.ts and nowhere else", async () => {
    const offenders = (await sources()).filter(
      (file) => !["lib/env.ts", "lib/env.client.ts", "next.config.ts"].includes(file) && read(file).includes("process.env"),
    );
    expect(offenders).toEqual([]);
  });

  test("no NEXT_PUBLIC_* name exists except NEXT_PUBLIC_EDGE_URL", async () => {
    // The only names that may be client-visible; none is needed, so none is introduced.
    const allowed = ["NEXT_PUBLIC_EDGE_URL"];
    const offenders = (await sources()).filter((file) => {
      const src = read(file);
      return allowed.some((a) => src.includes(a)) ? false : src.includes("NEXT_PUBLIC");
    });
    expect(offenders).toEqual([]);
  });

  test("no client component imports a server-only module", async () => {
    const offenders: string[] = [];
    for (const file of await sources()) {
      const src = read(file);
      if (!src.includes('"use client"')) continue;
      for (const mod of SERVER_ONLY) {
        if (src.includes(`from "${mod}"`)) offenders.push(`${file} -> ${mod}`);
      }
      if (/from "\.{1,2}\/(server-only|env|session)"/.test(src)) offenders.push(`${file} -> relative`);
    }
    expect(offenders).toEqual([]);
  });

  test("every module holding an upstream URL or identity imports the server-only guard", () => {
    for (const file of [
      "lib/env.ts",
      "lib/session.ts",
      "lib/bff/client.ts",
      "lib/bff/headers.ts",
      "lib/bff/route.ts",
      "lib/bff/server.ts",
    ]) {
      expect(read(file), `${file} must import the guard`).toContain("server-only");
    }
  });

  test("API_INTERNAL_URL is named only in lib/env.ts", async () => {
    const offenders = (await sources()).filter(
      (file) => file !== "lib/env.ts" && read(file).includes("API_INTERNAL_URL"),
    );
    expect(offenders).toEqual([]);
  });
});

describe("no personal data in a client log or an error surface", () => {
  test("there is no console call anywhere in the app", async () => {
    const offenders = (await sources()).filter((file) => /\bconsole\s*\./.test(read(file)));
    expect(offenders).toEqual([]);
  });

  test("the upload handler does not forward the client filename", () => {
    const src = read("app/api/documents/route.ts");
    // The third argument to FormData.set is the filename sent upstream; it must be a constant.
    expect(src).toContain('outgoing.set("file", file, "upload.bin")');
    expect(src).not.toContain("file.name");
  });

  test("the error boundary never renders the error's own message", () => {
    const src = read("app/error.tsx");
    expect(src).not.toContain("error.message");
    expect(src).toContain("error.digest");
  });
});

describe("untrusted document content", () => {
  test("no HTML injection vector exists", async () => {
    const offenders = (await sources()).filter((file) =>
      /dangerouslySetInnerHTML|\.innerHTML|\beval\(|new Function\(/.test(read(file)),
    );
    expect(offenders).toEqual([]);
  });

  test("a section body is only ever rendered through the sanitizing path", async () => {
    // Every read of `.body` on contract data must be wrapped by asDisplayText, or handed to
    // DocumentText (which wraps it). A direct `{section.body}` in JSX would be a bypass.
    const offenders: string[] = [];
    for (const file of await sources("components/**/*.tsx")) {
      for (const line of read(file).split("\n")) {
        if (!/\b(section|baselineById\.get\(id\)\?|currentById\.get\(id\)\?)\.body\b/.test(line)) continue;
        const sanitized = line.includes("asDisplayText(") || line.includes("<DocumentText");
        if (!sanitized) offenders.push(`${file}: ${line.trim()}`);
      }
    }
    expect(offenders).toEqual([]);
  });

  test("an unsupported section is a gap: its body is never rendered beside it", () => {
    const src = read("components/review/ReportView.tsx");
    const start = src.indexOf('section.status === "unsupported"');
    // The branch ends at the `}` that closes the `if`, at two-space indentation.
    const branch = src.slice(start, src.indexOf("\n  }\n", start));
    expect(branch).toContain("gap");
    expect(branch).not.toContain("DocumentText");
    expect(branch).not.toContain("section.body");
  });

  test("the citation component is handed a handler, never a URL", () => {
    const src = read("components/review/Citations.tsx");
    expect(src).toContain("onSelect={onSelect}");
    expect(src).not.toContain("href");
  });

  test("document text keeps the design system's bidi isolation", () => {
    const src = read("components/DocumentText.tsx");
    expect(src).toContain("dga-untrusted-text");
    expect(src).toContain("<bdi");
  });
});

describe("the BFF does no heavy work", () => {
  test("/healthz touches no dependency, no session and no API", () => {
    const src = read("app/healthz/route.ts");
    expect(src).toContain('dynamic = "force-static"');
    expect(src).not.toContain("fetch");
    expect(src).not.toContain("Session");
    expect(src).not.toContain("call(");
  });

  test("no route handler imports a store, a broker, an OCR engine or a provider SDK", async () => {
    // A handler validates, forwards and streams. Checked on import specifiers only: the prose
    // in these files names RabbitMQ on purpose, to say who owns the durable work.
    const forbidden = /^(amqplib|pg|postgres|ioredis|redis|@qdrant|tesseract|openai|@anthropic|@aws-sdk)/;
    const offenders: string[] = [];
    for (const file of await sources("app/api/**/*.ts")) {
      for (const match of read(file).matchAll(/from\s+"([^"]+)"/g)) {
        const specifier = match[1]!;
        if (forbidden.test(specifier)) offenders.push(`${file} -> ${specifier}`);
      }
    }
    expect(offenders).toEqual([]);
  });

  test("the only streaming handler hands the body straight back", () => {
    const src = read("app/api/runs/[runId]/events/route.ts");
    expect(src).toContain("new Response(stream.body");
    // No accumulation: a buffered stream would make the handler hold the whole run.
    expect(src).not.toContain("getReader");
    expect(src).not.toContain("TextDecoder");
  });

  test("every browser request target is a same-origin /api path", async () => {
    const targets: string[] = [];
    for (const file of [...(await sources("components/**/*.tsx")), ...(await sources("hooks/*.ts"))]) {
      for (const match of read(file).matchAll(/(?:fetch|new EventSource)\(\s*[`"']([^`"']*)/g)) {
        targets.push(match[1]!);
      }
    }
    expect(targets.length).toBeGreaterThan(4);
    for (const target of targets) {
      expect(target.startsWith("/api/"), `${target} is not same-origin /api/*`).toBe(true);
    }
  });
});

describe("the standalone build contract", () => {
  test("next.config.ts keeps what web.Dockerfile requires", () => {
    const src = read("next.config.ts");
    expect(src).toContain('output: "standalone"');
    expect(src).toContain("outputFileTracingRoot");
    expect(src).toContain('transpilePackages: ["@docagent/contracts"]');
  });

  test("the CSP admits no third-party origin and no provider", () => {
    const src = read("middleware.ts");
    expect(src).toContain("connect-src 'self'");
    expect(src).toContain("frame-ancestors 'none'");
    expect(src).toContain("object-src 'none'");
    expect(src).toContain("base-uri 'none'");
    // /healthz must not depend on locale negotiation or a nonce.
    expect(src).toContain("healthz");
  });

  test("middleware deletes every client-forgeable identity header", () => {
    const src = read("middleware.ts");
    for (const header of ["remote-name", "remote-email", "x-forwarded-user", "x-forwarded-groups"]) {
      expect(src).toContain(header);
    }
  });
});
