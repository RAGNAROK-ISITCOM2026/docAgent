import { strict as assert } from "node:assert";
import { test } from "node:test";
import { errorBody, messageKeyFor, toSafeError } from "../lib/bff/errors.ts";

const CORRELATION = "corr-0001-abcd";

test("maps a known contract code to its catalogue key", () => {
  assert.equal(messageKeyFor("authorization_denied"), "error.authorization_denied");
  assert.equal(messageKeyFor("back_pressure_active"), "error.back_pressure_active");
});

test("an unknown code degrades to a generic key instead of being echoed", () => {
  assert.equal(messageKeyFor("something_new"), "error.unexpected");
  assert.equal(messageKeyFor(""), "error.unexpected");
});

test("carries the upstream code, retryable flag and correlation id", () => {
  const safe = toSafeError(
    403,
    {
      code: "authorization_denied",
      message: "denied",
      retryable: false,
      correlation_id: "upstream-corr-01",
    },
    CORRELATION,
  );
  assert.equal(safe.code, "authorization_denied");
  assert.equal(safe.messageKey, "error.authorization_denied");
  assert.equal(safe.correlationId, "upstream-corr-01");
  assert.equal(safe.retryable, false);
  assert.equal(safe.status, 403);
});

test("the upstream message never reaches the client body", () => {
  // The contract calls `message` client-safe; the BFF still does not forward it. A UI that
  // renders an upstream string will eventually render content.
  const leaky = {
    code: "validation_failed",
    message: "le contrat de Jean Dupont (contrat.pdf) ligne 4 est invalide",
    retryable: false,
    correlation_id: CORRELATION,
    details: { field: "sensitivity" },
  };
  const body = errorBody(toSafeError(400, leaky, CORRELATION));
  const serialised = JSON.stringify(body);

  assert.equal("message" in body, false);
  assert.equal("details" in body, false);
  for (const leak of ["Jean", "Dupont", "contrat.pdf", "ligne 4"]) {
    assert.equal(serialised.includes(leak), false, `client body leaked ${leak}`);
  }
  assert.deepEqual(Object.keys(body).sort(), [
    "code",
    "correlation_id",
    "message_key",
    "retryable",
  ]);
});

test("forwards retry_after_seconds so back-pressure can be honoured", () => {
  const safe = toSafeError(
    429,
    {
      code: "back_pressure_active",
      message: "queue full",
      retryable: true,
      correlation_id: CORRELATION,
      retry_after_seconds: 30,
    },
    CORRELATION,
  );
  assert.equal(safe.retryAfterSeconds, 30);
  assert.equal(errorBody(safe).retry_after_seconds, 30);
});

test("a non-envelope upstream body becomes a generic error, not a passthrough", () => {
  for (const body of [null, "boom", 500, [], { unexpected: true }, { code: 7 }]) {
    const safe = toSafeError(500, body, CORRELATION);
    assert.equal(safe.code, "internal_error");
    assert.equal(safe.messageKey, "error.internal_error");
    assert.equal(safe.correlationId, CORRELATION);
    assert.equal(safe.retryable, true);
  }
});

test("a 404 with no envelope stays a not_found, and is not retryable", () => {
  const safe = toSafeError(404, null, CORRELATION);
  assert.equal(safe.code, "not_found");
  assert.equal(safe.retryable, false);
});

test("a raw HTML or stack-trace body cannot survive into the client body", () => {
  const html = "<html><pre>Traceback: /srv/api/app/main.py line 42</pre></html>";
  const serialised = JSON.stringify(errorBody(toSafeError(500, html, CORRELATION)));
  assert.equal(serialised.includes("Traceback"), false);
  assert.equal(serialised.includes("main.py"), false);
  assert.equal(serialised.includes("<html>"), false);
});
