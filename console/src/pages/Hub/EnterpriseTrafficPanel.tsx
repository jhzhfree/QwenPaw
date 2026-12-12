import { useState } from "react";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Select,
  Space,
  Table,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import { hubApi, type HubEnterpriseTraffic } from "../../api/modules/hub";
import { downloadReceipt } from "./pageUtils";

export default function EnterpriseTrafficPanel() {
  const { t } = useTranslation();
  const [days, setDays] = useState(7);
  const [report, setReport] = useState<HubEnterpriseTraffic>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    setBusy(true);
    setError("");
    setReport(undefined);
    try {
      setReport(await hubApi.enterpriseTraffic(days));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  }

  function counts(values: { total: number; failed: number }) {
    return t("hub.enterprise.traffic.counts", values);
  }

  return (
    <Card
      size="small"
      title={t("hub.enterprise.traffic.title")}
      style={{ marginBottom: 16 }}
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        <Space wrap>
          <Select<number>
            aria-label={t("hub.enterprise.traffic.window")}
            disabled={busy}
            value={days}
            options={[1, 7, 30].map((value) => ({
              value,
              label: t("hub.enterprise.traffic.days", { count: value }),
            }))}
            onChange={(value) => {
              setDays(value);
              setReport(undefined);
              setError("");
            }}
          />
          <Button disabled={busy} onClick={() => void load()}>
            {t("hub.enterprise.traffic.load")}
          </Button>
          {report && (
            <Button
              onClick={() =>
                downloadReceipt(
                  `enterprise-traffic-${report.since}-${report.until}.json`,
                  report,
                )
              }
            >
              {t("hub.enterprise.traffic.download")}
            </Button>
          )}
        </Space>
        {error && <Alert type="error" message={error} />}
        {report && (
          <>
            <Typography.Text type="secondary">
              {t("hub.enterprise.traffic.range", {
                since: report.since,
                until: report.until,
              })}
            </Typography.Text>
            <Descriptions
              size="small"
              title={t("hub.enterprise.traffic.queries")}
              column={{ xs: 1, sm: 2, lg: 3 }}
            >
              <Descriptions.Item
                label={t("hub.enterprise.traffic.totalQueries")}
              >
                {counts(report.queries)}
              </Descriptions.Item>
              {Object.entries(report.sources).map(([source, item]) => (
                <Descriptions.Item
                  key={source}
                  label={t(`hub.enterprise.querySources.${source}`)}
                >
                  {counts(item)}
                </Descriptions.Item>
              ))}
            </Descriptions>
            <Descriptions
              size="small"
              title={t("hub.enterprise.traffic.reads")}
              column={{ xs: 1, sm: 2, lg: 3 }}
            >
              {Object.entries(report.services).map(([service, item]) => (
                <Descriptions.Item
                  key={service}
                  label={t(`hub.enterprise.${service}`)}
                >
                  {counts(item)}
                </Descriptions.Item>
              ))}
            </Descriptions>
            <details>
              <summary>{t("hub.enterprise.traffic.byDay")}</summary>
              <Table
                rowKey="date"
                size="small"
                pagination={false}
                dataSource={report.days}
                columns={[
                  {
                    title: t("hub.enterprise.traffic.utcDate"),
                    dataIndex: "date",
                  },
                  {
                    title: t("hub.enterprise.traffic.total"),
                    dataIndex: "total",
                  },
                  {
                    title: t("hub.enterprise.traffic.failed"),
                    dataIndex: "failed",
                  },
                ]}
              />
            </details>
          </>
        )}
      </Space>
    </Card>
  );
}
