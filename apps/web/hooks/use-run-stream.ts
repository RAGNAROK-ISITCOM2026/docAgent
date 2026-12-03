"use client";

import { useEffect, useRef, useState } from "react";
import { EMPTY_RUN_VIEW, applyAguiFrame, decodeAguiFrame, type RunView } from "@/lib/agui";

export type StreamStatus = "connecting" | "live" | "reconnecting" | "closed";

const MAX_ATTEMPTS = 6;
const BASE_DELAY_MS = 500;
const MAX_DELAY_MS = 15_000;
/** No frame and no heartbeat for this long means the connection is gone, not merely quiet. */
const IDLE_TIMEOUT_MS = 45_000;

/**
 * Subscribes to the run's AG-UI stream through the BFF. Reconnects with backoff, and the
 * monotonic `sequence` makes a missed frame visible: `gapDetected` on the view tells the
 * surface to say so rather than pretend the state it shows is complete.
 *
 * EventSource is used deliberately: it carries the session cookie, it cannot be pointed at a
 * cross-origin host, and reconnection is observable.
 */
export function useRunStream(runId: string | null): { view: RunView; status: StreamStatus } {
  const [view, setView] = useState<RunView>(EMPTY_RUN_VIEW);
  const [status, setStatus] = useState<StreamStatus>("connecting");
  const sequenceRef = useRef(-1);

  useEffect(() => {
    if (runId === null) {
      setStatus("closed");
      return;
    }

    let source: EventSource | null = null;
    let attempt = 0;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let idleTimer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;

    const resetIdle = () => {
      if (idleTimer !== undefined) clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        source?.close();
        schedule();
      }, IDLE_TIMEOUT_MS);
    };

    const schedule = () => {
      if (disposed) return;
      if (attempt >= MAX_ATTEMPTS) {
        // Honest end state: the surface stops claiming to be live and offers a reload.
        setStatus("closed");
        return;
      }
      setStatus("reconnecting");
      const delay = Math.min(MAX_DELAY_MS, BASE_DELAY_MS * 2 ** attempt);
      attempt += 1;
      retryTimer = setTimeout(connect, delay);
    };

    const connect = () => {
      if (disposed) return;
      // No resume cursor: /runs/{run_id}/events takes no `since` in api-v1.yaml, so a gap is
      // disclosed (view.gapDetected) and the surface re-reads GET /runs/{run_id} rather than
      // the stream inventing a replay the contract does not offer.
      source = new EventSource(`/api/runs/${runId}/events`);

      source.onopen = () => {
        attempt = 0;
        setStatus("live");
        resetIdle();
      };

      source.onmessage = (message: MessageEvent<string>) => {
        resetIdle();
        const frame = decodeAguiFrame(message.data);
        // A frame that is not contract-shaped is dropped, not rendered and not reported.
        if (frame === null) return;
        sequenceRef.current = Math.max(sequenceRef.current, frame.sequence);
        setView((current) => applyAguiFrame(current, frame));
      };

      source.onerror = () => {
        source?.close();
        schedule();
      };
    };

    connect();

    return () => {
      disposed = true;
      if (retryTimer !== undefined) clearTimeout(retryTimer);
      if (idleTimer !== undefined) clearTimeout(idleTimer);
      source?.close();
    };
  }, [runId]);

  return { view, status };
}
