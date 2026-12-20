import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Form,
  Input,
  InputNumber,
  List,
  Popconfirm,
  Select,
  Skeleton,
  Space,
  Tabs,
  Tag,
  Timeline,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import { agentsApi } from "../../api/modules/agents";
import {
  hubApi,
  type HubOAGateway,
  type HubOARequest,
  type HubOARequestState,
  type HubOARequestStatus,
  type HubOAFollowUp,
  type HubOAFollowUpBucket,
  type HubKnowledgeBase,
  type HubKnowledgeExcerpts,
  type HubKnowledgePlan,
  type HubKnowledgePreset,
  type HubKnowledgePresetScope,
  type HubJiraPage,
  type HubJiraIssue,
  type HubJiraBookmark,
  type HubJiraBookmarkState,
  type HubJiraWindow,
  type HubOATimelineEvent,
  type HubEnterpriseCheck,
  type HubEmployeeEnterpriseService,
  type HubProjectBinding,
  type HubEnterpriseQuerySummary,
  type HubEnterpriseQueryReceipt,
  type HubEnterpriseHistoryFilters,
} from "../../api/modules/hub";
import { downloadReceipt } from "./pageUtils";
import EnterpriseGitLab from "./EnterpriseGitLab";
import EnterpriseProjects from "./EnterpriseProjects";
import DeliveryWorkbench from "./DeliveryWorkbench";
import LegacyGatewayArchive from "./LegacyGatewayArchive";
import EnterpriseSupportCases, {
  EnterpriseAccessSnapshots,
} from "./EnterpriseSupportCases";

function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

function EnterpriseReceiptId({ id }: { id: string }) {
  const { t } = useTranslation();
  if (!id) return null;
  return (
    <Typography.Text copyable={{ text: id }}>
      {t("hub.enterprise.queryId")} {id}
    </Typography.Text>
  );
}

function Result({ data }: { data?: Record<string, unknown> }) {
  const { t } = useTranslation();
  if (!data) return null;
  if (Array.isArray(data.issues)) {
    return (
      <Space direction="vertical" style={{ width: "100%" }}>
        {data.issues.length === 0 && (
          <Alert type="info" message={t("hub.enterprise.noResults")} />
        )}
        {data.issues.map((issue) => (
          <Result key={issue.issue_key} data={issue} />
        ))}
        {data.has_more === true && (
          <Typography.Text type="secondary">
            {t("hub.enterprise.moreIssues")}
          </Typography.Text>
        )}
      </Space>
    );
  }
  const heading = data.summary ?? data.title ?? data.content;
  const details = [
    "issue_key",
    "asset_id",
    "status",
    "state",
    "issue_type",
    "version",
    "outcome",
    "receipt_id",
    "write_request_id",
    "source_title",
    "code",
  ];
  const fields = details.filter(
    (key) => typeof data[key] === "string" || typeof data[key] === "number",
  );
  if (typeof heading === "string" || fields.length) {
    return (
      <Card size="small">
        {typeof heading === "string" && (
          <Typography.Paragraph style={{ whiteSpace: "pre-wrap" }}>
            {heading}
          </Typography.Paragraph>
        )}
        <dl style={{ margin: 0 }}>
          {fields.map((key) => (
            <div key={key}>
              <dt style={{ display: "inline", fontWeight: 600 }}>
                {t(`hub.enterprise.fields.${key}`)}{" "}
              </dt>
              <dd style={{ display: "inline", margin: 0 }}>
                {String(data[key])}
              </dd>
            </div>
          ))}
        </dl>
        {data.receipt && typeof data.receipt === "object" ? (
          <Result data={data.receipt as Record<string, unknown>} />
        ) : null}
      </Card>
    );
  }
  return (
    <Card size="small">
      <pre
        style={{ margin: 0, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
      >
        {JSON.stringify(data, null, 2)}
      </pre>
    </Card>
  );
}

function Knowledge() {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [bases, setBases] = useState<HubKnowledgeBase[]>([]);
  const [chosen, setChosen] = useState<HubKnowledgeBase[]>([]);
  const [catalogText, setCatalogText] = useState("");
  const [catalogQuery, setCatalogQuery] = useState("");
  const [catalogNext, setCatalogNext] = useState<number | null>(null);
  const [catalogTotal, setCatalogTotal] = useState<number>();
  const [plan, setPlan] = useState<HubKnowledgePlan>();
  const [result, setResult] = useState<HubKnowledgeExcerpts>();
  const [searchedQuestion, setSearchedQuestion] = useState("");
  const [query, setQuery] = useState("");
  const [baseIds, setBaseIds] = useState<string[]>([]);
  const [topK, setTopK] = useState(5);
  const [presets, setPresets] = useState<HubKnowledgePreset[]>([]);
  const [presetId, setPresetId] = useState<string>();
  const [presetName, setPresetName] = useState("");
  const [presetScope, setPresetScope] = useState<HubKnowledgePresetScope>();
  const [resultLibrary, setResultLibrary] = useState<string>();
  const [sourceFilter, setSourceFilter] = useState("");
  const activePreset = presets.find((item) => item.preset_id === presetId);
  const defaultPreset = presets.find((item) => item.is_default);
  const scope = result ?? plan;
  const selector = baseIds.length ? baseIds : undefined;
  const currentScope = result?.selected.map((item) => item.id) ?? [];
  const filter = sourceFilter.trim().toLocaleLowerCase();
  const visible = (result?.results ?? [])
    .filter(({ base }) => !resultLibrary || base.id === resultLibrary)
    .map(({ base, chunks }) => ({
      base,
      chunks: filter
        ? chunks.filter((excerpt) =>
            [excerpt.title, excerpt.source_name, excerpt.evidence_code].some(
              (value) => value?.toLocaleLowerCase().includes(filter),
            ),
          )
        : chunks,
    }));
  const failures =
    result?.unavailable.map((id) => ({
      id,
      name: result.selected.find((item) => item.id === id)?.name ?? id,
      reason:
        result.failures?.find((item) => item.base_id === id)?.reason ??
        "unavailable",
    })) ?? [];
  const options = [
    ...new Map([...chosen, ...bases].map((item) => [item.id, item])).values(),
  ];

  function clearResults() {
    setResult(undefined);
    setPlan(undefined);
    setSearchedQuestion("");
    setResultLibrary(undefined);
    setSourceFilter("");
  }

  function retrieve(question: string, selected?: string[]) {
    if (!question || busy) return;
    void run(async () => {
      clearResults();
      const next = await hubApi.enterpriseKnowledgeExcerpts(
        question,
        selected,
        topK,
      );
      setResult(next);
      setSearchedQuestion(question);
    });
  }

  function loadCatalog(term: string, offset = 0) {
    void run(async () => {
      if (!offset) {
        clearResults();
        setBases([]);
        setCatalogTotal(undefined);
        setCatalogNext(null);
      }
      const page = await hubApi.enterpriseKnowledgeCatalog(term, offset);
      setCatalogQuery(term);
      setCatalogTotal(page.total);
      setCatalogNext(page.next_offset);
      setBases((previous) =>
        offset
          ? [
              ...new Map(
                [...previous, ...page.items].map((item) => [item.id, item]),
              ).values(),
            ]
          : page.items,
      );
    });
  }

  async function refreshPresets() {
    setPresetScope(undefined);
    setPresets((await hubApi.knowledgePresets()).items);
  }

  function applyPreset(id: string) {
    void run(async () => {
      clearResults();
      setPresetScope(undefined);
      const preset = await hubApi.applyKnowledgePreset(id);
      setChosen(preset.libraries);
      setBaseIds(preset.bases);
      setTopK(preset.top_k);
      setPresetId(id);
      setPresetName(preset.name);
    });
  }

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Card size="small" title={t("hub.enterprise.knowledgePresets")}>
        <Space direction="vertical" style={{ width: "100%" }}>
          <Space wrap>
            <Button disabled={busy} onClick={() => void run(refreshPresets)}>
              {t("hub.enterprise.loadPresets")}
            </Button>
            <Select
              aria-label={t("hub.enterprise.knowledgePresets")}
              value={presetId}
              disabled={busy}
              style={{ minWidth: 170 }}
              options={presets.map((item) => ({
                value: item.preset_id,
                label: item.is_default
                  ? t("hub.enterprise.defaultPresetName", { name: item.name })
                  : item.name,
              }))}
              onChange={(id) => {
                setPresetScope(undefined);
                setPresetId(id);
                setPresetName(
                  presets.find((item) => item.preset_id === id)?.name ?? "",
                );
              }}
            />
            {activePreset && (
              <>
                <Button
                  disabled={busy}
                  onClick={() => applyPreset(activePreset.preset_id)}
                >
                  {t("hub.enterprise.applyPreset")}
                </Button>
                <Button
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      setPresetScope(undefined);
                      setPresetScope(
                        await hubApi.inspectKnowledgePresetScope(
                          activePreset.preset_id,
                        ),
                      );
                    })
                  }
                >
                  {t("hub.enterprise.inspectPresetScope")}
                </Button>
              </>
            )}
            {defaultPreset && (
              <Button
                disabled={busy}
                onClick={() => applyPreset(defaultPreset.preset_id)}
              >
                {t("hub.enterprise.applyDefaultPreset")}
              </Button>
            )}
          </Space>
          {activePreset && presetScope && (
            <Space wrap>
              <Tag color={presetScope.unavailable_count ? "warning" : "blue"}>
                {presetScope.mode === "automatic"
                  ? t("hub.enterprise.automaticPresetScope", {
                      count: presetScope.catalog_count,
                    })
                  : t("hub.enterprise.selectedPresetScope", {
                      available: presetScope.available.length,
                      unavailable: presetScope.unavailable_count,
                    })}
              </Tag>
              {presetScope.available.map((entry) => (
                <Tag key={entry.id}>{entry.name}</Tag>
              ))}
              {presetScope.unavailable_count > 0 &&
                presetScope.available.length > 0 && (
                  <Button
                    disabled={busy}
                    onClick={() => {
                      clearResults();
                      setChosen(presetScope.available);
                      setBaseIds(presetScope.available.map(({ id }) => id));
                      setTopK(activePreset.top_k);
                    }}
                  >
                    {t("hub.enterprise.useAvailablePresetScope")}
                  </Button>
                )}
            </Space>
          )}
          <Space wrap>
            <Input
              aria-label={t("hub.enterprise.presetName")}
              placeholder={t("hub.enterprise.presetName")}
              value={presetName}
              maxLength={80}
              disabled={busy}
              onChange={(event) => setPresetName(event.target.value)}
            />
            <Button
              disabled={busy || !presetName.trim()}
              onClick={() =>
                void run(async () => {
                  const saved = await hubApi.createKnowledgePreset(
                    presetName.trim(),
                    baseIds,
                    topK,
                  );
                  setPresetId(saved.preset_id);
                  await refreshPresets();
                })
              }
            >
              {t("hub.enterprise.savePreset")}
            </Button>
            {activePreset && (
              <>
                <Popconfirm
                  title={t("hub.enterprise.confirmReplacePresetScope", {
                    name: activePreset.name,
                  })}
                  onConfirm={() =>
                    run(async () => {
                      await hubApi.replaceKnowledgePresetScope(
                        activePreset.preset_id,
                        baseIds,
                        topK,
                      );
                      await refreshPresets();
                    })
                  }
                >
                  <Button disabled={busy}>
                    {t("hub.enterprise.replacePresetScope")}
                  </Button>
                </Popconfirm>
                <Button
                  disabled={busy || !presetName.trim()}
                  onClick={() =>
                    void run(async () => {
                      await hubApi.renameKnowledgePreset(
                        activePreset.preset_id,
                        presetName.trim(),
                      );
                      await refreshPresets();
                    })
                  }
                >
                  {t("hub.enterprise.renamePreset")}
                </Button>
                <Button
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await hubApi.setDefaultKnowledgePreset(
                        activePreset.preset_id,
                        !activePreset.is_default,
                      );
                      await refreshPresets();
                    })
                  }
                >
                  {t(
                    activePreset.is_default
                      ? "hub.enterprise.clearDefaultPreset"
                      : "hub.enterprise.setDefaultPreset",
                  )}
                </Button>
                <Popconfirm
                  title={t("hub.enterprise.removePreset")}
                  onConfirm={() =>
                    run(async () => {
                      await hubApi.removeKnowledgePreset(
                        activePreset.preset_id,
                      );
                      setPresetId(undefined);
                      setPresetName("");
                      await refreshPresets();
                    })
                  }
                >
                  <Button danger disabled={busy}>
                    {t("hub.enterprise.removePreset")}
                  </Button>
                </Popconfirm>
              </>
            )}
          </Space>
        </Space>
      </Card>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) loadCatalog(catalogText.trim());
        }}
      >
        <Space wrap>
          <Input
            aria-label={t("hub.enterprise.knowledgeCatalogQuery")}
            placeholder={t("hub.enterprise.knowledgeCatalogQuery")}
            maxLength={100}
            value={catalogText}
            onChange={(event) => setCatalogText(event.target.value)}
            disabled={busy}
          />
          <Button htmlType="submit" disabled={busy}>
            {t("hub.enterprise.loadBases")}
          </Button>
          {catalogNext !== null && (
            <Button
              disabled={busy || catalogText.trim() !== catalogQuery}
              onClick={() => loadCatalog(catalogQuery, catalogNext)}
            >
              {t("hub.enterprise.knowledgeCatalogMore")}
            </Button>
          )}
          {catalogTotal !== undefined && (
            <Typography.Text>
              {t("hub.enterprise.knowledgeCatalogTotal", {
                count: catalogTotal,
              })}
            </Typography.Text>
          )}
        </Space>
      </form>
      <Form layout="vertical" onFinish={() => retrieve(query.trim(), selector)}>
        <Form.Item label={t("hub.enterprise.base")} htmlFor="enterprise-base">
          <Select
            id="enterprise-base"
            mode="multiple"
            maxCount={4}
            allowClear
            disabled={busy}
            placeholder={t("hub.enterprise.autoBase")}
            value={baseIds}
            onChange={(value) => {
              setBaseIds(value);
              setChosen(options.filter((item) => value.includes(item.id)));
              clearResults();
            }}
            options={options.map((item) => ({
              value: item.id,
              label: item.name,
              description: item.description,
            }))}
            optionRender={(option) => (
              <Space direction="vertical" size={0}>
                {option.label}
                {option.data.description && (
                  <Typography.Text type="secondary">
                    {option.data.description}
                  </Typography.Text>
                )}
              </Space>
            )}
          />
        </Form.Item>
        <Form.Item
          label={t("hub.enterprise.question")}
          htmlFor="enterprise-question"
          required
        >
          <Input.TextArea
            id="enterprise-question"
            value={query}
            disabled={busy}
            onChange={(event) => {
              setQuery(event.target.value);
              clearResults();
            }}
            maxLength={2048}
            rows={3}
          />
        </Form.Item>
        <Form.Item
          label={t("hub.enterprise.knowledgeTopK")}
          htmlFor="enterprise-knowledge-top-k"
        >
          <Select
            id="enterprise-knowledge-top-k"
            value={topK}
            disabled={busy}
            options={[1, 2, 3, 4, 5].map((value) => ({ value, label: value }))}
            onChange={(value) => {
              setTopK(value);
              clearResults();
            }}
          />
        </Form.Item>
        <Space wrap>
          <Button
            onClick={() =>
              void run(async () => {
                clearResults();
                setPlan(
                  await hubApi.enterpriseKnowledgePlan(
                    query.trim(),
                    selector,
                    topK,
                  ),
                );
              })
            }
            disabled={busy || !query.trim()}
          >
            {t("hub.enterprise.knowledgePreview")}
          </Button>
          <Button
            type="primary"
            htmlType="submit"
            aria-label={t("hub.enterprise.search")}
            loading={busy}
            disabled={busy || !query.trim()}
          >
            {t("hub.enterprise.search")}
          </Button>
        </Space>
      </Form>
      {error && <Alert type="error" message={error} />}
      {scope && (
        <Card size="small" title={t("hub.enterprise.knowledgeScope")}>
          <Space direction="vertical">
            <Typography.Text>
              {t("hub.enterprise.knowledgeMode." + scope.mode)}
            </Typography.Text>
            <Space wrap>
              {scope.selected.map((library) => (
                <Tag key={library.id}>{library.name}</Tag>
              ))}
            </Space>
            {scope.omitted > 0 && (
              <Typography.Text type="secondary">
                {t("hub.enterprise.knowledgeOmitted", { count: scope.omitted })}
              </Typography.Text>
            )}
          </Space>
        </Card>
      )}
      {scope && scope.selected.length === 0 && (
        <Alert type="info" message={t("hub.enterprise.knowledgeNoBases")} />
      )}
      {result?.query_id && (
        <Typography.Text copyable={{ text: result.query_id }}>
          {t("hub.enterprise.knowledgeQueryId", { id: result.query_id })}
        </Typography.Text>
      )}
      {result && currentScope.length > 0 && (
        <Space wrap>
          <Button
            disabled={busy}
            onClick={() => retrieve(searchedQuestion, currentScope)}
          >
            {t("hub.enterprise.refreshKnowledgeScope")}
          </Button>
          <Button
            disabled={busy}
            onClick={() =>
              void run(async () => {
                try {
                  const next = await hubApi.downloadKnowledgeExcerpts(
                    searchedQuestion,
                    currentScope,
                    topK,
                  );
                  setResult(next);
                  downloadReceipt(
                    `knowledge-excerpts-${next.query_id}.json`,
                    next,
                  );
                } catch (failure) {
                  clearResults();
                  throw failure;
                }
              })
            }
          >
            {t("hub.enterprise.downloadKnowledgeExcerpts")}
          </Button>
        </Space>
      )}
      {!!result?.results.length && (
        <Space wrap>
          {result.results.length > 1 && (
            <Select
              aria-label={t("hub.enterprise.knowledgeResultLibrary")}
              allowClear
              value={resultLibrary}
              placeholder={t("hub.enterprise.knowledgeResultLibrary")}
              onChange={setResultLibrary}
              options={result.results.map(({ base }) => ({
                value: base.id,
                label: base.name,
              }))}
            />
          )}
          <Input
            aria-label={t("hub.enterprise.knowledgeSourceFilter")}
            placeholder={t("hub.enterprise.knowledgeSourceFilter")}
            value={sourceFilter}
            onChange={(event) => setSourceFilter(event.target.value)}
            maxLength={128}
            allowClear
          />
        </Space>
      )}
      {!!failures.length && (
        <Alert
          type="warning"
          message={t("hub.enterprise.partial", {
            bases: failures.map(({ name }) => name).join(", "),
          })}
          description={
            <ul>
              {failures.map(({ id, name, reason }) => (
                <li key={id}>
                  {name} · {t(`hub.enterprise.checkStatus.${reason}`)}
                </li>
              ))}
            </ul>
          }
          action={
            <Space wrap>
              {failures
                .filter(({ reason }) => reason !== "access_denied")
                .map(({ id, name }) => (
                  <Button
                    key={id}
                    size="small"
                    disabled={busy || !searchedQuestion}
                    onClick={() => retrieve(searchedQuestion, [id])}
                  >
                    {t("hub.enterprise.knowledgeRetryLibrary", {
                      name,
                    })}
                  </Button>
                ))}
            </Space>
          }
        />
      )}
      {visible.map((item) => (
        <Card key={item.base.id} title={item.base.name} size="small">
          {item.chunks.length === 0 && (
            <Typography.Text>{t("hub.enterprise.noResults")}</Typography.Text>
          )}
          <List
            dataSource={item.chunks}
            locale={{ emptyText: null }}
            renderItem={(excerpt) => (
              <List.Item>
                <Space direction="vertical" size={4}>
                  {excerpt.title && (
                    <Typography.Text strong>{excerpt.title}</Typography.Text>
                  )}
                  <Space wrap>
                    {excerpt.source_name && (
                      <Typography.Text type="secondary">
                        {excerpt.source_name}
                      </Typography.Text>
                    )}
                    {excerpt.page_no && (
                      <Typography.Text type="secondary">
                        {t("hub.enterprise.knowledgePage", {
                          page: excerpt.page_no,
                        })}
                      </Typography.Text>
                    )}
                  </Space>
                  <Typography.Paragraph
                    style={{
                      margin: 0,
                      whiteSpace: "pre-wrap",
                      overflowWrap: "anywhere",
                    }}
                  >
                    {excerpt.content}
                  </Typography.Paragraph>
                  {excerpt.truncated && (
                    <Typography.Text type="secondary">
                      {t("hub.enterprise.knowledgeTruncated")}
                    </Typography.Text>
                  )}
                  {excerpt.evidence_code && (
                    <Typography.Text copyable={{ text: excerpt.evidence_code }}>
                      {t("hub.enterprise.knowledgeEvidenceCode", {
                        code: excerpt.evidence_code,
                      })}
                    </Typography.Text>
                  )}
                  <Typography.Text
                    copyable={{
                      text:
                        [
                          item.base.name,
                          excerpt.title,
                          excerpt.source_name,
                          excerpt.page_no
                            ? t("hub.enterprise.knowledgePage", {
                                page: excerpt.page_no,
                              })
                            : undefined,
                          excerpt.evidence_code,
                        ]
                          .filter(Boolean)
                          .join(" · ") +
                        "\n" +
                        excerpt.content +
                        (excerpt.truncated
                          ? "\n" + t("hub.enterprise.knowledgeTruncated")
                          : ""),
                    }}
                  >
                    {t("hub.enterprise.copyKnowledgeCitation")}
                  </Typography.Text>
                </Space>
              </List.Item>
            )}
          />
        </Card>
      ))}
    </Space>
  );
}

function JiraBrowseLink({
  base,
  issueKey,
}: {
  base?: string;
  issueKey: string;
}) {
  const { t } = useTranslation();
  if (!base || !/^[A-Z][A-Z0-9_]{0,31}-[1-9][0-9]{0,17}$/.test(issueKey))
    return null;
  return (
    <a
      href={`${base}/browse/${issueKey}`}
      target="_blank"
      rel="noopener noreferrer"
    >
      {t("hub.enterprise.jiraOpenInJira", { key: issueKey })}
    </a>
  );
}

function Jira({
  browseUrl,
  canImport,
}: {
  browseUrl?: string;
  canImport?: boolean;
}) {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [projects, setProjects] = useState<
    Awaited<ReturnType<typeof hubApi.enterpriseJiraProjects>>
  >([]);
  const [loaded, setLoaded] = useState(false);
  const [project, setProject] = useState("");
  const [issue, setIssue] = useState("");
  const [result, setResult] = useState<Record<string, unknown>>();
  const [receiptId, setReceiptId] = useState("");
  const [page, setPage] = useState<HubJiraPage>();
  const [preview, setPreview] = useState<HubJiraIssue>();
  const [bookmarks, setBookmarks] = useState<HubJiraBookmark[]>();
  const [bookmarkImport, setBookmarkImport] = useState<{
    added: number;
    unconfirmed: number;
  }>();
  const [bookmarkProject, setBookmarkProject] = useState<string>();
  const [selectedBookmarks, setSelectedBookmarks] = useState<string[]>([]);
  const [bookmarkChecks, setBookmarkChecks] = useState<
    Record<string, HubJiraBookmarkState>
  >({});

  async function loadBookmarks(projectFilter?: string) {
    const found = await hubApi.jiraBookmarks(projectFilter);
    setBookmarks(found.items);
    setBookmarkProject(projectFilter);
    setSelectedBookmarks([]);
    setBookmarkChecks({});
  }

  function saveBookmark(issue: string) {
    void run(async () => {
      await hubApi.saveJiraBookmark(issue);
      await loadBookmarks();
    });
  }

  const [pageOffsets, setPageOffsets] = useState([0]);
  const [days, setDays] = useState<HubJiraWindow | 0>(0);
  const selected = projects.find((entry) => entry.key === project);
  const issueKey = issue.trim().toUpperCase();
  const allowed =
    !loaded ||
    (issueKey ? selected?.query : selected?.search || selected?.recent);

  function clearResults() {
    setResult(undefined);
    setReceiptId("");
    setPage(undefined);
    setPreview(undefined);
    setPageOffsets([0]);
  }

  function changePage(offsets: number[]) {
    void run(async () => {
      setReceiptId("");
      setPage(undefined);
      setPreview(undefined);
      setPage(
        await hubApi.enterpriseJiraSearch(
          project,
          offsets[offsets.length - 1],
          days || undefined,
          setReceiptId,
        ),
      );
      setPageOffsets(offsets);
    });
  }

  function inspectIssue(key: string) {
    void run(async () => {
      setPreview(undefined);
      setReceiptId("");
      const data = await hubApi.enterpriseJiraQuery(project, key, setReceiptId);
      if (
        data.code ||
        data.asset_id !== project ||
        data.issue_key !== key ||
        typeof data.summary !== "string" ||
        typeof data.status !== "string" ||
        typeof data.issue_type !== "string"
      ) {
        throw new Error(t("hub.enterprise.jiraIssueUnavailable"));
      }
      setPreview({
        issue_key: key,
        summary: data.summary,
        status: data.status,
        issue_type: data.issue_type,
      });
    });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || !project || !allowed) return;
    clearResults();
    if (!issueKey && selected?.search) {
      changePage([0]);
      return;
    }
    void run(async () => {
      setResult(
        await hubApi.enterpriseJiraQuery(project, issueKey, setReceiptId),
      );
    });
  }
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Button
        disabled={busy}
        onClick={() =>
          void run(async () => {
            const entries = await hubApi.enterpriseJiraProjects();
            setProjects(entries);
            setLoaded(true);
            setProject(entries[0]?.key ?? "");
            setIssue("");
            setDays(0);
            clearResults();
          })
        }
      >
        {t("hub.enterprise.loadProjects")}
      </Button>
      <Card size="small" title={t("hub.enterprise.jiraBookmarks")}>
        <Space wrap>
          <Button
            disabled={busy}
            onClick={() => void run(() => loadBookmarks())}
          >
            {t("hub.enterprise.loadJiraBookmarks")}
          </Button>
          <Button
            disabled={busy || !project}
            onClick={() => void run(() => loadBookmarks(project))}
          >
            {t("hub.enterprise.loadJiraProjectBookmarks")}
          </Button>
          {canImport && (
            <Button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  setBookmarkImport(undefined);
                  setBookmarkImport(await hubApi.importJiraBookmarks());
                  await loadBookmarks();
                })
              }
            >
              {t("hub.enterprise.importJiraBookmarks")}
            </Button>
          )}
          {bookmarks && bookmarks.length > 0 && (
            <>
              <Button
                disabled={busy || selectedBookmarks.length === 0}
                onClick={() =>
                  void run(async () => {
                    setPreview(undefined);
                    setBookmarkChecks({});
                    const { items } = await hubApi.checkJiraBookmarks(
                      selectedBookmarks,
                    );
                    setBookmarkChecks(
                      Object.fromEntries(
                        items.map(({ issue_key, state }) => [issue_key, state]),
                      ),
                    );
                  })
                }
              >
                {t("hub.enterprise.checkSelectedBookmarks")}
              </Button>
              <Popconfirm
                title={t("hub.enterprise.confirmRemoveBookmarks", {
                  count: selectedBookmarks.length,
                })}
                onConfirm={() =>
                  run(async () => {
                    await hubApi.removeJiraBookmarks(selectedBookmarks);
                    if (
                      preview &&
                      selectedBookmarks.includes(preview.issue_key)
                    )
                      setPreview(undefined);
                    setBookmarks(
                      (current) =>
                        current?.filter(
                          (item) => !selectedBookmarks.includes(item.issue_key),
                        ),
                    );
                    setSelectedBookmarks([]);
                    setBookmarkChecks({});
                  })
                }
              >
                <Button
                  danger
                  disabled={busy || selectedBookmarks.length === 0}
                >
                  {t("hub.enterprise.removeSelectedBookmarks")}
                </Button>
              </Popconfirm>
              <Typography.Text type="secondary">
                {t("hub.enterprise.bookmarkSelection", {
                  count: selectedBookmarks.length,
                })}
              </Typography.Text>
            </>
          )}
        </Space>
        {bookmarks && (
          <List
            dataSource={bookmarks}
            rowKey="issue_key"
            locale={{ emptyText: t("hub.enterprise.noJiraBookmarks") }}
            renderItem={(item) => (
              <List.Item
                actions={[
                  <Button
                    type="link"
                    key="open"
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        setPreview(undefined);
                        setPreview(
                          await hubApi.openJiraBookmark(item.issue_key),
                        );
                      })
                    }
                  >
                    {t("hub.enterprise.openJiraBookmark")}
                  </Button>,
                  <Popconfirm
                    key="remove"
                    title={t("hub.enterprise.removeJiraBookmark")}
                    onConfirm={() =>
                      run(async () => {
                        await hubApi.removeJiraBookmark(item.issue_key);
                        if (preview?.issue_key === item.issue_key)
                          setPreview(undefined);
                        await loadBookmarks(bookmarkProject);
                      })
                    }
                  >
                    <Button type="link" danger disabled={busy}>
                      {t("hub.enterprise.removeJiraBookmark")}
                    </Button>
                  </Popconfirm>,
                ]}
              >
                <Space wrap>
                  <Checkbox
                    checked={selectedBookmarks.includes(item.issue_key)}
                    disabled={
                      busy ||
                      (selectedBookmarks.length >= 10 &&
                        !selectedBookmarks.includes(item.issue_key))
                    }
                    onChange={(event) =>
                      setSelectedBookmarks((keys) =>
                        event.target.checked
                          ? [...keys, item.issue_key]
                          : keys.filter((key) => key !== item.issue_key),
                      )
                    }
                  >
                    {item.issue_key}
                  </Checkbox>
                  {bookmarkChecks[item.issue_key] ? (
                    <Tag
                      color={
                        bookmarkChecks[item.issue_key] === "readable"
                          ? "success"
                          : "warning"
                      }
                    >
                      {t(
                        `hub.enterprise.bookmarkCheck.${
                          bookmarkChecks[item.issue_key]
                        }`,
                      )}
                    </Tag>
                  ) : (
                    item.query_granted !== true && (
                      <Tag>
                        {t(
                          item.query_granted === false
                            ? "hub.enterprise.jiraBookmarkGrantMissing"
                            : "hub.enterprise.jiraBookmarkGrantUnknown",
                        )}
                      </Tag>
                    )
                  )}
                </Space>
              </List.Item>
            )}
          />
        )}
        {bookmarkImport && (
          <Alert
            type={bookmarkImport.unconfirmed ? "warning" : "success"}
            message={t("hub.enterprise.preferenceImportResult", {
              count: bookmarkImport.added,
            })}
            description={
              bookmarkImport.unconfirmed
                ? t("hub.enterprise.preferenceImportUnconfirmed", {
                    count: bookmarkImport.unconfirmed,
                  })
                : undefined
            }
          />
        )}
      </Card>
      {loaded && projects.length === 0 && (
        <Alert type="info" message={t("hub.enterprise.noProjects")} />
      )}
      <form onSubmit={submit}>
        <Form component={false} layout="vertical">
          <Form.Item
            label={t("hub.enterprise.project")}
            htmlFor="enterprise-project"
            required
          >
            {loaded ? (
              <Select
                id="enterprise-project"
                value={project || undefined}
                disabled={busy}
                onChange={(value) => {
                  setProject(value);
                  setIssue("");
                  setDays(0);
                  clearResults();
                }}
                options={projects.map(({ key }) => ({
                  value: key,
                  label: key,
                }))}
              />
            ) : (
              <Input
                id="enterprise-project"
                value={project}
                disabled={busy}
                onChange={(event) => {
                  setProject(event.target.value.trim().toUpperCase());
                  clearResults();
                }}
                maxLength={50}
              />
            )}
          </Form.Item>
          <Form.Item
            label={t("hub.enterprise.issue")}
            htmlFor="enterprise-issue"
            help={t("hub.enterprise.issueHelp")}
          >
            <Input
              id="enterprise-issue"
              value={issue}
              disabled={busy}
              onChange={(event) => {
                setIssue(event.target.value);
                clearResults();
              }}
              maxLength={51}
            />
          </Form.Item>
          {!issueKey && selected?.search && (
            <Form.Item
              label={t("hub.enterprise.jiraUpdatedWithin")}
              htmlFor="jira-updated-window"
            >
              <Select<HubJiraWindow | 0>
                id="jira-updated-window"
                value={days}
                disabled={busy}
                options={[
                  { value: 0, label: t("hub.enterprise.jiraAnyTime") },
                  ...([7, 30, 90] as const).map((value) => ({
                    value,
                    label: t("hub.enterprise.jiraDays", { days: value }),
                  })),
                ]}
                onChange={(value) => {
                  setDays(value);
                  clearResults();
                }}
              />
            </Form.Item>
          )}
          <Button
            type="primary"
            htmlType="submit"
            disabled={!project || !allowed}
            loading={busy}
            aria-label={t(
              issueKey ? "hub.enterprise.search" : "hub.enterprise.recent",
            )}
          >
            {t(issueKey ? "hub.enterprise.search" : "hub.enterprise.recent")}
          </Button>
        </Form>
      </form>
      {error && <Alert type="error" message={error} />}
      <EnterpriseReceiptId id={receiptId} />
      <Result data={result} />
      {issueKey && result?.issue_key === issueKey && !result.code && (
        <Space wrap>
          <JiraBrowseLink base={browseUrl} issueKey={issueKey} />
          <Button disabled={busy} onClick={() => saveBookmark(issueKey)}>
            {t("hub.enterprise.saveJiraBookmark")}
          </Button>
        </Space>
      )}
      {page && (
        <>
          <List
            dataSource={page.issues}
            locale={{ emptyText: t("hub.enterprise.noResults") }}
            renderItem={(item) => (
              <List.Item
                actions={[
                  ...(selected?.query
                    ? [
                        <Button
                          key="inspect"
                          type="link"
                          disabled={busy}
                          onClick={() => inspectIssue(item.issue_key)}
                        >
                          {t("hub.enterprise.jiraInspectIssue", {
                            key: item.issue_key,
                          })}
                        </Button>,
                      ]
                    : []),
                  ...(browseUrl
                    ? [
                        <JiraBrowseLink
                          key="browse"
                          base={browseUrl}
                          issueKey={item.issue_key}
                        />,
                      ]
                    : []),
                ]}
              >
                <List.Item.Meta
                  title={`${item.issue_key} ${item.summary}`}
                  description={
                    <Space wrap>
                      <Tag>{item.status}</Tag>
                      {item.issue_type}
                    </Space>
                  }
                />
              </List.Item>
            )}
          />
          <Space wrap>
            {pageOffsets.length > 1 && (
              <Button
                disabled={busy}
                onClick={() => changePage(pageOffsets.slice(0, -1))}
              >
                {t("hub.enterprise.jiraPreviousPage")}
              </Button>
            )}
            {page.has_more && (
              <Button
                disabled={busy}
                onClick={() =>
                  changePage([
                    ...pageOffsets,
                    page.start_at + page.issues.length,
                  ])
                }
              >
                {t("hub.enterprise.jiraNextPage")}
              </Button>
            )}
          </Space>
        </>
      )}
      {preview && (
        <Card
          size="small"
          title={preview.issue_key + " " + preview.summary}
          extra={
            <Button onClick={() => setPreview(undefined)}>
              {t("common.close")}
            </Button>
          }
        >
          <Space wrap>
            <Tag>{preview.status}</Tag>
            {preview.issue_type}
            <JiraBrowseLink base={browseUrl} issueKey={preview.issue_key} />
            <Button
              disabled={busy}
              onClick={() => saveBookmark(preview.issue_key)}
            >
              {t("hub.enterprise.saveJiraBookmark")}
            </Button>
          </Space>
        </Card>
      )}
    </Space>
  );
}

type DecisionValues = {
  expected_version: number;
  action: "COMPLETE" | "RETURN";
  comment: string;
  request_key?: string;
};

const oaStateColors: Record<HubOARequestState, string> = {
  PENDING: "default",
  APPROVED: "processing",
  REJECTED: "error",
  EXECUTING: "processing",
  SUCCEEDED: "success",
  UNKNOWN: "warning",
  RECONCILED: "default",
  EXPIRED: "default",
  STALE: "warning",
  WITHDRAWN: "default",
  CANCELLED: "default",
  FAILED: "error",
  UNAVAILABLE: "default",
  CHECK_FAILED: "warning",
};

function oaReceiptOutcome(data?: Record<string, unknown>) {
  const receipt = data?.receipt;
  return receipt && typeof receipt === "object" && "outcome" in receipt
    ? receipt.outcome
    : data?.outcome;
}

function approvalDeadline(state: unknown, value: unknown) {
  if (
    (state !== "PENDING" && state !== "APPROVED" && state !== "EXPIRED") ||
    typeof value !== "string"
  ) {
    return undefined;
  }
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toLocaleString() : undefined;
}

function OAApplicationResult({
  data,
  canRequestReconciliation = false,
}: {
  data?: Record<string, unknown>;
  canRequestReconciliation?: boolean;
}) {
  const { t } = useTranslation();
  if (!data) return null;
  const outcome = oaReceiptOutcome(data);
  const expiry = approvalDeadline(data.state, data.expires_at);
  return (
    <>
      {typeof data.archived_at === "string" && (
        <Tag>{t("hub.legacyArchive.sealed")}</Tag>
      )}
      {typeof data.reviewed_at === "string" && (
        <Typography.Text type="secondary">
          {t("hub.legacyArchive.reviewedAt", {
            date: new Date(data.reviewed_at).toLocaleString(),
          })}
        </Typography.Text>
      )}
      {outcome === "APPLIED" && (
        <Alert type="success" message={t("hub.enterprise.oaOutcomeApplied")} />
      )}
      {outcome === "STALE" && (
        <Alert type="warning" message={t("hub.enterprise.oaOutcomeStale")} />
      )}
      {data.state === "STALE" && (
        <Alert type="warning" message={t("hub.enterprise.oaApprovalStale")} />
      )}
      {expiry && (
        <Typography.Text>
          {t("hub.enterprise.oaApprovalDeadline", { date: expiry })}
        </Typography.Text>
      )}
      {data.state === "EXPIRED" && (
        <Alert type="warning" message={t("hub.enterprise.oaApprovalExpired")} />
      )}
      {data.state === "UNKNOWN" && (
        <Alert
          type="warning"
          message={t(
            canRequestReconciliation
              ? "hub.enterprise.oaReconciliationPending"
              : "hub.enterprise.unknownOutcome",
          )}
        />
      )}
      {typeof data.reconciliation_requested_at === "string" && (
        <Alert
          type="info"
          message={t("hub.enterprise.oaReconciliationRequested", {
            date: new Date(data.reconciliation_requested_at).toLocaleString(),
          })}
        />
      )}
      {data.state === "RECONCILED" && (
        <Alert
          type="info"
          message={t(
            data.reconciliation === "APPLIED"
              ? "hub.enterprise.oaReconciledApplied"
              : data.reconciliation === "NOT_APPLIED"
              ? "hub.enterprise.oaReconciledNotApplied"
              : "hub.enterprise.oaStates.RECONCILED",
          )}
        />
      )}
      {typeof data.id === "string" && (
        <Typography.Text copyable={{ text: data.id }}>
          {t("hub.enterprise.fields.write_request_id")} {data.id}
        </Typography.Text>
      )}
      <Result data={data} />
    </>
  );
}

async function readOARequestStates(keys: string[], ...scope: [HubOAGateway?]) {
  const statuses: Record<string, HubOARequestStatus> = Object.fromEntries(
    keys.map((key) => [key, { state: "CHECK_FAILED" }]),
  );
  if (!keys.length) return statuses;
  try {
    const page = await hubApi.enterpriseOARequestStatuses(keys, ...scope);
    for (const { request_key: key, state, expires_at } of page.items) {
      if (Object.prototype.hasOwnProperty.call(statuses, key))
        statuses[key] = { state, expires_at };
    }
  } catch {
    // The list remains usable through the single-application status lookup.
  }
  return statuses;
}

function OARequestTimeline({ requestKey, gateway }: { requestKey: string; gateway?: HubOAGateway }) {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [events, setEvents] = useState<HubOATimelineEvent[]>();
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Button
        loading={busy}
        onClick={() =>
          void run(async () => {
            setEvents(undefined);
            const timeline = await hubApi.enterpriseOARequestTimeline(
              requestKey,
              ...(gateway ? [gateway] as const : []),
            );
            setEvents(timeline.events);
          })
        }
      >
        {t("hub.enterprise.loadOATimeline")}
      </Button>
      {error && <Alert type="error" message={error} />}
      {events?.length === 0 && (
        <Typography.Text type="secondary">
          {t("hub.enterprise.emptyOATimeline")}
        </Typography.Text>
      )}
      {events && events.length > 0 && (
        <Timeline
          items={events.map(({ event, at }) => ({
            children: (
              <Space wrap>
                {t(`hub.enterprise.oaTimelineEvents.${event}`)}
                <Typography.Text type="secondary">
                  <time dateTime={at}>{new Date(at).toLocaleString()}</time>
                </Typography.Text>
              </Space>
            ),
          }))}
        />
      )}
    </Space>
  );
}

function OAFollowUp({
  orderId,
  onOpen,
  blocked,
  automaticExecution,
  gateway,
}: {
  orderId?: string;
  onOpen: (key: string) => void;
  blocked: boolean;
  automaticExecution: boolean;
  gateway?: HubOAGateway;
}) {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [page, setPage] = useState<HubOAFollowUp>();
  const [cursor, setCursor] = useState<string>();
  const [group, setGroup] = useState<HubOAFollowUpBucket | "all">("all");
  const groups = (
    ["ready", "waiting", "attention", "finished", "unconfirmed"] as const
  ).filter((bucket) => !automaticExecution || bucket !== "ready");

  function load(before?: string) {
    void run(async () => {
      setPage(undefined);
      setCursor(before);
      setPage(await hubApi.enterpriseOAFollowUp(before, orderId, ...(gateway ? [gateway] as const : [])));
    });
  }

  return (
    <Card size="small" title={t("hub.enterprise.oaFollowUp")}>
      <Space direction="vertical" style={{ width: "100%" }}>
        <Space wrap>
          <Button disabled={blocked || busy} onClick={() => load(cursor)}>
            {t("hub.enterprise.loadOAFollowUp")}
          </Button>
          {cursor && (
            <Button disabled={busy || blocked} onClick={() => load()}>
              {t("hub.enterprise.latestOAFollowUp")}
            </Button>
          )}
          {page?.next_cursor && (
            <Button
              disabled={busy || blocked}
              onClick={() => load(page.next_cursor ?? undefined)}
            >
              {t("hub.enterprise.olderOAFollowUp")}
            </Button>
          )}
        </Space>
        {error && <Alert type="error" message={error} />}
        {page && (
          <>
            <Space wrap>
              <Select<HubOAFollowUpBucket | "all">
                aria-label={t("hub.enterprise.oaFollowUpGroup")}
                value={group}
                onChange={setGroup}
                options={[
                  { value: "all", label: t("hub.enterprise.allRequests") },
                  ...groups.map((bucket) => ({
                    value: bucket,
                    label: `${t(
                      `hub.enterprise.oaFollowUpGroups.${bucket}`,
                    )} (${page.counts[bucket]})`,
                  })),
                ]}
              />
              <Typography.Text type="secondary">
                {t("hub.enterprise.oaFollowUpObserved", {
                  time: new Date(page.observed_at).toLocaleString(),
                })}
              </Typography.Text>
            </Space>
            <List
              dataSource={page.items.filter(
                (item) => group === "all" || group === item.bucket,
              )}
              rowKey="request_key"
              locale={{ emptyText: t("hub.enterprise.emptyOAFollowUp") }}
              renderItem={(item) => (
                <List.Item
                  actions={
                    item.bucket === "unconfirmed"
                      ? undefined
                      : [
                          <Button
                            key="open"
                            type="link"
                            disabled={blocked}
                            onClick={() => onOpen(item.request_key)}
                          >
                            {t("hub.enterprise.openOAFollowUp")}
                          </Button>,
                        ]
                  }
                >
                  <Space wrap>
                    {item.order_id ?? (
                      <Typography.Text copyable>
                        {item.request_key}
                      </Typography.Text>
                    )}
                    <Tag color={oaStateColors[item.state]}>
                      {t(`hub.enterprise.oaStates.${item.state}`)}
                    </Tag>
                    {item.reason && (
                      <Tag color="warning">
                        {t(`hub.enterprise.oaFollowUpReason.${item.reason}`)}
                      </Tag>
                    )}
                    {item.deadline && (
                      <Tag
                        color={
                          item.deadline === "overdue" ||
                          item.deadline === "within_24h"
                            ? "warning"
                            : undefined
                        }
                      >
                        {t(
                          `hub.enterprise.oaFollowUpDeadline.${item.deadline}`,
                        )}
                      </Tag>
                    )}
                    {item.expires_at && (
                      <time dateTime={item.expires_at}>
                        {new Date(item.expires_at).toLocaleString()}
                      </time>
                    )}
                  </Space>
                </List.Item>
              )}
            />
          </>
        )}
      </Space>
    </Card>
  );
}

function OARequestHistory({
  gateway,
  formBusy,
  prepareNewRequest,
  automaticExecution,
  canResubmit,
  canWithdraw,
  canViewTimeline,
  canRequestReconciliation,
}: {
  gateway?: HubOAGateway;
  formBusy: boolean;
  prepareNewRequest?: (request: HubOARequest, linked?: boolean) => Promise<void>;
  automaticExecution: boolean;
  canResubmit: boolean;
  canWithdraw: boolean;
  canViewTimeline: boolean;
  canRequestReconciliation: boolean;
}) {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [items, setItems] = useState<HubOARequest[]>([]);
  const [states, setStates] = useState<Record<string, HubOARequestStatus>>({});
  const [filter, setFilter] = useState<HubOARequestState | "all">("all");
  const [orderInput, setOrderInput] = useState("");
  const [orderQuery, setOrderQuery] = useState("");
  const [requestKeyInput, setRequestKeyInput] = useState("");
  const [loading, setLoading] = useState(true);
  const [cursor, setCursor] = useState<string | null>(null);
  const [listError, setListError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [selection, setSelection] = useState<HubOARequest>();
  const [status, setStatus] = useState<Record<string, unknown>>();
  const [result, setResult] = useState<Record<string, unknown>>();
  const scope = gateway ? [gateway] as const : [] as const;

  useEffect(() => {
    let current = true;
    const scope = gateway ? [gateway] as const : [] as const;
    setLoading(true);
    setListError("");
    setStates({});
    void (async () => {
      try {
        const page = await hubApi.enterpriseOARequests(undefined, orderQuery, ...scope);
        if (!current) return;
        setItems(page.items);
        setCursor(page.next_cursor);
        const statuses = await readOARequestStates(
          page.items.map((item) => item.request_key),
          ...scope,
        );
        if (current) setStates(statuses);
      } catch (failure) {
        if (current) {
          setListError(
            failure instanceof Error ? failure.message : String(failure),
          );
        }
      } finally {
        if (current) setLoading(false);
      }
    })();
    return () => {
      current = false;
    };
  }, [refresh, orderQuery, gateway]);

  function searchOrder(value: string) {
    setOrderInput(value);
    setOrderQuery(value);
    setItems([]);
    setCursor(null);
    setFilter("all");
    setSelection(undefined);
    setStatus(undefined);
    setResult(undefined);
    setRefresh((current) => current + 1);
  }

  function inspect(request: HubOARequest) {
    setSelection(request);
    setStatus(undefined);
    setResult(undefined);
    void run(async () => {
      await loadStatus(request.request_key);
    });
  }

  function inspectByKey(key: string) {
    setSelection(undefined);
    setStatus(undefined);
    setResult(undefined);
    void run(async () => {
      const request = await hubApi.enterpriseOARequestMetadata(key, ...scope);
      setSelection(request);
      await loadStatus(request.request_key);
    });
  }

  function downloadStatusReceipt(key: string, includeTimeline: boolean) {
    void run(async () => {
      const receipt = await hubApi.enterpriseOAStatusReceipt(
        key,
        includeTimeline,
        ...scope,
      );
      downloadReceipt(`oa-status-${gateway ? `${gateway}-` : ""}${key}.json`, receipt);
    });
  }

  async function loadStatus(key: string) {
    let entry: HubOARequestStatus = { state: "CHECK_FAILED" };
    try {
      const current = await hubApi.enterpriseDecisionStatus(key, ...scope);
      setStatus(current);
      if (
        typeof current.state === "string" &&
        Object.prototype.hasOwnProperty.call(oaStateColors, current.state)
      ) {
        entry = {
          state: current.state as HubOARequestState,
          expires_at:
            typeof current.expires_at === "string"
              ? current.expires_at
              : undefined,
        };
      }
      return current;
    } finally {
      setStates((previous) => ({ ...previous, [key]: entry }));
    }
  }

  const visible =
    filter === "all"
      ? items
      : items.filter((item) => states[item.request_key]?.state === filter);
  const details = result ?? status;
  const archived = typeof details?.archived_at === "string";
  const selectedState = selection && states[selection.request_key]?.state;

  return (
    <Card
      title={t(gateway ? `hub.enterprise.oaArchivedRequests.${gateway}` : "hub.enterprise.myRequests")}
      extra={
        <Button
          loading={loading}
          disabled={busy}
          onClick={() => {
            setSelection(undefined);
            setStatus(undefined);
            setResult(undefined);
            setRefresh((value) => value + 1);
          }}
        >
          {t("hub.enterprise.refreshRequests")}
        </Button>
      }
    >
      {listError && <Alert type="error" message={listError} />}
      {error && <Alert type="error" message={error} />}
      <Form onFinish={() => searchOrder(orderInput.trim())}>
        <Space wrap>
          <Input
            aria-label={t("hub.enterprise.requestOrderFilter")}
            placeholder={t("hub.enterprise.orderId")}
            value={orderInput}
            maxLength={64}
            disabled={busy || loading}
            onChange={(event) => setOrderInput(event.target.value)}
          />
          <Button
            htmlType="submit"
            disabled={busy || loading || !orderInput.trim()}
          >
            {t("hub.enterprise.requestOrderFilter")}
          </Button>
          {orderQuery && (
            <Button disabled={busy || loading} onClick={() => searchOrder("")}>
              {t("hub.enterprise.clearRequestOrderFilter")}
            </Button>
          )}
        </Space>
      </Form>
      <Form onFinish={() => inspectByKey(requestKeyInput.trim())}>
        <Space wrap>
          <Input
            aria-label={t("hub.enterprise.requestKeyLookup")}
            placeholder={t("hub.enterprise.requestKeyLookup")}
            value={requestKeyInput}
            maxLength={36}
            disabled={busy}
            onChange={(event) => setRequestKeyInput(event.target.value)}
          />
          <Button
            htmlType="submit"
            disabled={busy || requestKeyInput.trim().length !== 36}
          >
            {t("hub.enterprise.openByRequestKey")}
          </Button>
        </Space>
      </Form>
      <OAFollowUp
        key={orderQuery}
        orderId={orderQuery || undefined}
        onOpen={inspectByKey}
        blocked={busy || loading}
        automaticExecution={automaticExecution}
        gateway={gateway}
      />
      {items.length > 0 && (
        <Select<HubOARequestState | "all">
          aria-label={t("hub.enterprise.filterRequests")}
          value={filter}
          onChange={setFilter}
          options={[
            { value: "all", label: t("hub.enterprise.allRequests") },
            ...(automaticExecution
              ? ([
                  "PENDING",
                  "EXECUTING",
                  "SUCCEEDED",
                  "UNKNOWN",
                  "FAILED",
                  "CANCELLED",
                  "EXPIRED",
                  "REJECTED",
                ] as const)
              : ([
                  "APPROVED",
                  "PENDING",
                  "SUCCEEDED",
                  "WITHDRAWN",
                  "EXPIRED",
                  "REJECTED",
                ] as const)
            ).map((state) => ({
              value: state,
              label: t(`hub.enterprise.oaStates.${state}`),
            })),
          ]}
        />
      )}
      <List
        loading={loading && !items.length}
        dataSource={visible}
        rowKey="request_key"
        locale={{
          emptyText: t(
            items.length
              ? "hub.enterprise.noFilteredRequests"
              : orderQuery
              ? "hub.enterprise.noRequestsForOrder"
              : "hub.enterprise.noRequests",
          ),
        }}
        renderItem={(request) => {
          const entry = states[request.request_key];
          const expiry = approvalDeadline(entry?.state, entry?.expires_at);
          return (
            <List.Item
              actions={[
                <Button
                  key="status"
                  disabled={busy || loading}
                  onClick={() => inspect(request)}
                  aria-label={t("hub.enterprise.inspectOrder", {
                    id: request.order_id,
                  })}
                >
                  {t("hub.enterprise.checkApprovalStatus")}
                </Button>,
              ]}
            >
              <List.Item.Meta
                title={
                  <Space wrap>
                    {request.order_id}
                    <Tag color={entry && oaStateColors[entry.state]}>
                      {entry
                        ? t(`hub.enterprise.oaStates.${entry.state}`)
                        : t("hub.enterprise.checkingRequests")}
                    </Tag>
                    {expiry && (
                      <Typography.Text type="secondary">
                        {t("hub.enterprise.oaApprovalDeadline", {
                          date: expiry,
                        })}
                      </Typography.Text>
                    )}
                  </Space>
                }
                description={t("hub.enterprise.requestSummary", {
                  action: t(
                    request.action === "COMPLETE"
                      ? "hub.enterprise.complete"
                      : "hub.enterprise.return",
                  ),
                  version: request.expected_version,
                  date: new Date(request.created_at).toLocaleString(),
                })}
              />
            </List.Item>
          );
        }}
      />
      {cursor && (
        <Button
          disabled={busy || loading}
          onClick={() =>
            void run(async () => {
              const page = await hubApi.enterpriseOARequests(
                cursor,
                orderQuery,
                ...scope,
              );
              setItems((previous) => [
                ...previous,
                ...page.items.filter(
                  (item) =>
                    !previous.some(
                      (existing) => existing.request_key === item.request_key,
                    ),
                ),
              ]);
              setCursor(page.next_cursor);
              const olderStates = await readOARequestStates(
                page.items.map((item) => item.request_key),
                ...scope,
              );
              setStates((previous) => ({ ...previous, ...olderStates }));
            })
          }
        >
          {t("hub.enterprise.moreRequests")}
        </Button>
      )}
      {selection && (
        <Space direction="vertical" style={{ width: "100%" }}>
          <Typography.Text strong>{selection.order_id}</Typography.Text>
          <Typography.Text copyable>{selection.request_key}</Typography.Text>
          {selection.retry_of && (
            <Button
              type="link"
              disabled={busy || formBusy}
              onClick={() => inspectByKey(selection.retry_of!)}
            >
              {t("hub.enterprise.oaOriginalRequest")} {selection.retry_of}
            </Button>
          )}
          {selection.successor_key && (
            <Button
              type="link"
              disabled={busy || formBusy}
              onClick={() => inspectByKey(selection.successor_key!)}
            >
              {t("hub.enterprise.oaLinkedReapplication")}{" "}
              {selection.successor_key}
            </Button>
          )}
          <OAApplicationResult
            data={details}
            canRequestReconciliation={canRequestReconciliation && !archived}
          />
          {(typeof status?.id === "string" || archived) && (
            <Space wrap>
              <Button
                disabled={busy || formBusy}
                onClick={() =>
                  downloadStatusReceipt(selection.request_key, false)
                }
              >
                {t("hub.enterprise.oaDownloadStatusReceipt")}
              </Button>
              {canViewTimeline && (
                <Button
                  disabled={busy || formBusy}
                  onClick={() =>
                    downloadStatusReceipt(selection.request_key, true)
                  }
                >
                  {t("hub.enterprise.oaDownloadStatusReceiptWithTimeline")}
                </Button>
              )}
            </Space>
          )}
          {!archived && canRequestReconciliation &&
            status?.state === "UNKNOWN" &&
            !status.reconciliation_requested_at && (
              <Button
                disabled={busy || formBusy}
                onClick={() =>
                  void run(async () => {
                    const key = selection.request_key;
                    setStatus(undefined);
                    setResult(undefined);
                    try {
                      const submitted =
                        await hubApi.enterpriseRequestOAReconciliation(key);
                      setStatus(submitted);
                      setStates((previous) => ({
                        ...previous,
                        [key]: { state: submitted.state },
                      }));
                      if (submitted.state === "SUCCEEDED")
                        await loadStatus(key).catch(() => undefined);
                    } catch (failure) {
                      const current = await loadStatus(key).catch(
                        () => undefined,
                      );
                      if (!current?.reconciliation_requested_at) throw failure;
                    }
                  })
                }
              >
                {t("hub.enterprise.requestOAReconciliation")}
              </Button>
            )}
          {canViewTimeline && details && (
            <OARequestTimeline
              key={selection.request_key}
              requestKey={selection.request_key}
              gateway={gateway}
            />
          )}
          {canResubmit &&
            !details &&
            (selectedState === "UNAVAILABLE" ||
              selectedState === "CHECK_FAILED") && (
              <Button
                loading={busy}
                disabled={formBusy}
                onClick={() =>
                  void run(async () => {
                    const current = await hubApi.enterpriseResubmitOARequest(
                      selection.request_key,
                    );
                    setStatus(current);
                    setStates((previous) => ({
                      ...previous,
                      [selection.request_key]: { state: current.state },
                    }));
                  })
                }
              >
                {t("hub.enterprise.resubmitForApproval")}
              </Button>
            )}
          {!archived && prepareNewRequest && (details?.state === "STALE" ||
            oaReceiptOutcome(details) === "STALE") && (
            <Button
              disabled={busy || formBusy}
              onClick={() => void run(() => prepareNewRequest(selection))}
            >
              {t("hub.enterprise.oaPrepareNewRequest")}
            </Button>
          )}
          {!archived && prepareNewRequest && canResubmit &&
            !selection.successor_key &&
            (status?.state === "EXPIRED" ||
              (automaticExecution && status?.state === "WITHDRAWN") ||
              (status?.state === "RECONCILED" &&
                status.reconciliation === "NOT_APPLIED")) && (
              <Button
                disabled={busy || formBusy}
                onClick={() =>
                  void run(() => prepareNewRequest(selection, true))
                }
              >
                {t(
                  status.state === "EXPIRED"
                    ? "hub.enterprise.oaPrepareExpiredReapplication"
                    : status.state === "WITHDRAWN"
                    ? "hub.enterprise.oaPrepareWithdrawnReapplication"
                    : "hub.enterprise.oaPrepareReconciledReapplication",
                )}
              </Button>
            )}
          {!archived && canWithdraw &&
            (status?.state === "PENDING" || status?.state === "APPROVED") && (
              <Popconfirm
                key={selection.request_key}
                title={t("hub.enterprise.withdrawConfirm")}
                description={t("hub.enterprise.withdrawExplanation")}
                okText={t("hub.enterprise.confirmWithdrawal")}
                okButtonProps={{ danger: true }}
                disabled={busy || formBusy}
                onConfirm={() =>
                  run(async () => {
                    const key = selection.request_key;
                    setStatus(undefined);
                    try {
                      const withdrawn =
                        await hubApi.enterpriseWithdrawOARequest(key);
                      setStatus(withdrawn);
                      setStates((previous) => ({
                        ...previous,
                        [key]: { state: withdrawn.state },
                      }));
                    } catch (failure) {
                      const current = await loadStatus(key).catch(
                        () => undefined,
                      );
                      if (current?.state !== "WITHDRAWN") throw failure;
                    }
                  })
                }
              >
                <Button danger disabled={busy || formBusy}>
                  {t("hub.enterprise.withdrawRequest")}
                </Button>
              </Popconfirm>
            )}
          {!gateway && !archived && !automaticExecution && (
            <Button
              type="primary"
              aria-label={t("hub.enterprise.resumeApproved")}
              loading={busy}
              disabled={busy || status?.state !== "APPROVED"}
              onClick={() =>
                void run(async () => {
                  setStatus(undefined);
                  setResult(undefined);
                  try {
                    setResult(
                      await hubApi.enterpriseResumeOARequest(
                        selection.request_key,
                      ),
                    );
                  } finally {
                    const latest = await readOARequestStates([
                      selection.request_key,
                    ]);
                    setStates((previous) => ({ ...previous, ...latest }));
                  }
                })
              }
            >
              {t("hub.enterprise.resumeApproved")}
            </Button>
          )}
        </Space>
      )}
    </Card>
  );
}

function WorkOrders({
  historyGateway,
  readOnly,
  automaticExecution,
  canResubmit,
  canWithdraw,
  canViewTimeline,
  canRequestReconciliation,
}: {
  historyGateway?: HubOAGateway;
  readOnly: boolean;
  automaticExecution: boolean;
  canResubmit: boolean;
  canWithdraw: boolean;
  canViewTimeline: boolean;
  canRequestReconciliation: boolean;
}) {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [form] = Form.useForm<DecisionValues>();
  const key = Form.useWatch("request_key", form);
  const [orderId, setOrderId] = useState("");
  const [retryOf, setRetryOf] = useState<string>();
  const [result, setResult] = useState<Record<string, unknown>>();
  const [receiptId, setReceiptId] = useState("");
  const [submission, setSubmission] = useState<Record<string, unknown>>();
  const [status, setStatus] = useState<Record<string, unknown>>();
  const [revision, setRevision] = useState(0);
  const [preparing, setPreparing] = useState(false);
  const [showArchive, setShowArchive] = useState(false);
  const attempt = useRef<{ fingerprint: string; key: string } | undefined>(
    undefined,
  );

  async function prepareNewRequest(request: HubOARequest, linked = false) {
    setPreparing(true);
    try {
      setReceiptId("");
      const order = await hubApi.enterpriseWorkOrder(
        request.order_id,
        setReceiptId,
      );
      const version = order.version;
      if (
        order.asset_id !== request.order_id ||
        order.status !== "PENDING" ||
        typeof version !== "number" ||
        !Number.isSafeInteger(version) ||
        version < 1 ||
        version > 999999999
      ) {
        throw new Error(t("hub.enterprise.oaOrderNoLongerActionable"));
      }
      setOrderId(request.order_id);
      setRetryOf(linked ? request.request_key : undefined);
      setResult(order);
      setStatus(undefined);
      setSubmission(undefined);
      attempt.current = undefined;
      form.setFieldsValue({
        action: request.action,
        expected_version: version,
        comment: "",
        request_key: "",
      });
      form.scrollToField("comment", { block: "center" });
    } finally {
      setPreparing(false);
    }
  }

  function submit(values: DecisionValues) {
    void run(async () => {
      setStatus(undefined);
      setSubmission(undefined);
      const { request_key: legacyKey, ...parameters } = values;
      const id = orderId.trim();
      if (!automaticExecution && !retryOf && legacyKey?.trim()) {
        setSubmission(
          await hubApi.enterpriseDecision(id, {
            ...parameters,
            request_key: legacyKey.trim(),
          }),
        );
        return;
      }
      const payload = {
        order_id: id,
        ...parameters,
        comment: parameters.comment.trim(),
        ...(retryOf ? { retry_of: retryOf } : {}),
      };
      const fingerprint = JSON.stringify(payload);
      if (attempt.current?.fingerprint !== fingerprint) {
        attempt.current = { fingerprint, key: crypto.randomUUID() };
      }
      try {
        setSubmission(
          await hubApi.enterpriseCreateOARequest({
            ...payload,
            request_key: attempt.current.key,
          }),
        );
      } finally {
        setRevision((value) => value + 1);
      }
    });
  }
  const lookup = (
    <>
      <Form
        layout="vertical"
        disabled={preparing}
        onFinish={() =>
          void run(async () => {
            setResult(undefined);
            setReceiptId("");
            const order = await hubApi.enterpriseWorkOrder(
              orderId.trim(),
              setReceiptId,
            );
            setResult(order);
            if (!readOnly && typeof order.version === "number" && !key)
              form.setFieldValue("expected_version", order.version);
          })
        }
      >
        <Form.Item
          label={t("hub.enterprise.orderId")}
          htmlFor="enterprise-order"
          required
        >
          <Input
            id="enterprise-order"
            value={orderId}
            disabled={Boolean(retryOf) || preparing || busy}
            onChange={(event) => {
              setOrderId(event.target.value);
              setResult(undefined);
              setReceiptId("");
            }}
            maxLength={64}
          />
        </Form.Item>
        <Button
          htmlType="submit"
          loading={busy}
          disabled={preparing || !orderId.trim()}
        >
          {t("hub.enterprise.search")}
        </Button>
      </Form>
      <EnterpriseReceiptId id={receiptId} />
      <Result data={result} />
    </>
  );
  const archive = historyGateway && (
    <>
      <Button onClick={() => setShowArchive((visible) => !visible)} aria-expanded={showArchive}>
        {t(showArchive ? "hub.enterprise.hideOAArchive" : `hub.enterprise.oaArchivedRequests.${historyGateway}`)}
      </Button>
      {showArchive && (
        <OARequestHistory
          key={historyGateway}
          gateway={historyGateway}
          formBusy={false}
          automaticExecution={historyGateway === "eac"}
          canResubmit={false}
          canWithdraw={false}
          canViewTimeline={canViewTimeline}
          canRequestReconciliation={false}
        />
      )}
    </>
  );
  if (readOnly) {
    return (
      <Space direction="vertical" style={{ width: "100%" }}>
        {lookup}
        {error && <Alert type="error" message={error} />}
        {archive}
      </Space>
    );
  }
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {lookup}
      {retryOf && (
        <Space wrap>
          <Typography.Text>
            {t("hub.enterprise.oaOriginalRequest")} {retryOf}
          </Typography.Text>
          <Button
            disabled={busy || preparing}
            onClick={() => {
              setRetryOf(undefined);
              setOrderId("");
              setResult(undefined);
              setReceiptId("");
              form.resetFields();
            }}
          >
            {t("hub.enterprise.oaCancelReapplication")}
          </Button>
        </Space>
      )}
      <Typography.Text type="secondary">
        {t(
          automaticExecution
            ? "hub.enterprise.eacApprovalHelp"
            : "hub.enterprise.approvalHelp",
        )}
      </Typography.Text>
      <Form
        form={form}
        layout="vertical"
        disabled={preparing}
        onFinish={submit}
        initialValues={{ action: "COMPLETE" }}
      >
        <Form.Item
          name="action"
          label={t("hub.enterprise.action")}
          rules={[{ required: true }]}
        >
          <Select
            disabled={Boolean(retryOf) || preparing}
            options={[
              { value: "COMPLETE", label: t("hub.enterprise.complete") },
              { value: "RETURN", label: t("hub.enterprise.return") },
            ]}
          />
        </Form.Item>
        <Form.Item
          name="expected_version"
          label={t("hub.enterprise.version")}
          rules={[{ required: true }]}
        >
          <InputNumber
            min={1}
            max={999999999}
            precision={0}
            disabled={Boolean(retryOf) || preparing}
          />
        </Form.Item>
        <Form.Item
          name="comment"
          label={t("hub.enterprise.comment")}
          rules={[{ required: true, whitespace: true }]}
        >
          <Input.TextArea maxLength={256} rows={2} />
        </Form.Item>
        {!automaticExecution && (
          <Form.Item
            name="request_key"
            label={t("hub.enterprise.legacyRequestKey")}
            hidden={Boolean(retryOf)}
          >
            <Input maxLength={36} spellCheck={false} />
          </Form.Item>
        )}
        <Space wrap>
          <Button
            type="primary"
            htmlType="submit"
            aria-label={t("hub.enterprise.submit")}
            disabled={preparing || !orderId.trim() || busy}
            loading={busy}
          >
            {t("hub.enterprise.submit")}
          </Button>
          {!automaticExecution && (
            <Button
              disabled={preparing || !key || busy}
              onClick={() =>
                void run(async () => {
                  setStatus(undefined);
                  setStatus(await hubApi.enterpriseDecisionStatus(key!.trim()));
                })
              }
            >
              {t("hub.enterprise.checkApprovalStatus")}
            </Button>
          )}
        </Space>
      </Form>
      {error && <Alert type="error" message={error} />}
      {submission?.code === "WRITE_APPROVAL_REQUIRED" && (
        <Alert type="info" message={t("hub.enterprise.awaiting")} />
      )}
      <OAApplicationResult data={submission} />
      <OAApplicationResult data={status} />
      <OARequestHistory
        key={revision}
        formBusy={busy || preparing}
        prepareNewRequest={prepareNewRequest}
        automaticExecution={automaticExecution}
        canResubmit={canResubmit}
        canWithdraw={canWithdraw}
        canViewTimeline={canViewTimeline}
        canRequestReconciliation={canRequestReconciliation}
      />
      {archive}
    </Space>
  );
}

function EnterpriseQuery({
  managed, binding, fixedAgent, onSettled, allowArchive,
}: {
  managed: boolean;
  binding?: HubProjectBinding;
  fixedAgent?: string;
  onSettled?: () => void;
  allowArchive?: boolean;
}) {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [options, setOptions] = useState<{ value: string; label: string }[]>();
  const [loadError, setLoadError] = useState("");
  const [agent, setAgent] = useState<string | undefined>(fixedAgent);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [queryId, setQueryId] = useState("");
  const [archive, setArchive] = useState(false);
  const inFlight = useRef<AbortController | null>(null);
  useEffect(() => {
    let active = true;
    if (!fixedAgent) void agentsApi.listAgents().then(
      ({ agents }) => {
        if (!active) return;
        const personal = agents
          .filter(
            (item) =>
              item.enabled &&
              item.backend === "qwenpaw" &&
              !item.managed_by_app,
          )
          .map((item) => ({ value: item.id, label: item.name || item.id }));
        setOptions(personal);
        setAgent(personal[0]?.value);
      },
      (failure: Error) => {
        if (active) setLoadError(failure.message);
      },
    );
    return () => {
      active = false;
      inFlight.current?.abort();
    };
  }, [fixedAgent]);

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Typography.Text>
        {t(allowArchive ? "hub.projects.liveRetention" : "hub.enterprise.queryRetention")}
      </Typography.Text>
      {managed && (
        <Typography.Text type="secondary">
          {t(binding ? "hub.projects.queryScope" : "hub.enterprise.queryManagedModel")}
        </Typography.Text>
      )}
      {loadError && <Alert type="error" message={loadError} />}
      {options?.length === 0 && (
        <Alert type="warning" message={t("hub.enterprise.noNativeAgent")} />
      )}
      <Form
        layout="vertical"
        onFinish={() => {
          if (!agent || !question.trim() || busy) return;
          setAnswer("");
          setQueryId("");
          const saveThisQuestion = allowArchive && archive;
          setArchive(false);
          const controller = new AbortController();
          inFlight.current?.abort();
          inFlight.current = controller;
          void run(async () => {
            const onQueryId = (id: string) => {
              if (!controller.signal.aborted) setQueryId(id);
            };
            try {
              const args = [agent, question.trim(), controller.signal, onQueryId] as const;
              const result = binding
                ? saveThisQuestion
                  ? await hubApi.enterpriseQuery(...args, binding, true)
                  : await hubApi.enterpriseQuery(...args, binding)
                : await hubApi.enterpriseQuery(...args);
              if (!controller.signal.aborted) setAnswer(result.answer);
            } finally {
              if (!controller.signal.aborted) onSettled?.();
            }
          });
        }}
      >
        <Form.Item
          label={t("hub.enterprise.queryAgent")}
          htmlFor="enterprise-query-agent"
        >
          {fixedAgent ? (
            <Input id="enterprise-query-agent" value={fixedAgent} readOnly />
          ) : <Select
            id="enterprise-query-agent"
            options={options}
            loading={!options && !loadError}
            value={agent}
            onChange={(value) => {
              setAgent(value);
              setAnswer("");
              setQueryId("");
            }}
            disabled={busy}
          />}
        </Form.Item>
        <Form.Item
          label={t("hub.enterprise.question")}
          htmlFor="enterprise-query-question"
        >
          <Input.TextArea
            id="enterprise-query-question"
            maxLength={2048}
            rows={3}
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            disabled={busy}
          />
        </Form.Item>
        {binding && allowArchive && (
          <Form.Item>
            <Checkbox
              checked={archive}
              onChange={(event) => setArchive(event.target.checked)}
              disabled={busy}
            >
              {t("hub.projects.archiveThisQuery")}
            </Checkbox>
          </Form.Item>
        )}
        <Space>
          <Button
            type="primary"
            htmlType="submit"
            loading={busy}
            disabled={!agent || !question.trim()}
          >
            {t("hub.enterprise.querySubmit")}
          </Button>
          <Button
            disabled={busy || (!answer && !question)}
            onClick={() => {
              setQuestion("");
              setAnswer("");
              setQueryId("");
              setArchive(false);
            }}
          >
            {t("hub.enterprise.clearQuery")}
          </Button>
        </Space>
      </Form>
      {error && <Alert type="error" message={error} />}
      <EnterpriseReceiptId id={queryId} />
      {answer && (
        <Card size="small" title={t("hub.enterprise.queryAnswer")}>
          <Typography.Paragraph style={{ whiteSpace: "pre-wrap" }}>
            {answer}
          </Typography.Paragraph>
        </Card>
      )}
    </Space>
  );
}

function EnterpriseChecks({ employee = false }: { employee?: boolean }) {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [report, setReport] = useState<
    HubEnterpriseCheck | HubEnterpriseCheck<HubEmployeeEnterpriseService>
  >();
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Typography.Text>
        {t(
          employee
            ? "hub.enterprise.selfCheckHelp"
            : "hub.enterprise.checkHelp",
        )}
      </Typography.Text>
      <Button
        loading={busy}
        onClick={() =>
          void run(async () => {
            setReport(undefined);
            setReport(
              await (employee
                ? hubApi.myEnterpriseCheck()
                : hubApi.enterpriseCheck()),
            );
          })
        }
      >
        {t("hub.enterprise.runCheck")}
      </Button>
      {error && <Alert type="error" message={error} />}
      {report && (
        <>
          <Typography.Text type="secondary">
            <time dateTime={report.checked_at}>
              {new Date(report.checked_at).toLocaleString()}
            </time>
            {" · "}
            {t(`hub.enterprise.authSource.${report.auth_source}`)}
            {" · "}
            {t(
              report.query_enabled
                ? "hub.enterprise.queryOn"
                : "hub.enterprise.queryOff",
            )}
          </Typography.Text>
          <List
            dataSource={Object.entries(report.checks)}
            renderItem={([service, item]) => {
              return (
                <List.Item>
                  <Space wrap>
                    <Typography.Text strong>
                      {t(`hub.enterprise.${service}`)}
                    </Typography.Text>
                    <Tag
                      color={
                        item.status === "ready"
                          ? "success"
                          : item.status === "unavailable"
                          ? "error"
                          : "default"
                      }
                    >
                      {t(`hub.enterprise.checkStatus.${item.status}`)}
                    </Tag>
                    {item.base_count !== undefined &&
                      t("hub.enterprise.visibleBases", {
                        count: item.base_count,
                      })}
                    {item.project_count !== undefined &&
                      t("hub.enterprise.gitlabUi.projectCount", {
                        count: item.project_count,
                      })}
                    {item.visible_tools?.map((tool) => (
                      <Tag key={tool}>
                        {t(`hub.enterprise.checkTools.${tool}`)}
                      </Tag>
                    ))}
                  </Space>
                </List.Item>
              );
            }}
          />
        </>
      )}
    </Space>
  );
}

const queryStatusLabels: Record<number, string> = {
  401: "receiptStatus.sessionExpired",
  403: "checkStatus.access_denied",
  422: "receiptStatus.invalidOrEmpty",
  429: "checkStatus.rate_limited",
  499: "receiptStatus.canceled",
  504: "checkStatus.timeout",
};

function QueryStatus({ status }: { status: number | null }) {
  const { t } = useTranslation();
  const succeeded = status !== null && status >= 200 && status < 300;
  const label = succeeded
    ? "receiptStatus.complete"
    : status === null
    ? "receiptStatus.unknown"
    : queryStatusLabels[status] ?? "checkStatus.unavailable";
  return (
    <Tag color={succeeded ? "success" : "default"}>
      {t(`hub.enterprise.${label}`)}
      {status !== null && ` · ${status}`}
    </Tag>
  );
}

function MyEnterpriseQueries({
  onSupport,
}: {
  onSupport: (id: string) => void;
}) {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [items, setItems] = useState<HubEnterpriseQuerySummary[]>();
  const [receipt, setReceipt] = useState<HubEnterpriseQueryReceipt>();
  const [filters, setFilters] = useState<HubEnterpriseHistoryFilters>({});
  const [applied, setApplied] = useState<HubEnterpriseHistoryFilters>();
  const [nextBefore, setNextBefore] = useState<string | null>(null);
  const [selections, setSelections] = useState<string[]>([]);
  const [lookup, setLookup] = useState("");
  const key = lookup.trim().toLowerCase();
  const validKey = /^[0-9a-f]{32}$/.test(key);
  const invalidDates = Boolean(
    filters.since && filters.until && filters.since > filters.until,
  );

  function open(id: string) {
    void run(async () => {
      setReceipt(undefined);
      setReceipt(await hubApi.myEnterpriseQuery(id));
    });
  }

  function load(before?: string) {
    void run(async () => {
      if (!before) {
        setReceipt(undefined);
        setItems(undefined);
        setNextBefore(null);
        setSelections([]);
      }
      const response = await hubApi.enterpriseQueryHistory(filters, before);
      setItems((previous) =>
        before ? [...(previous ?? []), ...response.items] : response.items,
      );
      setApplied(filters);
      setNextBefore(response.next_before);
    });
  }
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Typography.Title level={4}>
        {t("hub.enterprise.myQueries")}
      </Typography.Title>
      <Space wrap>
        <Select<"all" | NonNullable<HubEnterpriseHistoryFilters["source"]>>
          aria-label={t("hub.enterprise.querySource")}
          disabled={busy}
          value={filters.source ?? "all"}
          options={[
            { value: "all", label: t("hub.enterprise.allQuerySources") },
            ...(
              [
                "assistant",
                "knowledge_console",
                "jira_console",
                "oa_console",
                "gitlab_console",
              ] as const
            ).map((value) => ({
              value,
              label: t(`hub.enterprise.querySources.${value}`),
            })),
          ]}
          onChange={(value) =>
            setFilters({
              ...filters,
              source: value === "all" ? undefined : value,
            })
          }
        />
        <Select<"all" | HubEmployeeEnterpriseService>
          aria-label={t("hub.enterprise.readService")}
          disabled={busy}
          value={filters.service ?? "all"}
          options={[
            { value: "all", label: t("hub.enterprise.allReadServices") },
            ...(["knowledge", "jira", "oa", "gitlab"] as const).map(
              (value) => ({
                value,
                label: t(`hub.enterprise.${value}`),
              }),
            ),
          ]}
          onChange={(value) =>
            setFilters({
              ...filters,
              service: value === "all" ? undefined : value,
            })
          }
        />
        <Checkbox
          checked={filters.read_errors ?? false}
          disabled={busy}
          onChange={(event) =>
            setFilters({
              ...filters,
              read_errors: event.target.checked || undefined,
            })
          }
        >
          {t("hub.enterprise.onlyReadErrors")}
        </Checkbox>
        <Select<"all" | "success" | "error">
          aria-label={t("hub.enterprise.historyOutcome")}
          disabled={busy}
          value={filters.outcome ?? "all"}
          options={[
            { value: "all", label: t("hub.enterprise.historyAllOutcomes") },
            { value: "success", label: t("hub.enterprise.historySuccess") },
            { value: "error", label: t("hub.enterprise.historyError") },
          ]}
          onChange={(outcome) =>
            setFilters({
              ...filters,
              outcome: outcome === "all" ? undefined : outcome,
            })
          }
        />
        {(["since", "until"] as const).map((field) => (
          <label key={field}>
            {t(`hub.enterprise.historyDate.${field}`)}
            <Input
              type="date"
              disabled={busy}
              value={filters[field] ?? ""}
              onChange={(event) =>
                setFilters({
                  ...filters,
                  [field]: event.target.value || undefined,
                })
              }
            />
          </label>
        ))}
        <Button loading={busy} disabled={invalidDates} onClick={() => load()}>
          {t("hub.enterprise.loadMyQueries")}
        </Button>
      </Space>
      {invalidDates && (
        <Alert
          type="warning"
          message={t("hub.enterprise.historyInvalidDates")}
        />
      )}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (validKey && !busy) open(key);
        }}
      >
        <Space wrap>
          <Input
            aria-label={t("hub.enterprise.queryReceiptId")}
            placeholder={t("hub.enterprise.queryReceiptId")}
            value={lookup}
            onChange={(event) => setLookup(event.target.value)}
            maxLength={32}
            disabled={busy}
          />
          <Button htmlType="submit" disabled={!validKey || busy}>
            {t("hub.enterprise.findQueryReceipt")}
          </Button>
        </Space>
      </form>
      {error && <Alert type="error" message={error} />}
      {!!items?.length && (
        <Space wrap>
          <Button
            disabled={busy || applied !== filters || selections.length === 0}
            onClick={() =>
              void run(async () => {
                const batch = await hubApi.exportEnterpriseReceipts(selections);
                downloadReceipt(
                  `enterprise-receipts-${batch.exported_at.slice(0, 10)}.json`,
                  batch,
                );
              })
            }
          >
            {t("hub.enterprise.exportPickedReceipts")}
          </Button>
          <Button
            disabled={busy || !selections.length}
            onClick={() => setSelections([])}
          >
            {t("hub.enterprise.clearReceiptSelection")}
          </Button>
          <Typography.Text type="secondary">
            {t("hub.enterprise.receiptSelection", { count: selections.length })}
          </Typography.Text>
        </Space>
      )}
      {items && (
        <List
          dataSource={items}
          rowKey="query_id"
          locale={{ emptyText: t("hub.enterprise.noQueries") }}
          renderItem={(item) => (
            <List.Item
              actions={[
                <Button
                  key="inspect"
                  type="link"
                  disabled={busy}
                  onClick={() => open(item.query_id)}
                >
                  {t("hub.enterprise.inspectQuery")}
                </Button>,
              ]}
            >
              <Space wrap>
                <Checkbox
                  aria-label={t("hub.enterprise.selectReceipt", {
                    id: item.query_id,
                  })}
                  checked={selections.includes(item.query_id)}
                  disabled={
                    busy ||
                    applied !== filters ||
                    (selections.length === 10 &&
                      !selections.includes(item.query_id))
                  }
                  onChange={(event) =>
                    setSelections((current) =>
                      event.target.checked
                        ? [...current, item.query_id]
                        : current.filter((id) => id !== item.query_id),
                    )
                  }
                />
                <time dateTime={item.created_at}>
                  {new Date(item.created_at).toLocaleString()}
                </time>
                <QueryStatus status={item.status} />
                <Tag>
                  {t(
                    `hub.enterprise.querySources.${item.source ?? "assistant"}`,
                  )}
                </Tag>
                {!!item.failed_reads && (
                  <Tag color="warning">
                    {t("hub.enterprise.failedReads", {
                      count: item.failed_reads,
                    })}
                  </Tag>
                )}
                <Typography.Text copyable>{item.query_id}</Typography.Text>
              </Space>
            </List.Item>
          )}
        />
      )}
      {nextBefore && (
        <Button
          disabled={busy || applied !== filters}
          onClick={() => load(nextBefore)}
        >
          {t("hub.enterprise.historyMore")}
        </Button>
      )}
      {receipt && (
        <Card
          title={t("hub.enterprise.queryReads")}
          size="small"
          extra={
            <Button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  const value = await hubApi.downloadEnterpriseQuery(
                    receipt.query_id,
                  );
                  downloadReceipt(
                    `enterprise-query-${value.query_id}.json`,
                    value,
                  );
                })
              }
            >
              {t("hub.enterprise.downloadQueryReceipt")}
            </Button>
          }
        >
          <Button disabled={busy} onClick={() => onSupport(receipt.query_id)}>
            {t("hub.support.useReceipt")}
          </Button>
          <Typography.Paragraph copyable>
            {receipt.query_id}
          </Typography.Paragraph>
          {receipt.reads.length ? (
            <ul>
              {receipt.reads.map((read, index) => (
                <li key={`${read.service}-${index}`}>
                  <Space wrap>
                    {t(`hub.enterprise.${read.service}`)}{" "}
                    <QueryStatus status={read.status} />
                  </Space>
                </li>
              ))}
            </ul>
          ) : (
            <Typography.Text>
              {t("hub.enterprise.noQueryReads")}
            </Typography.Text>
          )}
        </Card>
      )}
    </Space>
  );
}

function EmployeeSupport() {
  const [suggestedReceipt, setSuggestedReceipt] = useState<{ id: string }>();
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <EnterpriseChecks employee />
      <EnterpriseAccessSnapshots />
      <MyEnterpriseQueries onSupport={(id) => setSuggestedReceipt({ id })} />
      <EnterpriseSupportCases suggestedReceipt={suggestedReceipt} />
    </Space>
  );
}

export default function EnterprisePanel({
  revision,
  admin = false,
  configured = true,
}: {
  revision: number;
  admin?: boolean;
  configured?: boolean;
}) {
  const { t } = useTranslation();
  const [settings, setSettings] =
    useState<Awaited<ReturnType<typeof hubApi.enterpriseSettings>>>();
  const [error, setError] = useState("");
  useEffect(() => {
    if (!configured) return;
    let active = true;
    setError("");
    void hubApi.enterpriseSettings().then(
      (data) => {
        if (active) setSettings(data);
      },
      (failure: Error) => {
        if (active) setError(failure.message);
      },
    );
    return () => {
      active = false;
    };
  }, [revision, configured]);

  if (!configured || error)
    return (
      <section>
        <Typography.Title level={3}>
          {t("hub.enterprise.title")}
        </Typography.Title>
        {error && <Alert type="error" message={error} />}
        {admin ? (
          <Tabs
            items={[
              {
                key: "setup",
                label: t("hub.enterprise.connectionCheck"),
                children: <EnterpriseChecks />,
              },
              {
                key: "support",
                label: t("hub.enterprise.employeeSupport"),
                children: <EmployeeSupport />,
              },
            ]}
          />
        ) : (
          <EmployeeSupport />
        )}
      </section>
    );
  if (!settings) return <Skeleton active />;
  const panels: {
    key: "knowledge" | "jira" | "oa" | "gitlab";
    children: ReactNode;
  }[] = [
    { key: "knowledge", children: <Knowledge /> },
    {
      key: "jira",
      children: (
        <Jira
          browseUrl={settings.jira_browse_url}
          canImport={settings.jira_bookmark_import_enabled}
        />
      ),
    },
    {
      key: "gitlab",
      children: (
        <EnterpriseGitLab
          browseUrl={settings.gitlab_browse_url}
          canImport={settings.gitlab_favorite_import_enabled}
        />
      ),
    },
    {
      key: "oa",
      children: (
        <WorkOrders
          key={
            settings.eac_oa_processing_enabled
              ? "eac"
              : settings.oa_read_only
                ? "read"
                : "workflow"
          }
          readOnly={settings.oa_read_only === true}
          historyGateway={settings.oa_history_gateway}
          automaticExecution={settings.eac_oa_processing_enabled === true}
          canResubmit={settings.oa_submit_only_enabled === true}
          canWithdraw={settings.oa_withdrawal_enabled === true}
          canViewTimeline={settings.oa_timeline_enabled === true}
          canRequestReconciliation={
            settings.oa_reconciliation_request_enabled === true
          }
        />
      ),
    },
  ];
  return (
    <section>
      <Typography.Title level={3}>{t("hub.enterprise.title")}</Typography.Title>
      <Typography.Text type="secondary">
        {t("hub.enterprise.clientId")}
      </Typography.Text>
      <Typography.Paragraph copyable>{settings.client_id}</Typography.Paragraph>
      {settings.chat_tools_enabled && (
        <Alert type="info" message={t("hub.enterprise.chatToolsEnabled")} />
      )}
      <Tabs
        items={[
          ...panels
            .filter(({ key }) => settings[key])
            .map((panel) => ({
              ...panel,
              label: t(`hub.enterprise.${panel.key}`),
              destroyOnHidden: panel.key === "gitlab",
            })),
          ...(settings.chat_tools_enabled
            ? [
                {
                  key: "query",
                  label: t("hub.enterprise.queryTab"),
                  children: (
                    <EnterpriseQuery
                      managed={settings.chat_model_managed === true}
                    />
                  ),
                  destroyOnHidden: true,
                },
              ]
            : []),
          ...(settings.project_workspaces_enabled
            ? [{
                key: "projects",
                label: t("hub.projects.title"),
                destroyOnHidden: true,
                children: (
                  <EnterpriseProjects
                    admin={admin}
                    skillsEnabled={settings.project_skills_enabled === true}
                    historyDays={settings.project_history_enabled
                      ? settings.project_history_retention_days ?? 30
                      : undefined}
                    renderQuery={(session, binding, onSettled) => (
                      <EnterpriseQuery
                        managed
                        fixedAgent={session.agent_id}
                        binding={binding}
                        onSettled={onSettled}
                        allowArchive={settings.project_history_enabled === true}
                      />
                    )}
                  />
                ),
              }]
            : []),
          ...(settings.project_delivery_enabled
            ? [{
                key: "delivery",
                label: t("hub.delivery.title"),
                destroyOnHidden: true,
                children: <DeliveryWorkbench admin={admin} gitlabEnabled={settings.gitlab}
                  gitlabExecution={settings.project_delivery_gitlab_execution_enabled} />,
              }]
            : []),
          ...(admin && settings.legacy_archive_services?.length
            ? [{
                key: "legacy-archive",
                label: t("hub.legacyArchive.title"),
                destroyOnHidden: true,
                children: (
                  <LegacyGatewayArchive
                    services={settings.legacy_archive_services}
                    offline={settings.legacy_gateway_offline === true}
                  />
                ),
              }]
            : []),
          {
            key: "employee-support",
            label: t("hub.enterprise.employeeSupport"),
            children: <EmployeeSupport />,
            destroyOnHidden: true,
          },
          ...(admin
            ? [
                {
                  key: "check",
                  label: t("hub.enterprise.connectionCheck"),
                  children: <EnterpriseChecks />,
                },
              ]
            : []),
        ]}
      />
    </section>
  );
}
