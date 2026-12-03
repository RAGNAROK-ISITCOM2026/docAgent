# Trusted proxies — who is allowed to say where a request came from

> Deployment unit: edge-auth
> Status: **specified**, not yet validated against a running stack
> Configured in: `caddy/Caddyfile` (`trusted_proxies`), `nginx/snippets/real-ip.conf`
> Variable: `EDGE_TRUSTED_PROXY_CIDR`

## Default: trust nothing

`edge-auth` is normally internet-facing with nothing in front of it. In that topology the
correct value is **no trusted proxy at all**:

- Caddy: `trusted_proxies static {$EDGE_TRUSTED_PROXY_CIDR:127.0.0.1/32}` — the default
  trusts loopback only, which no external client can originate from.
- Nginx: `nginx/snippets/real-ip.conf` ships with **no directives**. With no
  `set_real_ip_from`, `X-Forwarded-For` is ignored entirely and `$remote_addr` is the
  address of the TCP peer — a fact, not a claim.

Leave it that way unless a CDN or load balancer genuinely terminates in front of this
host.

## What goes wrong if this is too wide

Every CIDR listed is a network whose `X-Forwarded-For` the proxy will believe. List
`0.0.0.0/0`, or a range wider than the real proxy, and any caller on the internet can
declare their own client IP. Consequences, in order of severity:

1. **The per-IP rate limits stop working.** Both implementations key on the client IP, so
   the login limit — the control standing between a credential-stuffing tool and every
   account — becomes a per-forged-header limit, i.e. nothing.
2. **IP-based blocking becomes evadable.** An incident response that blocks an abusive
   address blocks a string the attacker chooses.
3. **Access logs become untrustworthy.** `client_net` / `client_ip` is attacker-controlled,
   so any incident timeline or abuse analysis built on it is wrong — and wrong in a
   direction that can implicate an innocent third party's address.

Being too **narrow** is merely degraded service: every request appears to come from the
proxy, so all users share one rate-limit bucket. Loud, inconvenient, and not a security
hole. When in doubt, be too narrow.

## If a proxy really is in front

1. Obtain the provider's **egress** CIDRs — the addresses that connect to this host — not
   its advertised anycast ranges.
2. Enter the exact CIDRs. Never a `/8`, never a whole cloud region.
3. Nginx additionally needs `real_ip_recursive on`, so it walks `X-Forwarded-For` from the
   right and stops at the first untrusted address. With it off, Nginx takes the last entry
   — which the client can have planted.
4. Confirm the front proxy **replaces** rather than appends to a client-supplied
   `X-Forwarded-For`. Many do not by default.
5. Re-run the rate-limit test with a forged `X-Forwarded-For`: the limit must still trip.

## Change and review procedure

| Step | Owner | Evidence |
| --- | --- | --- |
| Propose the change with the provider's documented egress ranges | operator | link + retrieval date |
| Second review by someone who did not propose it | reviewer | recorded approval |
| Apply to **both** `caddy/Caddyfile` and `nginx/snippets/real-ip.conf` in one change | operator | diff |
| Re-run the forged-`X-Forwarded-For` rate-limit test | operator | test output |
| Record in this file: date, CIDRs, reason, reviewer | operator | table below |
| Review on every provider change and at least every 6 months | operator | review date |

### Change log

_No change has been made: the current value is the trust-nothing default. This file and
both configurations are newly written and have not been validated against a running stack._
