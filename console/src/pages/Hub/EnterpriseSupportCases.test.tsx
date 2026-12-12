import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { hubApi, type HubSupportCaseDetail } from "../../api/modules/hub";
import EnterpriseSupportCases, {
  EnterpriseAccessSnapshots,
} from "./EnterpriseSupportCases";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: {
    createSupportCase: vi.fn(),
    supportCases: vi.fn(),
    supportCase: vi.fn(),
    updateSupportCase: vi.fn(),
    captureAccessSnapshot: vi.fn(),
  },
}));

const caseId = "3c311111-2222-4333-8444-555555555555";
const receipt = "a".repeat(32);
const time = "2026-12-12T12:00:00Z";
const openCase: HubSupportCaseDetail = {
  case_id: caseId,
  service: "general",
  reason: "incorrect_result",
  state: "open",
  query_id: receipt,
  resolution: null,
  revision: 1,
  created_at: time,
  updated_at: time,
  events: [
    {
      revision: 1,
      action: "create",
      actor_role: "employee",
      resolution: null,
      occurred_at: time,
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
});

it("links a suggested receipt and reuses the submission key after a failed refresh", async () => {
  vi.mocked(hubApi.createSupportCase).mockResolvedValue(openCase);
  vi.mocked(hubApi.supportCase)
    .mockRejectedValueOnce(new Error("Connection lost"))
    .mockResolvedValue(openCase);
  vi.mocked(hubApi.supportCases).mockResolvedValue({
    items: [openCase],
    next_before: null,
  });
  render(<EnterpriseSupportCases suggestedReceipt={{ id: receipt }} />);
  const submit = screen.getByRole("button", { name: "hub.support.create" });
  const input = screen.getByRole("textbox", {
    name: "hub.support.receiptInput",
  });
  expect(input).toHaveValue(receipt);
  fireEvent.click(submit);
  await screen.findByText("Connection lost");
  expect(input).toHaveValue(receipt);
  fireEvent.click(submit);
  await screen.findByText("hub.support.history");
  const calls = vi.mocked(hubApi.createSupportCase).mock.calls;
  expect(calls).toHaveLength(2);
  expect(calls[0][0]).toEqual({
    case_id: expect.stringMatching(/^[0-9a-f-]{36}$/),
    service: "general",
    reason: "incorrect_result",
    query_id: receipt,
  });
  expect(calls[0]).toEqual(calls[1]);
});

it("uses the administrator detail revision when claiming a case", async () => {
  const assigned: HubSupportCaseDetail = {
    ...openCase,
    state: "assigned",
    revision: 2,
    assigned_to_me: true,
    assignee_username: "operator",
  };
  vi.mocked(hubApi.supportCase)
    .mockResolvedValueOnce(openCase)
    .mockResolvedValue(assigned);
  vi.mocked(hubApi.updateSupportCase).mockResolvedValue(assigned);
  vi.mocked(hubApi.supportCases).mockResolvedValue({
    items: [assigned],
    next_before: null,
  });
  render(<EnterpriseSupportCases admin />);
  fireEvent.change(
    screen.getByRole("textbox", { name: "hub.support.caseId" }),
    {
      target: { value: caseId },
    },
  );
  fireEvent.click(screen.getByRole("button", { name: "hub.support.findCase" }));
  fireEvent.click(
    await screen.findByRole("button", { name: "hub.support.action.claim" }),
  );
  await screen.findByRole("button", { name: "hub.support.action.release" });
  expect(hubApi.updateSupportCase).toHaveBeenCalledWith(true, caseId, {
    action: "claim",
    revision: 1,
    resolution: undefined,
  });
});

it("shows the before and after access state following a capture", async () => {
  const before = { status: "ready" as const, count: 2 };
  const after = { status: "access_denied" as const };
  vi.mocked(hubApi.captureAccessSnapshot).mockResolvedValue({
    previous: { checked_at: time, checks: { gitlab: before } },
    current: { checked_at: "2026-12-12T13:00:00Z", checks: { gitlab: after } },
    changes: [{ service: "gitlab", before, after }],
  });
  render(<EnterpriseAccessSnapshots />);
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.snapshots.capture" }),
  );
  await waitFor(() => {
    expect(
      screen.getByText(/hub\.enterprise\.checkStatus\.ready/),
    ).toBeInTheDocument();
    expect(
      screen.getAllByText(/hub\.enterprise\.checkStatus\.access_denied/),
    ).toHaveLength(2);
  });
  expect(hubApi.captureAccessSnapshot).toHaveBeenCalledTimes(1);
});
