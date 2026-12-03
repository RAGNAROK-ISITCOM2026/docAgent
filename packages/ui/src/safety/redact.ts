/** Last-line defence for text that came out of a document or an LLM.
 *
 *  The server is supposed to never hand a key, token or email to the browser.
 *  This masks them anyway, because an OCR passage can legitimately *contain*
 *  such a string and a UI must not be the thing that discloses it. Masking is
 *  display-only: the value is never logged, and nothing here is a substitute
 *  for server-side filtering. */

const PATTERNS: readonly RegExp[] = [
  // Email addresses: personal data, never shown raw.
  /[\p{L}\p{N}._%+-]+@[\p{L}\p{N}.-]+\.[\p{L}]{2,}/gu,
  // Common provider key prefixes (OpenAI, Anthropic, Google, GitHub, Slack, AWS).
  /\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}/g,
  /\bsk-ant-[A-Za-z0-9_-]{16,}/g,
  /\bAIza[0-9A-Za-z_-]{30,}/g,
  /\bgh[pousr]_[A-Za-z0-9]{20,}/g,
  /\bxox[abprs]-[A-Za-z0-9-]{10,}/g,
  /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g,
  // Bearer tokens and JWTs.
  /\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*/gi,
  /\bey[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/g,
  // `api_key = ...` / `password: ...` assignments.
  /\b(?:api[_-]?key|secret|password|passwd|token)\b\s*[:=]\s*\S{6,}/gi,
];

export const SECRET_MASK = "██████";

export interface RedactionResult {
  readonly text: string;
  readonly redacted: boolean;
}

/** Replaces every secret-shaped and email-shaped run with an opaque mask. */
export function redactSecrets(input: string): RedactionResult {
  let text = input;
  for (const pattern of PATTERNS) {
    // Fresh lastIndex per call: these literals are module-level and global.
    pattern.lastIndex = 0;
    text = text.replace(pattern, SECRET_MASK);
  }
  return { text, redacted: text !== input };
}

export const containsSecretShape = (input: string): boolean => redactSecrets(input).redacted;
