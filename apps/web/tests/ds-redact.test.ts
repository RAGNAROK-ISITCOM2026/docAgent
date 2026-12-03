import { describe, expect, it } from "bun:test";

import { redactSecrets, containsSecretShape, SECRET_MASK } from "../ds/safety/redact.ts";
import { formatDocumentRef, formatLocator, formatSourceHash, isCitable } from "../ds/safety/reference.ts";

/** Synthetic, structurally valid, never-real values. No real credential appears
 *  in this repository, and nothing here is logged. */
const FAKE = {
  openai: `sk-${"A1b2C3d4E5f6G7h8I9j0"}`,
  anthropic: `sk-ant-${"A1b2C3d4E5f6G7h8I9j0"}`,
  google: `AIza${"A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5"}`,
  github: `ghp_${"A1b2C3d4E5f6G7h8I9j0abcdef"}`,
  aws: "AKIAIOSFODNN7EXAMPLE",
  bearer: `Bearer ${"A1b2C3d4E5f6G7h8I9j0K1l2"}`,
  jwt: "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r",
  assignment: "api_key = hunter2hunter2",
  email: "reviewer.one@example.org",
  arabicEmail: "مراجع@example.org",
};

describe("redactSecrets", () => {
  for (const [name, value] of Object.entries(FAKE)) {
    it(`masks a ${name}-shaped run`, () => {
      const { text, redacted } = redactSecrets(`before ${value} after`);
      expect(redacted).toBe(true);
      expect(text).toContain(SECRET_MASK);
      expect(text).not.toContain(value);
    });
  }

  it("leaves ordinary document prose untouched", () => {
    const prose = "Le contrat prend effet le 1 janvier 2026.";
    expect(redactSecrets(prose)).toEqual({ text: prose, redacted: false });
  });

  it("leaves Arabic prose untouched", () => {
    const prose = "يسري العقد من 2026.";
    expect(redactSecrets(prose)).toEqual({ text: prose, redacted: false });
  });

  it("masks every occurrence, not just the first", () => {
    const { text } = redactSecrets(`${FAKE.email} and ${FAKE.openai} and ${FAKE.email}`);
    expect(text).not.toMatch(/example\.org/);
    expect(text.split(SECRET_MASK)).toHaveLength(4);
  });

  it("is stable across calls (module-level global regexes do not keep state)", () => {
    const input = `${FAKE.openai} ${FAKE.email}`;
    expect(redactSecrets(input).text).toBe(redactSecrets(input).text);
    expect(containsSecretShape(input)).toBe(true);
  });
});

const PROVENANCE = {
  document_id: "doc-0123456789abcdef",
  version_id: "ver-0123456789abcdef",
  source_hash: `sha256:${"a".repeat(64)}`,
  page_number: 12,
  block_id: "blk-0123456789",
};

describe("document reference formatting", () => {
  it("renders an opaque reference, never a filename", () => {
    const ref = formatDocumentRef(PROVENANCE);
    expect(ref).toBe("doc:doc-0123… v:ver-0123…");
    expect(ref).not.toMatch(/\.(pdf|docx|png|jpe?g|tiff)$/i);
  });

  it("renders the page and block locator", () => {
    expect(formatLocator(PROVENANCE)).toBe("p.12 / b:blk-0123…");
  });

  it("shows a short, comparable source hash", () => {
    expect(formatSourceHash(PROVENANCE.source_hash)).toBe("a".repeat(12));
  });
});

describe("isCitable", () => {
  it("accepts complete provenance", () => {
    expect(isCitable(PROVENANCE)).toBe(true);
  });

  for (const missing of ["document_id", "version_id", "page_number", "block_id"] as const) {
    it(`refuses provenance without ${missing}`, () => {
      const partial = { ...PROVENANCE, [missing]: missing === "page_number" ? 0 : "" };
      expect(isCitable(partial)).toBe(false);
    });
  }

  it("refuses null and undefined", () => {
    expect(isCitable(null)).toBe(false);
    expect(isCitable(undefined)).toBe(false);
  });

  it("refuses a page number below 1 or non-integer", () => {
    expect(isCitable({ ...PROVENANCE, page_number: 0 })).toBe(false);
    expect(isCitable({ ...PROVENANCE, page_number: 1.5 })).toBe(false);
  });
});
