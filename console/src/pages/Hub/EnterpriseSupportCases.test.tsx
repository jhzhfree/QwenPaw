import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { hubApi, type HubSupportCaseDetail } from "../../api/modules/hub";
import EnterpriseSupportCases, {
  EnterpriseAccessSnapshots,
} from "./EnterpriseSupportCases";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, params?: { hours?: number }) =>
      params?.hours ? `${key}.${params.hours}` : key,
  }),
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: {
    createSupportCase: vi.fn(),
    supportCases: vi.fn(),
    supportCase: vi.fn(),
    updateSupportCase: vi.fn(),
    captureAccessSnapshot: vi.fn(),
    supportInbox: vi.fn(),
    acknowledgeSupportNotices: vi.fn(),
    supportAssignees: vi.fn(),
    sendSupportReminders: vi.fn(),
    supportViews: vi.fn(),
    saveSupportView: vi.fn(),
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

it("filters cases by minimum reply wait and sends the selected queue order", async () => {
  vi.mocked(hubApi.supportCases).mockResolvedValue({
    items: [
      {
        ...openCase,
        state: "assigned",
        needs_reply: true,
        reply_requested_at: time,
      },
    ],
    next_before: "3c311111-2222-4333-8444-555555555554",
  });
  render(<EnterpriseSupportCases />);
  fireEvent.mouseDown(
    screen.getByRole("combobox", { name: "hub.support.queue.orderLabel" }),
  );
  fireEvent.click(await screen.findByText("hub.support.queue.oldest_reply"));
  fireEvent.mouseDown(
    screen.getByRole("combobox", { name: "hub.support.queue.waitLabel" }),
  );
  fireEvent.click(await screen.findByText("hub.support.queue.waitHours.24"));
  expect(
    screen.getByRole("checkbox", { name: "hub.support.followup.filter" }),
  ).toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "hub.support.load" }));
  await screen.findByText(/hub\.support\.queue\.waitSince/);
  expect(hubApi.supportCases).toHaveBeenCalledWith(
    false,
    { order: "oldest_reply", min_reply_hours: 24 },
    undefined,
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.queue.next" }),
  );
  expect(hubApi.supportCases).toHaveBeenLastCalledWith(
    false,
    { order: "oldest_reply", min_reply_hours: 24 },
    "3c311111-2222-4333-8444-555555555554",
  );
});

it("applies an employee's saved view to the first page of the current queue", async () => {
  const filters = { service: "jira" as const, needs_reply: false };
  vi.mocked(hubApi.supportViews).mockResolvedValue({
    items: [
      {
        view_id: "3c311111-2222-4333-8444-555555555553",
        name: "My Jira",
        revision: 1,
        filters,
        created_at: time,
        updated_at: time,
      },
    ],
  });
  vi.mocked(hubApi.supportCases)
    .mockResolvedValueOnce({ items: [openCase], next_before: caseId })
    .mockResolvedValueOnce({ items: [], next_before: null });
  render(<EnterpriseSupportCases />);
  fireEvent.click(screen.getByRole("button", { name: "hub.support.load" }));
  await screen.findByRole("button", { name: "hub.support.queue.next" });
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.views.load" }),
  );
  fireEvent.mouseDown(
    await screen.findByRole("combobox", { name: "hub.support.views.choose" }),
  );
  fireEvent.click(await screen.findByText("My Jira"));
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.views.apply" }),
  );
  await screen.findByText("hub.support.empty");
  expect(hubApi.supportCases).toHaveBeenLastCalledWith(
    false,
    filters,
    undefined,
  );
  expect(
    screen.queryByRole("button", { name: "hub.support.queue.next" }),
  ).not.toBeInTheDocument();
});

it("reuses the new view identifier when retrying a lost save response", async () => {
  vi.mocked(hubApi.supportViews).mockResolvedValue({ items: [] });
  vi.mocked(hubApi.saveSupportView)
    .mockRejectedValueOnce(new Error("Connection interrupted"))
    .mockImplementationOnce(async (_admin, id, input) => ({
      ...input,
      view_id: id,
      revision: 1,
      created_at: time,
      updated_at: time,
    }));
  render(<EnterpriseSupportCases admin />);
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.views.load" }),
  );
  const name = await screen.findByRole("textbox", {
    name: "hub.support.views.name",
  });
  fireEvent.change(name, { target: { value: " Daily review " } });
  const save = screen.getByRole("button", { name: "hub.support.views.save" });
  fireEvent.click(save);
  await screen.findByText("Connection interrupted");
  fireEvent.click(save);
  await screen.findByRole("button", { name: "hub.support.views.replace" });
  const calls = vi.mocked(hubApi.saveSupportView).mock.calls;
  expect(calls).toHaveLength(2);
  expect(calls[0]).toEqual([
    true,
    expect.any(String),
    { name: "Daily review", filters: {}, revision: 0 },
  ]);
  expect(calls[0]).toEqual(calls[1]);
});

it("sends reminders only for selected ready cases that I handle", async () => {
  const ready = {
    ...openCase,
    state: "assigned" as const,
    assigned_to_me: true,
    needs_reply: true,
    reminder: {
      status: "ready" as const,
      sent: 0,
      last_sent_at: null,
      next_at: time,
    },
  };
  const other = {
    ...ready,
    case_id: "3c311111-2222-4333-8444-555555555554",
    assigned_to_me: false,
  };
  const waiting = {
    ...ready,
    case_id: "3c311111-2222-4333-8444-555555555553",
    reminder: { ...ready.reminder, status: "waiting" as const },
  };
  vi.mocked(hubApi.supportCases)
    .mockResolvedValueOnce({
      items: [ready, other, waiting],
      next_before: null,
    })
    .mockResolvedValueOnce({ items: [], next_before: null });
  vi.mocked(hubApi.sendSupportReminders).mockResolvedValue({ sent: 1 });
  render(<EnterpriseSupportCases admin />);
  fireEvent.click(
    screen.getByRole("checkbox", { name: "hub.support.reminder.filter" }),
  );
  fireEvent.click(screen.getByRole("button", { name: "hub.support.load" }));
  fireEvent.click(
    await screen.findByRole("checkbox", {
      name: "hub.support.reminder.selectCase",
    }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.reminder.sendSelected" }),
  );
  await screen.findByText("hub.support.reminder.delivered");
  expect(hubApi.sendSupportReminders).toHaveBeenCalledWith([
    { case_id: caseId, revision: ready.revision },
  ]);
  expect(hubApi.supportCases).toHaveBeenLastCalledWith(true, {
    reminder_ready: true,
  });
});

it("refreshes reminder timing and hides the detail action during cooldown", async () => {
  const ready: HubSupportCaseDetail = {
    ...openCase,
    state: "assigned",
    assigned_to_me: true,
    revision: 3,
    needs_reply: true,
    reminder: { status: "ready", sent: 0, last_sent_at: null, next_at: time },
  };
  const updated: HubSupportCaseDetail = {
    ...ready,
    revision: 4,
    reminder: {
      status: "waiting",
      sent: 1,
      last_sent_at: time,
      next_at: "2026-12-13T12:00:00Z",
    },
  };
  vi.mocked(hubApi.supportCase)
    .mockResolvedValueOnce(ready)
    .mockResolvedValue(updated);
  vi.mocked(hubApi.supportCases).mockResolvedValue({
    items: [updated],
    next_before: null,
  });
  vi.mocked(hubApi.sendSupportReminders).mockResolvedValue({ sent: 1 });
  render(<EnterpriseSupportCases admin />);
  fireEvent.change(
    screen.getByRole("textbox", { name: "hub.support.caseId" }),
    { target: { value: caseId } },
  );
  fireEvent.click(screen.getByRole("button", { name: "hub.support.findCase" }));
  fireEvent.click(
    await screen.findByRole("button", { name: "hub.support.reminder.sendOne" }),
  );
  await screen.findByText("hub.support.reminder.status.waiting");
  expect(
    screen.queryByRole("button", { name: "hub.support.reminder.sendOne" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByText(/hub\.support\.reminder\.nextAt/),
  ).toBeInTheDocument();
  expect(hubApi.sendSupportReminders).toHaveBeenCalledWith([
    { case_id: caseId, revision: 3 },
  ]);
});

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

it("opens a notification's case and writes only a selected page of unread IDs", async () => {
  vi.mocked(hubApi.supportCase).mockResolvedValue(openCase);
  vi.mocked(hubApi.supportInbox)
    .mockResolvedValueOnce({
      items: [
        {
          notification_id: 19,
          case_id: caseId,
          revision: 2,
          action: "request_followup",
          occurred_at: time,
          read_at: null,
        },
      ],
      next_before: 19,
      unread: 2,
    })
    .mockResolvedValueOnce({ items: [], next_before: null, unread: 1 });
  vi.mocked(hubApi.acknowledgeSupportNotices).mockResolvedValue({
    updated: 1,
    unread: 1,
  });
  render(<EnterpriseSupportCases />);
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.inbox.load" }),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "hub.support.inbox.openCase" }),
  );
  await screen.findByText("hub.support.history");
  expect(hubApi.supportCase).toHaveBeenCalledWith(false, caseId);
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.inbox.readPage" }),
  );
  await screen.findByText("hub.support.inbox.empty");
  expect(hubApi.acknowledgeSupportNotices).toHaveBeenCalledWith(false, [19]);
  expect(hubApi.supportInbox).toHaveBeenLastCalledWith(false, true, undefined);
});

it("submits a structured employee reply at the displayed revision", async () => {
  const pending: HubSupportCaseDetail = {
    ...openCase,
    state: "assigned",
    revision: 3,
    needs_reply: true,
    followup: {
      request_revision: 3,
      prompt: "retry_query",
      status: "pending",
      answer: null,
      requested_at: time,
    },
  };
  const answered: HubSupportCaseDetail = {
    ...pending,
    revision: 4,
    needs_reply: false,
    followup: {
      ...pending.followup!,
      status: "answered",
      answer: "still_affected",
    },
  };
  vi.mocked(hubApi.supportCase)
    .mockResolvedValueOnce(pending)
    .mockResolvedValue(answered);
  vi.mocked(hubApi.supportCases).mockResolvedValue({
    items: [answered],
    next_before: null,
  });
  vi.mocked(hubApi.updateSupportCase).mockResolvedValue(answered);
  render(<EnterpriseSupportCases />);
  fireEvent.change(
    screen.getByRole("textbox", { name: "hub.support.caseId" }),
    { target: { value: caseId } },
  );
  fireEvent.click(screen.getByRole("button", { name: "hub.support.findCase" }));
  const reply = await screen.findByRole("combobox", {
    name: "hub.support.followup.answerLabel",
  });
  fireEvent.mouseDown(reply);
  fireEvent.click(
    await screen.findByText("hub.support.followup.answer.still_affected"),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.action.answer_followup" }),
  );
  await screen.findByText("hub.support.followup.status.answered");
  expect(hubApi.updateSupportCase).toHaveBeenCalledWith(false, caseId, {
    action: "answer_followup",
    answer: "still_affected",
    revision: 3,
    resolution: undefined,
  });
});

it("uses the selected administrator identifier for handoff and refreshes the handler", async () => {
  const assigned: HubSupportCaseDetail = {
    ...openCase,
    state: "assigned",
    revision: 2,
    assigned_to_me: true,
    assignee_username: "primary",
    followup: {
      request_revision: 2,
      prompt: "check_access",
      status: "pending",
      answer: null,
      requested_at: time,
    },
  };
  const handedOff = {
    ...assigned,
    assigned_to_me: false,
    assignee_username: "secondary",
    revision: 3,
  };
  vi.mocked(hubApi.supportCase)
    .mockResolvedValueOnce(assigned)
    .mockResolvedValue(handedOff);
  vi.mocked(hubApi.supportCases).mockResolvedValue({
    items: [handedOff],
    next_before: null,
  });
  vi.mocked(hubApi.updateSupportCase).mockResolvedValue(handedOff);
  vi.mocked(hubApi.supportAssignees).mockResolvedValue({
    items: [{ user_id: "b".repeat(32), username: "secondary" }],
  });
  render(<EnterpriseSupportCases admin />);
  fireEvent.change(
    screen.getByRole("textbox", { name: "hub.support.caseId" }),
    { target: { value: caseId } },
  );
  fireEvent.click(screen.getByRole("button", { name: "hub.support.findCase" }));
  const search = await screen.findByRole("textbox", {
    name: "hub.support.handoff.search",
  });
  fireEvent.change(search, { target: { value: " secon " } });
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.handoff.lookup" }),
  );
  fireEvent.mouseDown(
    await screen.findByRole("combobox", { name: "hub.support.handoff.choose" }),
  );
  fireEvent.click(await screen.findByText("secondary"));
  fireEvent.click(
    screen.getByRole("button", { name: "hub.support.action.handoff" }),
  );
  await waitFor(() =>
    expect(
      screen.queryByRole("button", { name: "hub.support.action.release" }),
    ).not.toBeInTheDocument(),
  );
  expect(hubApi.supportAssignees).toHaveBeenCalledWith("secon");
  expect(hubApi.updateSupportCase).toHaveBeenCalledWith(true, caseId, {
    action: "handoff",
    assignee_id: "b".repeat(32),
    revision: 2,
    resolution: undefined,
  });
});
