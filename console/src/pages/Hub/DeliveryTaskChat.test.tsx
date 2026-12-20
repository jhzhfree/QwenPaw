import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { hubApi, type DeliveryEvent, type DeliveryTestRun } from "../../api/modules/hub";
import DeliveryTaskChat from "./DeliveryTaskChat";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: {
    deliveryEvents: vi.fn(),
    deliveryNewEvents: vi.fn(),
    readDeliveryGroup: vi.fn(),
    sendDeliveryMessage: vi.fn(),
    deliverySubtasks: vi.fn(),
    deliveryTestRuns: vi.fn(),
    startDeliveryTestRun: vi.fn(),
  },
}));

it("submits a multi-role delegation and shows a directly mentioned agent's deliverable", async () => {
  const date = "2026-12-14T00:00:00Z";
  const item = {
    subtask_id: "product-task",
    role: "product",
    assignee_id: "employee",
    source_revision: 1,
    depends_on: null,
    state: "delivered",
    reason: null,
    updated_at: date,
  } as const;
  let events: DeliveryEvent[] = [];
  vi.mocked(hubApi.deliveryEvents).mockResolvedValue({
    items: [],
    next_before: null,
  });
  vi.mocked(hubApi.deliveryNewEvents).mockImplementation(
    async (_p, _w, after) => ({
      items: events.filter((event) => event.revision > after),
      next_before: null,
    }),
  );
  vi.mocked(hubApi.readDeliveryGroup).mockResolvedValue(undefined);
  vi.mocked(hubApi.deliverySubtasks).mockResolvedValue({ items: [item] });
  vi.mocked(hubApi.sendDeliveryMessage).mockImplementation(
    async (_p, _w, message) => {
      if (message.agents?.[0] === "product" && !message.delegate) {
        events = [
          {
            revision: 2,
            kind: "subtask",
            actor_id: "delivery-task-bot",
            actor_name: "Task Bot",
            stage_key: null,
            reply_to: 1,
            text: "Acceptance draft ready",
            created_at: date,
            detail: {
              subtask: item,
              deliverable: "Confirm baseline and rollback.",
            },
          },
        ];
      }
    },
  );

  render(
    <DeliveryTaskChat
      project="p"
      work="w"
      user="leader"
      members={[{ user_id: "employee", username: "Lin", roles: ["product"] }]}
      canDelegate
      active
      refresh={0}
      onMentionsRead={vi.fn()}
    />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "hub.deliveryAgents.delegate" }),
  );
  const text = await screen.findByRole("textbox", {
    name: "hub.deliveryAgents.brief",
  });
  fireEvent.change(text, { target: { value: "Prepare the supplier handoff" } });
  const dialog = within(text.closest('[role="dialog"]') as HTMLElement);
  fireEvent.click(
    dialog.getByRole("button", { name: "hub.deliveryAgents.dispatch" }),
  );
  await waitFor(() =>
    expect(hubApi.sendDeliveryMessage).toHaveBeenCalledWith(
      "p",
      "w",
      expect.objectContaining({
        text: "Prepare the supplier handoff",
        delegate: true,
        agents: ["product", "engineering", "qa"],
        request_id: expect.stringMatching(/^[0-9a-f]{32}$/),
      }),
    ),
  );
  await waitFor(() =>
    expect(
      screen.queryByRole("textbox", { name: "hub.deliveryAgents.brief" }),
    ).not.toBeInTheDocument(),
  );

  fireEvent.click(
    screen.getByRole("button", { name: "hub.deliveryChat.mention" }),
  );
  fireEvent.mouseDown(
    screen.getByRole("combobox", { name: "hub.deliveryChat.mention" }),
  );
  fireEvent.click(await screen.findByText("@hub.deliveryAgents.roles.product"));
  fireEvent.change(
    screen.getByRole("textbox", { name: "hub.delivery.message" }),
    { target: { value: "Draft exit criteria" } },
  );
  fireEvent.click(screen.getByRole("button", { name: "hub.delivery.send" }));
  expect(await screen.findByText("Acceptance draft ready")).toBeInTheDocument();
  fireEvent.click(screen.getByText("hub.deliveryAgents.result"));
  expect(
    screen.getByText("Confirm baseline and rollback."),
  ).toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "hub.deliveryAgents.tasks" }),
  );
  await waitFor(() =>
    expect(hubApi.deliverySubtasks).toHaveBeenCalledWith("p", "w"),
  );
});

it("shows test receipts in the group and lets QA verify a recorded commit", async () => {
  const commit = "c".repeat(40);
  const change: DeliveryTestRun = {
    run_id: "a".repeat(32),
    subtask_id: "engineering-task",
    mode: "change",
    asset_id: "101",
    source_run: null,
    file_path: "src/pricing.py",
    first_line: 1,
    state: "succeeded",
    approval_id: null,
    reason: null,
    updated_at: "2026-12-14T00:00:00Z",
    evidence: { commit },
  };
  const result: DeliveryTestRun = {
    ...change, run_id: "b".repeat(32), mode: "verify", file_path: null, first_line: null,
    source_run: change.run_id,
    approval_id: "d".repeat(48),
    approval_gateway: "eac",
    evidence: {
      commit, pipeline_id: "300", unit_state: "success", deploy_state: "success",
      environment: "test", artifacts: [{
        name: "tests.zip", job_id: "88",
        url: "https://git.example.test/acme/pricing/-/jobs/88/artifacts/download",
      }],
    },
  };
  vi.mocked(hubApi.deliveryEvents).mockResolvedValue({
    items: [{
      revision: 2, kind: "test_run", actor_id: "delivery-task-bot", actor_name: "Task Bot",
      stage_key: null, reply_to: 1, text: null, created_at: result.updated_at,
      detail: { test_run: result },
    }],
    next_before: null,
  });
  vi.mocked(hubApi.deliveryNewEvents).mockResolvedValue({ items: [], next_before: null });
  vi.mocked(hubApi.readDeliveryGroup).mockResolvedValue(undefined);
  vi.mocked(hubApi.deliveryTestRuns).mockResolvedValue({ items: [change] });
  vi.mocked(hubApi.startDeliveryTestRun).mockResolvedValue({ ...result, state: "preparing", evidence: {} });

  render(
    <DeliveryTaskChat
      project="p" work="w" user="qa" members={[]} canDelegate={false} active
      refresh={0} onMentionsRead={vi.fn()} testDelivery={{ assets: ["101"], roles: ["qa"] }}
    />,
  );
  expect(await screen.findByRole("link", { name: "tests.zip · #88" })).toHaveAttribute(
    "href", result.evidence.artifacts?.[0].url,
  );
  expect(screen.getByText(`hub.deliveryTestRuns.eacApproval · ${result.approval_id}`)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "hub.deliveryTestRuns.title" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.queryByRole("textbox", { name: "hub.deliveryTestRuns.file" })).not.toBeInTheDocument();
  fireEvent.mouseDown(dialog.getByRole("combobox", { name: "hub.deliveryTestRuns.source" }));
  fireEvent.click(await screen.findByText(`src/pricing.py · ${commit}`));
  fireEvent.change(dialog.getByRole("textbox", { name: "hub.deliveryTestRuns.instruction" }), {
    target: { value: "Run the configured test pipeline" },
  });
  fireEvent.click(dialog.getByRole("button", { name: "hub.deliveryTestRuns.submit" }));
  await waitFor(() => expect(hubApi.startDeliveryTestRun).toHaveBeenCalledWith("p", "w", {
    request_id: expect.stringMatching(/^[0-9a-f]{32}$/),
    mode: "verify", asset_id: "101", source_run: change.run_id,
    instruction: "Run the configured test pipeline",
  }));
});
