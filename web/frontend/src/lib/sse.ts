import type { SystemEvent } from "../types/api";
import { ApiClientError, api } from "./api";

type EventCallback = (event: SystemEvent) => void;

class MockEventSource {
  private callbacks: EventCallback[] = [];
  private closed = false;
  private unsubscribe?: () => void;

  constructor() {
    import("./mock").then(({ eventStreamSubscribers }) => {
      if (this.closed) return;
      const listener: EventCallback = (evt) => this.callbacks.forEach(cb => cb(evt));
      eventStreamSubscribers.push(listener);
      this.unsubscribe = () => {
        const index = eventStreamSubscribers.indexOf(listener);
        if (index >= 0) eventStreamSubscribers.splice(index, 1);
      };
    });
  }

  onMessage(cb: EventCallback) {
    this.callbacks.push(cb);
  }

  close() {
    this.closed = true;
    this.unsubscribe?.();
    this.callbacks = [];
  }
}

class RealEventSource {
  private controller = new AbortController();
  private callbacks: EventCallback[] = [];
  private retryTimeout: number | undefined;

  constructor() {
    void this.connect();
  }

  private async connect() {
    const { signal } = this.controller;
    if (signal.aborted || !localStorage.getItem('auth_token')) return;

    try {
      const response = await api.stream('/admin/events/stream', signal);
      if (!response.body) throw new Error('Event stream has no response body');

      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = '';
      try {
        while (!signal.aborted) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += value;
          for (let boundary = /\r?\n\r?\n/.exec(buffer); boundary; boundary = /\r?\n\r?\n/.exec(buffer)) {
            const frame = buffer.slice(0, boundary.index);
            buffer = buffer.slice(boundary.index + boundary[0].length);
            const data = frame.split(/\r?\n/).filter(line => line.startsWith('data:'))
              .map(line => line.slice(5).replace(/^ /, '')).join('\n');
            if (!data) continue;
            try {
              const event: SystemEvent = JSON.parse(data);
              this.callbacks.forEach(callback => callback(event));
            } catch (err) {
              console.error('Failed to read SSE message', err);
            }
          }
        }
      } finally {
        await reader.cancel();
      }
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 401) return;
    }
    if (!signal.aborted && localStorage.getItem('auth_token')) {
      this.retryTimeout = window.setTimeout(() => void this.connect(), 5000);
    }
  }

  onMessage(cb: EventCallback) {
    this.callbacks.push(cb);
  }

  close() {
    this.controller.abort();
    this.callbacks = [];
    window.clearTimeout(this.retryTimeout);
  }
}

export function createEventStream(): { onMessage: (cb: EventCallback) => void; close: () => void } {
  if (import.meta.env.VITE_USE_MOCKS === 'true') {
    return new MockEventSource();
  }
  return new RealEventSource();
}
