import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { expect, it, vi } from "vitest";
import {
  hubApi,
  type DeliveryDetail,
  type DeliveryEvent,
} from "../../api/modules/hub";
import DeliveryWorkbench from "./DeliveryWorkbench";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: {
    enterpriseProjects: vi.fn(),
    deliveryWork: vi.fn(),
    deliveryDetail: vi.fn(),
    deliveryEvents: vi.fn(),
    deliveryNewEvents: vi.fn(),
    readDeliveryGroup: vi.fn(),
    advanceDeliveryStage: vi.fn(),
    sendDeliveryMessage: vi.fn(),
  },
}));

it("opens a task group, starts an assigned stage, mentions the leader and reads a bot report", async () => {
  const timestamp = "2026-12-14T00:00:00Z";
  vi.mocked(hubApi.enterpriseProjects).mockResolvedValue({
    items: [
      {
        id: "supplier",
        name: "Supplier tools",
        resources: { knowledge: [], jira: [], gitlab: [], oa: [] },
      },
    ],
  });
  vi.mocked(hubApi.deliveryWork).mockResolvedValue({
    items: [
      {
        work_id: "work-2",
        kind: "coordination",
        title: "Supplier review",
        total_steps: 4,
        done_steps: 1,
        blocked_steps: 0,
        updated_at: timestamp,
      },
    ],
    more: false,
    user_id: "engineer",
    roles: ["engineering"],
    allowed_kinds: ["coordination"],
  });
  let work: DeliveryDetail = {
    work_id: "work-2",
    kind: "coordination",
    title: "Supplier review",
    brief: "Review new filters",
    repository: null,
    target: null,
    revision: 8,
    release: null,
    approval_needs_review: false,
    team: [
      { user_id: "engineer", username: "Wei", roles: ["engineering"] },
      { user_id: "lead", username: "Chen", roles: ["leader"] },
    ],
    stages: [
      {
        key: "coordinate_engineering",
        role: "engineering",
        state: "waiting",
        requires: [],
        assignee_id: "engineer",
        completed_by: null,
        result: null,
        ready: true,
        actions: ["start"],
        evidence_fields: [],
      },
    ],
  };
  const question: DeliveryEvent = {
    revision: 8,
    kind: "question",
    actor_id: "lead",
    actor_name: "Chen",
    stage_key: null,
    reply_to: null,
    text: "Is the filter testable?",
    detail: {},
    created_at: timestamp,
  };
  vi.mocked(hubApi.deliveryDetail).mockImplementation(async () => work);
  vi.mocked(hubApi.deliveryEvents).mockResolvedValue({
    items: [question],
    next_before: null,
  });
  const report: DeliveryEvent = {
    revision: 10,
    kind: "bot",
    actor_id: "delivery-task-bot",
    actor_name: "Task Bot",
    stage_key: null,
    reply_to: 9,
    text: null,
    detail: { command: "report", done: 1, total: 4 },
    attachment: { name: "task-progress.json", size: 200 },
    created_at: timestamp,
  };
  let reportReady = false;
  vi.mocked(hubApi.deliveryNewEvents).mockImplementation(
    async (_project, _work, after) => ({
      items: reportReady && after < report.revision ? [report] : [],
      next_before: null,
    }),
  );
  vi.mocked(hubApi.readDeliveryGroup).mockResolvedValue(undefined);
  vi.mocked(hubApi.advanceDeliveryStage).mockImplementation(async () => {
    work = {
      ...work,
      revision: 9,
      stages: [
        { ...work.stages[0], state: "active", actions: ["block", "complete"] },
      ],
    };
    return work;
  });
  vi.mocked(hubApi.sendDeliveryMessage).mockImplementation(
    async (_project, _work, input) => {
      if (input.text === "/report" && input.notify_bot) reportReady = true;
    },
  );

  render(<DeliveryWorkbench admin={false} />);
  fireEvent.click(
    await screen.findByRole("button", { name: "Supplier review" }),
  );
  expect(await screen.findByText("Review new filters")).toBeInTheDocument();
  expect(
    await screen.findByText("Is the filter testable?"),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "hub.deliveryChat.stages" }));
  fireEvent.click(
    screen.getByRole("button", { name: "hub.delivery.actions.start" }),
  );
  const help = await screen.findByText("hub.delivery.startHelp");
  const dialog = help.closest('[role="dialog"]');
  expect(dialog).toBeInTheDocument();
  fireEvent.click(
    within(dialog as HTMLElement).getByRole("button", {
      name: "hub.delivery.actions.start",
    }),
  );
  await waitFor(() =>
    expect(hubApi.advanceDeliveryStage).toHaveBeenCalledWith(
      "supplier",
      "work-2",
      "coordinate_engineering",
      { revision: 8, action: "start" },
    ),
  );
  expect(
    await screen.findByText("hub.delivery.states.active"),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "hub.deliveryChat.title" }));
  fireEvent.click(
    screen.getByRole("button", { name: "hub.delivery.events.reply" }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.deliveryChat.mention" }),
  );
  fireEvent.mouseDown(
    screen.getByRole("combobox", { name: "hub.deliveryChat.mention" }),
  );
  fireEvent.click(await screen.findByText("@Chen"));
  fireEvent.change(
    screen.getByRole("textbox", { name: "hub.delivery.message" }),
    { target: { value: "Ready in staging" } },
  );
  fireEvent.click(screen.getByRole("button", { name: "hub.delivery.send" }));
  await waitFor(() =>
    expect(hubApi.sendDeliveryMessage).toHaveBeenCalledWith(
      "supplier",
      "work-2",
      {
        kind: "reply",
        text: "Ready in staging",
        reply_to: 8,
        mentions: ["lead"],
        notify_bot: false,
        request_id: expect.stringMatching(/^[0-9a-f]{32}$/),
      },
    ),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.deliveryChat.report" }),
  );
  expect(
    await screen.findByRole("button", { name: "hub.deliveryChat.download" }),
  ).toBeInTheDocument();
  expect(hubApi.deliveryNewEvents).toHaveBeenCalledWith(
    "supplier",
    "work-2",
    8,
    expect.any(AbortSignal),
  );
});
