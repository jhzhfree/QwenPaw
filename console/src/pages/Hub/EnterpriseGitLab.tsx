import { useState } from "react";
import {
  Alert,
  Button,
  Card,
  Input,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  gitlabPipelineStatuses,
  type HubGitLabFavorite,
  type HubGitLabGrant,
  type HubGitLabMergeDetail,
  type HubGitLabPage,
  type HubGitLabProject,
  type HubGitLabState,
  type HubGitLabPipelinePage,
  type HubGitLabPipelineStatus,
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
  canImport,
}: {
  browseUrl?: string | null;
  canImport?: boolean;
}) {
  const { t } = useTranslation();
  const [grants, setGrants] = useState<HubGitLabGrant[]>();
  const [projectId, setProjectId] = useState<string>();
  const [project, setProject] = useState<HubGitLabProject>();
  const [page, setPage] = useState<HubGitLabPage>();
  const [detail, setDetail] = useState<HubGitLabMergeDetail>();
  const [iidInput, setIidInput] = useState("");
  const [pipelines, setPipelines] = useState<HubGitLabPipelinePage>();
  const [pipelineStatus, setPipelineStatus] =
    useState<HubGitLabPipelineStatus>();
  const [ref, setRef] = useState("");
  const [favorites, setFavorites] = useState<HubGitLabFavorite[]>();
  const [favoriteImport, setFavoriteImport] = useState<number>();
  const [state, setState] = useState<HubGitLabState>("opened");
  const [receipt, setReceipt] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const selected = grants?.find((item) => item.project_id === projectId);
  const iid = iidInput.trim().replace(/^!/, "");
  const pipelineRef = ref.trim();
  const validRef =
    !pipelineRef || /^[A-Za-z0-9_][A-Za-z0-9_./-]{0,254}$/.test(pipelineRef);
  const link = projectLink(
    browseUrl,
    project?.asset_id === projectId ? project : undefined,
  );

  function clearResults() {
    setProject(undefined);
    setPage(undefined);
    setDetail(undefined);
    setIidInput("");
    setPipelines(undefined);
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
      setDetail(undefined);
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

  function loadDetail(number: string) {
    if (!selected?.merge_detail || !/^[1-9][0-9]{0,17}$/.test(number)) return;
    void run(async () => {
      setDetail(undefined);
      setIidInput(number);
      setDetail(
        await hubApi.enterpriseGitLabMergeDetail(
          selected.project_id,
          number,
          setReceipt,
        ),
      );
    });
  }

  function loadPipelines(number: number) {
    if (!selected?.pipelines || !validRef) return;
    void run(async () => {
      setPipelines(undefined);
      setPipelines(
        await hubApi.enterpriseGitLabPipelines(
          selected.project_id,
          number,
          {
            status: pipelineStatus,
            ref: pipelineRef || undefined,
          },
          setReceipt,
        ),
      );
    });
  }

  async function loadFavorites() {
    setFavorites((await hubApi.enterpriseGitLabFavorites()).items);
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
      <Space wrap>
        <Button disabled={busy} onClick={() => void run(loadFavorites)}>
          {t("hub.enterprise.gitlabUi.loadFavorites")}
        </Button>
        {canImport && (
          <Button
            disabled={busy}
            onClick={() =>
              void run(async () => {
                setFavoriteImport(undefined);
                const { added } = await hubApi.importGitLabFavorites();
                setFavoriteImport(added);
                await loadFavorites();
              })
            }
          >
            {t("hub.enterprise.gitlabUi.importFavorites")}
          </Button>
        )}
        {selected &&
          !favorites?.some(
            (item) => item.project_id === selected.project_id,
          ) && (
            <Button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  await hubApi.enterpriseGitLabSaveFavorite(
                    selected.project_id,
                  );
                  await loadFavorites();
                })
              }
            >
              {t("hub.enterprise.gitlabUi.saveFavorite")}
            </Button>
          )}
      </Space>
      {favorites && (
        <List
          size="small"
          dataSource={favorites}
          rowKey="project_id"
          locale={{ emptyText: t("hub.enterprise.gitlabUi.noFavorites") }}
          renderItem={(item) => (
            <List.Item
              actions={[
                <Button
                  key="open"
                  type="link"
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      clearResults();
                      const grant = await hubApi.enterpriseGitLabOpenFavorite(
                        item.project_id,
                      );
                      setGrants((current) => [
                        ...(current?.filter(
                          (row) => row.project_id !== grant.project_id,
                        ) ?? []),
                        grant,
                      ]);
                      setProjectId(grant.project_id);
                    })
                  }
                >
                  {t("hub.enterprise.gitlabUi.openFavorite")}
                </Button>,
                <Button
                  key="remove"
                  type="link"
                  danger
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await hubApi.enterpriseGitLabDeleteFavorite(
                        item.project_id,
                      );
                      setFavorites(
                        (current) =>
                          current?.filter(
                            (row) => row.project_id !== item.project_id,
                          ),
                      );
                    })
                  }
                >
                  {t("hub.enterprise.gitlabUi.removeFavorite")}
                </Button>,
              ]}
            >
              <Space wrap>
                {item.project_id}
                <Tag>
                  {t(`hub.enterprise.gitlabUi.favoriteStatus.${item.status}`)}
                </Tag>
              </Space>
            </List.Item>
          )}
        />
      )}
      {favoriteImport !== undefined && (
        <Alert
          type="success"
          message={t("hub.enterprise.preferenceImportResult", {
            count: favoriteImport,
          })}
        />
      )}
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
              setDetail(undefined);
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
      {selected?.merge_detail && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            loadDetail(iid);
          }}
        >
          <Space wrap>
            <Input
              aria-label={t("hub.enterprise.gitlabUi.mergeNumber")}
              placeholder={t("hub.enterprise.gitlabUi.mergeNumber")}
              disabled={busy}
              maxLength={19}
              value={iidInput}
              onChange={(event) => {
                setIidInput(event.target.value);
                setDetail(undefined);
              }}
            />
            <Button
              htmlType="submit"
              disabled={busy || !/^[1-9][0-9]{0,17}$/.test(iid)}
            >
              {t("hub.enterprise.gitlabUi.readMergeDetail")}
            </Button>
          </Space>
        </form>
      )}
      {selected?.pipelines && (
        <Space wrap>
          <Select<HubGitLabPipelineStatus>
            aria-label={t("hub.enterprise.gitlabUi.pipelineStatus")}
            placeholder={t("hub.enterprise.gitlabUi.pipelineStatus")}
            style={{ minWidth: 145 }}
            disabled={busy}
            allowClear
            value={pipelineStatus}
            options={gitlabPipelineStatuses.map((value) => ({
              value,
              label: t(`hub.enterprise.gitlabUi.pipelineStates.${value}`),
            }))}
            onChange={(value) => {
              setPipelineStatus(value);
              setPipelines(undefined);
            }}
          />
          <Input
            aria-label={t("hub.enterprise.gitlabUi.pipelineRef")}
            placeholder={t("hub.enterprise.gitlabUi.pipelineRef")}
            disabled={busy}
            maxLength={255}
            status={validRef ? undefined : "error"}
            value={ref}
            onChange={(event) => {
              setRef(event.target.value);
              setPipelines(undefined);
            }}
          />
          <Button disabled={busy || !validRef} onClick={() => loadPipelines(1)}>
            {t("hub.enterprise.gitlabUi.loadPipelines")}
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
                  {selected?.merge_detail && (
                    <Button
                      type="link"
                      disabled={busy}
                      onClick={() => loadDetail(item.iid)}
                    >
                      {t("hub.enterprise.gitlabUi.openMergeDetail")}
                    </Button>
                  )}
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
      {detail && (
        <Card size="small" title={`!${detail.iid} ${detail.title}`}>
          <Space wrap>
            <Tag>{t(`hub.enterprise.gitlabUi.states.${detail.state}`)}</Tag>
            {detail.draft && <Tag>{t("hub.enterprise.gitlabUi.draft")}</Tag>}
            <Typography.Text>
              {t("hub.enterprise.gitlabUi.branches", {
                source: detail.source_branch,
                target: detail.target_branch,
              })}
            </Typography.Text>
            <time dateTime={detail.updated_at}>
              {new Date(detail.updated_at).toLocaleString()}
            </time>
          </Space>
        </Card>
      )}
      {pipelines && (
        <Card size="small" title={t("hub.enterprise.gitlabUi.pipelines")}>
          <List
            dataSource={pipelines.pipelines}
            rowKey="id"
            locale={{ emptyText: t("hub.enterprise.gitlabUi.noPipelines") }}
            renderItem={(item) => (
              <List.Item>
                <Space wrap>
                  {link ? (
                    <a
                      href={`${link}/-/pipelines/${item.id}`}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      #{item.id}
                    </a>
                  ) : (
                    <Typography.Text>#{item.id}</Typography.Text>
                  )}
                  <Typography.Text>{item.ref}</Typography.Text>
                  <Tag
                    color={
                      item.status === "success"
                        ? "success"
                        : item.status === "failed"
                        ? "error"
                        : "default"
                    }
                  >
                    {t(`hub.enterprise.gitlabUi.pipelineStates.${item.status}`)}
                  </Tag>
                  <time dateTime={item.updated_at}>
                    {new Date(item.updated_at).toLocaleString()}
                  </time>
                </Space>
              </List.Item>
            )}
          />
          <Space wrap>
            <Button
              disabled={busy || pipelines.page <= 1}
              onClick={() => loadPipelines(pipelines.page - 1)}
            >
              {t("hub.enterprise.gitlabUi.previous")}
            </Button>
            <Typography.Text>
              {t("hub.enterprise.gitlabUi.page", { count: pipelines.page })}
            </Typography.Text>
            <Button
              disabled={busy || !pipelines.has_more}
              onClick={() => loadPipelines(pipelines.page + 1)}
            >
              {t("hub.enterprise.gitlabUi.next")}
            </Button>
          </Space>
        </Card>
      )}
    </Space>
  );
}
