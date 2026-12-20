import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { agentsApi } from "../../api/modules/agents";
import { hubApi, type HubOARequest } from "../../api/modules/hub";
import EnterprisePanel from "./EnterprisePanel";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: { days?: number }) =>
      key === "hub.enterprise.jiraDays" ? key + "." + values?.days : key,
  }),
}));
vi.mock("../../api/modules/agents", () => ({
  agentsApi: { listAgents: vi.fn() },
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: {
    enterpriseSettings: vi.fn(),
    legacyArchive: vi.fn(),
    reconcileLegacyArchive: vi.fn(),
    enterpriseQuery: vi.fn(),
    enterpriseProjects: vi.fn(),
    enterpriseProjectSessions: vi.fn(),
    enterpriseProjectSkills: vi.fn(),
    createEnterpriseProjectSession: vi.fn(),
    enterpriseProjectNote: vi.fn(),
    saveEnterpriseProjectNote: vi.fn(),
    enterpriseProjectReceipts: vi.fn(),
    enterpriseProjectHistory: vi.fn(),
    enterpriseProjectHistoryAnswer: vi.fn(),
    deleteEnterpriseProjectHistoryAnswer: vi.fn(),
    enterpriseCheck: vi.fn(),
    myEnterpriseCheck: vi.fn(),
    enterpriseQueryHistory: vi.fn(),
    myEnterpriseQuery: vi.fn(),
    downloadEnterpriseQuery: vi.fn(),
    exportEnterpriseReceipts: vi.fn(),
    enterpriseWorkOrder: vi.fn(),
    enterpriseKnowledgeCatalog: vi.fn(),
    knowledgePresets: vi.fn(),
    createKnowledgePreset: vi.fn(),
    applyKnowledgePreset: vi.fn(),
    inspectKnowledgePresetScope: vi.fn(),
    replaceKnowledgePresetScope: vi.fn(),
    jiraBookmarks: vi.fn(),
    importJiraBookmarks: vi.fn(),
    openJiraBookmark: vi.fn(),
    saveJiraBookmark: vi.fn(),
    checkJiraBookmarks: vi.fn(),
    removeJiraBookmarks: vi.fn(),
    downloadKnowledgeExcerpts: vi.fn(),
    enterpriseKnowledgePlan: vi.fn(),
    enterpriseKnowledgeExcerpts: vi.fn(),
    enterpriseJiraProjects: vi.fn(),
    enterpriseJiraQuery: vi.fn(),
    enterpriseJiraSearch: vi.fn(),
    enterpriseDecision: vi.fn(),
    enterpriseDecisionStatus: vi.fn(),
    enterpriseOARequests: vi.fn(),
    enterpriseOARequestMetadata: vi.fn(),
    enterpriseOAStatusReceipt: vi.fn(),
    enterpriseOARequestStatuses: vi.fn(),
    enterpriseOAFollowUp: vi.fn(),
    enterpriseCreateOARequest: vi.fn(),
    enterpriseResumeOARequest: vi.fn(),
    enterpriseResubmitOARequest: vi.fn(),
    enterpriseWithdrawOARequest: vi.fn(),
    enterpriseOARequestTimeline: vi.fn(),
    enterpriseRequestOAReconciliation: vi.fn(),
  },
}));

it("records an administrator's manual outcome for an archived approval", async () => {
  const key = "hub.legacyArchive";
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false, jira: false, oa: false,
    client_id: "archive-fixture", issuer: "https://hub.example.test/identity",
    legacy_archive_services: ["oa"], legacy_gateway_offline: true,
  });
  const entry = {
    sequence: 71, request_key: "original-request", asset: "PLAT-43",
    approval: { id: "original-approval", state: "UNKNOWN" },
    sealed_at: "2026-12-22T08:00:00Z", needs_review: 1,
    outcome: null, evidence_reference: null,
  };
  const page = { total: 1, captured: 1, sealed: 1, pending_review: 1, next_cursor: null };
  vi.mocked(hubApi.legacyArchive)
    .mockResolvedValueOnce({ ...page, items: [entry] })
    .mockResolvedValue({
      ...page, pending_review: 0,
      items: [{ ...entry, outcome: "APPLIED", evidence_reference: "OA-audit-72" }],
    });
  vi.mocked(hubApi.reconcileLegacyArchive).mockResolvedValue({
    outcome: "APPLIED", reviewed_at: "2026-12-22T09:00:00Z",
  });

  render(<EnterprisePanel revision={0} admin />);
  fireEvent.click(await screen.findByRole("tab", { name: `${key}.title` }));
  expect(await screen.findByText("original-approval")).toBeVisible();
  expect(screen.queryByRole("button", { name: `${key}.collect` })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: `${key}.review` }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: `${key}.outcome` }));
  fireEvent.click(await screen.findByText(`${key}.outcomes.APPLIED`));
  fireEvent.change(screen.getByRole("textbox", { name: `${key}.evidence` }), {
    target: { value: "OA-audit-72" },
  });
  fireEvent.click(screen.getByRole("button", { name: `${key}.confirm` }));
  await waitFor(() => expect(hubApi.reconcileLegacyArchive).toHaveBeenCalledWith("oa", 71, {
    outcome: "APPLIED", evidence_reference: "OA-audit-72",
  }));
  expect(await screen.findByText("OA-audit-72")).toBeVisible();
});

it("imports old Jira bookmarks when migration is enabled", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: true,
    oa: false,
    jira_bookmark_import_enabled: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.importJiraBookmarks).mockResolvedValue({
    added: 1,
    unconfirmed: 0,
  });
  vi.mocked(hubApi.jiraBookmarks).mockResolvedValue({
    items: [
      {
        issue_key: "OPS-42",
        created_at: "2026-12-12T09:00:00Z",
        query_granted: true,
      },
    ],
  });
  render(<EnterprisePanel revision={0} />);
  fireEvent.click(
    await screen.findByRole("button", {
      name: "hub.enterprise.importJiraBookmarks",
    }),
  );
  expect(
    await screen.findByText("hub.enterprise.preferenceImportResult"),
  ).toBeVisible();
  expect(await screen.findByText("OPS-42")).toBeVisible();
  expect(hubApi.importJiraBookmarks).toHaveBeenCalledOnce();
});

it("looks up EAC OA work orders without loading the processing queue", async () => {
  vi.mocked(hubApi.enterpriseOARequests).mockClear();
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    oa_read_only: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseWorkOrder).mockResolvedValueOnce({
    asset_id: "PLAT-42",
    title: "Approved project work order",
    status: "PENDING",
    version: 3,
  });

  render(<EnterprisePanel revision={0} />);
  fireEvent.change(await screen.findByLabelText("hub.enterprise.orderId"), {
    target: { value: "PLAT-42" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.search" }),
  );
  expect(await screen.findByText("Approved project work order")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "hub.enterprise.submit" }),
  ).toBeNull();
  expect(hubApi.enterpriseOARequests).not.toHaveBeenCalled();
});

it("looks up archived legacy approvals without offering execution", async () => {
  const key = "44444444-4444-4444-8444-444444444444";
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    oa_read_only: true,
    oa_history_gateway: "legacy",
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [{
      request_key: key,
      order_id: "PLAT-42",
      action: "COMPLETE",
      expected_version: 3,
      created_at: "2026-12-20T08:30:00Z",
    }],
    next_cursor: null,
  });
  vi.mocked(hubApi.enterpriseOARequestStatuses).mockResolvedValue({
    items: [{ request_key: key, state: "APPROVED" }],
  });
  vi.mocked(hubApi.enterpriseDecisionStatus).mockResolvedValueOnce({
    id: key,
    asset: "PLAT-42",
    state: "APPROVED",
  });

  render(<EnterprisePanel revision={0} />);
  fireEvent.click(await screen.findByRole("button", {
    name: "hub.enterprise.oaArchivedRequests.legacy",
  }));
  await waitFor(() => expect(hubApi.enterpriseOARequests).toHaveBeenCalledWith(
    undefined, "", "legacy",
  ));
  const inspect = await screen.findByRole("button", { name: "hub.enterprise.inspectOrder" });
  await waitFor(() => expect(inspect).toBeEnabled());
  fireEvent.click(inspect);
  expect(await screen.findByRole("button", {
    name: "hub.enterprise.oaDownloadStatusReceipt",
  })).toBeVisible();
  expect(hubApi.enterpriseDecisionStatus).toHaveBeenCalledWith(key, "legacy");
  expect(screen.queryByRole("button", { name: "hub.enterprise.resumeApproved" })).toBeNull();
});

it("shows the EAC receipt without offering manual execution", async () => {
  const key = "44444444-4444-4444-8444-444444444444";
  vi.mocked(hubApi.enterpriseResumeOARequest).mockClear();
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    eac_oa_processing_enabled: true,
    oa_submit_only_enabled: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [
      {
        request_key: key,
        order_id: "PLAT-42",
        action: "COMPLETE",
        expected_version: 3,
        created_at: "2026-12-20T08:30:00Z",
      },
    ],
    next_cursor: null,
  });
  vi.mocked(hubApi.enterpriseOARequestStatuses).mockResolvedValue({
    items: [{ request_key: key, state: "SUCCEEDED" }],
  });
  vi.mocked(hubApi.enterpriseDecisionStatus).mockResolvedValueOnce({
    id: "a".repeat(48),
    asset: "PLAT-42",
    state: "SUCCEEDED",
    receipt_id: 2001,
    receipt: { outcome: "APPLIED" },
  });

  render(<EnterprisePanel revision={0} />);
  expect(
    await screen.findByText("hub.enterprise.eacApprovalHelp"),
  ).toBeVisible();
  fireEvent.click(
    await screen.findByRole("button", { name: "hub.enterprise.inspectOrder" }),
  );
  expect(await screen.findByText("2001")).toBeVisible();
  expect(screen.getByText("hub.enterprise.oaOutcomeApplied")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "hub.enterprise.resumeApproved" }),
  ).toBeNull();
  expect(screen.queryByLabelText("hub.enterprise.legacyRequestKey")).toBeNull();
  expect(hubApi.enterpriseResumeOARequest).not.toHaveBeenCalled();
});

it("opens a bound project session and hides its note when project access is revoked", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false, jira: false, oa: false,
    chat_tools_enabled: true, chat_model_managed: true, project_workspaces_enabled: true,
    client_id: "qwenpaw-fixture", issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseProjects).mockResolvedValue({
    items: [{ id: "procurement", name: "Procurement", resources: {
      knowledge: ["KB_PURCHASE"], jira: [], gitlab: [], oa: [],
    } }],
  });
  vi.mocked(hubApi.enterpriseProjectSessions).mockResolvedValue({
    items: [{ id: "session-1", title: "Current request", agent_id: "buyer", created_at: "2026-12-13" }],
  });
  vi.mocked(agentsApi.listAgents).mockResolvedValue({ agents: [{
    id: "buyer", name: "Buyer", description: "", workspace_dir: "/test",
    enabled: true, backend: "qwenpaw",
  }] });
  vi.mocked(hubApi.enterpriseProjectNote).mockResolvedValue({ text: "Private draft", revision: 2 });
  vi.mocked(hubApi.saveEnterpriseProjectNote).mockResolvedValue({ text: "Updated draft", revision: 3 });
  let revoked = false;
  vi.mocked(hubApi.enterpriseProjectReceipts).mockImplementation(async () => {
    if (revoked) throw new Error("Project unavailable");
    return { items: [] };
  });
  vi.mocked(hubApi.enterpriseQuery)
    .mockResolvedValueOnce({ answer: "Current project answer" })
    .mockImplementationOnce(async () => {
      revoked = true;
      throw new Error("Project unavailable");
    });
  render(<EnterprisePanel revision={0} />);
  fireEvent.click(await screen.findByRole("tab", { name: "hub.projects.title" }));
  const note = await screen.findByRole("textbox", { name: "hub.projects.note" });
  expect(note).toHaveValue("Private draft");
  expect(screen.queryByText("hub.projects.manage")).not.toBeInTheDocument();
  fireEvent.change(note, { target: { value: "Updated draft" } });
  fireEvent.click(screen.getByRole("button", { name: "hub.projects.saveNote" }));
  const binding = { projectId: "procurement", sessionId: "session-1" };
  await waitFor(() => expect(hubApi.saveEnterpriseProjectNote).toHaveBeenCalledWith(
    binding, { revision: 2, text: "Updated draft" },
  ));
  const question = await screen.findByLabelText("hub.enterprise.question");
  fireEvent.change(question, { target: { value: "Read purchase policy" } });
  const submit = screen.getByRole("button", { name: "hub.enterprise.querySubmit" });
  fireEvent.click(submit);
  await screen.findByText("Current project answer");
  expect(hubApi.enterpriseQuery).toHaveBeenCalledWith(
    "buyer", "Read purchase policy", expect.any(AbortSignal), expect.any(Function), binding,
  );
  fireEvent.click(submit);
  await waitFor(() => expect(note).toHaveValue(""));
  expect(screen.queryByText("Current project answer")).not.toBeInTheDocument();
});

it("opts in to each archive and clears a saved answer when verification fails", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false, jira: true, oa: false,
    chat_tools_enabled: true, chat_model_managed: true, project_workspaces_enabled: true,
    project_history_enabled: true, project_history_retention_days: 7,
    client_id: "qwenpaw-fixture", issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseProjects).mockResolvedValue({
    items: [{ id: "procurement", name: "Procurement", resources: {
      knowledge: [], jira: ["OPS"], gitlab: [], oa: [],
    } }],
  });
  vi.mocked(hubApi.enterpriseProjectSessions).mockResolvedValue({
    items: [{ id: "session-1", title: "Current request", agent_id: "buyer", created_at: "2026-12-13" }],
  });
  vi.mocked(hubApi.enterpriseProjectNote).mockResolvedValue({ text: "", revision: 0 });
  vi.mocked(hubApi.enterpriseProjectReceipts).mockResolvedValue({ items: [] });
  const record = {
    id: "archived-id", created_at: "2026-12-13T00:00:00Z", expires_at: "2026-12-20T00:00:00Z",
  };
  let saved = false;
  vi.mocked(hubApi.enterpriseProjectHistory).mockImplementation(async () => ({ items: saved ? [record] : [] }));
  vi.mocked(hubApi.enterpriseQuery).mockImplementationOnce(async () => {
    saved = true;
    return { answer: "Live response" };
  });
  vi.mocked(hubApi.enterpriseProjectHistoryAnswer)
    .mockResolvedValueOnce({ question: "Prior question", answer: "Archived answer" })
    .mockRejectedValueOnce(new Error("Project history sources have changed"));
  render(<EnterprisePanel revision={0} />);
  fireEvent.click(await screen.findByRole("tab", { name: "hub.projects.title" }));
  const archive = await screen.findByRole("checkbox", { name: "hub.projects.archiveThisQuery" });
  expect(archive).not.toBeChecked();
  fireEvent.click(archive);
  const question = await screen.findByLabelText("hub.enterprise.question");
  fireEvent.change(question, { target: { value: "Read OPS-7" } });
  fireEvent.click(screen.getByRole("button", { name: "hub.enterprise.querySubmit" }));
  await screen.findByText("Live response");
  expect(hubApi.enterpriseQuery).toHaveBeenCalledWith(
    "buyer", "Read OPS-7", expect.any(AbortSignal), expect.any(Function),
    { projectId: "procurement", sessionId: "session-1" }, true,
  );
  expect(archive).not.toBeChecked();
  expect(hubApi.enterpriseProjectHistoryAnswer).not.toHaveBeenCalled();
  const open = await screen.findByRole("button", { name: "hub.projects.openHistory" });
  fireEvent.click(open);
  await screen.findByText("Archived answer");
  fireEvent.click(open);
  await screen.findByText("Project history sources have changed");
  expect(screen.queryByText("Archived answer")).not.toBeInTheDocument();
  expect(screen.queryByText("Prior question")).not.toBeInTheDocument();
});

it("opens an employee project session with the selected published skill", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false, jira: true, oa: false,
    chat_tools_enabled: true, chat_model_managed: true, project_workspaces_enabled: true,
    project_skills_enabled: true,
    client_id: "qwenpaw-fixture", issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseProjects).mockResolvedValue({
    items: [{ id: "procurement", name: "Procurement", resources: {
      knowledge: [], jira: ["OPS"], gitlab: [], oa: [],
    } }],
  });
  vi.mocked(hubApi.enterpriseProjectSessions).mockResolvedValue({ items: [] });
  vi.mocked(agentsApi.listAgents).mockResolvedValue({ agents: [{
    id: "buyer", name: "Buyer", description: "", workspace_dir: "/test",
    enabled: true, backend: "qwenpaw",
  }] });
  const skill = { id: "purchase-skill", version: 2, name: "Purchase review" };
  vi.mocked(hubApi.enterpriseProjectSkills).mockResolvedValue({ items: [{
    ...skill, description: "Verify supplier approvals", operations: ["jira"],
  }] });
  vi.mocked(hubApi.createEnterpriseProjectSession).mockResolvedValue({
    id: "skilled-session", title: "Supplier review", agent_id: "buyer", created_at: "2026-12-14", skill,
  });
  vi.mocked(hubApi.enterpriseProjectNote).mockResolvedValue({ text: "", revision: 0 });
  vi.mocked(hubApi.enterpriseProjectReceipts).mockResolvedValue({ items: [] });
  render(<EnterprisePanel revision={0} />);
  fireEvent.click(await screen.findByRole("tab", { name: "hub.projects.title" }));
  const picker = await screen.findByRole("combobox", { name: "hub.skills.chooseForSession" });
  fireEvent.mouseDown(picker);
  fireEvent.click(await screen.findByText("Purchase review · v2"));
  expect(screen.getByText(/Verify supplier approvals/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("hub.projects.sessionTitle"), { target: { value: "Supplier review" } });
  fireEvent.click(screen.getByRole("button", { name: "hub.projects.createSession" }));
  await screen.findByText("hub.skills.bound");
  expect(hubApi.createEnterpriseProjectSession).toHaveBeenCalledWith("procurement", {
    title: "Supplier review", agent_id: "buyer", skill: { id: "purchase-skill", version: 2 },
  });
  expect(screen.queryByText("hub.skills.manage")).not.toBeInTheDocument();
});

it("clears live queries when switching tabs and shows a fresh access denial", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    chat_tools_enabled: true,
    chat_model_managed: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [],
    next_cursor: null,
  });
  vi.mocked(agentsApi.listAgents).mockResolvedValue({
    agents: [
      {
        id: "buyer",
        name: "Buyer",
        description: "",
        workspace_dir: "/test",
        enabled: true,
        backend: "qwenpaw",
      },
    ],
  });
  vi.mocked(hubApi.enterpriseQuery)
    .mockResolvedValueOnce({ answer: "Visible while authorized" })
    .mockImplementationOnce(async (_agent, _question, _signal, onQueryId) => {
      onQueryId("record-id-fixture");
      throw new Error("Access removed");
    });
  render(<EnterprisePanel revision={0} />);
  const live = await screen.findByRole("tab", {
    name: "hub.enterprise.queryTab",
  });
  fireEvent.click(live);
  expect(
    await screen.findByText("hub.enterprise.queryManagedModel"),
  ).toBeTruthy();
  const run = async () => {
    const question = await screen.findByLabelText("hub.enterprise.question");
    fireEvent.change(question, { target: { value: " Read OPS-7 " } });
    const submit = screen.getByRole("button", {
      name: "hub.enterprise.querySubmit",
    });
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(submit);
  };
  fireEvent.click(live);
  await run();
  await screen.findByText("Visible while authorized");
  expect(hubApi.enterpriseQuery).toHaveBeenCalledWith(
    "buyer",
    "Read OPS-7",
    expect.any(AbortSignal),
    expect.any(Function),
  );
  fireEvent.click(screen.getByRole("tab", { name: "hub.enterprise.oa" }));
  await waitFor(() =>
    expect(screen.queryByText("Visible while authorized")).toBeNull(),
  );
  fireEvent.click(live);
  expect(await screen.findByLabelText("hub.enterprise.question")).toHaveValue(
    "",
  );
  await run();
  await screen.findByText("Access removed");
  await screen.findByText(/record-id-fixture/);
  expect(screen.queryByText("Visible while authorized")).toBeNull();
});

it("lets an administrator check commissioning before integrations are configured", async () => {
  vi.mocked(hubApi.enterpriseCheck).mockResolvedValue({
    checked_at: "2026-12-10T00:00:00Z",
    auth_source: "ad",
    query_enabled: false,
    checks: {
      directory: { status: "ready" },
      knowledge: { status: "not_configured" },
      jira: { status: "partial", visible_tools: ["get_jira_issue"] },
      oa: { status: "access_denied" },
    },
  });
  const view = render(
    <EnterprisePanel revision={0} configured={false} admin />,
  );
  expect(hubApi.enterpriseCheck).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.runCheck" }),
  );
  await screen.findByText("hub.enterprise.checkStatus.ready");
  await screen.findByText("hub.enterprise.checkStatus.access_denied");
  await screen.findByText("hub.enterprise.checkTools.get_jira_issue");
  view.rerender(<EnterprisePanel revision={0} configured={false} />);
  expect(
    screen.queryByRole("tab", { name: "hub.enterprise.connectionCheck" }),
  ).toBeNull();
  expect(screen.getByText("hub.support.employeeTitle")).toBeVisible();
});

it("lets an employee check access and reopen a redacted query receipt", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: true,
    oa: false,
    chat_tools_enabled: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.myEnterpriseCheck).mockResolvedValue({
    checked_at: "2026-12-10T00:00:00Z",
    auth_source: "ad",
    query_enabled: true,
    checks: {
      knowledge: { status: "not_configured" },
      jira: { status: "partial", visible_tools: ["get_jira_issue"] },
      oa: { status: "access_denied" },
    },
  });
  const previous = {
    query_id: "70c3e715d4604c7ea82a8fa4901ce727",
    created_at: "2026-12-10T00:00:00Z",
    status: 403,
  };
  vi.mocked(hubApi.enterpriseQueryHistory).mockResolvedValue({
    items: [previous],
    next_before: null,
  });
  vi.mocked(hubApi.myEnterpriseQuery).mockResolvedValue({
    ...previous,
    reads: [{ service: "jira", status: 403 }],
  });
  const workbench = render(<EnterprisePanel revision={0} />);
  fireEvent.click(
    await screen.findByRole("tab", { name: "hub.enterprise.employeeSupport" }),
  );
  expect(
    screen.queryByRole("tab", { name: "hub.enterprise.connectionCheck" }),
  ).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.runCheck" }),
  );
  await screen.findByText("hub.enterprise.checkTools.get_jira_issue");
  expect(screen.queryByText("hub.enterprise.directory")).toBeNull();

  workbench.unmount();
  render(<EnterprisePanel revision={1} />);
  fireEvent.click(
    await screen.findByRole("tab", { name: "hub.enterprise.employeeSupport" }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.loadMyQueries" }),
  );
  await screen.findByText(previous.query_id);
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.inspectQuery" }),
  );
  await screen.findByText("hub.enterprise.queryReads");
  expect(hubApi.myEnterpriseQuery).toHaveBeenCalledWith(previous.query_id);
  expect(screen.getAllByText(/403/)).toHaveLength(2);
  const source = screen.getByRole("combobox", {
    name: "hub.enterprise.querySource",
  });
  await waitFor(() => expect(source).toBeEnabled());
  fireEvent.mouseDown(source);
  fireEvent.click(
    await screen.findByText("hub.enterprise.querySources.knowledge_console"),
  );
  fireEvent.change(screen.getByLabelText("hub.enterprise.historyDate.since"), {
    target: { value: "2026-12-10" },
  });
  fireEvent.click(
    screen.getByRole("checkbox", { name: "hub.enterprise.onlyReadErrors" }),
  );
  vi.mocked(hubApi.enterpriseQueryHistory)
    .mockResolvedValueOnce({
      items: [{ ...previous, failed_reads: 1 }],
      next_before: previous.query_id,
    })
    .mockResolvedValueOnce({ items: [], next_before: null });
  fireEvent.click(
    screen.getByRole("button", { name: /hub\.enterprise\.loadMyQueries$/ }),
  );
  await screen.findByText("hub.enterprise.failedReads");
  fireEvent.click(
    await screen.findByRole("button", { name: "hub.enterprise.historyMore" }),
  );
  await waitFor(() =>
    expect(hubApi.enterpriseQueryHistory).toHaveBeenLastCalledWith(
      { source: "knowledge_console", since: "2026-12-10", read_errors: true },
      previous.query_id,
    ),
  );
  const input = await screen.findByLabelText("hub.enterprise.queryReceiptId");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, {
    target: { value: previous.query_id.toUpperCase() },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.findQueryReceipt" }),
  );
  await screen.findByText("hub.enterprise.queryReads");
  expect(hubApi.myEnterpriseQuery).toHaveBeenLastCalledWith(previous.query_id);

  vi.mocked(hubApi.downloadEnterpriseQuery).mockResolvedValue({
    ...previous,
    reads: [{ service: "jira", status: 403 }],
  });
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = vi.fn(() => "blob:query-fixture");
      static revokeObjectURL = vi.fn();
    },
  );
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  try {
    fireEvent.click(
      screen.getByRole("button", {
        name: "hub.enterprise.downloadQueryReceipt",
      }),
    );
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect(click.mock.contexts[0]).toHaveProperty(
      "download",
      "enterprise-query-" + previous.query_id + ".json",
    );
    expect(hubApi.downloadEnterpriseQuery).toHaveBeenLastCalledWith(
      previous.query_id,
    );
  } finally {
    click.mockRestore();
    vi.unstubAllGlobals();
  }
});

it("restores a saved request after reopening and enables continuation only after approval", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    chat_tools_enabled: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseWorkOrder).mockResolvedValue({
    asset_id: "OA-1001",
    status: "PENDING",
    version: 3,
    title: "设备领用",
  });
  let saved: HubOARequest | undefined;
  vi.mocked(hubApi.enterpriseOARequests).mockImplementation(async () => ({
    items: saved ? [saved] : [],
    next_cursor: null,
  }));
  vi.mocked(hubApi.enterpriseOARequestStatuses).mockImplementation(
    async (keys) => ({
      items: keys.map((request_key) => ({ request_key, state: "PENDING" })),
    }),
  );
  vi.mocked(hubApi.enterpriseCreateOARequest).mockImplementation(
    async (request) => {
      saved = {
        request_key: request.request_key,
        order_id: request.order_id,
        action: request.action,
        expected_version: request.expected_version,
        created_at: "2026-12-10T08:31:00Z",
      };
      return {
        code: "WRITE_APPROVAL_REQUIRED",
        write_request_id: "approval-1",
      };
    },
  );
  vi.mocked(hubApi.enterpriseDecisionStatus)
    .mockResolvedValueOnce({ state: "PENDING" })
    .mockResolvedValueOnce({ state: "APPROVED" });
  vi.mocked(hubApi.enterpriseResumeOARequest).mockResolvedValue({
    outcome: "APPLIED",
    receipt_id: "approval-1",
  });

  const first = render(<EnterprisePanel revision={0} />);
  await screen.findByText("hub.enterprise.chatToolsEnabled");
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
  const request = vi.mocked(hubApi.enterpriseCreateOARequest).mock.calls[0][0];
  expect(request).toMatchObject({
    order_id: "OA-1001",
    action: "COMPLETE",
    expected_version: 3,
    comment: "Reviewed",
  });
  expect(request.request_key).toMatch(/^[a-f0-9-]{36}$/);

  first.unmount();
  render(<EnterprisePanel revision={0} />);
  const inspect = await screen.findByRole("button", {
    name: "hub.enterprise.inspectOrder",
  });
  fireEvent.click(inspect);
  await screen.findByText("PENDING");
  const resume = screen.getByRole("button", {
    name: "hub.enterprise.resumeApproved",
  });
  await waitFor(() => expect(inspect).toBeEnabled(), { timeout: 5000 });
  expect(resume).toBeDisabled();
  fireEvent.click(inspect);
  await screen.findByText("APPROVED");
  await waitFor(() => expect(resume).toBeEnabled(), { timeout: 5000 });
  fireEvent.click(resume);
  await screen.findByText("APPLIED", undefined, { timeout: 5000 });
  expect(screen.getByText("hub.enterprise.oaOutcomeApplied")).toBeVisible();
  expect(hubApi.enterpriseResumeOARequest).toHaveBeenCalledWith(
    request.request_key,
  );
  expect(hubApi.enterpriseCreateOARequest).toHaveBeenCalledTimes(1);
  expect(hubApi.enterpriseDecision).not.toHaveBeenCalled();
}, 20000);

it("recovers an unconfirmed approval under its original key without resuming it", async () => {
  vi.mocked(hubApi.enterpriseResumeOARequest).mockClear();
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    oa_submit_only_enabled: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  const key = "44444444-4444-4444-8444-444444444444";
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [
      {
        request_key: key,
        order_id: "OA-401",
        action: "COMPLETE",
        expected_version: 1,
        created_at: "2026-12-11T08:30:00Z",
      },
    ],
    next_cursor: null,
  });
  vi.mocked(hubApi.enterpriseOARequestStatuses).mockResolvedValue({
    items: [{ request_key: key, state: "UNAVAILABLE" }],
  });
  vi.mocked(hubApi.enterpriseDecisionStatus).mockRejectedValueOnce(
    new Error("Approval status unavailable"),
  );
  vi.mocked(hubApi.enterpriseResubmitOARequest).mockResolvedValue({
    state: "APPROVED",
    id: "approval-401",
  });

  render(<EnterprisePanel revision={0} />);
  await screen.findByText("hub.enterprise.oaStates.UNAVAILABLE");
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.inspectOrder" }),
  );
  await screen.findByText("Approval status unavailable");
  fireEvent.click(
    await screen.findByRole("button", {
      name: /hub\.enterprise\.resubmitForApproval/,
    }),
  );
  await screen.findByText("hub.enterprise.oaStates.APPROVED");
  expect(hubApi.enterpriseResubmitOARequest).toHaveBeenCalledExactlyOnceWith(
    key,
  );
  expect(hubApi.enterpriseResumeOARequest).not.toHaveBeenCalled();
  expect(
    screen.getByRole("button", { name: "hub.enterprise.resumeApproved" }),
  ).toBeEnabled();
  expect(
    screen.queryByRole("button", {
      name: /hub\.enterprise\.resubmitForApproval/,
    }),
  ).toBeNull();
});

it.each([false, true])(
  "confirms withdrawal and records the terminal state (lost response: %s)",
  async (lostResponse) => {
    vi.mocked(hubApi.enterpriseResumeOARequest).mockClear();
    vi.mocked(hubApi.enterpriseWithdrawOARequest).mockClear();
    vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
      knowledge: false,
      jira: false,
      oa: true,
      oa_withdrawal_enabled: true,
      client_id: "qwenpaw-fixture",
      issuer: "https://hub.example.test/identity",
    });
    const key = "11111111-4321-4555-8111-111111111117";
    vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
      items: [
        {
          request_key: key,
          order_id: "OA-547",
          action: "COMPLETE",
          expected_version: 1,
          created_at: "2026-12-11T08:30:00Z",
        },
      ],
      next_cursor: null,
    });
    vi.mocked(hubApi.enterpriseOARequestStatuses).mockResolvedValue({
      items: [{ request_key: key, state: "APPROVED" }],
    });
    vi.mocked(hubApi.enterpriseDecisionStatus).mockResolvedValueOnce({
      state: "APPROVED",
    });
    const withdrawn = { state: "WITHDRAWN", id: "approval-547" } as const;
    if (lostResponse) {
      vi.mocked(hubApi.enterpriseWithdrawOARequest).mockRejectedValueOnce(
        new Error("Response lost"),
      );
      vi.mocked(hubApi.enterpriseDecisionStatus).mockResolvedValueOnce(
        withdrawn,
      );
    } else {
      vi.mocked(hubApi.enterpriseWithdrawOARequest).mockResolvedValueOnce(
        withdrawn,
      );
    }

    render(<EnterprisePanel revision={0} />);
    await screen.findByText("hub.enterprise.oaStates.APPROVED");
    fireEvent.click(
      screen.getByRole("button", { name: "hub.enterprise.inspectOrder" }),
    );
    fireEvent.click(
      await screen.findByRole("button", {
        name: "hub.enterprise.withdrawRequest",
      }),
    );
    const confirm = await screen.findByRole("button", {
      name: "hub.enterprise.confirmWithdrawal",
    });
    expect(hubApi.enterpriseWithdrawOARequest).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    await screen.findByText("hub.enterprise.oaStates.WITHDRAWN");
    expect(hubApi.enterpriseWithdrawOARequest).toHaveBeenCalledExactlyOnceWith(
      key,
    );
    expect(hubApi.enterpriseResumeOARequest).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: "hub.enterprise.resumeApproved" }),
    ).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "hub.enterprise.withdrawRequest" }),
    ).toBeNull();
    expect(screen.queryByText("Response lost")).toBeNull();
  },
);

it("loads the timeline on demand and clears displayed events when access is lost", async () => {
  const timeline = vi.mocked(hubApi.enterpriseOARequestTimeline);
  timeline.mockClear();
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    oa_timeline_enabled: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  const key = "90110901-4321-4555-8111-111111111117";
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [
      {
        request_key: key,
        order_id: "OA-612",
        action: "COMPLETE",
        expected_version: 1,
        created_at: "2026-12-11T08:30:00Z",
      },
    ],
    next_cursor: null,
  });
  vi.mocked(hubApi.enterpriseOARequestStatuses).mockResolvedValue({
    items: [{ request_key: key, state: "WITHDRAWN" }],
  });
  vi.mocked(hubApi.enterpriseDecisionStatus).mockResolvedValueOnce({
    state: "WITHDRAWN",
  });
  timeline
    .mockResolvedValueOnce({
      events: [
        { event: "SUBMITTED", at: "2026-12-11T08:30:00Z" },
        { event: "WITHDRAWN", at: "2026-12-11T08:35:00Z" },
      ],
    })
    .mockRejectedValueOnce(new Error("Timeline access removed"));

  render(<EnterprisePanel revision={0} />);
  await screen.findByText("hub.enterprise.oaStates.WITHDRAWN");
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.inspectOrder" }),
  );
  const load = await screen.findByRole("button", {
    name: /hub\.enterprise\.loadOATimeline/,
  });
  expect(timeline).not.toHaveBeenCalled();
  fireEvent.click(load);
  const entries = await screen.findAllByText(
    /^hub\.enterprise\.oaTimelineEvents\./,
  );
  expect(entries.map((entry) => entry.textContent)).toEqual([
    "hub.enterprise.oaTimelineEvents.SUBMITTED",
    "hub.enterprise.oaTimelineEvents.WITHDRAWN",
  ]);
  expect(entries[0].parentElement?.querySelector("time")).toHaveAttribute(
    "datetime",
    "2026-12-11T08:30:00Z",
  );
  fireEvent.click(load);
  await screen.findByText("Timeline access removed");
  expect(
    screen.queryByText("hub.enterprise.oaTimelineEvents.SUBMITTED"),
  ).toBeNull();
  expect(timeline.mock.calls).toEqual([[key], [key]]);
});

it("requests reconciliation for an uncertain outcome and confirms it after a lost response", async () => {
  const requestReconciliation = vi.mocked(
    hubApi.enterpriseRequestOAReconciliation,
  );
  requestReconciliation.mockClear();
  vi.mocked(hubApi.enterpriseResumeOARequest).mockClear();
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    oa_reconciliation_request_enabled: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  const key = "90110901-4321-4555-8111-111111111118";
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [
      {
        request_key: key,
        order_id: "OA-813",
        action: "COMPLETE",
        expected_version: 1,
        created_at: "2026-12-11T08:30:00Z",
      },
    ],
    next_cursor: null,
  });
  vi.mocked(hubApi.enterpriseOARequestStatuses).mockResolvedValue({
    items: [{ request_key: key, state: "UNKNOWN" }],
  });
  vi.mocked(hubApi.enterpriseDecisionStatus)
    .mockResolvedValueOnce({ state: "UNKNOWN", id: "approval-813" })
    .mockResolvedValueOnce({
      state: "UNKNOWN",
      id: "approval-813",
      reconciliation_requested_at: "2026-12-11T08:37:00Z",
    });
  requestReconciliation.mockRejectedValueOnce(
    new Error("Lost reconciliation response"),
  );

  render(<EnterprisePanel revision={0} />);
  await screen.findByText("hub.enterprise.oaStates.UNKNOWN");
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.inspectOrder" }),
  );
  fireEvent.click(
    await screen.findByRole("button", {
      name: "hub.enterprise.requestOAReconciliation",
    }),
  );
  await screen.findByText("hub.enterprise.oaReconciliationRequested");
  expect(requestReconciliation).toHaveBeenCalledExactlyOnceWith(key);
  expect(hubApi.enterpriseResumeOARequest).not.toHaveBeenCalled();
  expect(
    screen.queryByRole("button", {
      name: "hub.enterprise.requestOAReconciliation",
    }),
  ).toBeNull();
  expect(screen.queryByText("Lost reconciliation response")).toBeNull();
});

it("searches the full request history by work order and paginates inside that search", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  const first = {
    request_key: "search-first",
    order_id: "OA-OLD",
    action: "RETURN",
    expected_version: 1,
    created_at: "2026-12-11T08:31:00Z",
  } as const;
  const unrelated = { ...first, request_key: "search-new", order_id: "OA-NEW" };
  const second = { ...first, request_key: "search-second" };
  const list = vi.mocked(hubApi.enterpriseOARequests);
  list.mockClear().mockImplementation(async (before, order) => ({
    items: order ? (before ? [second] : [first]) : [unrelated],
    next_cursor: order && !before ? first.request_key : null,
  }));
  vi.mocked(hubApi.enterpriseOARequestStatuses).mockImplementation(
    async (keys) => ({
      items: keys.map((request_key) => ({ request_key, state: "PENDING" })),
    }),
  );
  render(<EnterprisePanel revision={0} />);
  await screen.findByText("OA-NEW");
  fireEvent.change(
    screen.getByRole("textbox", { name: "hub.enterprise.requestOrderFilter" }),
    { target: { value: "  OA-OLD  " } },
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.requestOrderFilter" }),
  );
  await screen.findByText("OA-OLD");
  expect(screen.queryByText("OA-NEW")).toBeNull();
  const more = screen.getByRole("button", {
    name: "hub.enterprise.moreRequests",
  });
  await waitFor(() => expect(more).toBeEnabled());
  fireEvent.click(more);
  await waitFor(() => expect(screen.getAllByText("OA-OLD")).toHaveLength(2));
  expect(list.mock.calls).toEqual([
    [undefined, ""],
    [undefined, "OA-OLD"],
    [first.request_key, "OA-OLD"],
  ]);
});

it("filters a batch to approved work and leaves failed status checks visible in the full list", async () => {
  vi.mocked(hubApi.enterpriseResumeOARequest).mockClear();
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  const approved = "11111111-1111-4111-8111-111111111111";
  const failed = "22222222-2222-4222-8222-222222222222";
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [
      [approved, "OA-APPROVED"],
      [failed, "OA-CHECK-FAILED"],
    ].map(([request_key, order_id]) => ({
      request_key,
      order_id,
      action: "COMPLETE",
      expected_version: 1,
      created_at: "2026-12-10T08:31:00Z",
    })),
    next_cursor: null,
  });
  vi.mocked(hubApi.enterpriseOARequestStatuses).mockResolvedValue({
    items: [
      { request_key: approved, state: "APPROVED" },
      { request_key: failed, state: "CHECK_FAILED" },
    ],
  });
  render(<EnterprisePanel revision={0} />);
  await screen.findByText("hub.enterprise.oaStates.CHECK_FAILED");
  expect(hubApi.enterpriseOARequestStatuses).toHaveBeenCalledWith([
    approved,
    failed,
  ]);
  fireEvent.mouseDown(
    screen.getByRole("combobox", { name: "hub.enterprise.filterRequests" }),
  );
  const option = await screen.findByTitle("hub.enterprise.oaStates.APPROVED");
  fireEvent.click(option);
  expect(screen.getByText("OA-APPROVED")).toBeInTheDocument();
  expect(screen.queryByText("OA-CHECK-FAILED")).toBeNull();
  expect(hubApi.enterpriseResumeOARequest).not.toHaveBeenCalled();
});

it("explains OA conflicts and prepares a fresh request only after a live eligible work order read", async () => {
  vi.mocked(hubApi.enterpriseResumeOARequest).mockClear();
  vi.mocked(hubApi.enterpriseCreateOARequest).mockClear();
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    client_id: "qwenpaw-fixture",
    issuer: "https://hub.example.test/identity",
  });
  const requestKey = "33333333-3333-4333-8333-333333333333";
  const orderId = "OA-1003";
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [
      {
        request_key: requestKey,
        order_id: orderId,
        action: "RETURN",
        expected_version: 3,
        created_at: "2026-12-10T08:31:00Z",
      },
    ],
    next_cursor: null,
  });
  vi.mocked(hubApi.enterpriseOARequestStatuses).mockResolvedValue({
    items: [{ request_key: requestKey, state: "STALE" }],
  });
  vi.mocked(hubApi.enterpriseDecisionStatus)
    .mockResolvedValueOnce({ state: "STALE" })
    .mockResolvedValueOnce({ state: "UNKNOWN", id: "OA-review-17" })
    .mockResolvedValueOnce({
      state: "RECONCILED",
      reconciliation: "NOT_APPLIED",
    })
    .mockResolvedValueOnce({
      state: "SUCCEEDED",
      receipt: { outcome: "STALE", receipt_id: "OA-receipt-17" },
    });
  vi.mocked(hubApi.enterpriseWorkOrder)
    .mockResolvedValueOnce({
      asset_id: orderId,
      status: "COMPLETED",
      version: 4,
    })
    .mockResolvedValueOnce({
      asset_id: orderId,
      status: "PENDING",
      version: 5,
    });
  vi.mocked(hubApi.enterpriseCreateOARequest).mockResolvedValue({
    code: "WRITE_APPROVAL_REQUIRED",
  });

  render(<EnterprisePanel revision={0} />);
  await screen.findByText("hub.enterprise.oaStates.STALE");
  const inspect = screen.getByRole("button", {
    name: "hub.enterprise.inspectOrder",
  });
  const prepareName = "hub.enterprise.oaPrepareNewRequest";
  fireEvent.click(inspect);
  await screen.findByText("hub.enterprise.oaApprovalStale");
  expect(
    screen.getByRole("button", { name: "hub.enterprise.resumeApproved" }),
  ).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: prepareName }));
  await screen.findByText("hub.enterprise.oaOrderNoLongerActionable");
  expect(screen.getByLabelText("hub.enterprise.orderId")).toHaveValue("");

  fireEvent.click(inspect);
  await screen.findByText("hub.enterprise.unknownOutcome");
  expect(screen.getByText(/OA-review-17/)).toBeVisible();
  expect(screen.queryByRole("button", { name: prepareName })).toBeNull();
  fireEvent.click(inspect);
  await screen.findByText("hub.enterprise.oaReconciledNotApplied");
  fireEvent.click(inspect);
  await screen.findByText("hub.enterprise.oaOutcomeStale");
  expect(screen.getByText("OA-receipt-17")).toBeVisible();

  const comment = screen.getByLabelText("hub.enterprise.comment");
  const legacyKey = screen.getByLabelText("hub.enterprise.legacyRequestKey");
  fireEvent.change(comment, { target: { value: "An older draft" } });
  fireEvent.change(legacyKey, { target: { value: requestKey } });
  fireEvent.click(screen.getByRole("button", { name: prepareName }));
  await waitFor(() =>
    expect(screen.getByLabelText("hub.enterprise.version")).toHaveValue("5"),
  );
  expect(screen.getByLabelText("hub.enterprise.orderId")).toHaveValue(orderId);
  expect(comment).toHaveValue("");
  expect(legacyKey).toHaveValue("");
  expect(hubApi.enterpriseCreateOARequest).not.toHaveBeenCalled();
  expect(hubApi.enterpriseResumeOARequest).not.toHaveBeenCalled();

  fireEvent.change(comment, {
    target: { value: "Reviewed the current version" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.submit" }),
  );
  await screen.findByText("hub.enterprise.awaiting");
  expect(hubApi.enterpriseCreateOARequest).toHaveBeenCalledOnce();
  const fresh = vi.mocked(hubApi.enterpriseCreateOARequest).mock.calls[0][0];
  expect(fresh).toMatchObject({
    order_id: orderId,
    action: "RETURN",
    expected_version: 5,
    comment: "Reviewed the current version",
  });
  expect(fresh.request_key).not.toBe(requestKey);
}, 20000);

it.each([
  ["RECONCILED", "NOT_APPLIED", "oaPrepareReconciledReapplication", false],
  ["EXPIRED", undefined, "oaPrepareExpiredReapplication", true],
  ["WITHDRAWN", undefined, "oaPrepareWithdrawnReapplication", true],
] as const)(
  "links a new OA application after %s with the refreshed order",
  async (state, reconciliation, button, eac) => {
    const requestKey = "33333333-3333-4333-8333-333333333333";
    const orderId = "OA-1003";
    vi.mocked(hubApi.enterpriseCreateOARequest).mockClear();
    vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
      knowledge: false,
      jira: false,
      oa: true,
      oa_submit_only_enabled: true,
      eac_oa_processing_enabled: eac,
      client_id: "qwenpaw-fixture",
      issuer: "https://hub.example.test/identity",
    });
    vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
      items: [
        {
          request_key: requestKey,
          order_id: orderId,
          action: "RETURN",
          expected_version: 3,
          created_at: "2026-12-10T08:31:00Z",
        },
      ],
      next_cursor: null,
    });
    vi.mocked(hubApi.enterpriseOARequestStatuses).mockResolvedValue({
      items: [
        {
          request_key: requestKey,
          state,
          expires_at: "2026-12-11T08:30:00Z",
        },
      ],
    });
    vi.mocked(hubApi.enterpriseDecisionStatus).mockResolvedValue({
      state,
      reconciliation,
    });
    vi.mocked(hubApi.enterpriseWorkOrder).mockResolvedValue({
      asset_id: orderId,
      status: "PENDING",
      version: 6,
    });
    vi.mocked(hubApi.enterpriseCreateOARequest).mockResolvedValue({
      state: "PENDING",
    });

    render(<EnterprisePanel revision={0} />);
    await screen.findByText(`hub.enterprise.oaStates.${state}`);
    if (state === "EXPIRED")
      expect(
        screen.getByText("hub.enterprise.oaApprovalDeadline"),
      ).toBeVisible();
    else
      expect(
        screen.queryByText("hub.enterprise.oaApprovalDeadline"),
      ).toBeNull();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "hub.enterprise.inspectOrder",
      }),
    );
    fireEvent.click(
      await screen.findByRole("button", {
        name: `hub.enterprise.${button}`,
      }),
    );
    const version = screen.getByLabelText("hub.enterprise.version");
    await waitFor(() => expect(version).toHaveValue("6"));
    expect(version).toBeDisabled();
    expect(screen.getByLabelText("hub.enterprise.orderId")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("hub.enterprise.comment"), {
      target: { value: "Rechecked the work order" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "hub.enterprise.submit" }),
    );
    await waitFor(() =>
      expect(hubApi.enterpriseCreateOARequest).toHaveBeenCalledOnce(),
    );
    const fresh = vi.mocked(hubApi.enterpriseCreateOARequest).mock.calls[0][0];
    expect(fresh).toMatchObject({
      order_id: orderId,
      action: "RETURN",
      expected_version: 6,
      comment: "Rechecked the work order",
      retry_of: requestKey,
    });
    expect(fresh.request_key).not.toBe(requestKey);
  },
  20000,
);

it("opens an owned OA application and follows related records outside the loaded page", async () => {
  const parentKey = "33333333-3333-4333-8333-333333333333";
  const childKey = "44444444-4444-4444-8444-444444444444";
  const summary = {
    order_id: "OA-1003",
    action: "COMPLETE" as const,
    expected_version: 3,
    created_at: "2026-12-10T08:31:00Z",
  };
  vi.mocked(hubApi.enterpriseOARequestMetadata)
    .mockResolvedValueOnce({
      ...summary,
      request_key: parentKey,
      successor_key: childKey,
    })
    .mockResolvedValueOnce({
      ...summary,
      request_key: childKey,
      retry_of: parentKey,
    });
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    oa_timeline_enabled: true,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [],
    next_cursor: null,
  });
  vi.mocked(hubApi.enterpriseDecisionStatus).mockResolvedValue({
    state: "PENDING",
    id: "approval-1",
    expires_at: "2026-12-11T08:30:00Z",
  });
  vi.mocked(hubApi.enterpriseOAStatusReceipt).mockResolvedValue({
    approval_id: "approval-1",
    state: "PENDING",
  });

  render(<EnterprisePanel revision={0} />);
  fireEvent.change(
    await screen.findByLabelText("hub.enterprise.requestKeyLookup"),
    {
      target: { value: parentKey },
    },
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.openByRequestKey" }),
  );
  await screen.findByText("hub.enterprise.oaApprovalDeadline");
  const follow = await screen.findByRole("button", {
    name: "hub.enterprise.oaLinkedReapplication " + childKey,
  });
  await waitFor(() => expect(follow).toBeEnabled());
  fireEvent.click(follow);
  expect(
    await screen.findByRole("button", {
      name: "hub.enterprise.oaOriginalRequest " + parentKey,
    }),
  ).toBeVisible();
  expect(hubApi.enterpriseOARequestMetadata).toHaveBeenNthCalledWith(
    1,
    parentKey,
  );
  expect(hubApi.enterpriseOARequestMetadata).toHaveBeenNthCalledWith(
    2,
    childKey,
  );
  const createObjectURL = vi.fn(() => "blob:fixture");
  const revokeObjectURL = vi.fn();
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = createObjectURL;
      static revokeObjectURL = revokeObjectURL;
    },
  );
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  try {
    fireEvent.click(
      await screen.findByRole("button", {
        name: "hub.enterprise.oaDownloadStatusReceipt",
      }),
    );
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect(hubApi.enterpriseOAStatusReceipt).toHaveBeenCalledWith(
      childKey,
      false,
    );
    expect(click.mock.contexts[0]).toHaveProperty(
      "download",
      `oa-status-${childKey}.json`,
    );
    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob));
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:fixture");
    const withTimeline = screen.getByRole("button", {
      name: "hub.enterprise.oaDownloadStatusReceiptWithTimeline",
    });
    await waitFor(() => expect(withTimeline).toBeEnabled());
    fireEvent.click(withTimeline);
    await waitFor(() => expect(click).toHaveBeenCalledTimes(2));
    expect(hubApi.enterpriseOAStatusReceipt).toHaveBeenLastCalledWith(
      childKey,
      true,
    );
  } finally {
    click.mockRestore();
    vi.unstubAllGlobals();
  }
}, 20000);

it("keeps the project and update window when moving between Jira result pages", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: true,
    jira_browse_url: "https://jira.example.test/tracker",
    oa: false,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseJiraProjects).mockResolvedValue([
    { key: "OPS", query: true, recent: true, search: true },
  ]);
  const first = {
    issue_key: "OPS-41",
    summary: "Inspect equipment",
    status: "Open",
    issue_type: "Task",
  };
  const second = { ...first, issue_key: "OPS-42", summary: "Inspect delivery" };
  vi.mocked(hubApi.enterpriseJiraQuery)
    .mockClear()
    .mockImplementationOnce(async (_project, _issue, onReceipt) => {
      onReceipt?.("f9c269cc42fc4b6a880088ddabdc1143");
      return { ...second, asset_id: "OTHER" };
    })
    .mockResolvedValueOnce({
      ...second,
      asset_id: "OPS",
      summary: "Authorized fresh detail",
    });
  vi.mocked(hubApi.enterpriseJiraSearch)
    .mockClear()
    .mockResolvedValueOnce({
      asset_id: "OPS",
      start_at: 0,
      has_more: true,
      issues: [first],
    })
    .mockResolvedValueOnce({
      asset_id: "OPS",
      start_at: 1,
      has_more: false,
      issues: [second],
    })
    .mockResolvedValueOnce({
      asset_id: "OPS",
      start_at: 0,
      has_more: true,
      issues: [first],
    });
  render(<EnterprisePanel revision={0} />);
  fireEvent.click(
    await screen.findByRole("button", { name: "hub.enterprise.loadProjects" }),
  );
  fireEvent.mouseDown(
    await screen.findByLabelText("hub.enterprise.jiraUpdatedWithin"),
  );
  fireEvent.click(await screen.findByText("hub.enterprise.jiraDays.30"));
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.recent" }),
  );
  await screen.findByText("OPS-41 Inspect equipment");
  const browse = screen.getByRole("link", {
    name: "hub.enterprise.jiraOpenInJira",
  });
  expect(browse).toHaveAttribute(
    "href",
    "https://jira.example.test/tracker/browse/OPS-41",
  );
  expect(browse).toHaveAttribute("rel", "noopener noreferrer");
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.jiraNextPage" }),
  );
  await screen.findByText("OPS-42 Inspect delivery");
  expect(screen.queryByText("OPS-41 Inspect equipment")).toBeNull();
  const details = screen.getByRole("button", {
    name: "hub.enterprise.jiraInspectIssue",
  });
  fireEvent.click(details);
  await screen.findByText("hub.enterprise.jiraIssueUnavailable");
  expect(screen.getByText(/f9c269cc42fc4b6a880088ddabdc1143/)).toBeVisible();
  expect(screen.getByText("OPS-42 Inspect delivery")).toBeVisible();
  await waitFor(() => expect(details).toBeEnabled());
  fireEvent.click(details);
  await screen.findByText("OPS-42 Authorized fresh detail");
  expect(hubApi.enterpriseJiraQuery).toHaveBeenLastCalledWith(
    "OPS",
    "OPS-42",
    expect.any(Function),
  );
  fireEvent.click(screen.getByRole("button", { name: "common.close" }));
  expect(screen.queryByText("OPS-42 Authorized fresh detail")).toBeNull();
  expect(screen.getByText("OPS-42 Inspect delivery")).toBeVisible();
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.jiraPreviousPage" }),
  );
  await screen.findByText("OPS-41 Inspect equipment");
  expect(hubApi.enterpriseJiraSearch).toHaveBeenNthCalledWith(
    1,
    "OPS",
    0,
    30,
    expect.any(Function),
  );
  expect(hubApi.enterpriseJiraSearch).toHaveBeenNthCalledWith(
    2,
    "OPS",
    1,
    30,
    expect.any(Function),
  );
  expect(hubApi.enterpriseJiraSearch).toHaveBeenNthCalledWith(
    3,
    "OPS",
    0,
    30,
    expect.any(Function),
  );
}, 20000);

it("keeps Jira project search available without a separate detail grant", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: true,
    oa: false,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseJiraProjects).mockResolvedValue([
    { key: "OPS", query: false, recent: false, search: true },
  ]);
  vi.mocked(hubApi.enterpriseJiraSearch).mockResolvedValue({
    asset_id: "OPS",
    start_at: 0,
    has_more: false,
    issues: [
      {
        issue_key: "OPS-41",
        summary: "Search only",
        status: "Open",
        issue_type: "Task",
      },
    ],
  });
  render(<EnterprisePanel revision={0} />);
  fireEvent.click(
    await screen.findByRole("button", { name: "hub.enterprise.loadProjects" }),
  );
  await screen.findByLabelText("hub.enterprise.jiraUpdatedWithin");
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "hub.enterprise.recent" }),
    ).toBeEnabled(),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.recent" }),
  );
  await screen.findByText("OPS-41 Search only");
  expect(
    screen.queryByRole("button", { name: "hub.enterprise.jiraInspectIssue" }),
  ).toBeNull();
  expect(
    screen.queryByRole("link", { name: "hub.enterprise.jiraOpenInJira" }),
  ).toBeNull();
}, 20000);

it("previews live knowledge scope and renders readable excerpts for chosen libraries", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: true,
    jira: false,
    oa: false,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  const payroll = {
    id: "KB_PAYROLL",
    name: "Payroll",
    description: "Salary policies",
  };
  const leave = {
    id: "KB_LEAVE",
    name: "Leave",
    description: "Vacation policies",
  };
  vi.mocked(hubApi.enterpriseKnowledgeCatalog)
    .mockResolvedValueOnce({ items: [payroll], total: 2, next_offset: 1 })
    .mockResolvedValueOnce({ items: [leave], total: 2, next_offset: null });
  const scope = {
    selected: [payroll, leave],
    mode: "selected" as const,
    omitted: 0,
  };
  vi.mocked(hubApi.enterpriseKnowledgePlan).mockResolvedValue(scope);
  const partial = {
    ...scope,
    results: [
      {
        base: payroll,
        chunks: [
          {
            content: "Payroll policy excerpt",
            title: "Employee handbook",
            source_name: "HR office",
            page_no: 4,
            truncated: true,
          },
        ],
      },
    ],
    unavailable: [leave.id],
  };
  vi.mocked(hubApi.enterpriseKnowledgeExcerpts)
    .mockResolvedValueOnce(partial)
    .mockResolvedValueOnce({
      ...scope,
      selected: [leave],
      unavailable: [],
      results: [
        {
          base: leave,
          chunks: [
            { content: "Leave policy after recovery", truncated: false },
          ],
        },
      ],
    })
    .mockResolvedValueOnce(partial)
    .mockRejectedValueOnce(new Error("Library access was revoked"));
  render(<EnterprisePanel revision={0} />);
  const load = await screen.findByRole("button", {
    name: "hub.enterprise.loadBases",
  });
  const library = screen.getByLabelText("hub.enterprise.base");
  fireEvent.change(
    screen.getByLabelText("hub.enterprise.knowledgeCatalogQuery"),
    {
      target: { value: "policy" },
    },
  );
  fireEvent.click(load);
  await screen.findByRole("button", {
    name: "hub.enterprise.knowledgeCatalogMore",
  });
  fireEvent.mouseDown(library);
  fireEvent.click(await screen.findByText("Payroll", { exact: true }));
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.knowledgeCatalogMore" }),
  );
  await waitFor(() =>
    expect(hubApi.enterpriseKnowledgeCatalog).toHaveBeenLastCalledWith(
      "policy",
      1,
    ),
  );
  await waitFor(() => expect(load).toBeEnabled());
  fireEvent.mouseDown(library);
  fireEvent.click(
    await screen.findByText("Vacation policies", { exact: true }),
  );
  const question = screen.getByLabelText("hub.enterprise.question");
  fireEvent.change(question, { target: { value: " payroll rules " } });
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.knowledgePreview" }),
  );
  await screen.findByText("hub.enterprise.knowledgeMode.selected");
  expect(hubApi.enterpriseKnowledgePlan).toHaveBeenLastCalledWith(
    "payroll rules",
    [payroll.id, leave.id],
    5,
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.search" }),
  );
  await screen.findByText("Payroll policy excerpt");
  expect(screen.getByText("Employee handbook")).toBeVisible();
  expect(screen.getByText("HR office")).toBeVisible();
  expect(screen.getByText("hub.enterprise.knowledgePage")).toBeVisible();
  expect(screen.getByText("hub.enterprise.knowledgeTruncated")).toBeVisible();
  expect(hubApi.enterpriseKnowledgeExcerpts).toHaveBeenLastCalledWith(
    "payroll rules",
    [payroll.id, leave.id],
    5,
  );
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.knowledgeRetryLibrary",
    }),
  );
  await screen.findByText("Leave policy after recovery");
  expect(hubApi.enterpriseKnowledgeExcerpts).toHaveBeenLastCalledWith(
    "payroll rules",
    [leave.id],
    5,
  );
  expect(screen.queryByText("Payroll policy excerpt")).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.search" }),
  );
  await screen.findByText("Payroll policy excerpt");
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.knowledgeRetryLibrary",
    }),
  );
  await screen.findByText("Library access was revoked");
  expect(screen.queryByText("Payroll policy excerpt")).toBeNull();
  fireEvent.change(question, { target: { value: "other question" } });
  expect(screen.queryByText("Payroll policy excerpt")).toBeNull();
}, 20000);

it("applies an authorized default knowledge preset without replacing the employee question", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: true,
    jira: false,
    oa: false,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  const preset = {
    preset_id: "preset",
    name: "Desk manual",
    top_k: 3,
    bases: ["KB_GUIDE"],
    is_default: true,
  };
  const library = {
    id: "KB_GUIDE",
    name: "Guidebook",
    description: "Office processes",
  };
  vi.mocked(hubApi.knowledgePresets).mockResolvedValue({ items: [preset] });
  vi.mocked(hubApi.applyKnowledgePreset).mockResolvedValue({
    ...preset,
    libraries: [library],
  });
  vi.mocked(hubApi.createKnowledgePreset).mockResolvedValue(preset);
  vi.mocked(hubApi.enterpriseKnowledgeExcerpts)
    .mockReset()
    .mockResolvedValue({
      mode: "selected",
      omitted: 0,
      selected: [library],
      unavailable: [],
      results: [
        {
          base: library,
          chunks: [
            {
              content: "Runbook excerpt",
              source_name: "Operations manual",
              evidence_code: "EV_OPERATIONS",
              truncated: false,
            },
          ],
        },
      ],
    });
  render(<EnterprisePanel revision={0} />);
  const question = await screen.findByLabelText("hub.enterprise.question");
  fireEvent.change(question, { target: { value: "Keep this draft" } });
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.loadPresets" }),
  );
  fireEvent.click(
    await screen.findByRole("button", {
      name: "hub.enterprise.applyDefaultPreset",
    }),
  );
  await screen.findByText("Guidebook", { exact: true });
  expect(question).toHaveValue("Keep this draft");
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.search" }),
  );
  await screen.findByText("Runbook excerpt");
  expect(hubApi.enterpriseKnowledgeExcerpts).toHaveBeenLastCalledWith(
    "Keep this draft",
    ["KB_GUIDE"],
    3,
  );
  const filter = screen.getByLabelText("hub.enterprise.knowledgeSourceFilter");
  fireEvent.change(filter, { target: { value: "different source" } });
  expect(screen.queryByText("Runbook excerpt")).toBeNull();
  fireEvent.change(filter, { target: { value: "EV_OPERATIONS" } });
  expect(screen.getByText("Runbook excerpt")).toBeVisible();
  expect(
    screen.getByText("hub.enterprise.copyKnowledgeCitation"),
  ).toBeVisible();
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.refreshKnowledgeScope",
    }),
  );
  await screen.findByText("Runbook excerpt");
  expect(hubApi.enterpriseKnowledgeExcerpts).toHaveBeenCalledTimes(2);
  expect(hubApi.enterpriseKnowledgeExcerpts).toHaveBeenLastCalledWith(
    "Keep this draft",
    ["KB_GUIDE"],
    3,
  );
}, 20000);

it("loads Jira bookmarks and uses fresh issue details when one opens", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: true,
    oa: false,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.jiraBookmarks).mockResolvedValue({
    items: [
      {
        issue_key: "OPS-44",
        created_at: "2026-12-10T00:00:00Z",
        query_granted: false,
      },
    ],
  });
  vi.mocked(hubApi.openJiraBookmark).mockResolvedValue({
    issue_key: "OPS-44",
    summary: "Fresh bookmarked issue",
    status: "Open",
    issue_type: "Task",
  });
  render(<EnterprisePanel revision={0} />);
  fireEvent.click(
    await screen.findByRole("button", {
      name: "hub.enterprise.loadJiraBookmarks",
    }),
  );
  await screen.findByText("hub.enterprise.jiraBookmarkGrantMissing");
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.openJiraBookmark" }),
  );
  await screen.findByText("OPS-44 Fresh bookmarked issue");
  expect(hubApi.openJiraBookmark).toHaveBeenCalledWith("OPS-44");
  fireEvent.click(screen.getByRole("button", { name: "common.close" }));
  expect(screen.queryByText("OPS-44 Fresh bookmarked issue")).toBeNull();
}, 20000);

it("fills a draft with the still accessible libraries before replacing the saved preset", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: true,
    jira: false,
    oa: false,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  const preset = {
    preset_id: "shared-preset",
    name: "Quarterly review",
    bases: ["KB_OLD", "KB_NEW"],
    top_k: 2,
    is_default: false,
  };
  const updated = { ...preset, bases: ["KB_NEW"] };
  vi.mocked(hubApi.knowledgePresets)
    .mockResolvedValueOnce({ items: [preset] })
    .mockResolvedValueOnce({ items: [updated] });
  vi.mocked(hubApi.inspectKnowledgePresetScope).mockResolvedValue({
    mode: "selected",
    available: [{ id: "KB_NEW", name: "Current rules", description: "Rules" }],
    unavailable_count: 1,
    catalog_count: 1,
  });
  vi.mocked(hubApi.replaceKnowledgePresetScope)
    .mockClear()
    .mockResolvedValue(updated);
  render(<EnterprisePanel revision={0} />);
  const question = await screen.findByLabelText("hub.enterprise.question");
  fireEvent.change(question, { target: { value: "Keep my draft" } });
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.loadPresets" }),
  );
  const select = screen.getByRole("combobox", {
    name: "hub.enterprise.knowledgePresets",
  });
  await waitFor(() => expect(select).toBeEnabled());
  fireEvent.mouseDown(select);
  fireEvent.click(await screen.findByText("Quarterly review"));
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.inspectPresetScope" }),
  );
  fireEvent.click(
    await screen.findByRole("button", {
      name: "hub.enterprise.useAvailablePresetScope",
    }),
  );
  expect(question).toHaveValue("Keep my draft");
  expect(hubApi.replaceKnowledgePresetScope).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.replacePresetScope" }),
  );
  fireEvent.click(await screen.findByRole("button", { name: "OK" }));
  await waitFor(() =>
    expect(hubApi.replaceKnowledgePresetScope).toHaveBeenCalledWith(
      "shared-preset",
      ["KB_NEW"],
      2,
    ),
  );
}, 20000);

it("checks only selected Jira bookmarks and removes them after confirmation", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: true,
    oa: false,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.jiraBookmarks).mockResolvedValue({
    items: ["OPS-54", "OPS-55"].map((issue_key) => ({
      issue_key,
      created_at: "2026-12-10T00:00:00Z",
      query_granted: true,
    })),
  });
  vi.mocked(hubApi.checkJiraBookmarks)
    .mockClear()
    .mockResolvedValue({
      items: [{ issue_key: "OPS-54", state: "unconfirmed" }],
    });
  vi.mocked(hubApi.removeJiraBookmarks)
    .mockClear()
    .mockResolvedValue(undefined);
  render(<EnterprisePanel revision={0} />);
  fireEvent.click(
    await screen.findByRole("button", {
      name: "hub.enterprise.loadJiraBookmarks",
    }),
  );
  fireEvent.click(await screen.findByRole("checkbox", { name: "OPS-54" }));
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.checkSelectedBookmarks",
    }),
  );
  await screen.findByText("hub.enterprise.bookmarkCheck.unconfirmed");
  expect(hubApi.checkJiraBookmarks).toHaveBeenLastCalledWith(["OPS-54"]);
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.removeSelectedBookmarks",
    }),
  );
  expect(hubApi.removeJiraBookmarks).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: "OK" }));
  await waitFor(() =>
    expect(screen.queryByRole("checkbox", { name: "OPS-54" })).toBeNull(),
  );
  expect(screen.getByRole("checkbox", { name: "OPS-55" })).toBeEnabled();
  expect(hubApi.removeJiraBookmarks).toHaveBeenLastCalledWith(["OPS-54"]);
}, 20000);

it("paginates OA follow-up and opens confirmed details through the current gateway status", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: true,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  vi.mocked(hubApi.enterpriseOARequests).mockResolvedValue({
    items: [],
    next_cursor: null,
  });
  const key = "b1612233-4455-4667-8889-000000000000";
  const observed_at = "2026-12-11T10:00:00Z";
  const counts = {
    ready: 1,
    waiting: 0,
    attention: 0,
    finished: 0,
    unconfirmed: 0,
  };
  vi.mocked(hubApi.enterpriseOAFollowUp)
    .mockClear()
    .mockResolvedValueOnce({
      items: [
        {
          request_key: key,
          order_id: "OA-NEAR",
          state: "APPROVED",
          bucket: "ready",
          deadline: "within_24h",
        },
      ],
      observed_at,
      counts,
      next_cursor: key,
    })
    .mockResolvedValueOnce({
      items: [
        {
          request_key: "older-key",
          state: "CHECK_FAILED",
          bucket: "unconfirmed",
        },
      ],
      observed_at,
      counts: { ...counts, ready: 0, unconfirmed: 1 },
      next_cursor: null,
    });
  vi.mocked(hubApi.enterpriseOARequestMetadata).mockResolvedValue({
    request_key: key,
    order_id: "OA-NEAR",
    action: "COMPLETE",
    expected_version: 1,
    created_at: observed_at,
  });
  vi.mocked(hubApi.enterpriseDecisionStatus)
    .mockClear()
    .mockResolvedValue({ state: "APPROVED" });
  vi.mocked(hubApi.enterpriseResumeOARequest).mockClear();
  render(<EnterprisePanel revision={0} />);
  const load = await screen.findByRole("button", {
    name: "hub.enterprise.loadOAFollowUp",
  });
  await waitFor(() => expect(load).toBeEnabled());
  fireEvent.click(load);
  await screen.findByText("hub.enterprise.oaFollowUpDeadline.within_24h");
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.openOAFollowUp" }),
  );
  await waitFor(() =>
    expect(hubApi.enterpriseDecisionStatus).toHaveBeenLastCalledWith(key),
  );
  const older = screen.getByRole("button", {
    name: "hub.enterprise.olderOAFollowUp",
  });
  await waitFor(() => expect(older).toBeEnabled());
  fireEvent.click(older);
  await screen.findByText("older-key");
  expect(hubApi.enterpriseOAFollowUp).toHaveBeenLastCalledWith(key, undefined);
  expect(
    screen.queryByRole("button", { name: "hub.enterprise.openOAFollowUp" }),
  ).toBeNull();
  expect(hubApi.enterpriseResumeOARequest).not.toHaveBeenCalled();
}, 20000);

it("exports a selected page of owned receipts and clears selections on rerun", async () => {
  vi.mocked(hubApi.enterpriseSettings).mockResolvedValue({
    knowledge: false,
    jira: false,
    oa: false,
    client_id: "fixture",
    issuer: "https://hub.example.test/identity",
  });
  const summary = ["a".repeat(32), "b".repeat(32)].map((query_id) => ({
    query_id,
    created_at: "2026-12-12T09:00:00Z",
    status: 200,
  }));
  vi.mocked(hubApi.enterpriseQueryHistory)
    .mockReset()
    .mockResolvedValue({ items: summary, next_before: null });
  vi.mocked(hubApi.exportEnterpriseReceipts).mockResolvedValue({
    format: "qwenpaw.enterprise.receipts.v1",
    exported_at: "2026-12-12T09:00:00Z",
    items: [{ ...summary[0], reads: [] }],
  });
  vi.stubGlobal("URL", {
    createObjectURL: vi.fn(() => "blob:receipts"),
    revokeObjectURL: vi.fn(),
  });
  let filename = "";
  const save = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(function (this: HTMLAnchorElement) {
      filename = this.download;
    });
  try {
    render(<EnterprisePanel revision={0} />);
    fireEvent.click(
      await screen.findByRole("button", {
        name: "hub.enterprise.loadMyQueries",
      }),
    );
    const checks = await screen.findAllByRole("checkbox", {
      name: "hub.enterprise.selectReceipt",
    });
    const exportButton = screen.getByRole("button", {
      name: "hub.enterprise.exportPickedReceipts",
    });
    await waitFor(() => expect(checks[0]).toBeEnabled());
    fireEvent.click(checks[0]);
    fireEvent.click(exportButton);
    await waitFor(() =>
      expect(filename).toBe("enterprise-receipts-2026-12-12.json"),
    );
    expect(hubApi.exportEnterpriseReceipts).toHaveBeenLastCalledWith([
      summary[0].query_id,
    ]);
    const load = screen.getByRole("button", {
      name: /hub\.enterprise\.loadMyQueries$/,
    });
    await waitFor(() => expect(load).toBeEnabled());
    fireEvent.click(load);
    await waitFor(() =>
      expect(
        screen.getByRole("button", {
          name: "hub.enterprise.exportPickedReceipts",
        }),
      ).toBeDisabled(),
    );
  } finally {
    save.mockRestore();
    vi.unstubAllGlobals();
  }
});
