import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { hubApi } from "../../api/modules/hub";
import EnterpriseTrafficPanel from "./EnterpriseTrafficPanel";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (
      key: string,
      values?: { count?: number; total?: number; failed?: number },
    ) => {
      if (key === "hub.enterprise.traffic.days") return String(values?.count);
      if (key === "hub.enterprise.traffic.counts")
        return `${values?.total}/${values?.failed}`;
      return key;
    },
  }),
}));
vi.mock("../../api/modules/hub", () => ({
  hubApi: { enterpriseTraffic: vi.fn() },
}));

it("loads a chosen UTC window and exports the displayed aggregate", async () => {
  const empty = { total: 0, failed: 0 };
  vi.mocked(hubApi.enterpriseTraffic).mockResolvedValue({
    since: "2026-12-12",
    until: "2026-12-12",
    observed_at: "2026-12-12T11:00:00Z",
    queries: { total: 6, failed: 2 },
    sources: {
      assistant: empty,
      jira_console: { total: 6, failed: 2 },
      knowledge_console: empty,
      oa_console: empty,
      other: empty,
    },
    services: { knowledge: empty, jira: { total: 6, failed: 3 }, oa: empty },
    days: [{ date: "2026-12-12", total: 6, failed: 2 }],
  });
  const create = vi.fn().mockReturnValue("blob:traffic");
  const release = vi.fn();
  vi.stubGlobal("URL", { createObjectURL: create, revokeObjectURL: release });
  let filename = "";
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(function (this: HTMLAnchorElement) {
      filename = this.download;
    });
  try {
    render(<EnterpriseTrafficPanel />);
    const window = screen.getByRole("combobox", {
      name: "hub.enterprise.traffic.window",
    });
    fireEvent.mouseDown(window);
    fireEvent.click(
      await screen.findByText("1", { ignore: '[role="option"]' }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "hub.enterprise.traffic.load" }),
    );
    await screen.findByText("6/3");
    expect(hubApi.enterpriseTraffic).toHaveBeenCalledWith(1);
    fireEvent.click(
      screen.getByRole("button", { name: "hub.enterprise.traffic.download" }),
    );
    expect(filename).toBe("enterprise-traffic-2026-12-12-2026-12-12.json");
    expect(create).toHaveBeenCalledWith(expect.any(Blob));
    expect(release).toHaveBeenCalledWith("blob:traffic");
    fireEvent.mouseDown(window);
    fireEvent.click(
      await screen.findByText("30", { ignore: '[role="option"]' }),
    );
    expect(
      screen.queryByRole("button", { name: "hub.enterprise.traffic.download" }),
    ).toBeNull();
  } finally {
    click.mockRestore();
    vi.unstubAllGlobals();
  }
});
