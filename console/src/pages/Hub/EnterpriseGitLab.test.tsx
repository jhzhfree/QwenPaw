import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { hubApi } from "../../api/modules/hub";
import EnterpriseGitLab from "./EnterpriseGitLab";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: {
    enterpriseGitLabGrants: vi.fn(),
    enterpriseGitLabProject: vi.fn(),
    enterpriseGitLabMergeRequests: vi.fn(),
  },
}));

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
