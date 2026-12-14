import { useState } from "react";
import {
  Alert,
  Button,
  Card,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type DeliveryGitLabActivity,
  type DeliveryGitLabView,
} from "../../api/modules/hub";
import { formatDate } from "./pageUtils";

export default function DeliveryRepositoryProgress({
  project,
  work,
  repository,
  assets,
}: {
  project: string;
  work: string;
  repository: string;
  assets: string[];
}) {
  const { t, i18n } = useTranslation();
  const [asset, setAsset] = useState(
    assets.includes(repository)
      ? repository
      : assets.length === 1
      ? assets[0]
      : undefined,
  );
  const [result, setResult] = useState<DeliveryGitLabActivity>();
  const [receipt, setReceipt] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const width = { width: "100%" };

  async function read(view: DeliveryGitLabView) {
    if (!asset || busy) return;
    setBusy(true);
    setError("");
    setResult(undefined);
    setReceipt("");
    try {
      setResult(
        await hubApi.deliveryGitLabActivity(
          project,
          work,
          asset,
          view,
          setReceipt,
        ),
      );
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card size="small" title={t("hub.deliveryRepository.title")}>
      <Space direction="vertical" style={width}>
        {error && <Alert type="error" message={error} />}
        <Typography.Text type="secondary">
          {t("hub.deliveryRepository.scope", { repository })}
        </Typography.Text>
        <Space wrap>
          <Select
            aria-label={t("hub.deliveryRepository.project")}
            placeholder={t("hub.deliveryRepository.project")}
            value={asset}
            style={{ minWidth: 180 }}
            disabled={busy}
            options={assets.map((value) => ({ value, label: `#${value}` }))}
            onChange={(value) => {
              setAsset(value);
              setResult(undefined);
              setReceipt("");
              setError("");
            }}
          />
          <Button
            disabled={!asset || busy}
            onClick={() => void read("merge_requests")}
          >
            {t("hub.enterprise.gitlabUi.loadMergeRequests")}
          </Button>
          <Button
            disabled={!asset || busy}
            loading={busy}
            onClick={() => void read("pipelines")}
          >
            {t("hub.enterprise.gitlabUi.loadPipelines")}
          </Button>
        </Space>
        {receipt && (
          <Typography.Text copyable={{ text: receipt }}>
            {t("hub.enterprise.queryId")} {receipt}
          </Typography.Text>
        )}
        {result && (
          <>
            <Typography.Text>
              {result.repository} ·{" "}
              {formatDate(result.observed_at, i18n.language)}
            </Typography.Text>
            {result.view === "merge_requests" ? (
              <List
                header={t("hub.enterprise.gitlabUi.mergeRequests")}
                size="small"
                dataSource={result.activity.merge_requests}
                locale={{ emptyText: t("hub.enterprise.gitlabUi.empty") }}
                renderItem={(item) => (
                  <List.Item key={item.iid}>
                    <Space wrap>
                      <Typography.Text>
                        !{item.iid} {item.title}
                      </Typography.Text>
                      <Tag>
                        {t(`hub.enterprise.gitlabUi.states.${item.state}`)}
                      </Tag>
                      <Typography.Text type="secondary">
                        {formatDate(item.updated_at, i18n.language)}
                      </Typography.Text>
                    </Space>
                  </List.Item>
                )}
              />
            ) : (
              <List
                header={t("hub.enterprise.gitlabUi.pipelines")}
                size="small"
                dataSource={result.activity.pipelines}
                locale={{ emptyText: t("hub.enterprise.gitlabUi.empty") }}
                renderItem={(item) => (
                  <List.Item key={item.id}>
                    <Space wrap>
                      <Typography.Text>
                        #{item.id} · {item.ref}
                      </Typography.Text>
                      <Tag>
                        {t(
                          `hub.enterprise.gitlabUi.pipelineStates.${item.status}`,
                        )}
                      </Tag>
                      <Typography.Text type="secondary">
                        {formatDate(item.updated_at, i18n.language)}
                      </Typography.Text>
                    </Space>
                  </List.Item>
                )}
              />
            )}
            {result.activity.has_more && (
              <Typography.Text type="secondary">
                {t("hub.deliveryRepository.firstPage")}
              </Typography.Text>
            )}
          </>
        )}
      </Space>
    </Card>
  );
}
