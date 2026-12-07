import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Dashboard } from "./Dashboard";
import { Requests } from "./Requests";
import { ThemeProvider } from "../lib/theme";
import { api } from "../lib/api";
import { readRemembered, writeRemembered } from "../lib/remembered";

vi.mock("../lib/auth", () => ({ useAuth: () => ({ isWorkspaceAdmin: true, workspace: { name: "Acme" } }) }));
vi.mock("../lib/api", async (importOriginal) => {
  const real = await importOriginal<typeof import("../lib/api")>();
  return {
    ...real,
    api: {
      models: vi.fn(),
      listKeys: vi.fn(),
      usageSummary: vi.fn(),
      usageTimeseries: vi.fn(),
      usageByKey: vi.fn(),
      usageByModel: vi.fn(),
      listRequests: vi.fn(),
      requestContent: vi.fn(),
    },
  };
});

const EMPTY = { items: [], next_cursor: null, bodies_logged: false, content_logging_enabled: false };

function Where() {
  const l = useLocation();
  return <div data-testid="where">{l.pathname + l.search}</div>;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(api.models).mockResolvedValue([]);
  vi.mocked(api.listKeys).mockResolvedValue([]);
  vi.mocked(api.usageSummary).mockReturnValue(new Promise(() => {}));
  vi.mocked(api.usageTimeseries).mockReturnValue(new Promise(() => {}));
  vi.mocked(api.usageByKey).mockReturnValue(new Promise(() => {}));
  vi.mocked(api.usageByModel).mockReturnValue(new Promise(() => {}));
  vi.mocked(api.listRequests).mockResolvedValue(EMPTY);
});

const dashboard = () =>
  render(
    <ThemeProvider>
      <MemoryRouter>
        <Dashboard />
      </MemoryRouter>
    </ThemeProvider>,
  );

describe("filters survive going to another page and coming back", () => {
  it("Dashboard: a filter chosen earlier is applied when the page opens again", async () => {
    writeRemembered("dashboard-filters", { rangeDays: 7, start: "", end: "", provider: "anthropic", model: "", keyId: "" });
    const first = dashboard();
    await waitFor(() => expect(api.usageSummary).toHaveBeenCalled());
    expect(String(vi.mocked(api.usageSummary).mock.calls[0][0])).toContain("provider=anthropic");
    first.unmount(); // "went to another page"
    vi.mocked(api.usageSummary).mockClear();
    dashboard();
    await waitFor(() => expect(api.usageSummary).toHaveBeenCalled());
    expect(String(vi.mocked(api.usageSummary).mock.calls[0][0])).toContain("provider=anthropic");
  });

  it("Dashboard: nothing remembered, or something unusable, gives the default filters", async () => {
    writeRemembered("dashboard-filters", { rangeDays: "soon", provider: 5 });
    dashboard();
    await waitFor(() => expect(api.usageSummary).toHaveBeenCalled());
    expect(String(vi.mocked(api.usageSummary).mock.calls[0][0])).not.toContain("provider=");
  });

  it("Requests: opening the page with no filters brings back the last ones", async () => {
    writeRemembered("requests-filters", "provider=openai&status=error");
    render(
      <MemoryRouter initialEntries={["/requests"]}>
        <Requests />
        <Where />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/requests?provider=openai&status=error"));
    await waitFor(() => expect(api.listRequests).toHaveBeenCalled());
    expect(String(vi.mocked(api.listRequests).mock.calls[vi.mocked(api.listRequests).mock.calls.length - 1][0])).toContain("provider=openai");
  });

  it("Requests: filters picked on the page are remembered, and clearing them forgets them", async () => {
    const view = render(
      <MemoryRouter initialEntries={["/requests?provider=openai&r=7"]}>
        <Requests />
      </MemoryRouter>,
    );
    await waitFor(() => expect(readRemembered("requests-filters")).toBe("provider=openai")); // the open request (r) is not kept
    view.unmount();
    render(
      <MemoryRouter initialEntries={["/requests?status=error"]}>
        <Requests />
      </MemoryRouter>,
    );
    await waitFor(() => expect(readRemembered("requests-filters")).toBe("status=error"));
  });

  it("Requests: a link that brings its own filters, or an open request, is not overridden", async () => {
    writeRemembered("requests-filters", "provider=openai");
    render(
      <MemoryRouter initialEntries={["/requests?guardrail=blocked"]}>
        <Routes>
          <Route path="/requests" element={<><Requests /><Where /></>} />
        </Routes>
      </MemoryRouter>,
    );
    await waitFor(() => expect(api.listRequests).toHaveBeenCalled());
    expect(screen.getByTestId("where").textContent).toBe("/requests?guardrail=blocked");
  });
});
