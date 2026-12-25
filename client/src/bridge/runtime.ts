/**
 * Single source of truth for `invoke`/`listen`/`Channel` so the bridge layer
 * works identically in two transports:
 *  - Tauri: uses `@tauri-apps/api/core` + `/event` directly.
 *  - Web: posts JSON to `/api/cmd/<name>` and multiplexes events over a single
 *    `/ws` connection.
 *
 * Detection happens once at module-eval. Switching transports requires a full
 * page reload, which matches Tauri's existing semantics (no IPC hot-swap).
 */

import { Channel as TauriChannel, invoke as tauriInvoke } from '@tauri-apps/api/core';
import { listen as tauriListen, type UnlistenFn } from '@tauri-apps/api/event';

export const isTauri = typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;

export type EventCallback<T> = (event: { payload: T }) => void;

type InvokeArgs = Record<string, unknown> | undefined;

// ─── Web transport ──────────────────────────────────────────────────────────

/**
 * Web-side `Channel` lookalike. The Tauri `Channel` is used by mic capture to
 * stream high-rate PCM frames over IPC; the web build never crosses the
 * bridge for that path (the browser owns the mic), so this class only needs
 * to satisfy the type at construction time and not actually carry traffic.
 */
class WebChannel {
  onmessage: ((message: unknown) => void) | null = null;
}

const nativeCommands = new Set([
  'frontend_ready',
  'window_immersive',
  'minimize_window',
  'restore_window_state',
  'import_custom_background',
  'get_media_endpoint',
  'remote_control_info',
  'list_microphones',
  'start_mic_capture',
  'set_mic_monitoring',
  'stop_mic_capture',
]);

const apiCall = async (name: string, args: InvokeArgs): Promise<unknown> => {
  const res = await fetch(`/api/cmd/${name}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(args ?? {}),
  });

  if (!res.ok) {
    const body = await res.text().catch(() => '');
    throw new Error(body || `HTTP ${res.status}`);
  }

  if (res.status === 204) {
    return undefined;
  }

  const body: unknown = await res.json();
  return body;
};

type WsEnvelope = {
  type: string;
  payload?: unknown;
};

type WsListener = (payload: unknown) => void;

let socket: WebSocket | null = null;
let connecting: Promise<WebSocket> | null = null;
const wsListeners = new Map<string, Set<WsListener>>();

// A phone on the car's Wi-Fi or hotspot loses the socket whenever the signal
// drops or the screen locks. Nothing reopened it, so the remote stopped
// getting any event (progress, queue) until the page was reloaded: reopen it
// while something listens, waiting longer after each failed try.
const RECONNECT_MIN_MS = 1000;
const RECONNECT_MAX_MS = 15_000;
let reconnectDelay = RECONNECT_MIN_MS;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
// A PC that left the hotspot ends its side of the socket without the phone
// ever hearing of it, and a phone only waiting for events never finds out: it
// kept a dead socket and showed an old queue until the page was reloaded.
// Sending something now and then gets the reset that closes it. The server
// drops frames it does not know.
const PROBE_MS = 5000;
/** A socket closed or failed to open, so the next one to open is a reconnect. */
let dropped = false;
const reconnectListeners = new Set<() => void>();

const scheduleReconnect = (): void => {
  if (reconnectTimer !== null || socket !== null || connecting !== null || wsListeners.size === 0) {
    return;
  }
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    // A failed try closes its socket, which schedules the next one.
    ensureSocket().catch(() => undefined);
  }, reconnectDelay);
  reconnectDelay = Math.min(reconnectDelay * 2, RECONNECT_MAX_MS);
};

/**
 * Calls `fn` each time the web transport's event socket opens again after it
 * was lost: events sent meanwhile are gone, so state should be read again.
 * Never fires under Tauri.
 */
export const onEventsReconnected = (fn: () => void): (() => void) => {
  reconnectListeners.add(fn);
  return () => {
    reconnectListeners.delete(fn);
  };
};

const wsUrl = (): string => {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';

  return `${proto}//${window.location.host}/ws`;
};

function parseWsEnvelope(data: unknown): WsEnvelope | null {
  let parsed: unknown;

  try {
    parsed = typeof data === 'string' ? JSON.parse(data) : null;
  } catch {
    return null;
  }

  if (
    typeof parsed !== 'object' ||
    parsed === null ||
    !('type' in parsed) ||
    typeof parsed.type !== 'string'
  ) {
    return null;
  }

  return {
    type: parsed.type,
    payload: 'payload' in parsed ? parsed.payload : undefined,
  };
}

function dispatchWsMessage(message: MessageEvent<unknown>): void {
  const envelope = parseWsEnvelope(message.data);
  if (!envelope) {
    return;
  }

  const subscribers = wsListeners.get(envelope.type);
  if (!subscribers) {
    return;
  }

  for (const fn of subscribers) {
    try {
      fn(envelope.payload);
    } catch {
      // Listeners must not break the fan-out loop.
    }
  }
}

const ensureSocket = (): Promise<WebSocket> => {
  if (socket && socket.readyState === WebSocket.OPEN) {
    return Promise.resolve(socket);
  }

  if (connecting) {
    return connecting;
  }

  const attempt = new Promise<WebSocket>((resolve, reject) => {
    const next = new WebSocket(wsUrl());
    let opened = false;
    const failed = (error: unknown): void => {
      if (connecting === attempt) {
        connecting = null;
      }
      reject(error);
    };

    let probe: ReturnType<typeof setInterval> | undefined;

    next.addEventListener('open', () => {
      opened = true;
      socket = next;
      probe = setInterval(() => next.send('{}'), PROBE_MS);
      if (connecting === attempt) {
        connecting = null;
      }
      reconnectDelay = RECONNECT_MIN_MS;
      resolve(next);
      if (dropped) {
        dropped = false;
        for (const fn of reconnectListeners) {
          try {
            fn();
          } catch {
            // One listener must not keep the others from running.
          }
        }
      }
    });

    next.addEventListener('error', (error) => {
      if (!opened) {
        failed(error);
      }
    });

    next.addEventListener('close', () => {
      clearInterval(probe);
      if (socket === next) {
        socket = null;
      }
      // Lost or never opened: either way events may have been missed.
      dropped = true;
      if (!opened) {
        // Settle a try that closed without an 'error' event too.
        failed(new Error('event socket closed'));
      }
      scheduleReconnect();
    });

    next.addEventListener('message', dispatchWsMessage);
  });
  connecting = attempt;

  return attempt;
};

const webListen = async (event: string, cb: EventCallback<unknown>): Promise<UnlistenFn> => {
  // Wait for the WS to actually open before resolving. Server-side events go
  // out over a `tokio::broadcast` channel that only delivers to clients with
  // an active outbound task, so anything emitted before this socket finishes
  // its handshake is gone forever. Awaiting here lets call sites do
  // `await listen(...); invoke(...)` and trust that the invoke can't race
  // ahead of the subscription. Failures fall through so the listener is still
  // registered for a later reconnect attempt.
  try {
    await ensureSocket();
  } catch {
    // Server might be down momentarily; the next attempt re-opens.
  }

  let subscribers = wsListeners.get(event);

  if (!subscribers) {
    subscribers = new Set();
    wsListeners.set(event, subscribers);
  }

  const wrapped: WsListener = (payload) => cb({ payload });

  subscribers.add(wrapped);
  // The socket could not be opened above: keep trying now that someone listens.
  scheduleReconnect();

  return () => {
    const set = wsListeners.get(event);

    set?.delete(wrapped);

    if (set && set.size === 0) {
      wsListeners.delete(event);
    }
  };
};

// ─── Exports ────────────────────────────────────────────────────────────────

export function invoke<T>(name: string, args?: InvokeArgs): Promise<T>;
export function invoke(name: string, args?: InvokeArgs): Promise<unknown> {
  if (!isTauri) {
    return apiCall(name, args);
  }
  if (nativeCommands.has(name)) {
    return tauriInvoke(name, args);
  }
  return tauriInvoke('dispatch_command', { name, payload: args ?? {} });
}

/**
 * Command that must still reach the server while the page is being torn down.
 * A plain `fetch` is dropped when the tab closes, so the web transport uses a
 * beacon instead. Only for small bodies (browsers cap beacons at 64 KiB).
 */
export const invokeOnUnload = (name: string, args?: InvokeArgs): void => {
  if (isTauri) {
    void invoke(name, args).catch(() => undefined);
    return;
  }

  const body = new Blob([JSON.stringify(args ?? {})], { type: 'application/json' });
  if (!navigator.sendBeacon(`/api/cmd/${name}`, body)) {
    void invoke(name, args).catch(() => undefined);
  }
};

export function listen<T>(event: string, cb: EventCallback<T>): Promise<UnlistenFn>;
export function listen(event: string, cb: EventCallback<unknown>): Promise<UnlistenFn> {
  return isTauri ? tauriListen(event, cb) : webListen(event, cb);
}

export type RuntimeChannel<T> = { onmessage: ((message: T) => void) | null };

export function createChannel<T>(): RuntimeChannel<T> {
  return isTauri ? new TauriChannel<T>() : new WebChannel();
}

export type { UnlistenFn };
