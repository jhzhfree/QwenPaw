import { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Divider,
  Empty,
  Form,
  Input,
  InputNumber,
  List,
  Modal,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type DeliveryRole,
  type DeliveryTestMode,
  type DeliveryTestRun,
  type DeliveryTestRunInput,
} from "../../api/modules/hub";

const key = "hub.deliveryTestRuns";

export function TestRunReceipt({ run }: { run: DeliveryTestRun }) {
  const { t } = useTranslation();
  const evidence = run.evidence;
  const archive = run.legacy_archive;
  const color =
    run.state === "succeeded"
      ? "green"
      : run.state === "failed" || run.state === "blocked"
      ? "red"
      : "blue";
  const approval = evidence.approval_state;
  return (
    <Space direction="vertical" size={3} style={{ maxWidth: "100%" }}>
      <Space wrap size={[4, 4]}>
        <Typography.Text strong>
          {t(`${key}.modes.${run.mode}`)}
        </Typography.Text>
        <Tag color={color}>{t(`${key}.states.${run.state}`)}</Tag>
        {run.observe_only && <Tag>{t(`${key}.observationOnly`)}</Tag>}
        {archive && <Tag>{t("hub.legacyArchive.sealed")}</Tag>}
        {(archive?.outcome ?? evidence.manual_outcome) && (
          <Tag color="blue">
            {t(`hub.legacyArchive.outcomes.${archive?.outcome ?? evidence.manual_outcome}`)}
          </Tag>
        )}
        {approval && run.state === "approval" && (
          <Tag>
            {t(`${key}.approvals.${approval}`, { defaultValue: approval })}
          </Tag>
        )}
      </Space>
      <Typography.Text type="secondary" copyable={{ text: run.run_id }}>
        {t(`${key}.runId`)} · {run.run_id}
      </Typography.Text>
      {archive?.approval_id && archive.approval_id !== run.approval_id && (
        <Typography.Text type="secondary" copyable={{ text: archive.approval_id }}>
          {t(`${key}.priorApproval`)} · {archive.approval_id}
        </Typography.Text>
      )}
      {archive?.receipt && !evidence.branch && (
        <>
          <Typography.Text copyable>{archive.receipt.branch}</Typography.Text>
          <Typography.Text copyable>{archive.receipt.commit}</Typography.Text>
          {archive.receipt.pipeline_id && (
            <Typography.Text>{t(`${key}.pipeline`)} #{archive.receipt.pipeline_id}</Typography.Text>
          )}
        </>
      )}
      {run.file_path && (
        <Typography.Text code>
          {run.file_path}:{run.first_line}
        </Typography.Text>
      )}
      {evidence.branch && (
        <Typography.Text copyable>{evidence.branch}</Typography.Text>
      )}
      {evidence.commit && (
        <Typography.Text copyable>{evidence.commit}</Typography.Text>
      )}
      {run.approval_id && (
        <Typography.Text type="secondary" copyable={{ text: run.approval_id }}>
          {t(`${key}.${run.approval_gateway === "eac" ? "eacApproval" : "approval"}`)} · {run.approval_id}
        </Typography.Text>
      )}
      {run.prior_approval_id && (
        <Typography.Text type="secondary" copyable={{ text: run.prior_approval_id }}>
          {t(`${key}.priorApproval`)} · {run.prior_approval_id}
        </Typography.Text>
      )}
      {evidence.pipeline_id && (
        <Space wrap size={[6, 4]}>
          <Typography.Text>
            {t(`${key}.pipeline`)} #{evidence.pipeline_id}
          </Typography.Text>
          {evidence.environment && <Tag>{evidence.environment}</Tag>}
          {evidence.monitor_gateway && (
            <Tag>{t(`${key}.monitorGateway.${evidence.monitor_gateway}`)}</Tag>
          )}
        </Space>
      )}
      {(evidence.unit_state || evidence.deploy_state) && (
        <Space wrap size={[4, 4]}>
          {(
            [
              ["unit", evidence.unit_state],
              ["deploy", evidence.deploy_state],
            ] as const
          ).map(
            ([job, status]) =>
              status && (
                <Tag key={job}>
                  {t(`${key}.${job}`)} ·{" "}
                  {t(`${key}.jobs.${status}`, { defaultValue: status })}
                </Tag>
              ),
          )}
        </Space>
      )}
      {!!evidence.artifacts?.length && (
        <Typography.Text strong>{t(`${key}.artifacts`)}</Typography.Text>
      )}
      {evidence.artifacts?.map(({ job_id, name, url }) => (
        <div key={job_id}>
          {url && url.startsWith("https://") ? (
            <a href={url} target="_blank" rel="noopener noreferrer">
              {name} · #{job_id}
            </a>
          ) : (
            <Typography.Text>
              {name} · #{job_id}
            </Typography.Text>
          )}
        </div>
      ))}
      {run.reason && (
        <Typography.Text
          type={
            run.state === "pipeline" || run.state === "approval"
              ? "warning"
              : "danger"
          }
        >
          {t(`${key}.reasons.${run.reason}`, { defaultValue: run.reason })}
        </Typography.Text>
      )}
    </Space>
  );
}

type FormValues = Omit<DeliveryTestRunInput, "request_id">;

export default function DeliveryTestRuns({
  project,
  work,
  assets,
  roles,
  refresh,
  newRequestId,
  onClose,
  onStarted,
}: {
  project: string;
  work: string;
  assets: string[];
  roles: DeliveryRole[];
  refresh: number;
  newRequestId: () => string;
  onClose: () => void;
  onStarted: () => void;
}) {
  const { t } = useTranslation();
  const [form] = Form.useForm<FormValues>();
  const [runs, setRuns] = useState<DeliveryTestRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [submitError, setSubmitError] = useState("");
  const [recovering, setRecovering] = useState<string>();
  const [recoveryError, setRecoveryError] = useState("");
  const [receipt, setReceipt] = useState<DeliveryTestRun>();
  const [receiptBusy, setReceiptBusy] = useState(false);
  const [receiptError, setReceiptError] = useState("");
  const attempt = useRef<{ request: string; id: string }>();
  const submitting = useRef(false);
  const modes: DeliveryTestMode[] = [];
  if (roles.includes("leader") || roles.includes("engineering"))
    modes.push("change");
  if (roles.includes("leader") || roles.includes("qa")) modes.push("verify");
  const mode = Form.useWatch("mode", form) ?? modes[0];
  const asset = Form.useWatch("asset_id", form) ?? assets[0];
  const sources = runs.filter(
    (run) =>
      run.mode === "change" &&
      run.state === "succeeded" &&
      run.asset_id === asset,
  );

  useEffect(() => {
    const abort = new AbortController();
    void hubApi.deliveryTestRuns(project, work, abort.signal).then(
      (response) => {
        if (abort.signal.aborted) return;
        setRuns(response.items);
        setLoadError("");
        setLoading(false);
      },
      (error: Error) => {
        if (abort.signal.aborted) return;
        setLoadError(error.message);
        setLoading(false);
      },
    );
    return () => abort.abort();
  }, [project, work, refresh]);

  async function submit(values: FormValues) {
    if (submitting.current) return;
    const base = {
      mode: values.mode,
      asset_id: values.asset_id,
      instruction: values.instruction.trim(),
    };
    const input =
      values.mode === "change"
        ? {
            ...base,
            file_path: values.file_path?.trim(),
            first_line: values.first_line,
          }
        : { ...base, source_run: values.source_run };
    const request = JSON.stringify(input);
    const id =
      attempt.current?.request === request
        ? attempt.current.id
        : newRequestId();
    attempt.current = { id, request };
    submitting.current = true;
    setBusy(true);
    setSubmitError("");
    try {
      const run = await hubApi.startDeliveryTestRun(project, work, {
        ...input,
        request_id: id,
      });
      setRuns((current) => [
        run,
        ...current.filter((entry) => entry.run_id !== run.run_id),
      ]);
      form.setFieldValue("instruction", "");
      attempt.current = undefined;
      onStarted();
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : String(error));
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  async function recover(runId: string, action: "migrate" | "reconcile") {
    setRecovering(runId);
    setRecoveryError("");
    try {
      const run = await hubApi.recoverDeliveryTestRun(project, work, runId, action);
      setRuns((current) => current.map((entry) => entry.run_id === runId ? run : entry));
      onStarted();
    } catch (error) {
      setRecoveryError(error instanceof Error ? error.message : String(error));
    } finally {
      setRecovering(undefined);
    }
  }

  async function findReceipt(value: string) {
    const runId = value.trim();
    if (!/^[0-9a-f]{32}$/.test(runId)) {
      setReceiptError(t(`${key}.invalidRunId`));
      setReceipt(undefined);
      return;
    }
    setReceiptBusy(true);
    setReceiptError("");
    setReceipt(undefined);
    try {
      setReceipt(await hubApi.deliveryTestReceipt(project, work, runId));
    } catch (error) {
      setReceiptError(error instanceof Error ? error.message : String(error));
    } finally {
      setReceiptBusy(false);
    }
  }

  return (
    <Modal
      open
      title={t(`${key}.title`)}
      onCancel={onClose}
      footer={null}
      width={720}
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        {!!modes.length && !!assets.length && (
          <Form
            form={form}
            layout="vertical"
            disabled={busy}
            initialValues={{
              mode: modes[0],
              asset_id: assets[0],
              first_line: 1,
            }}
            onFinish={submit}
          >
            <Alert
              type="info"
              message={t(`${key}.reviewHelp`)}
              style={{ marginBottom: 16 }}
            />
            <Form.Item
              name="mode"
              label={t(`${key}.mode`)}
              rules={[{ required: true }]}
            >
              <Select
                options={modes.map((value) => ({
                  value,
                  label: t(`${key}.modes.${value}`),
                }))}
              />
            </Form.Item>
            <Form.Item
              name="asset_id"
              label={t(`${key}.asset`)}
              rules={[{ required: true }]}
            >
              <Select
                options={assets.map((value) => ({ value, label: value }))}
                onChange={() => form.setFieldValue("source_run", undefined)}
              />
            </Form.Item>
            {mode === "change" ? (
              <>
                <Form.Item
                  name="file_path"
                  label={t(`${key}.file`)}
                  rules={[{ required: true, whitespace: true }]}
                >
                  <Input placeholder="src/pricing.py" maxLength={180} />
                </Form.Item>
                <Form.Item
                  name="first_line"
                  label={t(`${key}.firstLine`)}
                  rules={[{ required: true }]}
                >
                  <InputNumber min={1} max={999990} precision={0} />
                </Form.Item>
              </>
            ) : (
              <Form.Item
                name="source_run"
                label={t(`${key}.source`)}
                rules={[{ required: true }]}
              >
                <Select
                  options={sources.map((run) => ({
                    value: run.run_id,
                    label: `${run.file_path ?? ""} · ${run.evidence.commit}`,
                  }))}
                  notFoundContent={t(`${key}.noSource`)}
                />
              </Form.Item>
            )}
            <Form.Item
              name="instruction"
              label={t(`${key}.instruction`)}
              rules={[{ required: true, whitespace: true }]}
            >
              <Input.TextArea rows={2} maxLength={4000} />
            </Form.Item>
            {submitError && (
              <Alert type="error" message={submitError} showIcon />
            )}
            <Button
              type="primary"
              htmlType="submit"
              loading={busy}
              disabled={mode === "verify" && !sources.length}
            >
              {t(`${key}.submit`)}
            </Button>
            <Divider />
          </Form>
        )}
        {!assets.length && <Alert type="info" message={t(`${key}.noAsset`)} />}
        <Input.Search
          aria-label={t(`${key}.runId`)}
          placeholder={t(`${key}.runId`)}
          enterButton={t(`${key}.findReceipt`)}
          loading={receiptBusy}
          maxLength={32}
          onSearch={(value) => void findReceipt(value)}
        />
        {receiptError && <Alert type="error" message={receiptError} />}
        {receipt && <TestRunReceipt run={receipt} />}
        {loadError && <Alert type="error" message={loadError} />}
        {recoveryError && <Alert type="error" message={recoveryError} />}
        <List
          loading={loading}
          dataSource={runs}
          rowKey="run_id"
          locale={{ emptyText: <Empty description={t(`${key}.empty`)} /> }}
          renderItem={(run) => (
            <List.Item actions={
              (["migrate", "reconcile"] as const)
                .filter((action) => action === "migrate" ? run.can_migrate : run.can_reconcile)
                .map((action) => (
                  <Button
                    key={action}
                    disabled={recovering !== undefined}
                    loading={recovering === run.run_id}
                    onClick={() => void recover(run.run_id, action)}
                  >
                    {t(`${key}.${action}`)}
                  </Button>
                ))
            }>
              <TestRunReceipt run={run} />
            </List.Item>
          )}
        />
      </Space>
    </Modal>
  );
}
