// Liveness for the container healthcheck in infra/docker/web.Dockerfile. It touches no
// dependency, reads no session and returns no identifier: a blip upstream must not restart the
// web unit, and a probe must never be a way to learn something about a tenant.
export const dynamic = "force-static";
export const revalidate = false;

export function GET(): Response {
  return new Response('{"status":"ok"}', {
    status: 200,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    },
  });
}
