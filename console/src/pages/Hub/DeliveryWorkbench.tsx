import { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Collapse,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Progress,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type DeliveryAction,
  type DeliveryBoardPage,
  type DeliveryDetail,
  type DeliveryEvent,
  type DeliveryEvents,
  type DeliveryEvidence,
  type DeliveryInput,
  type DeliveryMember,
  type DeliveryMessageKind,
  type DeliveryRole,
  type DeliveryStage,
} from "../../api/modules/hub";
import { ApiError } from "../../api/request";
import { formatDate } from "./pageUtils";
import DeliveryRepositoryProgress from "./DeliveryRepositoryProgress";

const roles: DeliveryRole[] = ["leader", "product", "engineering", "qa"];
const messages = ["discussion", "question", "feedback", "reply"] as const;
const alias = /^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$/;
const stack = { width: "100%" };
const wrapped = { whiteSpace: "pre-wrap", overflowWrap: "anywhere" } as const;

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function useData<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T>();
  const [failure, setFailure] = useState<unknown>();
  useEffect(() => {
    let active = true;
    setFailure(undefined);
    void load().then(
      (value) => active && setData(value),
      (error) => {
        if (active) {
          setData(undefined);
          setFailure(error);
        }
      },
    );
    return () => {
      active = false;
    };
  }, [load]);
  return {
    data,
    setData,
    error: failure === undefined ? "" : message(failure),
    status: failure instanceof ApiError ? failure.status : undefined,
  };
}

function useSave() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);
  async function run(save: () => Promise<void>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      await save();
    } catch (failure) {
      setError(message(failure));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  return { busy, error, run };
}

function TeamEditor({ project }: { project: string }) {
  const { t } = useTranslation();
  const [reload, setReload] = useState(0);
  const [edits, setEdits] = useState<Record<string, DeliveryRole[]>>({});
  const load = useCallback(
    () => hubApi.deliveryTeam(project),
    [project, reload],
  );
  const team = useData(load);
  const save = useSave();
  return (
    <Space direction="vertical" style={stack}>
      <Typography.Text>{t("hub.delivery.teamHelp")}</Typography.Text>
      {team.error && <Alert type="error" message={team.error} />}
      {save.error && <Alert type="error" message={save.error} />}
      <Space wrap>
        <Button
          disabled={save.busy}
          onClick={() => {
            setEdits({});
            setReload(reload + 1);
          }}
        >
          {t("hub.delivery.refresh")}
        </Button>
        <Button
          type="primary"
          loading={save.busy}
          disabled={!team.data || !Object.keys(edits).length}
          onClick={() =>
            void save.run(async () => {
              const current = team.data;
              if (!current) return;
              team.setData(
                await hubApi.saveDeliveryTeam(
                  project,
                  current.revision,
                  current.members.map((member) => ({
                    user_id: member.user_id,
                    roles: edits[member.user_id] ?? member.roles,
                  })),
                ),
              );
              setEdits({});
            })
          }
        >
          {t("hub.delivery.saveTeam")}
        </Button>
      </Space>
      {!team.data && !team.error && <Spin />}
      {team.data?.members.length === 0 && (
        <Empty description={t("hub.delivery.noMembers")} />
      )}
      {team.data?.members.map((member) => (
        <Card key={member.user_id} size="small" title={member.username}>
          <Select
            mode="multiple"
            disabled={save.busy}
            style={stack}
            aria-label={t("hub.delivery.rolesFor", { name: member.username })}
            value={edits[member.user_id] ?? member.roles}
            onChange={(value) =>
              setEdits({ ...edits, [member.user_id]: value })
            }
            options={roles.map((role) => ({
              value: role,
              label: t(`hub.delivery.roles.${role}`),
            }))}
          />
        </Card>
      ))}
    </Space>
  );
}

function TeamAdministration() {
  const { t } = useTranslation();
  const load = useCallback(() => hubApi.adminEnterpriseProjects(), []);
  const projects = useData(load);
  const [project, setProject] = useState<string>();
  return (
    <Space direction="vertical" style={stack}>
      {projects.error && <Alert type="error" message={projects.error} />}
      <Select
        allowClear
        style={stack}
        aria-label={t("hub.delivery.teamProject")}
        placeholder={t("hub.delivery.teamProject")}
        value={project}
        onChange={setProject}
        loading={!projects.data && !projects.error}
        options={projects.data?.items
          .filter((item) => item.active && item.connection_matches)
          .map((item) => ({ value: item.id, label: item.name }))}
      />
      {project && <TeamEditor key={project} project={project} />}
    </Space>
  );
}

function CreateWork({
  project,
  kinds,
  onCancel,
  onCreated,
}: {
  project: string;
  kinds: DeliveryBoardPage["allowed_kinds"];
  onCancel: () => void;
  onCreated: (work: DeliveryDetail) => void;
}) {
  const { t } = useTranslation();
  const [form] = Form.useForm<Omit<DeliveryInput, "request_id">>();
  const kind = Form.useWatch("kind", form) ?? kinds[0];
  const attempt = useRef<{ key: string; body: string } | undefined>(undefined);
  const save = useSave();
  const required = { required: true, whitespace: true };
  return (
    <Modal
      open
      title={t("hub.delivery.create")}
      onCancel={onCancel}
      closable={!save.busy}
      maskClosable={false}
      keyboard={!save.busy}
      cancelButtonProps={{ disabled: save.busy }}
      confirmLoading={save.busy}
      okText={t("hub.delivery.create")}
      onOk={() => form.submit()}
    >
      {save.error && <Alert type="error" message={save.error} />}
      <Form
        form={form}
        layout="vertical"
        initialValues={{ kind: kinds[0] }}
        disabled={save.busy}
        onFinish={(fields) =>
          void save.run(async () => {
            const input = {
              ...fields,
              title: fields.title.trim(),
              brief: fields.brief.trim(),
            };
            const body = JSON.stringify(input);
            if (attempt.current?.body !== body) {
              const bytes = crypto.getRandomValues(new Uint8Array(16));
              const key = Array.from(bytes, (value) =>
                value.toString(16).padStart(2, "0"),
              ).join("");
              attempt.current = { body, key };
            }
            onCreated(
              await hubApi.createDeliveryWork(project, {
                ...input,
                request_id: attempt.current.key,
              }),
            );
          })
        }
      >
        <Form.Item
          label={t("hub.delivery.kind")}
          name="kind"
          rules={[{ required: true }]}
        >
          <Select
            options={kinds.map((value) => ({
              value,
              label: t(`hub.delivery.kinds.${value}`),
            }))}
          />
        </Form.Item>
        <Form.Item
          label={t("hub.delivery.workTitle")}
          name="title"
          rules={[required]}
        >
          <Input maxLength={120} />
        </Form.Item>
        <Form.Item
          label={t("hub.delivery.brief")}
          name="brief"
          rules={[required]}
        >
          <Input.TextArea rows={4} maxLength={4000} />
        </Form.Item>
        {kind === "delivery" && (
          <>
            <Form.Item
              label={t("hub.delivery.repository")}
              name="repository"
              preserve={false}
              rules={[
                required,
                { pattern: alias, message: t("hub.delivery.invalidAlias") },
              ]}
            >
              <Input maxLength={128} />
            </Form.Item>
            <Form.Item
              label={t("hub.delivery.productionTarget")}
              name="target"
              preserve={false}
              rules={[
                required,
                { pattern: alias, message: t("hub.delivery.invalidAlias") },
              ]}
            >
              <Input maxLength={128} />
            </Form.Item>
          </>
        )}
      </Form>
    </Modal>
  );
}

type StageEdit = { stage: DeliveryStage; action: DeliveryAction };

function stageActionLabel(
  action: DeliveryAction,
  stage: DeliveryStage,
  release: boolean,
) {
  if (action === "complete" && release) {
    if (stage.key === "baseline" || stage.key === "test_report")
      return "hub.delivery.actions.qaPass";
    if (stage.key === "release_approval")
      return "hub.delivery.actions.approveRelease";
  }
  return `hub.delivery.actions.${action}`;
}

function StageDialog({
  edit,
  work,
  project,
  access,
  onCancel,
  onSaved,
}: {
  edit: StageEdit;
  work: DeliveryDetail;
  project: string;
  access: DeliveryBoardPage;
  onCancel: () => void;
  onSaved: (work: DeliveryDetail) => void;
}) {
  const { t } = useTranslation();
  const [form] = Form.useForm<
    Omit<DeliveryEvidence, "release"> & { assignee_id?: string }
  >();
  const expectedRevision = useRef(work.revision).current;
  const save = useSave();
  const { stage, action } = edit;
  const allowUnassign = access.roles.includes("leader");
  const candidates = work.team.filter(
    (member) =>
      member.roles.includes(stage.role) &&
      (allowUnassign || member.user_id === access.user_id),
  );
  const source = work.stages.find((item) => item.key === "implementation")
    ?.result?.commit;
  const release = work.release;
  const fields = action === "complete" ? stage.evidence_fields : [];
  const approval = action === "complete" && stage.key === "release_approval";
  const label = t(stageActionLabel(action, stage, work.kind === "delivery"));
  const patterns = {
    reference: undefined,
    commit: /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/,
    sha256: /^[0-9a-f]{64}$/,
    target: alias,
  };
  const targetIsFixed = stage.key === "backup" || stage.key === "production";
  return (
    <Modal
      open
      title={`${label} · ${t(`hub.delivery.stages.${stage.key}`)}`}
      onCancel={onCancel}
      closable={!save.busy}
      maskClosable={false}
      keyboard={!save.busy}
      cancelButtonProps={{ disabled: save.busy }}
      confirmLoading={save.busy}
      okText={label}
      onOk={() => form.submit()}
    >
      {save.error && <Alert type="error" message={save.error} />}
      {approval && release && (
        <Space direction="vertical" style={stack}>
          <Alert
            type={release.executor_id ? "info" : "warning"}
            message={t("hub.delivery.approvalScope", {
              target: work.target,
              executor:
                work.team.find(
                  (member) => member.user_id === release.executor_id,
                )?.username ?? t("hub.delivery.unassigned"),
            })}
          />
          <Descriptions
            size="small"
            column={1}
            items={(
              [
                "commit",
                "sha256",
                "package_reference",
                "backup_reference",
                "test_report",
                "test_environment",
              ] as const
            ).flatMap((key) =>
              release[key]
                ? [
                    {
                      key,
                      label: t(`hub.delivery.evidence.${key}`),
                      children: (
                        <Typography.Text style={wrapped} copyable>
                          {release[key]}
                        </Typography.Text>
                      ),
                    },
                  ]
                : [],
            )}
          />
        </Space>
      )}
      {(action === "rework" || action === "reopen_approval") && (
        <Alert type="warning" message={t("hub.delivery.reworkHelp")} />
      )}
      <Form
        form={form}
        layout="vertical"
        disabled={save.busy}
        initialValues={{
          assignee_id:
            stage.assignee_id ?? (!allowUnassign ? access.user_id : undefined),
          commit:
            fields.includes("commit") && stage.key !== "implementation"
              ? source
              : undefined,
          sha256:
            fields.includes("sha256") && stage.key === "production"
              ? release?.sha256
              : undefined,
          target:
            fields.includes("target") && targetIsFixed
              ? work.target
              : undefined,
        }}
        onFinish={(values) =>
          void save.run(async () => {
            const result: Omit<DeliveryEvidence, "release"> | undefined =
              action === "assign" || action === "start"
                ? undefined
                : { summary: values.summary.trim() };
            if (result) {
              for (const field of fields) {
                const value = values[field]?.trim();
                if (value) result[field] = value;
              }
            }
            onSaved(
              await hubApi.advanceDeliveryStage(
                project,
                work.work_id,
                stage.key,
                {
                  revision: expectedRevision,
                  action,
                  assignee_id:
                    action === "assign"
                      ? values.assignee_id ?? null
                      : undefined,
                  result,
                },
              ),
            );
          })
        }
      >
        {action === "assign" ? (
          <Form.Item
            name="assignee_id"
            label={t("hub.delivery.assignee")}
            rules={[{ required: !allowUnassign }]}
          >
            <Select
              allowClear={allowUnassign}
              placeholder={t("hub.delivery.unassigned")}
              options={candidates.map((member) => ({
                label: member.username,
                value: member.user_id,
              }))}
            />
          </Form.Item>
        ) : action === "start" ? (
          <Typography.Paragraph>
            {t("hub.delivery.startHelp")}
          </Typography.Paragraph>
        ) : (
          <>
            <Form.Item
              name="summary"
              label={t("hub.delivery.summary")}
              rules={[{ required: true, whitespace: true }]}
            >
              <Input.TextArea maxLength={4000} rows={3} />
            </Form.Item>
            {fields.map((field) => (
              <Form.Item
                key={field}
                name={field}
                label={t(`hub.delivery.evidence.${field}`)}
                rules={[
                  { required: true, whitespace: true },
                  {
                    pattern: patterns[field],
                    message: t("hub.delivery.invalidEvidence"),
                  },
                ]}
              >
                <Input
                  maxLength={
                    field === "reference" ? 600 : field === "target" ? 128 : 64
                  }
                />
              </Form.Item>
            ))}
          </>
        )}
      </Form>
    </Modal>
  );
}

function StageCard({
  stage,
  members,
  release,
  onAction,
}: {
  stage: DeliveryStage;
  members: DeliveryMember[];
  release: boolean;
  onAction: (edit: StageEdit) => void;
}) {
  const { t } = useTranslation();
  const { result, state } = stage;
  const name = (id: string) =>
    members.find((member) => member.user_id === id)?.username ??
    t("hub.delivery.formerMember");
  const fields = ["reference", "commit", "sha256", "target"] as const;
  return (
    <Card
      size="small"
      title={t(`hub.delivery.stages.${stage.key}`)}
      extra={
        <Tag
          color={
            {
              waiting: "default",
              active: "processing",
              blocked: "error",
              done: "success",
            }[state]
          }
        >
          {t(`hub.delivery.states.${state}`)}
        </Tag>
      }
    >
      <Space direction="vertical" style={stack}>
        <Space wrap>
          <Tag>{t(`hub.delivery.roles.${stage.role}`)}</Tag>
          <Typography.Text>
            {stage.assignee_id
              ? name(stage.assignee_id)
              : t("hub.delivery.unassigned")}
          </Typography.Text>
          {stage.completed_by && stage.completed_by !== stage.assignee_id && (
            <Typography.Text>
              {t("hub.delivery.completedBy", {
                name: name(stage.completed_by),
              })}
            </Typography.Text>
          )}
        </Space>
        {!stage.ready && (
          <Typography.Text type="secondary">
            {t("hub.delivery.after", {
              stages: stage.requires
                .map((key) => t(`hub.delivery.stages.${key}`))
                .join(" / "),
            })}
          </Typography.Text>
        )}
        {result && (
          <>
            <Typography.Text style={wrapped}>{result.summary}</Typography.Text>
            <Descriptions
              size="small"
              column={1}
              items={fields.flatMap((key) => {
                const value =
                  result[key] ??
                  result.release?.[key as "commit" | "sha256" | "target"];
                return value
                  ? [
                      {
                        key,
                        label: t(`hub.delivery.evidence.${key}`),
                        children: (
                          <Typography.Text style={wrapped} copyable>
                            {value}
                          </Typography.Text>
                        ),
                      },
                    ]
                  : [];
              })}
            />
          </>
        )}
        <Space wrap>
          {stage.actions.map((action) => (
            <Button
              key={action}
              size="small"
              onClick={() => onAction({ stage, action })}
              type={
                action === "start" || action === "complete"
                  ? "primary"
                  : "default"
              }
            >
              {t(stageActionLabel(action, stage, release))}
            </Button>
          ))}
        </Space>
      </Space>
    </Card>
  );
}

function Activity({
  work,
  activity,
  project,
  onSaved,
}: {
  work: DeliveryDetail;
  activity: DeliveryEvents;
  project: string;
  onSaved: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [form] = Form.useForm<{ kind: DeliveryMessageKind; text: string }>();
  const [reply, setReply] = useState<DeliveryEvent>();
  const [older, setOlder] = useState<{
    revision: number;
    events: DeliveryEvent[];
    before: number | null;
  }>();
  const save = useSave();
  const history = useSave();
  const current = older?.revision === work.revision ? older : undefined;
  const entries = [...activity.items, ...(current?.events ?? [])];
  const cursor = current ? current.before : activity.next_before;
  return (
    <Card title={t("hub.delivery.activity")} size="small">
      <Space direction="vertical" style={stack}>
        {save.error && <Alert type="error" message={save.error} />}
        {history.error && <Alert type="error" message={history.error} />}
        {reply && (
          <Alert
            type="info"
            closable
            onClose={() => setReply(undefined)}
            message={t("hub.delivery.replyTo", {
              revision: reply.revision,
              name: reply.actor_name,
            })}
          />
        )}
        <Form
          form={form}
          layout="vertical"
          initialValues={{ kind: "discussion" }}
          disabled={save.busy}
          onFinish={(values) =>
            void save.run(async () => {
              await hubApi.sendDeliveryMessage(project, work.work_id, {
                kind: reply ? "reply" : values.kind,
                text: values.text.trim(),
                reply_to: reply?.revision,
              });
              form.resetFields();
              setReply(undefined);
              onSaved();
            })
          }
        >
          {!reply && (
            <Form.Item name="kind" label={t("hub.delivery.messageKind")}>
              <Select
                options={messages
                  .slice(0, 3)
                  .map((value) => ({
                    value,
                    label: t(`hub.delivery.events.${value}`),
                  }))}
              />
            </Form.Item>
          )}
          <Form.Item
            name="text"
            label={t("hub.delivery.message")}
            rules={[{ required: true, whitespace: true }]}
          >
            <Input.TextArea rows={3} maxLength={4000} />
          </Form.Item>
          <Button htmlType="submit" type="primary" loading={save.busy}>
            {t("hub.delivery.send")}
          </Button>
        </Form>
        {entries.map((event) => (
          <Card key={event.revision} size="small">
            <Space direction="vertical" style={stack}>
              <Space wrap>
                <Typography.Text strong>{event.actor_name}</Typography.Text>
                <Tag>
                  {t(`hub.delivery.events.${event.kind}`, {
                    defaultValue: event.kind,
                  })}
                </Tag>
                {event.stage_key && (
                  <Tag>{t(`hub.delivery.stages.${event.stage_key}`)}</Tag>
                )}
                <Typography.Text type="secondary">
                  #{event.revision} ·{" "}
                  {formatDate(event.created_at, i18n.language)}
                </Typography.Text>
              </Space>
              {event.reply_to != null && (
                <Typography.Text type="secondary">
                  {t("hub.delivery.replyReference", {
                    revision: event.reply_to,
                  })}
                </Typography.Text>
              )}
              {event.text && (
                <Typography.Text style={wrapped}>{event.text}</Typography.Text>
              )}
              {event.kind === "assign" && (
                <Typography.Text>
                  {event.detail.assignee_id
                    ? work.team.find(
                        (member) => member.user_id === event.detail.assignee_id,
                      )?.username ?? t("hub.delivery.formerMember")
                    : t("hub.delivery.unassigned")}
                </Typography.Text>
              )}
              {!!event.detail.reset?.length && (
                <Typography.Text>
                  {t("hub.delivery.resetStages", {
                    stages: event.detail.reset
                      .map((key) => t(`hub.delivery.stages.${key}`))
                      .join(" / "),
                  })}
                </Typography.Text>
              )}
              {(messages as readonly string[]).includes(event.kind) && (
                <Button
                  size="small"
                  disabled={save.busy}
                  onClick={() => setReply(event)}
                >
                  {t("hub.delivery.events.reply")}
                </Button>
              )}
            </Space>
          </Card>
        ))}
        {cursor != null && (
          <Button
            loading={history.busy}
            onClick={() =>
              void history.run(async () => {
                const next = await hubApi.deliveryEvents(
                  project,
                  work.work_id,
                  cursor,
                );
                setOlder({
                  revision: work.revision,
                  events: [...(current?.events ?? []), ...next.items],
                  before: next.next_before,
                });
              })
            }
          >
            {t("hub.delivery.older")}
          </Button>
        )}
      </Space>
    </Card>
  );
}

function WorkDetail({
  project,
  id,
  access,
  updated,
  reload,
  gitlabAssets,
}: {
  project: string;
  id: string;
  access: DeliveryBoardPage;
  updated: () => void;
  reload: number;
  gitlabAssets: string[];
}) {
  const { t } = useTranslation();
  const [version, setVersion] = useState(0);
  const load = useCallback(async () => {
    const [work, events] = await Promise.all([
      hubApi.deliveryDetail(project, id),
      hubApi.deliveryEvents(project, id),
    ]);
    return { work, events };
  }, [project, id, reload, version]);
  const detail = useData(load);
  const [edit, setEdit] = useState<StageEdit>();
  const data = detail.data;
  if (detail.error) return <Alert type="error" message={detail.error} />;
  if (!data) return <Spin />;
  const { work, events } = data;
  function refresh() {
    setVersion((value) => value + 1);
    updated();
  }
  const complete = work.stages.filter((stage) => stage.state === "done").length;
  return (
    <Card title={work.title} style={stack}>
      <Space direction="vertical" style={stack}>
        <Tag>{t(`hub.delivery.kinds.${work.kind}`)}</Tag>
        <Typography.Paragraph style={wrapped}>
          {work.brief}
        </Typography.Paragraph>
        {work.repository && (
          <Typography.Text>
            {t("hub.delivery.repository")} · {work.repository}
          </Typography.Text>
        )}
        {work.target && (
          <Typography.Text>
            {t("hub.delivery.productionTarget")} · {work.target}
          </Typography.Text>
        )}
        {work.repository && gitlabAssets.length > 0 && (
          <DeliveryRepositoryProgress
            key={reload}
            project={project}
            work={work.work_id}
            repository={work.repository}
            assets={gitlabAssets}
          />
        )}
        <Progress
          percent={Math.round((100 * complete) / work.stages.length)}
          format={() => `${complete} / ${work.stages.length}`}
        />
        {work.approval_needs_review && (
          <Alert
            type="warning"
            message={t("hub.delivery.approvalNeedsReview")}
          />
        )}
        {work.stages.map((stage) => (
          <StageCard
            key={stage.key}
            stage={stage}
            members={work.team}
            release={work.kind === "delivery"}
            onAction={setEdit}
          />
        ))}
        <Activity
          work={work}
          activity={events}
          project={project}
          onSaved={refresh}
        />
      </Space>
      {edit && (
        <StageDialog
          edit={edit}
          work={work}
          project={project}
          access={access}
          onCancel={() => setEdit(undefined)}
          onSaved={(next) => {
            detail.setData((current) =>
              current && current.work.revision <= next.revision
                ? { ...current, work: next }
                : current,
            );
            setEdit(undefined);
            refresh();
          }}
        />
      )}
    </Card>
  );
}

function ProjectBoard({
  project,
  gitlabAssets,
}: {
  project: string;
  gitlabAssets: string[];
}) {
  const { t, i18n } = useTranslation();
  const [reload, setReload] = useState(0);
  const [page, setPage] = useState(1);
  const [mine, setMine] = useState(false);
  const [listRevision, setListRevision] = useState(0);
  const [selected, setSelected] = useState<string>();
  const [creating, setCreating] = useState(false);
  const loadList = useCallback(
    () => hubApi.deliveryWork(project, page, mine),
    [project, page, mine, reload, listRevision],
  );
  const list = useData(loadList);
  const access = list.data;
  function updated() {
    setListRevision((value) => value + 1);
  }
  return (
    <Space direction="vertical" style={stack}>
      <Space wrap>
        <Button onClick={() => setReload(reload + 1)}>
          {t("hub.delivery.refresh")}
        </Button>
        {access && (
          <>
            {access.roles.map((role) => (
              <Tag key={role}>{t(`hub.delivery.roles.${role}`)}</Tag>
            ))}
            <Checkbox
              checked={mine}
              onChange={(event) => {
                setMine(event.target.checked);
                setPage(1);
              }}
            >
              {t("hub.delivery.mine")}
            </Checkbox>
            {!!access.allowed_kinds.length && (
              <Button type="primary" onClick={() => setCreating(true)}>
                {t("hub.delivery.create")}
              </Button>
            )}
          </>
        )}
      </Space>
      {list.error && (
        <Alert
          type={list.status === 403 ? "info" : "error"}
          message={
            list.status === 403 ? t("hub.delivery.needsRole") : list.error
          }
        />
      )}
      {!access && !list.error && <Spin />}
      {access && (
        <>
          <Card size="small" title={t("hub.delivery.workList")}>
            <Space direction="vertical" style={stack}>
              {access.items.length === 0 && (
                <Empty description={t("hub.delivery.empty")} />
              )}
              {access.items.map((item) => (
                <Space key={item.work_id} wrap>
                  <Button
                    type={item.work_id === selected ? "primary" : "link"}
                    onClick={() => setSelected(item.work_id)}
                  >
                    {item.title}
                  </Button>
                  <Tag>{t(`hub.delivery.kinds.${item.kind}`)}</Tag>
                  <Typography.Text>
                    {item.done_steps} / {item.total_steps}
                  </Typography.Text>
                  {item.blocked_steps > 0 && (
                    <Tag color="error">
                      {t("hub.delivery.blockedCount", {
                        count: item.blocked_steps,
                      })}
                    </Tag>
                  )}
                  <Typography.Text type="secondary">
                    {formatDate(item.updated_at, i18n.language)}
                  </Typography.Text>
                </Space>
              ))}
              <Space>
                <Button disabled={page <= 1} onClick={() => setPage(page - 1)}>
                  {t("hub.delivery.previous")}
                </Button>
                <Typography.Text>{page}</Typography.Text>
                <Button
                  disabled={!access.more}
                  onClick={() => setPage(page + 1)}
                >
                  {t("hub.delivery.next")}
                </Button>
              </Space>
            </Space>
          </Card>
          {selected && (
            <Drawer
              open
              title={t("hub.delivery.workDetails")}
              width="min(100%, 880px)"
              onClose={() => setSelected(undefined)}
              extra={
                <Button onClick={() => setReload((value) => value + 1)}>
                  {t("hub.delivery.refresh")}
                </Button>
              }
            >
              <WorkDetail
                key={selected}
                project={project}
                id={selected}
                access={access}
                updated={updated}
                reload={reload}
                gitlabAssets={gitlabAssets}
              />
            </Drawer>
          )}
          {creating && !!access.allowed_kinds.length && (
            <CreateWork
              project={project}
              kinds={access.allowed_kinds}
              onCancel={() => setCreating(false)}
              onCreated={(work) => {
                setCreating(false);
                setMine(false);
                setPage(1);
                setSelected(work.work_id);
                updated();
              }}
            />
          )}
        </>
      )}
    </Space>
  );
}

export default function DeliveryWorkbench({
  admin,
  gitlabEnabled,
}: {
  admin: boolean;
  gitlabEnabled?: boolean;
}) {
  const { t } = useTranslation();
  const load = useCallback(() => hubApi.enterpriseProjects(), []);
  const projects = useData(load);
  const [project, setProject] = useState<string>();
  const active = project ?? projects.data?.items[0]?.id;
  const gitlabAssets = gitlabEnabled
    ? projects.data?.items.find((item) => item.id === active)?.resources
        .gitlab ?? []
    : [];
  return (
    <Space direction="vertical" size="middle" style={stack}>
      {admin && (
        <Collapse
          items={[
            {
              key: "team",
              label: t("hub.delivery.configureTeam"),
              children: <TeamAdministration />,
            },
          ]}
        />
      )}
      <Alert type="info" message={t("hub.delivery.recordingHelp")} />
      {projects.error && <Alert type="error" message={projects.error} />}
      <Select
        style={stack}
        aria-label={t("hub.delivery.project")}
        placeholder={t("hub.delivery.project")}
        loading={!projects.data && !projects.error}
        value={active}
        onChange={setProject}
        options={projects.data?.items.map((item) => ({
          value: item.id,
          label: item.name,
        }))}
      />
      {projects.data?.items.length === 0 && (
        <Empty description={t("hub.delivery.noProjects")} />
      )}
      {active && (
        <ProjectBoard
          key={active}
          project={active}
          gitlabAssets={gitlabAssets}
        />
      )}
    </Space>
  );
}
