import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { hubApi, type HubSkillDetail } from "../../api/modules/hub";
import ProjectSkillAdmin from "./ProjectSkillAdmin";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("../../api/modules/hub", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/modules/hub")>()),
  hubApi: {
    adminProjectSkills: vi.fn(),
    adminEnterpriseProjects: vi.fn(),
    adminProjectSkill: vi.fn(),
    saveProjectSkill: vi.fn(),
    publishProjectSkill: vi.fn(),
  },
}));

it("saves Jira search skill permissions and keeps unsaved edits out of publishing", async () => {
  const draft: HubSkillDetail = {
    id: "skill-1",
    revision: 1,
    draft: {
      name: "Purchase review",
      description: "Review supplier tickets",
      instructions: "Summarize approval status",
      operations: ["jira/projects", "jira/search"],
    },
    versions: { items: [], next_before: null },
    grants: [],
  };
  vi.mocked(hubApi.adminProjectSkills).mockResolvedValue({ items: [] });
  vi.mocked(hubApi.adminEnterpriseProjects).mockResolvedValue({ items: [] });
  vi.mocked(hubApi.saveProjectSkill).mockResolvedValue(draft);
  vi.mocked(hubApi.adminProjectSkill).mockResolvedValue(draft);
  vi.mocked(hubApi.publishProjectSkill).mockResolvedValue({
    ...draft,
    revision: 2,
    versions: {
      next_before: null,
      items: [
        {
          name: draft.draft.name,
          version: 1,
          published_at: "2026-12-14",
          withdrawn_at: null,
        },
      ],
    },
  });
  const accessChanged = vi.fn();
  render(<ProjectSkillAdmin onAccessChange={accessChanged} />);
  expect(
    screen.queryByRole("button", { name: "hub.skills.publish" }),
  ).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("hub.skills.name"), {
    target: { value: draft.draft.name },
  });
  fireEvent.change(screen.getByLabelText("hub.skills.description"), {
    target: { value: draft.draft.description },
  });
  fireEvent.change(screen.getByLabelText("hub.skills.instructions"), {
    target: { value: draft.draft.instructions },
  });
  for (const operation of draft.draft.operations) {
    fireEvent.click(
      screen.getByRole("checkbox", { name: `hub.skills.ops.${operation}` }),
    );
  }
  fireEvent.click(screen.getByRole("button", { name: "hub.skills.saveDraft" }));
  const publish = await screen.findByRole("button", {
    name: "hub.skills.publish",
  });
  expect(hubApi.saveProjectSkill).toHaveBeenCalledWith(
    undefined,
    0,
    draft.draft,
  );
  fireEvent.click(publish);
  await screen.findByText("Purchase review · v1");
  expect(hubApi.publishProjectSkill).toHaveBeenCalledWith("skill-1", 1);
  expect(accessChanged).toHaveBeenCalledOnce();
  fireEvent.change(screen.getByLabelText("hub.skills.instructions"), {
    target: { value: "Unsaved policy" },
  });
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "hub.skills.publish" }),
    ).toBeDisabled(),
  );
});
