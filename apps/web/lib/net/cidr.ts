// Minimal IPv4/IPv6 CIDR containment. No dependency: this runs on every request and a
// transitive package here would widen the attack surface of the identity check itself.

function parseIpv4(text: string): bigint | null {
  const parts = text.split(".");
  if (parts.length !== 4) return null;
  let value = 0n;
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    const octet = Number(part);
    if (octet > 255) return null;
    value = (value << 8n) | BigInt(octet);
  }
  return value;
}

function parseIpv6(text: string): bigint | null {
  // IPv4-mapped form (::ffff:a.b.c.d) is normalised so a mapped address cannot bypass a rule.
  const mapped = /^(.*:)(\d{1,3}(?:\.\d{1,3}){3})$/.exec(text);
  let input = text;
  if (mapped?.[1] !== undefined && mapped[2] !== undefined) {
    const v4 = parseIpv4(mapped[2]);
    if (v4 === null) return null;
    const high = (v4 >> 16n) & 0xffffn;
    const low = v4 & 0xffffn;
    input = `${mapped[1]}${high.toString(16)}:${low.toString(16)}`;
  }

  const halves = input.split("::");
  if (halves.length > 2) return null;
  const head = halves[0] ? halves[0].split(":").filter((g) => g !== "") : [];
  const tail = halves.length === 2 && halves[1] ? halves[1].split(":").filter((g) => g !== "") : [];
  const fill = 8 - head.length - tail.length;
  if (halves.length === 1 ? head.length !== 8 : fill < 0) return null;

  const groups = halves.length === 1 ? head : [...head, ...Array(fill).fill("0"), ...tail];
  let value = 0n;
  for (const group of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(group)) return null;
    value = (value << 16n) | BigInt(Number.parseInt(group, 16));
  }
  return value;
}

type Address = { value: bigint; bits: 32 | 128 };

export function parseAddress(text: string): Address | null {
  const trimmed = text.trim().replace(/^\[|\]$/g, "");
  const v4 = parseIpv4(trimmed);
  if (v4 !== null) return { value: v4, bits: 32 };
  const v6 = parseIpv6(trimmed);
  if (v6 !== null) return { value: v6, bits: 128 };
  return null;
}

function contains(cidr: string, address: Address): boolean {
  const slash = cidr.lastIndexOf("/");
  if (slash < 0) {
    const exact = parseAddress(cidr);
    return exact !== null && exact.bits === address.bits && exact.value === address.value;
  }
  const network = parseAddress(cidr.slice(0, slash));
  const prefix = Number.parseInt(cidr.slice(slash + 1), 10);
  if (network === null || !Number.isInteger(prefix)) return false;
  if (network.bits !== address.bits) return false;
  if (prefix < 0 || prefix > network.bits) return false;

  const hostBits = BigInt(network.bits - prefix);
  return network.value >> hostBits === address.value >> hostBits;
}

/** True only when the address is inside one of the allowed CIDRs. Empty list denies. */
export function isInAnyCidr(text: string | null | undefined, cidrs: readonly string[]): boolean {
  if (!text || cidrs.length === 0) return false;
  const address = parseAddress(text);
  if (address === null) return false;
  return cidrs.some((cidr) => contains(cidr, address));
}
