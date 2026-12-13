import { afterEach } from "vitest";
import { cleanup } from "@testing-library/react";

// jsdom lacks these browser APIs that the console uses.
window.matchMedia ??= ((query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
  dispatchEvent: () => false,
})) as typeof window.matchMedia;
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

localStorage.setItem("ssl-sync-language", "en-US");
localStorage.setItem("auth_token", "test-token");
afterEach(cleanup);
