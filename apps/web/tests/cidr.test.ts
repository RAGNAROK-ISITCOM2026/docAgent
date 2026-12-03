import { strict as assert } from "node:assert";
import { test } from "node:test";
import { isInAnyCidr, parseAddress } from "../lib/net/cidr.ts";

const TRUSTED = ["10.1.0.0/16", "2001:db8::/32"];

test("accepts an address inside a trusted v4 CIDR", () => {
  assert.equal(isInAnyCidr("10.1.2.3", TRUSTED), true);
  assert.equal(isInAnyCidr("10.1.255.255", TRUSTED), true);
});

test("refuses an address outside every trusted CIDR", () => {
  assert.equal(isInAnyCidr("10.2.0.1", TRUSTED), false);
  assert.equal(isInAnyCidr("127.0.0.1", TRUSTED), false);
  assert.equal(isInAnyCidr("192.168.1.1", TRUSTED), false);
});

test("an empty allowlist denies everything - fail closed", () => {
  assert.equal(isInAnyCidr("10.1.2.3", []), false);
});

test("refuses absent, malformed and oversized input", () => {
  assert.equal(isInAnyCidr(null, TRUSTED), false);
  assert.equal(isInAnyCidr(undefined, TRUSTED), false);
  assert.equal(isInAnyCidr("", TRUSTED), false);
  assert.equal(isInAnyCidr("10.1.2", TRUSTED), false);
  assert.equal(isInAnyCidr("10.1.2.3.4", TRUSTED), false);
  assert.equal(isInAnyCidr("10.1.2.999", TRUSTED), false);
  assert.equal(isInAnyCidr("not-an-address", TRUSTED), false);
});

test("matches inside a trusted v6 CIDR and refuses outside it", () => {
  assert.equal(isInAnyCidr("2001:db8::1", TRUSTED), true);
  assert.equal(isInAnyCidr("2001:db9::1", TRUSTED), false);
  assert.equal(isInAnyCidr("::1", TRUSTED), false);
});

test("a v4 address never matches a v6 rule and the reverse", () => {
  assert.equal(isInAnyCidr("10.1.2.3", ["2001:db8::/32"]), false);
  assert.equal(isInAnyCidr("2001:db8::1", ["10.1.0.0/16"]), false);
});

test("an IPv4-mapped v6 address cannot smuggle itself past a v6 rule", () => {
  // ::ffff:10.1.2.3 is normalised, so it is judged by the v6 rule it actually is.
  assert.equal(isInAnyCidr("::ffff:10.1.2.3", ["10.1.0.0/16"]), false);
  assert.equal(isInAnyCidr("::ffff:10.1.2.3", ["::ffff:0:0/96"]), true);
});

test("brackets and surrounding whitespace are tolerated", () => {
  assert.equal(isInAnyCidr(" [2001:db8::1] ", TRUSTED), true);
});

test("a /32 host rule matches only that host", () => {
  assert.equal(isInAnyCidr("10.9.9.9", ["10.9.9.9/32"]), true);
  assert.equal(isInAnyCidr("10.9.9.10", ["10.9.9.9/32"]), false);
});

test("a /0 rule matches every address of its family", () => {
  assert.equal(isInAnyCidr("8.8.8.8", ["0.0.0.0/0"]), true);
});

test("a malformed rule never matches", () => {
  assert.equal(isInAnyCidr("10.1.2.3", ["10.1.0.0/99"]), false);
  assert.equal(isInAnyCidr("10.1.2.3", ["garbage/16"]), false);
  assert.equal(isInAnyCidr("10.1.2.3", ["10.1.0.0/"]), false);
});

test("parseAddress reports the family", () => {
  assert.equal(parseAddress("10.0.0.1")?.bits, 32);
  assert.equal(parseAddress("2001:db8::1")?.bits, 128);
  assert.equal(parseAddress("nope"), null);
});
