import {
  act,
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
  type DeliveryTestRun,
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
    deliveryTestRuns: vi.fn(),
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

  await act(async () => {
    render(<DeliveryWorkbench admin={false} />);
  });
  fireEvent.click(
    await screen.findByRole(
      "button",
      { name: "Supplier review" },
      { timeout: 5000 },
    ),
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

it("completes a test deployment from a matching GitLab receipt", async () => {
  const timestamp = "2026-12-14T00:00:00Z";
  const commit = "c".repeat(40);
  vi.mocked(hubApi.enterpriseProjects).mockResolvedValue({
    items: [
      {
        id: "supplier",
        name: "Supplier tools",
        resources: { knowledge: [], jira: [], gitlab: ["101"], oa: [] },
      },
    ],
  });
  vi.mocked(hubApi.deliveryWork).mockResolvedValue({
    items: [
      {
        work_id: "work-3",
        kind: "delivery",
        title: "Delivery receipts",
        total_steps: 10,
        done_steps: 3,
        blocked_steps: 0,
        updated_at: timestamp,
      },
    ],
    more: false,
    user_id: "engineer",
    roles: ["engineering"],
    allowed_kinds: ["delivery"],
  });
  const work: DeliveryDetail = {
    work_id: "work-3",
    kind: "delivery",
    title: "Delivery receipts",
    brief: "Verify the pricing changes",
    repository: "acme/pricing",
    target: "production",
    revision: 15,
    release: null,
    approval_needs_review: false,
    team: [{ user_id: "engineer", username: "Wei", roles: ["engineering"] }],
    stages: [
      {
        key: "implementation",
        role: "engineering",
        state: "done",
        assignee_id: "engineer",
        requires: [],
        completed_by: "engineer",
        result: { summary: "Implemented", commit },
        ready: true,
        actions: [],
        evidence_fields: ["commit"],
        gitlab_evidence_mode: "change",
      },
      {
        key: "test_environment",
        role: "engineering",
        state: "active",
        assignee_id: "engineer",
        requires: ["unit_tests"],
        completed_by: null,
        result: null,
        ready: true,
        actions: ["complete"],
        evidence_fields: ["reference", "commit", "target"],
        gitlab_evidence_mode: "verify",
      },
    ],
  };
  const verified: DeliveryTestRun = {
    run_id: "1".repeat(32),
    subtask_id: "qa-task",
    mode: "verify",
    asset_id: "101",
    source_run: "d".repeat(32),
    file_path: null,
    first_line: null,
    state: "succeeded",
    approval_id: "3d7efa87-efe6-40bc-96de-af98ecba5df8",
    reason: null,
    updated_at: timestamp,
    evidence: { commit, pipeline_id: "300", environment: "test" },
  };
  vi.mocked(hubApi.deliveryDetail).mockResolvedValue(work);
  vi.mocked(hubApi.deliveryEvents).mockResolvedValue({
    items: [],
    next_before: null,
  });
  vi.mocked(hubApi.deliveryNewEvents).mockResolvedValue({
    items: [],
    next_before: null,
  });
  vi.mocked(hubApi.deliveryTestRuns).mockResolvedValue({
    items: [
      verified,
      {
        ...verified,
        run_id: "2".repeat(32),
        evidence: { pipeline_id: "301", commit: "d".repeat(40) },
      },
      {
        ...verified,
        run_id: "3".repeat(32),
        state: "failed",
        evidence: { commit, pipeline_id: "302" },
      },
    ],
  });
  const reference = "https://git.example.test/acme/pricing/-/pipelines/300";
  vi.mocked(hubApi.advanceDeliveryStage).mockImplementation(async () => {
    const completed: DeliveryDetail = {
      ...work,
      revision: 16,
      stages: [
        work.stages[0],
        {
          ...work.stages[1],
          state: "done",
          actions: [],
          result: {
            summary: "Verified testing",
            reference,
            commit,
            target: "test",
            gitlab: {
              run_id: verified.run_id,
              approval_id: verified.approval_id!,
              asset_id: "101",
              branch: "qwenpaw-test/source",
              pipeline_id: "300",
              verified_at: timestamp,
            },
          },
        },
      ],
    };
    vi.mocked(hubApi.deliveryDetail).mockResolvedValue(completed);
    vi.mocked(hubApi.deliveryNewEvents).mockResolvedValue({
      items: [
        {
          revision: completed.revision,
          kind: "complete",
          actor_id: "engineer",
          actor_name: "Wei",
          stage_key: "test_environment",
          reply_to: null,
          text: "Verified testing",
          detail: { reference, gitlab: completed.stages[1].result?.gitlab },
          created_at: timestamp,
        },
      ],
      next_before: null,
    });
    return completed;
  });
  render(<DeliveryWorkbench admin={false} gitlabEnabled gitlabExecution />);
  fireEvent.click(
    await screen.findByRole("button", { name: "Delivery receipts" }),
  );
  await screen.findByText("Verify the pricing changes");
  fireEvent.click(screen.getByRole("tab", { name: "hub.deliveryChat.stages" }));
  fireEvent.click(
    screen.getByRole("button", { name: "hub.delivery.actions.complete" }),
  );
  const picker = await screen.findByRole("combobox", {
    name: "hub.delivery.gitlabEvidence.label",
  });
  const dialog = within(picker.closest('[role="dialog"]') as HTMLElement);
  fireEvent.mouseDown(picker);
  const option = await screen.findByText(
    `#300 · test · ${commit.slice(0, 12)}`,
  );
  expect(screen.queryByText(/^#30[12] ·/)).not.toBeInTheDocument();
  fireEvent.click(option);
  expect(
    dialog.queryByRole("textbox", { name: "hub.delivery.evidence.reference" }),
  ).not.toBeInTheDocument();
  fireEvent.change(
    dialog.getByRole("textbox", { name: "hub.delivery.summary" }),
    {
      target: { value: "Verified testing" },
    },
  );
  fireEvent.click(
    dialog.getByRole("button", { name: "hub.delivery.actions.complete" }),
  );
  await waitFor(() =>
    expect(hubApi.advanceDeliveryStage).toHaveBeenCalledWith(
      "supplier",
      "work-3",
      "test_environment",
      {
        revision: 15,
        action: "complete",
        result: { summary: "Verified testing" },
        gitlab_run_id: verified.run_id,
      },
    ),
  );
  expect(await screen.findByRole("link", { name: reference })).toHaveAttribute(
    "href",
    reference,
  );
  fireEvent.click(screen.getByRole("tab", { name: "hub.deliveryChat.title" }));
  expect(
    await screen.findByRole("link", {
      name: "hub.delivery.gitlabEvidence.verified · #300",
    }),
  ).toHaveAttribute("href", reference);
});
