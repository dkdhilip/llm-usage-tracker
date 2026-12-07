import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ProvidersCard } from "./ProvidersCard";
import type { WorkspaceProvider } from "../../lib/api";

vi.mock("../../lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("../../lib/api")>()), api: {} }));

const gemini = (over: Partial<WorkspaceProvider> = {}): WorkspaceProvider =>
  ({ provider: "gemini", configured: true, source: "workspace", last4: "6hfQ", monthly_cap_usd: null, spend_this_month: 12.5, ...over }) as WorkspaceProvider;

describe("a provider with no cap", () => {
  it("has no limit: no progress bar, and the cap field says so", () => {
    render(<ProvidersCard providers={[gemini()]} defaultCap={null} onChange={() => {}} />);
    expect(screen.getByText(/\$12\.50 · no limit/)).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.getByLabelText(/Monthly cap for Gemini/)).toHaveAttribute("placeholder", "no limit");
  });

  it("shows the spend against a cap once one is set", () => {
    render(<ProvidersCard providers={[gemini({ monthly_cap_usd: 20 })]} defaultCap={null} onChange={() => {}} />);
    expect(screen.getByText(/\$12\.50 \/ \$20\.00/)).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toBeInTheDocument();
  });
});
