import { describe, expect, it, vi } from "vitest";
import { act, screen } from "@testing-library/react";
import { renderPage } from "../test/render";
import { DEFAULT_SETTINGS_FIXTURE } from "../test/fixtures";
import { ApiClientError } from "../lib/api";
import type { NodeDetailResponse } from "../types/api";
import { NodeDetail } from "./NodeDetail";

const get = vi.hoisted(() => vi.fn());
vi.mock("../lib/api", async (original) => ({
  ...(await original<typeof import("../lib/api")>()),
  api: { get, post: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn() },
}));

const node: NodeDetailResponse = {
  id: "n1", name: "edge-hk-01", ip: "198.51.100.24", isOnline: true, lastHeartbeatAt: new Date().toISOString(),
  offlineAt: null, agentVersion: "2026.12.13.1", latestAgentVersion: "2026.12.13.1", updateAvailable: false,
  supportsSelfUpdate: true, certDir: "/etc/nginx/ssl", assignedDomainsCount: 0, lastError: null,
  assignments: [], recentEvents: [],
};

// Everything the page loads besides the node itself.
const other = (url: string) => Promise.resolve(url === "/admin/settings" ? DEFAULT_SETTINGS_FIXTURE : []);

describe("NodeDetail", () => {
  it("replaces stale data with a deleted state when a refresh returns 404", async () => {
    get.mockImplementation((url: string) => (url === "/admin/nodes/n1" ? Promise.resolve(node) : other(url)));
    const { client } = renderPage(<NodeDetail />, { path: "/nodes/:id", url: "/nodes/n1" });
    expect(await screen.findByText("edge-hk-01")).toBeTruthy();

    get.mockImplementation((url: string) =>
      url === "/admin/nodes/n1" ? Promise.reject(new ApiClientError(404, "Node not found")) : other(url),
    );
    await act(() => client.refetchQueries({ queryKey: ["nodes", "n1"] }));
    expect(await screen.findByText("Node not found")).toBeTruthy();
    expect(screen.queryByText("edge-hk-01")).toBeNull();
    expect(screen.getByRole("link", { name: /Nodes/ }).getAttribute("href")).toBe("/nodes");
  });
});
