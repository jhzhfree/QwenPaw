import { useState } from "react";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Form,
  Input,
  List,
  Space,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type HubEnterpriseQueryDiagnostics,
} from "../../api/modules/hub";
import { formatDate } from "./pageUtils";

export default function EnterpriseQueryDiagnostics() {
  const { t, i18n } = useTranslation();
  const [report, setReport] = useState<HubEnterpriseQueryDiagnostics>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function inspect({ queryId }: { queryId: string }) {
    if (busy) return;
    setBusy(true);
    setError("");
    setReport(undefined);
    try {
      setReport(
        await hubApi.enterpriseQueryDiagnostics(queryId.trim().toLowerCase()),
      );
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  }

  function elapsed(ms: number | null) {
    return ms === null
      ? t("hub.enterprise.diagnostics.unrecorded")
      : t("hub.enterprise.diagnostics.milliseconds", { count: ms });
  }

  return (
    <Card
      size="small"
      title={t("hub.enterprise.diagnostics.title")}
      style={{ marginBottom: 16 }}
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        <Form layout="inline" onFinish={inspect}>
          <Form.Item
            name="queryId"
            label={t("hub.enterprise.queryId")}
            rules={[
              {
                required: true,
                transform: (input: string | undefined) => input?.trim(),
                pattern: /^[a-fA-F0-9]{32}$/,
                message: t("hub.enterprise.diagnostics.invalidId"),
              },
            ]}
          >
            <Input maxLength={64} autoComplete="off" disabled={busy} />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={busy}>
            {t("hub.enterprise.diagnostics.inspect")}
          </Button>
        </Form>
        {error && <Alert type="error" message={error} />}
        {report && (
          <>
            <Typography.Text copyable>{report.query_id}</Typography.Text>
            <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }}>
              <Descriptions.Item label={t("hub.table.actor")}>
                {report.actor_username}
              </Descriptions.Item>
              <Descriptions.Item label={t("hub.table.time")}>
                {formatDate(report.created_at, i18n.language)}
              </Descriptions.Item>
              <Descriptions.Item label={t("hub.enterprise.querySource")}>
                {t(
                  `hub.enterprise.querySources.${report.source ?? "assistant"}`,
                )}
              </Descriptions.Item>
              <Descriptions.Item label={t("hub.table.result")}>
                {report.status === null ? (
                  t("hub.enterprise.diagnostics.unrecorded")
                ) : (
                  <Tag>HTTP {report.status}</Tag>
                )}
              </Descriptions.Item>
              <Descriptions.Item label={t("hub.enterprise.diagnostics.phase")}>
                {report.phase
                  ? t(`hub.enterprise.diagnostics.phases.${report.phase}`)
                  : t("hub.enterprise.diagnostics.unrecorded")}
              </Descriptions.Item>
              <Descriptions.Item
                label={t("hub.enterprise.diagnostics.duration")}
              >
                {elapsed(report.duration_ms)}
              </Descriptions.Item>
            </Descriptions>
            <List
              size="small"
              header={t("hub.enterprise.queryReads")}
              dataSource={report.reads}
              locale={{ emptyText: t("hub.enterprise.noQueryReads") }}
              renderItem={(read) => (
                <List.Item>
                  <Space wrap>
                    <Typography.Text strong>
                      {t(`hub.enterprise.${read.service}`)}
                    </Typography.Text>
                    <Tag color={read.status < 400 ? "success" : "error"}>
                      HTTP {read.status}
                    </Tag>
                    <time dateTime={read.created_at}>
                      {formatDate(read.created_at, i18n.language)}
                    </time>
                    <Typography.Text type="secondary">
                      {elapsed(read.duration_ms)}
                    </Typography.Text>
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
