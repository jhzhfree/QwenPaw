import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { hubApi } from "../../api/modules/hub";
import DeliveryRepositoryProgress from "./DeliveryRepositoryProgress";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: { deliveryGitLabActivity: vi.fn() },
}));

it("shows repository progress for the task and clears it after access is denied", async () => {
  const read = vi.mocked(hubApi.deliveryGitLabActivity);
  const date = "2026-12-14T00:00:00Z";
  read.mockImplementationOnce(
    async (_project, _work, _asset, _view, receipt) => {
      receipt?.("query-818");
      return {
        repository: "acme/supplier",
        observed_at: date,
        view: "pipelines",
        activity: {
          asset_id: "101",
          page: 1,
          has_more: false,
          pipelines: [
            { id: "818", ref: "main", status: "success", updated_at: date },
          ],
        },
      };
    },
  );
  read.mockRejectedValueOnce(new Error("Repository access was revoked"));

  render(
    <DeliveryRepositoryProgress
      project="p1"
      work="w1"
      repository="acme/supplier"
      assets={["101"]}
    />,
  );
  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.loadPipelines",
    }),
  );
  expect(await screen.findByText("#818 · main")).toBeInTheDocument();
  expect(screen.getByText(/query-818/)).toBeInTheDocument();
  expect(read).toHaveBeenCalledWith(
    "p1",
    "w1",
    "101",
    "pipelines",
    expect.any(Function),
  );

  fireEvent.click(
    screen.getByRole("button", {
      name: "hub.enterprise.gitlabUi.loadMergeRequests",
    }),
  );
  expect(
    await screen.findByText("Repository access was revoked"),
  ).toBeInTheDocument();
  expect(screen.queryByText("#818 · main")).not.toBeInTheDocument();
  expect(screen.queryByText(/query-818/)).not.toBeInTheDocument();
});
