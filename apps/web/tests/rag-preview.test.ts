import { strict as assert } from "node:assert";
import { test } from "node:test";
import { isDevelopment } from "../lib/env.ts";

test("the synthetic RAG preview is available only in development", () => {
  assert.equal(isDevelopment("development", undefined), true);
  assert.equal(isDevelopment("development", "development"), true);
  assert.equal(isDevelopment("development", "production"), false);
  assert.equal(isDevelopment("production", undefined), false);
  assert.equal(isDevelopment("test", undefined), false);
  assert.equal(isDevelopment(undefined, undefined), false);
});
