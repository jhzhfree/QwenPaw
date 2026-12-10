import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { hubApi } from "../../api/modules/hub";
import EnterpriseQueryDiagnostics from "./EnterpriseQueryDiagnostics";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "en" },
  }),
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: { enterpriseQueryDiagnostics: vi.fn() },
}));

it("looks up a redacted query by ID and clears the prior trace on a miss", async () => {
  const id = "a".repeat(32);
  const missing = "b".repeat(32);
  const time = "2026-12-10T00:00:00Z";
  vi.mocked(hubApi.enterpriseQueryDiagnostics)
    .mockResolvedValueOnce({
      query_id: id,
      actor_username: "employee",
      status: 504,
      created_at: time,
      phase: "forward",
      duration_ms: 2000,
      reads: [
        { service: "jira", status: 403, created_at: time, duration_ms: null },
      ],
    })
    .mockRejectedValueOnce(new Error("Query receipt not found"));
  render(<EnterpriseQueryDiagnostics />);
  const input = screen.getByRole("textbox", { name: "hub.enterprise.queryId" });
  const button = screen.getByRole("button", {
    name: "hub.enterprise.diagnostics.inspect",
  });

  fireEvent.change(input, { target: { value: "bad id" } });
  fireEvent.click(button);
  await screen.findByText("hub.enterprise.diagnostics.invalidId");
  expect(hubApi.enterpriseQueryDiagnostics).not.toHaveBeenCalled();

  fireEvent.change(input, { target: { value: ` ${id.toUpperCase()} ` } });
  fireEvent.click(button);
  await screen.findByText("hub.enterprise.diagnostics.phases.forward");
  expect(hubApi.enterpriseQueryDiagnostics).toHaveBeenCalledWith(id);
  expect(screen.getByText("employee")).toBeInTheDocument();
  expect(screen.getByText("HTTP 403")).toBeInTheDocument();
  expect(
    screen.getByText("hub.enterprise.diagnostics.unrecorded"),
  ).toBeInTheDocument();

  fireEvent.change(input, { target: { value: missing } });
  fireEvent.click(button);
  await screen.findByText("Query receipt not found");
  expect(screen.queryByText("employee")).toBeNull();
});
