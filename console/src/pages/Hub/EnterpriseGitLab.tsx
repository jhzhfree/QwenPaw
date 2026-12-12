import { useState } from "react";
import {
  Alert,
  Button,
  Card,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type HubGitLabGrant,
  type HubGitLabPage,
  type HubGitLabProject,
  type HubGitLabState,
} from "../../api/modules/hub";

function projectLink(
  origin: string | null | undefined,
  project: HubGitLabProject | undefined,
) {
  if (
    !origin ||
    !project ||
    !/^[A-Za-z0-9_][A-Za-z0-9_.-]*(\/[A-Za-z0-9_][A-Za-z0-9_.-]*)+$/.test(
      project.path,
    )
  )
    return undefined;
  try {
    const url = new URL(origin);
    if (
      url.protocol !== "https:" ||
      url.username ||
      url.password ||
      url.search ||
      url.hash
    )
      return undefined;
    return `${url.href.replace(/\/$/, "")}/${project.path}`;
  } catch {
    return undefined;
  }
}

export default function EnterpriseGitLab({
  browseUrl,
}: {
  browseUrl?: string | null;
}) {
  const { t } = useTranslation();
  const [grants, setGrants] = useState<HubGitLabGrant[]>();
  const [projectId, setProjectId] = useState<string>();
  const [project, setProject] = useState<HubGitLabProject>();
  const [page, setPage] = useState<HubGitLabPage>();
  const [state, setState] = useState<HubGitLabState>("opened");
  const [receipt, setReceipt] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const selected = grants?.find((item) => item.project_id === projectId);
  const link = projectLink(
    browseUrl,
    project?.asset_id === projectId ? project : undefined,
  );

  function clearResults() {
    setProject(undefined);
    setPage(undefined);
    setReceipt("");
    setError("");
  }

  async function run(operation: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setReceipt("");
    setError("");
    try {
      await operation();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  }

  function loadPage(number: number) {
    if (!selected?.merge_requests) return;
    void run(async () => {
      setPage(undefined);
      setPage(
        await hubApi.enterpriseGitLabMergeRequests(
          selected.project_id,
          number,
          state,
          setReceipt,
        ),
      );
    });
  }

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Space wrap>
        <Button
          disabled={busy}
          onClick={() =>
            void run(async () => {
              clearResults();
              setGrants(undefined);
              setProjectId(undefined);
              const next = await hubApi.enterpriseGitLabGrants();
              setGrants(next);
              setProjectId(
                next.find((item) => item.project_id === projectId)
                  ?.project_id ?? next[0]?.project_id,
              );
            })
          }
        >
          {t("hub.enterprise.gitlabUi.loadProjects")}
        </Button>
        <Select<string>
          aria-label={t("hub.enterprise.gitlabUi.project")}
          placeholder={t("hub.enterprise.gitlabUi.project")}
          style={{ minWidth: 170 }}
          disabled={busy || !grants?.length}
          value={projectId}
          options={grants?.map(({ project_id }) => ({
            value: project_id,
            label: project_id,
          }))}
          onChange={(id) => {
            clearResults();
            setProjectId(id);
          }}
        />
      </Space>
      {grants?.length === 0 && (
        <Alert type="info" message={t("hub.enterprise.gitlabUi.noProjects")} />
      )}
      {selected && (
        <Space wrap>
          <Button
            disabled={busy || !selected.summary}
            onClick={() =>
              void run(async () => {
                setProject(undefined);
                setProject(
                  await hubApi.enterpriseGitLabProject(
                    selected.project_id,
                    setReceipt,
                  ),
                );
              })
            }
          >
            {t("hub.enterprise.gitlabUi.readProject")}
          </Button>
          <Select<HubGitLabState>
            aria-label={t("hub.enterprise.gitlabUi.state")}
            disabled={busy || !selected.merge_requests}
            value={state}
            options={(["opened", "closed", "merged", "all"] as const).map(
              (value) => ({
                value,
                label: t(`hub.enterprise.gitlabUi.states.${value}`),
              }),
            )}
            onChange={(next) => {
              setState(next);
              setPage(undefined);
              setReceipt("");
              setError("");
            }}
          />
          <Button
            disabled={busy || !selected.merge_requests}
            onClick={() => loadPage(1)}
          >
            {t("hub.enterprise.gitlabUi.loadMergeRequests")}
          </Button>
        </Space>
      )}
      {error && <Alert type="error" message={error} />}
      {receipt && (
        <Typography.Text copyable={{ text: receipt }}>
          {t("hub.enterprise.queryId")} {receipt}
        </Typography.Text>
      )}
      {project && (
        <Card size="small" title={project.name}>
          <Space wrap>
            <Typography.Text>{project.path}</Typography.Text>
            {project.default_branch && (
              <Tag>
                {t("hub.enterprise.gitlabUi.defaultBranch", {
                  name: project.default_branch,
                })}
              </Tag>
            )}
            {project.archived && (
              <Tag>{t("hub.enterprise.gitlabUi.archived")}</Tag>
            )}
            {link && (
              <a href={link} target="_blank" rel="noopener noreferrer">
                {t("hub.enterprise.gitlabUi.openProject")}
              </a>
            )}
          </Space>
        </Card>
      )}
      {page && (
        <Card size="small" title={t("hub.enterprise.gitlabUi.mergeRequests")}>
          <List
            rowKey="iid"
            dataSource={page.merge_requests}
            locale={{ emptyText: t("hub.enterprise.gitlabUi.empty") }}
            renderItem={(item) => (
              <List.Item>
                <Space wrap>
                  {link ? (
                    <a
                      href={`${link}/-/merge_requests/${item.iid}`}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      !{item.iid} {item.title}
                    </a>
                  ) : (
                    <Typography.Text>
                      !{item.iid} {item.title}
                    </Typography.Text>
                  )}
                  <Tag>{t(`hub.enterprise.gitlabUi.states.${item.state}`)}</Tag>
                  <time dateTime={item.updated_at}>
                    {new Date(item.updated_at).toLocaleString()}
                  </time>
                </Space>
              </List.Item>
            )}
          />
          <Space wrap>
            <Button
              disabled={busy || page.page <= 1}
              onClick={() => loadPage(page.page - 1)}
            >
              {t("hub.enterprise.gitlabUi.previous")}
            </Button>
            <Typography.Text>
              {t("hub.enterprise.gitlabUi.page", { count: page.page })}
            </Typography.Text>
            <Button
              disabled={busy || !page.has_more}
              onClick={() => loadPage(page.page + 1)}
            >
              {t("hub.enterprise.gitlabUi.next")}
            </Button>
          </Space>
        </Card>
      )}
    </Space>
  );
}
