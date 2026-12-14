import { useEffect, useState, type ReactNode } from "react";
import {
  Alert,
  Button,
  Card,
  Collapse,
  Form,
  Input,
  List,
  Popconfirm,
  Select,
  Space,
  Switch,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import { agentsApi } from "../../api/modules/agents";
import {
  hubApi,
  type HubAdminProject,
  type HubEnterpriseProject,
  type HubProjectBinding,
  type HubProjectNote,
  type HubProjectReceipt,
  type HubProjectResources,
  type HubProjectSession,
  type HubProjectSkill,
  type HubProjectUpdate,
} from "../../api/modules/hub";
import ProjectHistory from "./ProjectHistory";
import ProjectSkillAdmin from "./ProjectSkillAdmin";

const services = ["knowledge", "jira", "gitlab", "oa"] as const;
const newProject: HubProjectUpdate = {
  name: "",
  resources: { knowledge: [], jira: [], gitlab: [], oa: [] },
  member_ids: [],
  active: true,
  revision: 0,
};
type QueryView = (
  session: HubProjectSession,
  binding: HubProjectBinding,
  refreshReceipts: () => void,
) => ReactNode;

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function useProjectAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

function ProjectAdministration({ updated }: { updated: () => void }) {
  const { t } = useTranslation();
  const [items, setItems] = useState<HubAdminProject[]>([]);
  const [selected, setSelected] = useState<string>();
  const [users, setUsers] = useState<{ label: string; value: string }[]>([]);
  const [reload, setReload] = useState(0);
  const [loadError, setLoadError] = useState("");
  const { busy, error, run } = useProjectAction();
  const current = items.find((item) => item.id === selected);

  useEffect(() => {
    let active = true;
    void hubApi.adminEnterpriseProjects().then(
      ({ items: found }) => {
        if (!active) return;
        setItems(found);
        setLoadError("");
      },
      (failure) => active && setLoadError(errorMessage(failure)),
    );
    void hubApi.listUsers({ page: 1, pageSize: 100 }).then(
      ({ items: members }) => {
        if (active) {
          setUsers(
            members
              .filter((member) => !member.disabled)
              .map((member) => ({
                label: member.username,
                value: member.user_id,
              })),
          );
        }
      },
      () => {},
    );
    return () => {
      active = false;
    };
  }, [reload]);

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {loadError && <Alert type="error" message={loadError} />}
      <Space wrap>
        <Select
          aria-label={t("hub.projects.editProject")}
          placeholder={t("hub.projects.newProject")}
          allowClear
          value={selected}
          onChange={setSelected}
          disabled={busy}
          style={{ minWidth: 240 }}
          options={items.map((item) => ({
            value: item.id,
            label: item.active
              ? item.name
              : `${item.name} (${t("hub.projects.archived")})`,
          }))}
        />
        <Button onClick={() => setReload((value) => value + 1)} disabled={busy}>
          {t("hub.projects.reload")}
        </Button>
      </Space>
      {current && !current.connection_matches && (
        <Alert type="warning" message={t("hub.projects.connectionsChanged")} />
      )}
      <Form<HubProjectUpdate>
        layout="vertical"
        key={current ? `${current.id}-${current.revision}` : "new"}
        initialValues={current ?? newProject}
        disabled={busy}
        onFinish={(values) => {
          void run(async () => {
            const saved = await hubApi.saveEnterpriseProject(current?.id, {
              name: values.name,
              active: values.active,
              revision: current?.revision ?? 0,
              member_ids: values.member_ids ?? [],
              resources: Object.fromEntries(
                services.map((key) => [key, values.resources?.[key] ?? []]),
              ) as HubProjectResources,
            });
            setItems((previous) => [
              ...previous.filter((item) => item.id !== saved.id),
              saved,
            ]);
            setSelected(saved.id);
            updated();
          });
        }}
      >
        <Form.Item
          name="name"
          label={t("hub.projects.name")}
          rules={[{ required: true, whitespace: true }]}
        >
          <Input maxLength={100} />
        </Form.Item>
        <Form.Item
          name="active"
          valuePropName="checked"
          label={t("hub.projects.active")}
        >
          <Switch />
        </Form.Item>
        <Form.Item name="member_ids" label={t("hub.projects.members")}>
          <Select
            mode="tags"
            optionFilterProp="label"
            tokenSeparators={[",", " "]}
            options={users}
          />
        </Form.Item>
        {services.map((service) => (
          <Form.Item
            key={service}
            name={["resources", service]}
            label={t(`hub.projects.${service}`)}
          >
            <Select mode="tags" tokenSeparators={[",", " ", "\n"]} />
          </Form.Item>
        ))}
        <Typography.Paragraph type="secondary">
          {t("hub.projects.policyEffect")}
        </Typography.Paragraph>
        <Button htmlType="submit" type="primary" loading={busy}>
          {t("hub.projects.savePolicy")}
        </Button>
      </Form>
      {error && <Alert type="error" message={error} />}
    </Space>
  );
}

function SessionWorkspace({
  project,
  session,
  renderQuery,
  historyDays,
}: {
  project: string;
  session: HubProjectSession;
  renderQuery: QueryView;
  historyDays?: number;
}) {
  const { t } = useTranslation();
  const binding = { projectId: project, sessionId: session.id };
  const [note, setNote] = useState<HubProjectNote>();
  const [draft, setDraft] = useState("");
  const [receipts, setReceipts] = useState<HubProjectReceipt[]>();
  const [revision, setRevision] = useState(0);
  const [receiptRevision, setReceiptRevision] = useState(0);
  const [noteError, setNoteError] = useState("");
  const [receiptError, setReceiptError] = useState("");
  const { busy, error, run } = useProjectAction();

  useEffect(() => {
    let active = true;
    const loadBinding = { projectId: project, sessionId: session.id };
    setNote(undefined);
    setDraft("");
    setNoteError("");
    void hubApi.enterpriseProjectNote(loadBinding).then(
      (value) => {
        if (!active) return;
        setNote(value);
        setDraft(value.text);
      },
      (failure) => active && setNoteError(errorMessage(failure)),
    );
    return () => {
      active = false;
    };
  }, [project, session.id, revision]);

  useEffect(() => {
    let active = true;
    setReceiptError("");
    void hubApi
      .enterpriseProjectReceipts({ projectId: project, sessionId: session.id })
      .then(
        ({ items }) => active && setReceipts(items),
        (failure) => {
          if (!active) return;
          setReceipts(undefined);
          setReceiptError(errorMessage(failure));
        },
      );
    return () => {
      active = false;
    };
  }, [project, session.id, receiptRevision]);

  const unavailable = !!noteError || !!receiptError;
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {session.skill && (
        <Typography.Text type="secondary">
          {t("hub.skills.bound", {
            name: session.skill.name,
            version: session.skill.version,
          })}
        </Typography.Text>
      )}
      {unavailable && (
        <Alert type="error" message={noteError || receiptError} />
      )}
      <Card size="small" title={t("hub.projects.note")}>
        <Typography.Paragraph type="secondary">
          {t("hub.projects.noteScope")}
        </Typography.Paragraph>
        <Input.TextArea
          aria-label={t("hub.projects.note")}
          value={unavailable ? "" : draft}
          maxLength={2000}
          rows={3}
          disabled={!note || unavailable || busy}
          onChange={(event) => setDraft(event.target.value)}
        />
        <Space wrap style={{ marginTop: 8 }}>
          <Button
            disabled={!note || draft === note.text || unavailable}
            loading={busy}
            onClick={() => {
              if (!note) return;
              void run(async () => {
                try {
                  const result = await hubApi.saveEnterpriseProjectNote(
                    binding,
                    {
                      text: draft,
                      revision: note.revision,
                    },
                  );
                  setNote(result);
                  setDraft(result.text);
                } catch (failure) {
                  setReceiptRevision((value) => value + 1);
                  throw failure;
                }
              });
            }}
          >
            {t("hub.projects.saveNote")}
          </Button>
          <Button
            disabled={busy}
            onClick={() => {
              setRevision((value) => value + 1);
              setReceiptRevision((value) => value + 1);
            }}
          >
            {t("hub.projects.reload")}
          </Button>
        </Space>
        {error && <Alert type="error" message={error} />}
      </Card>
      {note &&
        !unavailable &&
        renderQuery(session, binding, () =>
          setReceiptRevision((value) => value + 1),
        )}
      {note && !unavailable && historyDays !== undefined && (
        <ProjectHistory
          projectId={project}
          sessionId={session.id}
          revision={`${receiptRevision}:${note.revision}`}
          days={historyDays}
        />
      )}
      {!unavailable && (
        <Card size="small" title={t("hub.projects.receipts")}>
          <List
            size="small"
            loading={!receipts}
            dataSource={receipts ?? []}
            renderItem={(row) => (
              <List.Item>
                <Space wrap>
                  <Typography.Text copyable={{ text: row.query_id }}>
                    {row.query_id}
                  </Typography.Text>
                  <Typography.Text type="secondary">
                    {row.status} · {row.duration_ms} ms
                  </Typography.Text>
                  <time dateTime={row.created_at}>
                    {new Date(row.created_at).toLocaleString()}
                  </time>
                </Space>
              </List.Item>
            )}
          />
        </Card>
      )}
    </Space>
  );
}

function ProjectSessions({
  project,
  renderQuery,
  historyDays,
  skillsEnabled,
}: {
  project: HubEnterpriseProject;
  renderQuery: QueryView;
  historyDays?: number;
  skillsEnabled: boolean;
}) {
  const { t } = useTranslation();
  const [sessions, setSessions] = useState<HubProjectSession[]>();
  const [selected, setSelected] = useState<string>();
  const [title, setTitle] = useState("");
  const [agent, setAgent] = useState<string>();
  const [agents, setAgents] = useState<{ value: string; label: string }[]>();
  const [choices, setChoices] = useState<HubProjectSkill[]>([]);
  const [skill, setSkill] = useState<string>();
  const [loadError, setLoadError] = useState("");
  const { busy, error, run } = useProjectAction();
  const session = sessions?.find((item) => item.id === selected);
  const chosenSkill = skillsEnabled
    ? choices.find((item) => item.id === skill)
    : undefined;

  useEffect(() => {
    let active = true;
    const failed = (failure: unknown) =>
      active && setLoadError(errorMessage(failure));
    void hubApi.enterpriseProjectSessions(project.id).then(({ items }) => {
      if (!active) return;
      setSessions(items);
      setSelected(items[0]?.id);
    }, failed);
    void agentsApi.listAgents().then(({ agents: available }) => {
      if (!active) return;
      const options = available
        .filter(
          (item) =>
            item.enabled && item.backend === "qwenpaw" && !item.managed_by_app,
        )
        .map((item) => ({ value: item.id, label: item.name || item.id }));
      setAgents(options);
      setAgent(options[0]?.value);
    }, failed);
    if (skillsEnabled) {
      void hubApi.enterpriseProjectSkills(project.id).then(({ items }) => {
        if (active) setChoices(items);
      }, failed);
    }
    return () => {
      active = false;
    };
  }, [project.id, skillsEnabled]);

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {loadError && <Alert type="error" message={loadError} />}
      {error && <Alert type="error" message={error} />}
      <Space wrap>
        <Select
          aria-label={t("hub.projects.session")}
          loading={!sessions && !loadError}
          placeholder={t("hub.projects.session")}
          options={sessions?.map((item) => ({
            label: item.title,
            value: item.id,
          }))}
          value={selected}
          onChange={setSelected}
          style={{ minWidth: 200 }}
          disabled={busy}
        />
        {session && (
          <Popconfirm
            title={t("hub.projects.confirmDelete")}
            onConfirm={() =>
              run(async () => {
                await hubApi.deleteEnterpriseProjectSession({
                  projectId: project.id,
                  sessionId: session.id,
                });
                setSessions(
                  (previous) =>
                    previous?.filter((item) => item.id !== session.id),
                );
                setSelected(undefined);
              })
            }
          >
            <Button danger disabled={busy}>
              {t("hub.projects.deleteSession")}
            </Button>
          </Popconfirm>
        )}
      </Space>
      <Form
        layout="vertical"
        onFinish={() => {
          if (!agent || !title.trim() || busy) return;
          void run(async () => {
            const created = await hubApi.createEnterpriseProjectSession(
              project.id,
              {
                title: title.trim(),
                agent_id: agent,
                ...(chosenSkill
                  ? {
                      skill: {
                        id: chosenSkill.id,
                        version: chosenSkill.version,
                      },
                    }
                  : {}),
              },
            );
            setSessions((previous) => [created, ...(previous ?? [])]);
            setSelected(created.id);
            setTitle("");
            setSkill(undefined);
          });
        }}
      >
        <Space wrap align="start">
          <Form.Item
            label={t("hub.projects.sessionTitle")}
            htmlFor="project-session-title"
          >
            <Input
              id="project-session-title"
              value={title}
              maxLength={100}
              onChange={(event) => setTitle(event.target.value)}
              disabled={busy}
            />
          </Form.Item>
          <Form.Item
            label={t("hub.enterprise.queryAgent")}
            htmlFor="project-session-agent"
          >
            <Select
              id="project-session-agent"
              value={agent}
              options={agents}
              onChange={setAgent}
              disabled={busy}
              style={{ minWidth: 200 }}
            />
          </Form.Item>
          {skillsEnabled && choices.length > 0 && (
            <Form.Item
              label={t("hub.skills.chooseForSession")}
              htmlFor="project-session-skill"
            >
              <Select
                id="project-session-skill"
                allowClear
                placeholder={t("hub.skills.noSkill")}
                value={skill}
                onChange={setSkill}
                disabled={busy}
                style={{ minWidth: 220 }}
                options={choices.map((item) => ({
                  value: item.id,
                  label: `${item.name} · v${item.version}`,
                }))}
              />
            </Form.Item>
          )}
        </Space>
        {chosenSkill && (
          <Typography.Paragraph type="secondary">
            {chosenSkill.description} ·{" "}
            {chosenSkill.operations
              .map((item) => t(`hub.skills.ops.${item}`))
              .join(" · ")}
          </Typography.Paragraph>
        )}
        <Button
          htmlType="submit"
          disabled={!agent || !title.trim() || !sessions}
          loading={busy}
        >
          {t("hub.projects.createSession")}
        </Button>
      </Form>
      {session && (
        <SessionWorkspace
          key={session.id}
          project={project.id}
          session={session}
          renderQuery={renderQuery}
          historyDays={historyDays}
        />
      )}
    </Space>
  );
}

export default function EnterpriseProjects({
  admin,
  renderQuery,
  historyDays,
  skillsEnabled = false,
}: {
  admin: boolean;
  renderQuery: QueryView;
  historyDays?: number;
  skillsEnabled?: boolean;
}) {
  const { t } = useTranslation();
  const [projects, setProjects] = useState<HubEnterpriseProject[]>();
  const [selected, setSelected] = useState<string>();
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const project = projects?.find((item) => item.id === selected);
  const reload = () => setRevision((value) => value + 1);

  useEffect(() => {
    let active = true;
    setError("");
    void hubApi.enterpriseProjects().then(
      ({ items }) => {
        if (!active) return;
        setProjects(items);
        setSelected((current) =>
          items.some((item) => item.id === current) ? current : items[0]?.id,
        );
      },
      (failure) => {
        if (!active) return;
        setProjects(undefined);
        setSelected(undefined);
        setError(errorMessage(failure));
      },
    );
    return () => {
      active = false;
    };
  }, [revision]);

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {admin && (
        <Collapse
          items={[
            {
              key: "admin",
              label: t("hub.projects.manage"),
              children: <ProjectAdministration updated={reload} />,
            },
            ...(skillsEnabled
              ? [
                  {
                    key: "skills",
                    label: t("hub.skills.manage"),
                    children: <ProjectSkillAdmin onAccessChange={reload} />,
                  },
                ]
              : []),
          ]}
        />
      )}
      {error && <Alert type="error" message={error} />}
      <Space wrap>
        <Select
          aria-label={t("hub.projects.title")}
          placeholder={t("hub.projects.title")}
          value={selected}
          options={projects?.map((item) => ({
            label: item.name,
            value: item.id,
          }))}
          loading={!projects && !error}
          onChange={setSelected}
          style={{ minWidth: 220 }}
        />
        <Button onClick={reload}>{t("hub.projects.reload")}</Button>
      </Space>
      {projects?.length === 0 && (
        <Alert type="info" message={t("hub.projects.empty")} />
      )}
      {project && (
        <ProjectSessions
          key={`${project.id}-${revision}`}
          project={project}
          renderQuery={renderQuery}
          historyDays={historyDays}
          skillsEnabled={skillsEnabled}
        />
      )}
    </Space>
  );
}
