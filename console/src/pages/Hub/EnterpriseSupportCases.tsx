import { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Input,
  List,
  Popconfirm,
  Select,
  Space,
  Tag,
  Typography,
  type InputRef,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type HubAccessCheckItem,
  type HubAccessComparison,
  type HubEnterpriseQueryReceipt,
  type HubSupportCase,
  type HubSupportCaseDetail,
  type HubSupportFilters,
  type HubSupportReason,
  type HubSupportResolution,
  type HubSupportService,
  type HubSupportState,
  type HubSupportSummary,
  type HubSupportTransition,
} from "../../api/modules/hub";
import {
  EnterpriseSupportInbox,
  EnterpriseSupportWorkflow,
  useSupportAction,
} from "./EnterpriseSupportWorkflow";
import EnterpriseSupportViews from "./EnterpriseSupportViews";
import { downloadReceipt } from "./pageUtils";

const states = ["open", "assigned", "resolved", "withdrawn"] as const;
const services = ["general", "knowledge", "jira", "oa", "gitlab"] as const;
const reasons = ["access", "unavailable", "incorrect_result", "other"] as const;
const resolutions = [
  "restored",
  "policy_explained",
  "duplicate",
  "closed",
] as const;
const colors: Record<HubSupportState, string> = {
  open: "blue",
  assigned: "gold",
  resolved: "green",
  withdrawn: "default",
};
export default function EnterpriseSupportCases({
  admin = false,
  suggestedReceipt,
}: {
  admin?: boolean;
  suggestedReceipt?: { id: string };
}) {
  const { t } = useTranslation();
  const { busy, error, run } = useSupportAction();
  const [service, setService] = useState<HubSupportService>("general");
  const [reason, setReason] = useState<HubSupportReason>("access");
  const [queryId, setQueryId] = useState("");
  const formKey = useRef<{ fingerprint: string; id: string } | undefined>(
    undefined,
  );
  const caseInput = useRef<InputRef>(null);
  const [filters, setFilters] = useState<HubSupportFilters>({});
  const [applied, setApplied] = useState<HubSupportFilters>();
  const [page, setPage] = useState<{
    items: HubSupportCase[];
    next_before: string | null;
  }>();
  const [detail, setDetail] = useState<HubSupportCaseDetail>();
  const [receipt, setReceipt] = useState<HubEnterpriseQueryReceipt>();
  const [resolution, setResolution] = useState<HubSupportResolution>();
  const [caseIdInput, setCaseIdInput] = useState("");
  const [reminderSelection, setReminderSelection] = useState<string[]>([]);
  const [remindersSent, setRemindersSent] = useState<number>();
  const lookup = caseIdInput.trim().toLowerCase();
  const validCaseId =
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(
      lookup,
    );
  const normalizedId = queryId.trim().toLowerCase();
  const validId = !normalizedId || /^[0-9a-f]{32}$/.test(normalizedId);
  const invalidDates = Boolean(
    filters.since && filters.until && filters.since > filters.until,
  );
  const replyRequired =
    filters.min_reply_hours !== undefined ||
    filters.order === "oldest_reply" ||
    filters.reminder_ready;
  const selectedCases =
    applied === filters
      ? page?.items.filter(
          (item) =>
            item.assigned_to_me &&
            item.reminder?.status === "ready" &&
            reminderSelection.includes(item.case_id),
        ) ?? []
      : [];

  useEffect(() => {
    if (suggestedReceipt) {
      setQueryId(suggestedReceipt.id);
      setReason("incorrect_result");
      setService("general");
      caseInput.current?.focus();
    }
  }, [suggestedReceipt]);

  function options<T extends string>(group: string, values: readonly T[]) {
    return values.map((value) => ({
      value,
      label: t(`hub.support.${group}.${value}`),
    }));
  }

  function stateTag(value: HubSupportState) {
    return <Tag color={colors[value]}>{t(`hub.support.state.${value}`)}</Tag>;
  }

  function displayTime(value: string) {
    return <time dateTime={value}>{new Date(value).toLocaleString()}</time>;
  }

  function open(id: string) {
    void run(async () => {
      setDetail(undefined);
      setReceipt(undefined);
      setResolution(undefined);
      setDetail(await hubApi.supportCase(admin, id));
    });
  }

  function loadCases(before?: string, selection = filters) {
    void run(async () => {
      setReminderSelection([]);
      setRemindersSent(undefined);
      setPage(undefined);
      const next = await hubApi.supportCases(admin, selection, before);
      setPage(next);
      setApplied(selection);
    });
  }

  function createCase() {
    if (!validId || busy) return;
    void run(async () => {
      const payload = { service, reason, query_id: normalizedId || undefined };
      const fingerprint = JSON.stringify(payload);
      if (formKey.current?.fingerprint !== fingerprint) {
        formKey.current = { fingerprint, id: crypto.randomUUID() };
      }
      const created = await hubApi.createSupportCase({
        case_id: formKey.current.id,
        ...payload,
      });
      setReceipt(undefined);
      setResolution(undefined);
      setDetail(await hubApi.supportCase(false, created.case_id));
      setPage(await hubApi.supportCases(false, filters));
      formKey.current = undefined;
      setQueryId("");
      setApplied(filters);
    });
  }

  function transition(
    action: HubSupportTransition["action"],
    fields: Partial<HubSupportTransition> = {},
  ) {
    if (!detail) return;
    const id = detail.case_id;
    void run(async () => {
      await hubApi.updateSupportCase(admin, id, {
        ...fields,
        action,
        revision: detail.revision,
        resolution: action === "resolve" ? resolution : undefined,
      });
      setReminderSelection([]);
      setReceipt(undefined);
      setResolution(undefined);
      setDetail(await hubApi.supportCase(admin, id));
      setPage(await hubApi.supportCases(admin, filters));
      setApplied(filters);
    });
  }

  function sendReminders(items: HubSupportCase[]) {
    if (!admin || busy || !items.length) return;
    void run(async () => {
      setRemindersSent(undefined);
      const result = await hubApi.sendSupportReminders(
        items.map(({ case_id, revision }) => ({ case_id, revision })),
      );
      setReminderSelection([]);
      setRemindersSent(result.sent);
      setPage(undefined);
      if (detail && items.some((item) => item.case_id === detail.case_id)) {
        setDetail(undefined);
        setDetail(await hubApi.supportCase(true, detail.case_id));
      }
      setPage(await hubApi.supportCases(true, filters));
      setApplied(filters);
    });
  }

  return (
    <Card
      size="small"
      title={t(admin ? "hub.support.adminTitle" : "hub.support.employeeTitle")}
      style={{ width: "100%", marginBottom: 16 }}
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        {!admin && (
          <form
            onSubmit={(event) => {
              event.preventDefault();
              createCase();
            }}
          >
            <Space wrap>
              <Select<HubSupportService>
                aria-label={t("hub.support.createService")}
                disabled={busy}
                value={service}
                options={options("service", services)}
                onChange={setService}
              />
              <Select<HubSupportReason>
                aria-label={t("hub.support.createReason")}
                disabled={busy}
                value={reason}
                options={options("reason", reasons)}
                onChange={setReason}
              />
              <Input
                ref={caseInput}
                aria-label={t("hub.support.receiptInput")}
                placeholder={t("hub.support.receiptInput")}
                value={queryId}
                disabled={busy}
                maxLength={32}
                status={validId ? undefined : "error"}
                onChange={(event) => setQueryId(event.target.value)}
              />
              <Button
                type="primary"
                htmlType="submit"
                disabled={busy || !validId}
              >
                {t("hub.support.create")}
              </Button>
            </Space>
          </form>
        )}
        <EnterpriseSupportInbox admin={admin} disabled={busy} showCase={open} />
        <EnterpriseSupportViews
          admin={admin}
          filters={filters}
          disabled={busy}
          validFilters={!invalidDates}
          apply={(saved) => {
            setFilters(saved);
            loadCases(undefined, saved);
          }}
        />
        <Space wrap>
          <Select<HubSupportState>
            aria-label={t("hub.support.stateFilter")}
            placeholder={t("hub.support.stateFilter")}
            value={filters.state}
            options={options("state", states)}
            allowClear
            disabled={busy}
            onChange={(value) => setFilters({ ...filters, state: value })}
          />
          <Select<HubSupportService>
            aria-label={t("hub.support.serviceFilter")}
            placeholder={t("hub.support.serviceFilter")}
            value={filters.service}
            options={options("service", services)}
            allowClear
            disabled={busy}
            onChange={(value) => setFilters({ ...filters, service: value })}
          />
          <Select<HubSupportReason>
            aria-label={t("hub.support.reasonFilter")}
            placeholder={t("hub.support.reasonFilter")}
            value={filters.reason}
            options={options("reason", reasons)}
            allowClear
            disabled={busy}
            onChange={(value) => setFilters({ ...filters, reason: value })}
          />
          {admin && (
            <Select<NonNullable<HubSupportFilters["assignment"]>>
              aria-label={t("hub.support.assignmentFilter")}
              placeholder={t("hub.support.assignmentFilter")}
              value={filters.assignment}
              options={options("assignment", ["mine", "unassigned"] as const)}
              allowClear
              disabled={busy}
              onChange={(value) =>
                setFilters({
                  ...filters,
                  assignment: value,
                  reminder_ready:
                    value === "unassigned" ? undefined : filters.reminder_ready,
                })
              }
            />
          )}
          {(["since", "until"] as const).map((name) => (
            <label key={name}>
              {t(`hub.support.${name}`)}
              <Input
                type="date"
                value={filters[name] ?? ""}
                disabled={busy}
                onChange={(event) =>
                  setFilters({
                    ...filters,
                    [name]: event.target.value || undefined,
                  })
                }
              />
            </label>
          ))}
          <Checkbox
            checked={filters.needs_reply === true || replyRequired}
            disabled={busy || replyRequired}
            onChange={(event) =>
              setFilters({
                ...filters,
                needs_reply: event.target.checked || undefined,
              })
            }
          >
            {t("hub.support.followup.filter")}
          </Checkbox>
          {admin && (
            <Checkbox
              checked={filters.reminder_ready === true}
              disabled={busy || filters.assignment === "unassigned"}
              onChange={(event) =>
                setFilters({
                  ...filters,
                  reminder_ready: event.target.checked || undefined,
                })
              }
            >
              {t("hub.support.reminder.filter")}
            </Checkbox>
          )}
          <Select<number>
            allowClear
            aria-label={t("hub.support.queue.waitLabel")}
            placeholder={t("hub.support.queue.waitLabel")}
            value={filters.min_reply_hours}
            disabled={busy}
            options={[24, 72].map((hours) => ({
              value: hours,
              label: t("hub.support.queue.waitHours", { hours }),
            }))}
            onChange={(value) =>
              setFilters({ ...filters, min_reply_hours: value })
            }
          />
          <Select<NonNullable<HubSupportFilters["order"]>>
            aria-label={t("hub.support.queue.orderLabel")}
            value={filters.order ?? "newest"}
            disabled={busy}
            options={options("queue", ["newest", "oldest_reply"] as const)}
            onChange={(value) => setFilters({ ...filters, order: value })}
          />
          <Button disabled={busy || invalidDates} onClick={() => loadCases()}>
            {t("hub.support.load")}
          </Button>
          {page?.next_before && (
            <Button
              disabled={busy || applied !== filters}
              onClick={() => loadCases(page.next_before ?? undefined)}
            >
              {t("hub.support.queue.next")}
            </Button>
          )}
        </Space>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (validCaseId && !busy) open(lookup);
          }}
        >
          <Space wrap>
            <Input
              aria-label={t("hub.support.caseId")}
              placeholder={t("hub.support.caseId")}
              value={caseIdInput}
              disabled={busy}
              maxLength={36}
              onChange={(event) => setCaseIdInput(event.target.value)}
            />
            <Button htmlType="submit" disabled={busy || !validCaseId}>
              {t("hub.support.findCase")}
            </Button>
          </Space>
        </form>
        {invalidDates && (
          <Alert
            type="warning"
            message={t("hub.enterprise.historyInvalidDates")}
          />
        )}
        {error && <Alert type="error" message={error} />}
        {remindersSent !== undefined && (
          <Alert
            type="success"
            message={t("hub.support.reminder.delivered", {
              count: remindersSent,
            })}
          />
        )}
        {admin && selectedCases.length > 0 && (
          <Button disabled={busy} onClick={() => sendReminders(selectedCases)}>
            {t("hub.support.reminder.sendSelected", {
              count: selectedCases.length,
            })}
          </Button>
        )}
        {page && (
          <List
            rowKey="case_id"
            dataSource={page.items}
            locale={{ emptyText: t("hub.support.empty") }}
            renderItem={(item) => (
              <List.Item
                actions={[
                  <Button
                    key="inspect"
                    type="link"
                    disabled={busy}
                    onClick={() => open(item.case_id)}
                  >
                    {t("hub.support.inspect")}
                  </Button>,
                ]}
              >
                <Space wrap>
                  {admin &&
                    applied === filters &&
                    item.assigned_to_me &&
                    item.reminder?.status === "ready" && (
                      <Checkbox
                        aria-label={t("hub.support.reminder.selectCase", {
                          id: item.case_id,
                        })}
                        checked={reminderSelection.includes(item.case_id)}
                        disabled={
                          busy ||
                          (reminderSelection.length >= 10 &&
                            !reminderSelection.includes(item.case_id))
                        }
                        onChange={(event) =>
                          setReminderSelection(
                            event.target.checked
                              ? [...reminderSelection, item.case_id]
                              : reminderSelection.filter(
                                  (key) => key !== item.case_id,
                                ),
                          )
                        }
                      />
                    )}
                  {stateTag(item.state)}{" "}
                  {item.needs_reply && (
                    <Tag>{t("hub.support.followup.status.pending")}</Tag>
                  )}
                  {item.reply_requested_at && (
                    <Typography.Text>
                      {t("hub.support.queue.waitSince")}{" "}
                      {displayTime(item.reply_requested_at)}
                    </Typography.Text>
                  )}
                  {admin && item.reminder?.status === "ready" && (
                    <Tag>{t("hub.support.reminder.status.ready")}</Tag>
                  )}
                  {t(`hub.support.service.${item.service}`)}
                  {t(`hub.support.reason.${item.reason}`)}{" "}
                  {displayTime(item.created_at)}
                  {admin && item.owner_username && (
                    <Typography.Text>{item.owner_username}</Typography.Text>
                  )}
                  {admin && item.assignee_username && (
                    <Typography.Text>
                      {t("hub.support.handler", {
                        name: item.assignee_username,
                      })}
                    </Typography.Text>
                  )}
                </Space>
              </List.Item>
            )}
          />
        )}
        {detail && (
          <Card size="small" title={t("hub.support.details")}>
            <Space direction="vertical" style={{ width: "100%" }}>
              <Typography.Text copyable>{detail.case_id}</Typography.Text>
              <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }}>
                <Descriptions.Item label={t("hub.support.stateFilter")}>
                  {stateTag(detail.state)}
                </Descriptions.Item>
                <Descriptions.Item label={t("hub.support.updated")}>
                  {displayTime(detail.updated_at)}
                </Descriptions.Item>
                <Descriptions.Item label={t("hub.support.serviceFilter")}>
                  {t(`hub.support.service.${detail.service}`)}
                </Descriptions.Item>
                <Descriptions.Item label={t("hub.support.reasonFilter")}>
                  {t(`hub.support.reason.${detail.reason}`)}
                </Descriptions.Item>
                {detail.resolution && (
                  <Descriptions.Item label={t("hub.support.resolutionLabel")}>
                    {t(`hub.support.resolution.${detail.resolution}`)}
                  </Descriptions.Item>
                )}
                {admin && (
                  <Descriptions.Item label={t("hub.support.reporter")}>
                    {detail.owner_username}
                  </Descriptions.Item>
                )}
                {admin && (
                  <Descriptions.Item label={t("hub.support.assignmentFilter")}>
                    {detail.assignee_username ??
                      t("hub.support.assignment.unassigned")}
                  </Descriptions.Item>
                )}
                {detail.query_id && (
                  <Descriptions.Item label={t("hub.enterprise.queryId")}>
                    <Typography.Text copyable>
                      {detail.query_id}
                    </Typography.Text>
                  </Descriptions.Item>
                )}
              </Descriptions>
              <Space wrap>
                <Button disabled={busy} onClick={() => open(detail.case_id)}>
                  {t("hub.support.refreshDetail")}
                </Button>
                {detail.query_id && (
                  <Button
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        setReceipt(undefined);
                        setReceipt(
                          await hubApi.supportCaseReceipt(
                            admin,
                            detail.case_id,
                          ),
                        );
                      })
                    }
                  >
                    {t("hub.support.openReceipt")}
                  </Button>
                )}
                {!admin && (
                  <Button
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        const result = await hubApi.downloadSupportCase(
                          detail.case_id,
                        );
                        downloadReceipt(
                          `enterprise-support-${detail.case_id}.json`,
                          result,
                        );
                      })
                    }
                  >
                    {t("hub.support.download")}
                  </Button>
                )}
                {!admin &&
                  (detail.state === "open" || detail.state === "assigned") && (
                    <Popconfirm
                      title={t("hub.support.confirmWithdraw")}
                      onConfirm={() => transition("withdraw")}
                    >
                      <Button danger disabled={busy}>
                        {t("hub.support.action.withdraw")}
                      </Button>
                    </Popconfirm>
                  )}
                {!admin && detail.state === "resolved" && (
                  <Button disabled={busy} onClick={() => transition("reopen")}>
                    {t("hub.support.action.reopen")}
                  </Button>
                )}
                {admin &&
                  (detail.state === "open" ||
                    (detail.state === "assigned" &&
                      !detail.assignee_username)) && (
                    <Button
                      type="primary"
                      disabled={busy}
                      onClick={() => transition("claim")}
                    >
                      {t("hub.support.action.claim")}
                    </Button>
                  )}
                {admin &&
                  detail.state === "assigned" &&
                  detail.assigned_to_me && (
                    <>
                      <Button
                        disabled={busy}
                        onClick={() => transition("release")}
                      >
                        {t("hub.support.action.release")}
                      </Button>
                      <Select<HubSupportResolution>
                        aria-label={t("hub.support.resolutionLabel")}
                        placeholder={t("hub.support.resolutionLabel")}
                        value={resolution}
                        disabled={busy}
                        options={options("resolution", resolutions)}
                        onChange={setResolution}
                      />
                      <Button
                        type="primary"
                        disabled={busy || !resolution}
                        onClick={() => transition("resolve")}
                      >
                        {t("hub.support.action.resolve")}
                      </Button>
                    </>
                  )}
              </Space>
              {admin && detail.reminder && (
                <Space wrap>
                  <Tag>
                    {t("hub.support.reminder.status." + detail.reminder.status)}
                  </Tag>
                  <Typography.Text>
                    {t("hub.support.reminder.roundCount", {
                      count: detail.reminder.sent,
                    })}
                  </Typography.Text>
                  {detail.reminder.last_sent_at && (
                    <Typography.Text>
                      {t("hub.support.reminder.lastSent")}{" "}
                      {displayTime(detail.reminder.last_sent_at)}
                    </Typography.Text>
                  )}
                  {detail.reminder.status === "waiting" &&
                    detail.reminder.next_at && (
                      <Typography.Text>
                        {t("hub.support.reminder.nextAt")}{" "}
                        {displayTime(detail.reminder.next_at)}
                      </Typography.Text>
                    )}
                  {detail.assigned_to_me &&
                    detail.reminder.status === "ready" && (
                      <Button
                        disabled={busy}
                        onClick={() => sendReminders([detail])}
                      >
                        {t("hub.support.reminder.sendOne")}
                      </Button>
                    )}
                </Space>
              )}
              <EnterpriseSupportWorkflow
                key={`${detail.case_id}:${detail.revision}`}
                admin={admin}
                detail={detail}
                busy={busy}
                submit={({ action, ...fields }) => transition(action, fields)}
              />
              {receipt && (
                <Card size="small" title={t("hub.support.receiptSummary")}>
                  <Space wrap>
                    {displayTime(receipt.created_at)}{" "}
                    <Tag>{receipt.status ?? "—"}</Tag>
                    {receipt.reads.map((read, index) => (
                      <Tag key={index}>
                        {t(`hub.enterprise.${read.service}`)} · {read.status}
                      </Tag>
                    ))}
                  </Space>
                </Card>
              )}
              <List
                size="small"
                rowKey="revision"
                header={t("hub.support.history")}
                dataSource={detail.events}
                renderItem={(event) => (
                  <List.Item>
                    <Space wrap>
                      {displayTime(event.occurred_at)}{" "}
                      {t(`hub.support.action.${event.action}`)}
                      <Tag>{t(`hub.support.actor.${event.actor_role}`)}</Tag>
                      {event.resolution &&
                        t(`hub.support.resolution.${event.resolution}`)}
                      {event.prompt &&
                        t(`hub.support.followup.prompt.${event.prompt}`)}
                      {event.answer &&
                        t(`hub.support.followup.answer.${event.answer}`)}
                    </Space>
                  </List.Item>
                )}
              />
            </Space>
          </Card>
        )}
      </Space>
    </Card>
  );
}

export function EnterpriseAccessSnapshots() {
  const { t } = useTranslation();
  const { busy, error, run } = useSupportAction();
  const [report, setReport] = useState<HubAccessComparison>();
  function check(item: HubAccessCheckItem | null | undefined) {
    if (!item) return "—";
    return (
      t(`hub.enterprise.checkStatus.${item.status}`) +
      (item.count !== undefined ? ` · ${item.count}` : "")
    );
  }
  return (
    <Card
      size="small"
      title={t("hub.support.snapshots.title")}
      style={{ width: "100%" }}
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        <Space wrap>
          <Button
            disabled={busy}
            onClick={() =>
              void run(async () => setReport(await hubApi.myAccessSnapshots()))
            }
          >
            {t("hub.support.snapshots.load")}
          </Button>
          <Button
            disabled={busy}
            onClick={() =>
              void run(async () =>
                setReport(await hubApi.captureAccessSnapshot()),
              )
            }
          >
            {t("hub.support.snapshots.capture")}
          </Button>
          <Popconfirm
            title={t("hub.support.snapshots.confirmClear")}
            onConfirm={() =>
              run(async () => {
                await hubApi.clearAccessSnapshots();
                setReport({ current: null, previous: null, changes: [] });
              })
            }
          >
            <Button disabled={busy || !report?.current}>
              {t("hub.support.snapshots.clear")}
            </Button>
          </Popconfirm>
        </Space>
        {error && <Alert type="error" message={error} />}
        {report && !report.current && (
          <Typography.Text type="secondary">
            {t("hub.support.snapshots.empty")}
          </Typography.Text>
        )}
        {report?.current && (
          <>
            <Space wrap>
              <Typography.Text>
                {t("hub.support.snapshots.latest")}{" "}
                <time dateTime={report.current.checked_at}>
                  {new Date(report.current.checked_at).toLocaleString()}
                </time>
              </Typography.Text>
              {report.previous && (
                <Typography.Text>
                  {t("hub.support.snapshots.previous")}{" "}
                  <time dateTime={report.previous.checked_at}>
                    {new Date(report.previous.checked_at).toLocaleString()}
                  </time>
                </Typography.Text>
              )}
            </Space>
            <Space wrap>
              {Object.entries(report.current.checks).map(([service, value]) => (
                <Tag key={service}>
                  {t(`hub.enterprise.${service}`)} · {check(value)}
                </Tag>
              ))}
            </Space>
            {report.previous && (
              <List
                size="small"
                rowKey="service"
                dataSource={report.changes}
                locale={{ emptyText: t("hub.support.snapshots.unchanged") }}
                renderItem={({ service, before, after }) => (
                  <List.Item>
                    <Space wrap>
                      {t(`hub.enterprise.${service}`)}{" "}
                      <Tag>{check(before)}</Tag> → <Tag>{check(after)}</Tag>
                    </Space>
                  </List.Item>
                )}
              />
            )}
          </>
        )}
      </Space>
    </Card>
  );
}

export function EnterpriseSupportSummary() {
  const { t } = useTranslation();
  const { busy, error, run } = useSupportAction();
  const [range, setRange] = useState(7);
  const [report, setReport] = useState<HubSupportSummary>();
  return (
    <Card
      size="small"
      title={t("hub.support.summary.title")}
      style={{ marginBottom: 16 }}
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        <Space wrap>
          <Select<number>
            value={range}
            disabled={busy}
            aria-label={t("hub.enterprise.traffic.window")}
            options={[1, 7, 30].map((value) => ({
              value,
              label: t("hub.enterprise.traffic.days", { count: value }),
            }))}
            onChange={(value) => {
              setRange(value);
              setReport(undefined);
            }}
          />
          <Button
            disabled={busy}
            onClick={() =>
              void run(async () => {
                setReport(undefined);
                setReport(await hubApi.supportSummary(range));
              })
            }
          >
            {t("hub.support.summary.load")}
          </Button>
          {report && (
            <Button
              disabled={busy}
              onClick={() =>
                downloadReceipt(
                  `enterprise-support-summary-${report.through_date}.json`,
                  {
                    format: "qwenpaw.enterprise.support-summary.v1",
                    ...report,
                  },
                )
              }
            >
              {t("hub.support.summary.download")}
            </Button>
          )}
        </Space>
        {error && <Alert type="error" message={error} />}
        {report && (
          <>
            <Typography.Text>
              {t("hub.enterprise.traffic.range", {
                since: report.from_date,
                until: report.through_date,
              })}{" "}
              · {t("hub.support.summary.total", { count: report.total })}
            </Typography.Text>
            {(["state", "service", "reason"] as const).map((group) => (
              <Space key={group} wrap>
                <Typography.Text strong>
                  {t(`hub.support.summary.${group}`)}
                </Typography.Text>
                {Object.entries(report[`by_${group}`]).map(([key, count]) => (
                  <Tag key={key}>
                    {t(`hub.support.${group}.${key}`)} · {count}
                  </Tag>
                ))}
              </Space>
            ))}
            <Space wrap>
              <Typography.Text strong>
                {t("hub.support.summary.attention")}
              </Typography.Text>
              {Object.entries(report.attention).map(([key, count]) => (
                <Tag key={key}>
                  {t(`hub.support.summary.${key}`)} · {count}
                </Tag>
              ))}
              <Tag>
                {t("hub.support.summary.meanResolution")} ·{" "}
                {report.mean_resolution_minutes ?? "—"}
              </Tag>
            </Space>
            {report.workflow && (
              <Space wrap>
                <Typography.Text strong>
                  {t("hub.support.summary.workflow")}
                </Typography.Text>
                {Object.entries(report.workflow).map(([key, value]) => (
                  <Tag key={key}>
                    {t(`hub.support.summary.${key}`)} · {value ?? "—"}
                  </Tag>
                ))}
              </Space>
            )}
            {report.reply_backlog && (
              <Space wrap>
                <Typography.Text strong>
                  {t("hub.support.queue.backlog")}
                </Typography.Text>
                <Tag>
                  {t("hub.support.queue.waitHours", { hours: 24 })} ·{" "}
                  {report.reply_backlog.at_least_24h}
                </Tag>
                <Tag>
                  {t("hub.support.queue.waitHours", { hours: 72 })} ·{" "}
                  {report.reply_backlog.at_least_72h}
                </Tag>
              </Space>
            )}
            {report.reminders && (
              <Space wrap>
                <Typography.Text strong>
                  {t("hub.support.reminder.reportLabel")}
                </Typography.Text>
                {Object.entries(report.reminders).map(([key, count]) => (
                  <Tag key={key}>
                    {t("hub.support.reminder.report." + key)} · {count}
                  </Tag>
                ))}
              </Space>
            )}
            <details>
              <summary>{t("hub.support.summary.byDay")}</summary>
              <List
                size="small"
                rowKey="date"
                dataSource={report.days}
                renderItem={(row) => (
                  <List.Item>
                    <Space>
                      <time dateTime={row.date}>{row.date}</time> {row.total}
                    </Space>
                  </List.Item>
                )}
              />
            </details>
          </>
        )}
      </Space>
    </Card>
  );
}
