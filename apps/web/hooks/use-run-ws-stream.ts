"use client";

import { useEffect, useRef, useState } from "react";
import {
  EMPTY_RUN_VIEW,
  applyAguiFrame,
  decodeAguiFrame,
  type RunView,
} from "@/lib/agui";
import { getEdgeUrl } from "@/lib/env.client";

export type WsStreamStatus = "connecting" | "live" | "reconnecting" | "closed";

const MAX_ATTEMPTS = 6;
const BASE_DELAY_MS = 500;
const MAX_DELAY_MS = 15_000;
const IDLE_TIMEOUT_MS = 960_000;
const HEARTBEAT_INTERVAL_MS = 25_000;

/**
 * Subscribes to the run's AG-UI stream through the edge WebSocket endpoint.
 * Reconnects with backoff, and the monotonic `sequence` makes a missed frame visible.
 */
export function useRunWsStream(runId: string | null): { view: RunView; status: WsStreamStatus } {
  const [view, setView] = useState<RunView>(EMPTY_RUN_VIEW);
  const [status, setStatus] = useState<WsStreamStatus>("connecting");
  const sequenceRef = useRef(-1);
  const wsRef = useRef<WebSocket | null>(null);
  const heartbeatTimerRef = useRef<ReturnType<typeof setInterval> | number | undefined>(undefined);

  useEffect(() => {
    sequenceRef.current = -1;
    setView(EMPTY_RUN_VIEW);
    setStatus(runId === null ? "closed" : "connecting");
    if (runId === null) {
      return;
    }

    let attempt = 0;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let idleTimer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;

    const resetIdle = () => {
      if (idleTimer !== undefined) clearTimeout(idleTimer);
      idleTimer = setTimeout((): void => {
        wsRef.current?.close();
        schedule();
      }, IDLE_TIMEOUT_MS);
    };

    const schedule = () => {
      if (disposed) return;
      if (attempt >= MAX_ATTEMPTS) {
        setStatus("closed");
        return;
      }
      setStatus("reconnecting");
      const delay = Math.min(MAX_DELAY_MS, BASE_DELAY_MS * 2 ** attempt);
      attempt += 1;
      retryTimer = setTimeout((): void => connect(), delay);
    };

    const connect = () => {
      if (disposed) return;

      const edgeUrl = getEdgeUrl();
      const url = new URL(`/api/v1/ws?run_id=${encodeURIComponent(runId)}`, edgeUrl);
      url.protocol = url.protocol.replace("http", "ws");
      const ws = new WebSocket(url.toString());

      wsRef.current = ws;

      ws.onopen = () => {
        attempt = 0;
        setStatus("live");
        resetIdle();

        // Subscribe to the run
        ws.send(JSON.stringify({ type: "subscribe", run_id: runId, last_sequence: 0 }));

        // Start heartbeat
        heartbeatTimerRef.current = setInterval((): void => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "ping" }));
          }
        }, HEARTBEAT_INTERVAL_MS);
      };

      const onFrame = (event: MessageEvent) => {
        resetIdle();
        try {
          const frame = decodeAguiFrame(event.data);
          if (frame === null || frame.runId !== runId) return;
          sequenceRef.current = Math.max(sequenceRef.current, frame.sequence);
          setView((current) => applyAguiFrame(current, frame));
        } catch {
          // Drop malformed frames
        }
      };

      ws.onmessage = onFrame;

      ws.onerror = () => {
        // onclose will handle reconnection
      };

      ws.onclose = () => {
        if (heartbeatTimerRef.current !== undefined) {
          clearInterval(heartbeatTimerRef.current);
        }
        if (!disposed) {
          schedule();
        }
      };
    };

    connect();

    return () => {
      disposed = true;
      if (retryTimer !== undefined) clearTimeout(retryTimer);
      if (idleTimer !== undefined) clearTimeout(idleTimer);
      if (heartbeatTimerRef.current !== undefined) clearInterval(heartbeatTimerRef.current);
      wsRef.current?.close();
    };
  }, [runId]);

  return { view, status };
}