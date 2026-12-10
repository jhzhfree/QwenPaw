import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import {
  Alert,
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Select,
  Skeleton,
  Space,
  Tabs,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import { hubApi } from "../../api/modules/hub";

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
  const [bases, setBases] = useState<
    Awaited<ReturnType<typeof hubApi.enterpriseKnowledgeBases>>
  >([]);
  const [result, setResult] =
    useState<Awaited<ReturnType<typeof hubApi.enterpriseKnowledgeSearch>>>();
  const [query, setQuery] = useState("");
  const [base, setBase] = useState<string>();
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Button
        onClick={() =>
          void run(async () =>
            setBases(await hubApi.enterpriseKnowledgeBases()),
          )
        }
        disabled={busy}
      >
        {t("hub.enterprise.loadBases")}
      </Button>
      <Form
        layout="vertical"
        onFinish={() =>
          void run(async () => {
            setResult(undefined);
            setResult(await hubApi.enterpriseKnowledgeSearch(query, base));
          })
        }
      >
        <Form.Item label={t("hub.enterprise.base")} htmlFor="enterprise-base">
          <Select
            id="enterprise-base"
            allowClear
            placeholder={t("hub.enterprise.autoBase")}
            value={base}
            onChange={setBase}
            options={bases.map((item) => ({
              value: item.id,
              label: item.name,
              title: item.description,
            }))}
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
            onChange={(event) => setQuery(event.target.value)}
            maxLength={2048}
            rows={3}
          />
        </Form.Item>
        <Button
          type="primary"
          htmlType="submit"
          loading={busy}
          disabled={!query.trim()}
        >
          {t("hub.enterprise.search")}
        </Button>
      </Form>
      {error && <Alert type="error" message={error} />}
      {result && result.results.length === 0 && (
        <Alert type="info" message={t("hub.enterprise.noResults")} />
      )}
      {!!result?.unavailable.length && (
        <Alert
          type="warning"
          message={t("hub.enterprise.partial", {
            bases: result.unavailable.join(", "),
          })}
        />
      )}
      {result?.results.map((item) => (
        <Card key={item.base.id} title={item.base.name} size="small">
          {item.chunks.length === 0 && (
            <Typography.Text>{t("hub.enterprise.noResults")}</Typography.Text>
          )}
          {item.chunks.map((chunk, index) => (
            <Result key={index} data={chunk} />
          ))}
        </Card>
      ))}
    </Space>
  );
}

function Jira() {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [projects, setProjects] = useState<
    Awaited<ReturnType<typeof hubApi.enterpriseJiraProjects>>
  >([]);
  const [loaded, setLoaded] = useState(false);
  const [project, setProject] = useState("");
  const [issue, setIssue] = useState("");
  const [result, setResult] = useState<Record<string, unknown>>();
  const selected = projects.find((entry) => entry.key === project);
  const allowed = !loaded || (issue ? selected?.query : selected?.recent);
  function submit(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      setResult(undefined);
      setResult(
        await hubApi.enterpriseJiraQuery(project, issue.trim().toUpperCase()),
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
            setResult(undefined);
          })
        }
      >
        {t("hub.enterprise.loadProjects")}
      </Button>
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
                onChange={(value) => {
                  setProject(value);
                  setIssue("");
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
                onChange={(event) =>
                  setProject(event.target.value.trim().toUpperCase())
                }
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
              onChange={(event) => setIssue(event.target.value)}
              maxLength={51}
            />
          </Form.Item>
          <Button
            type="primary"
            htmlType="submit"
            disabled={!project || !allowed}
            loading={busy}
          >
            {t(issue ? "hub.enterprise.search" : "hub.enterprise.recent")}
          </Button>
        </Form>
      </form>
      {error && <Alert type="error" message={error} />}
      <Result data={result} />
    </Space>
  );
}

type DecisionValues = {
  expected_version: number;
  action: "COMPLETE" | "RETURN";
  comment: string;
  request_key?: string;
};

function WorkOrders() {
  const { t } = useTranslation();
  const { busy, error, run } = useAction();
  const [form] = Form.useForm<DecisionValues>();
  const key = Form.useWatch("request_key", form);
  const [orderId, setOrderId] = useState("");
  const [result, setResult] = useState<Record<string, unknown>>();
  const [submission, setSubmission] = useState<Record<string, unknown>>();
  const [status, setStatus] = useState<Record<string, unknown>>();

  function submit(values: DecisionValues) {
    void run(async () => {
      const requestKey = values.request_key?.trim() || crypto.randomUUID();
      form.setFieldValue("request_key", requestKey);
      setStatus(undefined);
      setSubmission(undefined);
      setSubmission(
        await hubApi.enterpriseDecision(orderId.trim(), {
          ...values,
          request_key: requestKey,
        }),
      );
    });
  }
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Form
        layout="vertical"
        onFinish={() =>
          void run(async () => {
            setResult(undefined);
            const order = await hubApi.enterpriseWorkOrder(orderId.trim());
            setResult(order);
            if (typeof order.version === "number" && !key)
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
            onChange={(event) => {
              setOrderId(event.target.value);
              setResult(undefined);
            }}
            maxLength={64}
          />
        </Form.Item>
        <Button htmlType="submit" loading={busy} disabled={!orderId.trim()}>
          {t("hub.enterprise.search")}
        </Button>
      </Form>
      <Result data={result} />
      <Typography.Text type="secondary">
        {t("hub.enterprise.approvalHelp")}
      </Typography.Text>
      <Form
        form={form}
        layout="vertical"
        onFinish={submit}
        initialValues={{ action: "COMPLETE" }}
      >
        <Form.Item
          name="action"
          label={t("hub.enterprise.action")}
          rules={[{ required: true }]}
        >
          <Select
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
          <InputNumber min={1} max={999999999} precision={0} />
        </Form.Item>
        <Form.Item
          name="comment"
          label={t("hub.enterprise.comment")}
          rules={[{ required: true, whitespace: true }]}
        >
          <Input.TextArea maxLength={256} rows={2} />
        </Form.Item>
        <Form.Item name="request_key" label={t("hub.enterprise.requestKey")}>
          <Input maxLength={36} spellCheck={false} />
        </Form.Item>
        <Space wrap>
          <Button
            type="primary"
            htmlType="submit"
            aria-label={t("hub.enterprise.submit")}
            disabled={!orderId.trim() || busy}
            loading={busy}
          >
            {t("hub.enterprise.submit")}
          </Button>
          <Button
            disabled={!key || busy}
            onClick={() =>
              void run(async () => {
                setStatus(undefined);
                setStatus(await hubApi.enterpriseDecisionStatus(key!.trim()));
              })
            }
          >
            {t("hub.enterprise.checkStatus")}
          </Button>
        </Space>
      </Form>
      {error && <Alert type="error" message={error} />}
      {submission?.code === "WRITE_APPROVAL_REQUIRED" && (
        <Alert type="info" message={t("hub.enterprise.awaiting")} />
      )}
      <Result data={submission} />
      <Result data={status} />
    </Space>
  );
}

export default function EnterprisePanel({ revision }: { revision: number }) {
  const { t } = useTranslation();
  const [settings, setSettings] =
    useState<Awaited<ReturnType<typeof hubApi.enterpriseSettings>>>();
  const [error, setError] = useState("");
  useEffect(() => {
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
  }, [revision]);

  if (error) return <Alert type="error" message={error} />;
  if (!settings) return <Skeleton active />;
  const panels: { key: "knowledge" | "jira" | "oa"; children: ReactNode }[] = [
    { key: "knowledge", children: <Knowledge /> },
    { key: "jira", children: <Jira /> },
    { key: "oa", children: <WorkOrders /> },
  ];
  return (
    <section>
      <Typography.Title level={3}>{t("hub.enterprise.title")}</Typography.Title>
      <Typography.Text type="secondary">
        {t("hub.enterprise.clientId")}
      </Typography.Text>
      <Typography.Paragraph copyable>{settings.client_id}</Typography.Paragraph>
      <Tabs
        items={panels
          .filter(({ key }) => settings[key])
          .map((panel) => ({
            ...panel,
            label: t(`hub.enterprise.${panel.key}`),
          }))}
      />
    </section>
  );
}
