import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { hubApi } from "../../api/modules/hub";
import EnterpriseGitLab from "./EnterpriseGitLab";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock(import("../../api/modules/hub"), async (importOriginal) => {
  const actual = await importOriginal();
  return {
    ...actual,
    hubApi: {
      ...actual.hubApi,
      enterpriseGitLabGrants: vi.fn(),
      enterpriseGitLabProject: vi.fn(),
      enterpriseGitLabMergeRequests: vi.fn(),
      enterpriseGitLabPipelines: vi.fn(),
      enterpriseGitLabMergeDetail: vi.fn(),
      enterpriseGitLabFavorites: vi.fn(),
      importGitLabFavorites: vi.fn(),
      enterpriseGitLabSaveFavorite: vi.fn(),
      enterpriseGitLabOpenFavorite: vi.fn(),
      enterpriseGitLabDeleteFavorite: vi.fn(),
    },
  };
});

it("imports old GitLab favorites when migration is enabled", async () => {
  vi.mocked(hubApi.importGitLabFavorites).mockResolvedValue({ added: 1 });
  vi.mocked(hubApi.enterpriseGitLabFavorites).mockResolvedValue({
    items: [
      {
        project_id: "101",
        created_at: "2026-12-12T09:00:00Z",
        status: "available",
      },
    ],
  });
  render(<EnterpriseGitLab canImport />);
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.importFavorites",
    }),
  );
  expect(
    await screen.findByText("hub.enterprise.preferenceImportResult"),
  ).toBeVisible();
  expect(await screen.findByText("101")).toBeVisible();
});

it("uses separate grants, follows the selected page and keeps browser links on the configured base", async () => {
  vi.mocked(hubApi.enterpriseGitLabGrants).mockResolvedValue([
    { project_id: "101", summary: true, merge_requests: true },
    { project_id: "202", summary: true, merge_requests: false },
  ]);
  vi.mocked(hubApi.enterpriseGitLabProject).mockImplementation(
    async (id, onReceipt) => {
      onReceipt("3bd89a90d02e4a688d85d842a79e93e7");
      return {
        asset_id: id,
        name: "Test portal",
        path: "procurement/portal",
        default_branch: "main",
        archived: false,
      };
    },
  );
  vi.mocked(hubApi.enterpriseGitLabMergeRequests).mockImplementation(
    async (id, page) => ({
      asset_id: id,
      page,
      has_more: page === 1,
      merge_requests: [
        {
          iid: String(10 + page),
          title: "Read test request",
          state: "opened",
          updated_at: "2026-12-12T09:00:00Z",
        },
      ],
    }),
  );
  render(<EnterpriseGitLab browseUrl="https://git.example.test/gitlab/" />);
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.loadProjects",
    }),
  );
  fireEvent.click(
    await screen.findByRole("button", {
      name: "hub.enterprise.gitlabUi.readProject",
    }),
  );
  await screen.findByText("Test portal");
  expect(screen.getByText(/3bd89a90d02e4a688d85d842a79e93e7/)).toBeVisible();
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.loadMergeRequests",
    }),
  );
  const request = await screen.findByRole("link", {
    name: "!11 Read test request",
  });
  expect(request).toHaveAttribute(
    "href",
    "https://git.example.test/gitlab/procurement/portal/-/merge_requests/11",
  );
  fireEvent.click(
    screen.getByRole("button", { name: "hub.enterprise.gitlabUi.next" }),
  );
  await screen.findByRole("link", { name: "!12 Read test request" });
  expect(hubApi.enterpriseGitLabMergeRequests).toHaveBeenLastCalledWith(
    "101",
    2,
    "opened",
    expect.any(Function),
  );
  fireEvent.mouseDown(
    screen.getByRole("combobox", { name: "hub.enterprise.gitlabUi.project" }),
  );
  fireEvent.click(
    await screen.findByText("202", { ignore: '[role="option"]' }),
  );
  expect(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.loadMergeRequests",
    }),
  ).toBeDisabled();
  expect(
    screen.queryByRole("link", { name: "!12 Read test request" }),
  ).toBeNull();
});

it("reopens a personal project with current grants and reads merge and pipeline metadata", async () => {
  const detail = {
    asset_id: "101",
    iid: "12",
    title: "Procurement review",
    state: "opened" as const,
    updated_at: "2026-12-12T09:00:00Z",
    source_branch: "feat/review",
    target_branch: "main",
    draft: true,
  };
  vi.mocked(hubApi.enterpriseGitLabFavorites).mockResolvedValue({
    items: [
      {
        project_id: "101",
        created_at: "2026-12-12T09:00:00Z",
        status: "available",
      },
    ],
  });
  vi.mocked(hubApi.enterpriseGitLabOpenFavorite).mockResolvedValue({
    project_id: "101",
    summary: false,
    merge_requests: false,
    merge_detail: true,
    pipelines: true,
  });
  vi.mocked(hubApi.enterpriseGitLabMergeDetail).mockResolvedValue(detail);
  vi.mocked(hubApi.enterpriseGitLabPipelines).mockResolvedValue({
    asset_id: "101",
    page: 1,
    has_more: false,
    pipelines: [
      {
        id: "500",
        ref: "main",
        status: "success",
        updated_at: detail.updated_at,
      },
    ],
  });
  vi.mocked(hubApi.enterpriseGitLabDeleteFavorite).mockResolvedValue(undefined);
  render(<EnterpriseGitLab />);
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.loadFavorites",
    }),
  );
  fireEvent.click(
    await screen.findByRole("button", {
      name: "hub.enterprise.gitlabUi.openFavorite",
    }),
  );
  const iid = await screen.findByRole("textbox", {
    name: "hub.enterprise.gitlabUi.mergeNumber",
  });
  fireEvent.change(iid, { target: { value: "!12" } });
  expect(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.loadMergeRequests",
    }),
  ).toBeDisabled();
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.readMergeDetail",
    }),
  );
  await screen.findByText("!12 Procurement review");
  expect(hubApi.enterpriseGitLabMergeDetail).toHaveBeenCalledWith(
    "101",
    "12",
    expect.any(Function),
  );
  const ref = screen.getByRole("textbox", {
    name: "hub.enterprise.gitlabUi.pipelineRef",
  });
  fireEvent.change(ref, { target: { value: "main" } });
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.loadPipelines",
    }),
  );
  await screen.findByText("#500");
  expect(hubApi.enterpriseGitLabPipelines).toHaveBeenLastCalledWith(
    "101",
    1,
    { ref: "main" },
    expect.any(Function),
  );
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.removeFavorite",
    }),
  );
  await screen.findByText("hub.enterprise.gitlabUi.noFavorites");
});
