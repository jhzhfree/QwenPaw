import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Drawer,
  Form,
  Input,
  InputNumber,
  List,
  Popconfirm,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  projectSkillOperations,
  type HubAdminProject,
  type HubSkillCatalogItem,
  type HubSkillDefinition,
  type HubSkillDetail,
  type HubSkillGrant,
} from "../../api/modules/hub";

type SkillInspection = Awaited<
  ReturnType<typeof hubApi.inspectProjectSkillVersion>
>;

export default function ProjectSkillAdmin({
  onAccessChange,
}: {
  onAccessChange: () => void;
}) {
  const { t } = useTranslation();
  const [items, setItems] = useState<
    Pick<HubSkillCatalogItem, "id" | "name">[]
  >([]);
  const [projects, setProjects] = useState<HubAdminProject[]>([]);
  const [selected, setSelected] = useState<string>();
  const [detail, setDetail] = useState<HubSkillDetail>();
  const [inspection, setInspection] = useState<SkillInspection>();
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const current = detail?.id === selected ? detail : undefined;
  const editingAvailable = !selected || !!current;

  useEffect(() => {
    let active = true;
    const failed = (failure: Error) => active && setError(failure.message);
    void hubApi
      .adminProjectSkills()
      .then(({ items: data }) => active && setItems(data), failed);
    void hubApi
      .adminEnterpriseProjects()
      .then(({ items: data }) => active && setProjects(data), failed);
    return () => {
      active = false;
    };
  }, [reload]);

  useEffect(() => {
    let active = true;
    if (selected) {
      void hubApi.adminProjectSkill(selected).then(
        (value) =>
          active &&
          setDetail((previous) =>
            previous?.id === value.id && previous.revision > value.revision
              ? previous
              : value,
          ),
        (failure: Error) => active && setError(failure.message),
      );
    }
    return () => {
      active = false;
    };
  }, [selected, reload]);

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

  function apply(value: HubSkillDetail) {
    setDetail(value);
    setSelected(value.id);
    setDirty(false);
    setItems((previous) =>
      [
        ...previous.filter((item) => item.id !== value.id),
        { id: value.id, name: value.draft.name },
      ].sort((a, b) => a.name.localeCompare(b.name)),
    );
  }

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {error && <Alert type="error" message={error} />}
      <Space wrap>
        <Select
          aria-label={t("hub.skills.select")}
          placeholder={t("hub.skills.create")}
          value={selected}
          allowClear
          disabled={busy}
          style={{ minWidth: 250 }}
          options={items.map((item) => ({ value: item.id, label: item.name }))}
          onChange={(id) => {
            setSelected(id);
            setInspection(undefined);
            setDirty(false);
            setError("");
          }}
        />
        <Button
          disabled={busy || dirty}
          onClick={() => setReload((value) => value + 1)}
        >
          {t("hub.skills.reload")}
        </Button>
      </Space>
      {editingAvailable && (
        <Form<HubSkillDefinition>
          layout="vertical"
          key={current ? `${current.id}:${current.revision}` : "new"}
          initialValues={current?.draft ?? { operations: [] }}
          disabled={busy}
          onValuesChange={() => setDirty(true)}
          onFinish={(definition) =>
            void run(async () => {
              apply(
                await hubApi.saveProjectSkill(
                  current?.id,
                  current?.revision ?? 0,
                  definition,
                ),
              );
            })
          }
        >
          <Form.Item
            label={t("hub.skills.name")}
            name="name"
            rules={[{ required: true, whitespace: true }]}
          >
            <Input maxLength={100} />
          </Form.Item>
          <Form.Item
            label={t("hub.skills.description")}
            name="description"
            rules={[{ required: true, whitespace: true }]}
          >
            <Input.TextArea rows={2} maxLength={400} />
          </Form.Item>
          <Form.Item
            label={t("hub.skills.instructions")}
            name="instructions"
            rules={[{ required: true, whitespace: true }]}
          >
            <Input.TextArea rows={4} maxLength={3000} />
          </Form.Item>
          <Form.Item
            label={t("hub.skills.allowedTools")}
            name="operations"
            rules={[{ type: "array", required: true, min: 1 }]}
          >
            <Checkbox.Group
              options={projectSkillOperations.map((operation) => ({
                value: operation,
                label: t(`hub.skills.ops.${operation}`),
              }))}
            />
          </Form.Item>
          <Space wrap>
            <Button htmlType="submit" loading={busy}>
              {t("hub.skills.saveDraft")}
            </Button>
            {current && (
              <Button
                type="primary"
                disabled={dirty || busy}
                onClick={() =>
                  void run(async () => {
                    apply(
                      await hubApi.publishProjectSkill(
                        current.id,
                        current.revision,
                      ),
                    );
                    onAccessChange();
                  })
                }
              >
                {t("hub.skills.publish")}
              </Button>
            )}
          </Space>
        </Form>
      )}
      {current && (
        <>
          <Card size="small" title={t("hub.skills.versions")}>
            <List
              size="small"
              dataSource={current.versions.items}
              rowKey="version"
              locale={{ emptyText: t("hub.skills.unpublished") }}
              renderItem={(entry) => (
                <List.Item>
                  <Space wrap>
                    <Typography.Text>
                      {entry.name} · v{entry.version}
                    </Typography.Text>
                    <time dateTime={entry.published_at}>
                      {new Date(entry.published_at).toLocaleString()}
                    </time>
                    {entry.withdrawn_at && (
                      <Tag>{t("hub.skills.withdrawn")}</Tag>
                    )}
                    <Button
                      size="small"
                      disabled={busy}
                      onClick={() =>
                        void run(async () => {
                          setInspection(
                            await hubApi.inspectProjectSkillVersion(
                              current.id,
                              entry.version,
                            ),
                          );
                        })
                      }
                    >
                      {t("hub.skills.viewVersion")}
                    </Button>
                    <Button
                      size="small"
                      disabled={busy || dirty}
                      onClick={() =>
                        void run(async () => {
                          apply(
                            await hubApi.changeProjectSkillVersion(
                              current.id,
                              entry.version,
                              "copy-to-draft",
                              current.revision,
                            ),
                          );
                        })
                      }
                    >
                      {t("hub.skills.copyVersion")}
                    </Button>
                    {!entry.withdrawn_at && (
                      <Popconfirm
                        title={t("hub.skills.confirmWithdraw")}
                        onConfirm={() =>
                          run(async () => {
                            apply(
                              await hubApi.changeProjectSkillVersion(
                                current.id,
                                entry.version,
                                "withdraw",
                                current.revision,
                              ),
                            );
                            onAccessChange();
                          })
                        }
                      >
                        <Button size="small" danger disabled={busy || dirty}>
                          {t("hub.skills.withdraw")}
                        </Button>
                      </Popconfirm>
                    )}
                  </Space>
                </List.Item>
              )}
            />
            {current.versions.next_before !== null && (
              <Button
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    const before = current.versions.next_before;
                    if (before === null) return;
                    const next = await hubApi.projectSkillVersions(
                      current.id,
                      before,
                    );
                    setDetail({
                      ...current,
                      versions: {
                        items: [...current.versions.items, ...next.items],
                        next_before: next.next_before,
                      },
                    });
                  })
                }
              >
                {t("hub.skills.loadOlder")}
              </Button>
            )}
          </Card>
          <Card size="small" title={t("hub.skills.projectGrants")}>
            <Form<{
              project: string;
              mode: "latest" | "fixed";
              version?: number;
            }>
              layout="vertical"
              key={current.id}
              disabled={busy || dirty}
              initialValues={{ mode: "latest" }}
              onFinish={({ project, mode, version }) =>
                void run(async () => {
                  let grant: HubSkillGrant = { mode: "latest" };
                  if (mode === "fixed") {
                    if (version == null) return;
                    grant = { mode, version };
                  }
                  apply(
                    await hubApi.grantProjectSkill(
                      current.id,
                      project,
                      current.revision,
                      grant,
                    ),
                  );
                  onAccessChange();
                })
              }
            >
              <Space wrap align="start">
                <Form.Item
                  name="project"
                  label={t("hub.projects.title")}
                  rules={[{ required: true }]}
                >
                  <Select
                    style={{ minWidth: 180 }}
                    options={projects
                      .filter((item) => item.active && item.connection_matches)
                      .map((item) => ({ value: item.id, label: item.name }))}
                  />
                </Form.Item>
                <Form.Item name="mode" label={t("hub.skills.versionPolicy")}>
                  <Select
                    style={{ minWidth: 160 }}
                    options={[
                      { value: "latest", label: t("hub.skills.latest") },
                      { value: "fixed", label: t("hub.skills.fixed") },
                    ]}
                  />
                </Form.Item>
                <Form.Item noStyle shouldUpdate>
                  {({ getFieldValue }) =>
                    getFieldValue("mode") === "fixed" && (
                      <Form.Item
                        name="version"
                        label={t("hub.skills.versionNumber")}
                        rules={[
                          {
                            required: true,
                            type: "integer",
                            min: 1,
                            max: 2147483647,
                          },
                        ]}
                      >
                        <InputNumber min={1} max={2147483647} precision={0} />
                      </Form.Item>
                    )
                  }
                </Form.Item>
              </Space>
              <Button
                htmlType="submit"
                disabled={busy || dirty || !current.versions.items.length}
              >
                {t("hub.skills.saveGrant")}
              </Button>
            </Form>
            <List
              size="small"
              rowKey="project_id"
              dataSource={current.grants}
              renderItem={(grant) => (
                <List.Item>
                  <Space wrap>
                    <Typography.Text>
                      {grant.project_name} ·{" "}
                      {grant.version === null
                        ? t("hub.skills.latest")
                        : `v${grant.version}`}
                    </Typography.Text>
                    <Popconfirm
                      title={t("hub.skills.confirmRemoveGrant")}
                      onConfirm={() =>
                        run(async () => {
                          apply(
                            await hubApi.grantProjectSkill(
                              current.id,
                              grant.project_id,
                              current.revision,
                              { mode: "disabled" },
                            ),
                          );
                          onAccessChange();
                        })
                      }
                    >
                      <Button size="small" danger disabled={busy || dirty}>
                        {t("hub.skills.removeGrant")}
                      </Button>
                    </Popconfirm>
                  </Space>
                </List.Item>
              )}
            />
          </Card>
        </>
      )}
      <Drawer
        title={inspection?.definition.name}
        open={!!inspection}
        onClose={() => setInspection(undefined)}
      >
        {inspection && (
          <Descriptions
            column={1}
            items={[
              {
                key: "version",
                label: t("hub.skills.versionNumber"),
                children: inspection.version,
              },
              {
                key: "description",
                label: t("hub.skills.description"),
                children: inspection.definition.description,
              },
              {
                key: "instructions",
                label: t("hub.skills.instructions"),
                children: (
                  <Typography.Paragraph style={{ whiteSpace: "pre-wrap" }}>
                    {inspection.definition.instructions}
                  </Typography.Paragraph>
                ),
              },
              {
                key: "operations",
                label: t("hub.skills.allowedTools"),
                children: inspection.definition.operations
                  .map((operation) => t(`hub.skills.ops.${operation}`))
                  .join(" · "),
              },
            ]}
          />
        )}
      </Drawer>
    </Space>
  );
}
