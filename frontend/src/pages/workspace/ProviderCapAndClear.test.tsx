import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { capProblem, ProvidersCard } from "./ProvidersCard";
import { api, type WorkspaceProvider } from "../../lib/api";

vi.mock("../../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../lib/api")>()),
  api: { setWorkspaceProviderCap: vi.fn(), clearWorkspaceProviderKey: vi.fn() },
}));

const gemini = (): WorkspaceProvider =>
  ({ provider: "gemini", configured: true, source: "workspace", last4: "6hfQ", monthly_cap_usd: null, spend_this_month: 0 }) as WorkspaceProvider;
const card = () => render(<ProvidersCard providers={[gemini()]} defaultCap={null} onChange={() => {}} />);

beforeEach(() => vi.clearAllMocks());

describe("capProblem", () => {
  it("accepts a positive amount and rejects empty, zero, negative and non-numbers", () => {
    expect(capProblem("20")).toBeNull();
    expect(capProblem("0.5")).toBeNull();
    expect(capProblem("")).toMatch(/Enter the monthly cap/);
    expect(capProblem("   ")).toMatch(/Enter the monthly cap/);
    expect(capProblem("0")).toMatch(/\$0 would block every request/);
    expect(capProblem("-3")).toMatch(/must be a number/);
    expect(capProblem("abc")).toMatch(/must be a number/);
  });
});

describe("setting a monthly cap", () => {
  it("explains what is wrong instead of saving a $0 cap, and saves nothing", async () => {
    const user = userEvent.setup();
    card();
    await user.click(screen.getByRole("button", { name: /Set monthly cap for Gemini/ })); // nothing entered
    expect(await screen.findByRole("alert")).toHaveTextContent(/Enter the monthly cap/);
    await user.type(screen.getByLabelText(/Monthly cap for Gemini/), "0");
    expect(screen.queryByRole("alert")).toBeNull(); // typing clears the message
    await user.click(screen.getByRole("button", { name: /Set monthly cap for Gemini/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/\$0 would block/);
    expect(api.setWorkspaceProviderCap).not.toHaveBeenCalled();
  });

  it("saves a valid amount", async () => {
    vi.mocked(api.setWorkspaceProviderCap).mockResolvedValue({} as never);
    const user = userEvent.setup();
    card();
    await user.type(screen.getByLabelText(/Monthly cap for Gemini/), "20");
    await user.click(screen.getByRole("button", { name: /Set monthly cap for Gemini/ }));
    await waitFor(() => expect(api.setWorkspaceProviderCap).toHaveBeenCalledWith("gemini", 20));
  });
});

describe("clearing a provider key", () => {
  it("asks first, and does nothing on Cancel", async () => {
    const user = userEvent.setup();
    card();
    await user.click(screen.getByRole("button", { name: "Clear Gemini key" }));
    expect(await screen.findByRole("alertdialog", { name: /Remove the Gemini key/ })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(api.clearWorkspaceProviderKey).not.toHaveBeenCalled();
  });

  it("clears the key once confirmed", async () => {
    vi.mocked(api.clearWorkspaceProviderKey).mockResolvedValue({} as never);
    const user = userEvent.setup();
    card();
    await user.click(screen.getByRole("button", { name: "Clear Gemini key" }));
    await user.click(await screen.findByRole("button", { name: "Remove key" }));
    await waitFor(() => expect(api.clearWorkspaceProviderKey).toHaveBeenCalledWith("gemini"));
  });
});
