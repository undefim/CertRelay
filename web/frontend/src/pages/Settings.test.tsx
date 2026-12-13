import { describe, expect, it, vi, beforeEach } from "vitest";
import { act, screen } from "@testing-library/react";
import { renderPage } from "../test/render";
import { DEFAULT_SETTINGS_FIXTURE } from "../test/fixtures";
import { Settings } from "./Settings";

const get = vi.hoisted(() => vi.fn());
vi.mock("../lib/api", async (original) => ({
  ...(await original<typeof import("../lib/api")>()),
  api: { get, post: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn() },
}));

describe("Settings", () => {
  beforeEach(() => get.mockReset());

  it("offers no way to save when the first load fails", async () => {
    get.mockImplementation((url: string) =>
      url === "/admin/settings" ? Promise.reject(new Error("offline")) : Promise.resolve({}),
    );
    renderPage(<Settings />);
    expect(await screen.findByText("Failed to load settings")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Save All Settings/ })).toBeNull();
    expect(document.querySelector("form")).toBeNull();
  });

  it("keeps the loaded settings and shows a warning when a refresh fails", async () => {
    get.mockImplementation((url: string) =>
      Promise.resolve(url === "/admin/settings" ? DEFAULT_SETTINGS_FIXTURE : {}),
    );
    const { client } = renderPage(<Settings />);
    expect(await screen.findByDisplayValue("https://ssl.example.com")).toBeTruthy();

    get.mockImplementation((url: string) =>
      url === "/admin/settings" ? Promise.reject(new Error("offline")) : Promise.resolve({}),
    );
    await act(() => client.refetchQueries({ queryKey: ["settings"] }));
    expect(await screen.findByText("Refresh failed. Showing the last loaded data.")).toBeTruthy();
    expect(screen.getByDisplayValue("https://ssl.example.com")).toBeTruthy();
  });
});
