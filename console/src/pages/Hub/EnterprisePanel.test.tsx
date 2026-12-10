import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { hubApi } from "../../api/modules/hub";
import EnterprisePanel from "./EnterprisePanel";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: {
    enterpriseSettings: vi.fn(),
    enterpriseWorkOrder: vi.fn(),
    enterpriseDecision: vi.fn(),
    enterpriseDecisionStatus: vi.fn(),
  },
}));

it("uses the queried OA version and preserves the request across approval", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseWorkOrder).mockResolvedValue({
    asset_id: "OA-1001",
    status: "PENDING",
    version: 3,
    title: "设备领用",
  });
  vi.mocked(hubApi.enterpriseDecision)
    .mockResolvedValueOnce({
      code: "WRITE_APPROVAL_REQUIRED",
      write_request_id: "approval-1",
    })
    .mockResolvedValueOnce({ outcome: "APPLIED", receipt_id: "approval-1" });
  vi.mocked(hubApi.enterpriseDecisionStatus).mockResolvedValue({
    state: "APPROVED",
  });

  render(<EnterprisePanel revision={0} />);
  fireEvent.change(await screen.findByLabelText("hub.enterprise.orderId"), {
    target: { value: "OA-1001" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.search" }),
  );
  await screen.findByText("设备领用");
  fireEvent.change(screen.getByLabelText("hub.enterprise.comment"), {
    target: { value: "Reviewed" },
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "hub.enterprise.submit" }),
  );
  await screen.findByText("hub.enterprise.awaiting");
  const request = vi.mocked(hubApi.enterpriseDecision).mock.calls[0][1];
  expect(request).toMatchObject({
    action: "COMPLETE",
    expected_version: 3,
    comment: "Reviewed",
  });
  expect(request.request_key).toMatch(/^[a-f0-9-]{36}$/);
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.checkStatus" }),
  );
  await screen.findByText("APPROVED");
  expect(hubApi.enterpriseDecisionStatus).toHaveBeenCalledWith(
    request.request_key,
  );
  const resume = screen.getByRole("button", {
    name: "hub.enterprise.submit",
  });
  await waitFor(() => expect(resume).toBeEnabled(), { timeout: 5000 });
  fireEvent.click(resume);
  await waitFor(() =>
    expect(hubApi.enterpriseDecision).toHaveBeenNthCalledWith(
      2,
      "OA-1001",
      request,
    ),
  );
  await screen.findByText("APPLIED", undefined, { timeout: 5000 });
}, 20000);
