import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, List, Popconfirm, Space, Typography } from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type HubProjectHistoryAnswer,
  type HubProjectHistoryItem,
} from "../../api/modules/hub";

export default function ProjectHistory({
  projectId,
  sessionId,
  revision,
  days,
}: {
  projectId: string;
  sessionId: string;
  revision: string;
  days: number;
}) {
  const { t } = useTranslation();
  const [items, setItems] = useState<HubProjectHistoryItem[]>();
  const [entry, setEntry] = useState<HubProjectHistoryAnswer>();
  const [opening, setOpening] = useState<string>();
  const [deleting, setDeleting] = useState<string>();
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const read = useRef<AbortController | null>(null);
  const binding = { projectId, sessionId };

  function closeAnswer() {
    read.current?.abort();
    setEntry(undefined);
    setOpening(undefined);
  }

  useEffect(() => {
    const list = new AbortController();
    setItems(undefined);
    setEntry(undefined);
    setOpening(undefined);
    setError("");
    void hubApi
      .enterpriseProjectHistory({ projectId, sessionId }, list.signal)
      .then(
        ({ items: found }) => {
          if (!list.signal.aborted) setItems(found);
        },
        (failure: Error) => {
          if (!list.signal.aborted) setError(failure.message);
        },
      );
    return () => {
      list.abort();
      read.current?.abort();
    };
  }, [projectId, sessionId, revision, reload]);

  async function open(id: string) {
    closeAnswer();
    const controller = new AbortController();
    read.current = controller;
    setError("");
    setOpening(id);
    try {
      const answer = await hubApi.enterpriseProjectHistoryAnswer(
        binding,
        id,
        controller.signal,
      );
      if (!controller.signal.aborted) setEntry(answer);
    } catch (failure) {
      if (!controller.signal.aborted && failure instanceof Error)
        setError(failure.message);
    } finally {
      if (!controller.signal.aborted) setOpening(undefined);
    }
  }

  async function erase(id: string) {
    closeAnswer();
    setError("");
    setDeleting(id);
    try {
      await hubApi.deleteEnterpriseProjectHistoryAnswer(binding, id);
      setItems((current) => current?.filter((item) => item.id !== id));
    } catch (failure) {
      if (failure instanceof Error) setError(failure.message);
    } finally {
      setDeleting(undefined);
    }
  }

  return (
    <Card
      size="small"
      title={t("hub.projects.history")}
      extra={
        <Button
          size="small"
          disabled={!!deleting}
          onClick={() => setReload((value) => value + 1)}
        >
          {t("hub.projects.refreshHistory")}
        </Button>
      }
    >
      <Typography.Paragraph type="secondary">
        {t("hub.projects.historyRetention", { days })}
      </Typography.Paragraph>
      {error && <Alert type="error" message={error} />}
      <List
        size="small"
        dataSource={items ?? []}
        loading={!items && !error}
        rowKey="id"
        locale={{ emptyText: t("hub.projects.historyEmpty") }}
        renderItem={(item) => (
          <List.Item>
            <Space wrap>
              <time dateTime={item.created_at}>
                {new Date(item.created_at).toLocaleString()}
              </time>
              <Typography.Text type="secondary">
                {t("hub.projects.historyExpires", {
                  when: new Date(item.expires_at).toLocaleString(),
                })}
              </Typography.Text>
              <Button
                size="small"
                loading={opening === item.id}
                disabled={!!deleting}
                onClick={() => void open(item.id)}
              >
                {t("hub.projects.openHistory")}
              </Button>
              <Popconfirm
                title={t("hub.projects.confirmDeleteHistory")}
                onConfirm={() => erase(item.id)}
              >
                <Button
                  size="small"
                  danger
                  loading={deleting === item.id}
                  disabled={!!deleting}
                >
                  {t("hub.projects.deleteHistory")}
                </Button>
              </Popconfirm>
            </Space>
          </List.Item>
        )}
      />
      {entry && (
        <Card
          size="small"
          title={t("hub.projects.savedQuestion")}
          extra={
            <Button size="small" onClick={closeAnswer}>
              {t("hub.projects.closeHistory")}
            </Button>
          }
        >
          <Typography.Paragraph style={{ whiteSpace: "pre-wrap" }}>
            {entry.question}
          </Typography.Paragraph>
          <Typography.Text strong>
            {t("hub.enterprise.queryAnswer")}
          </Typography.Text>
          <Typography.Paragraph style={{ whiteSpace: "pre-wrap" }}>
            {entry.answer}
          </Typography.Paragraph>
        </Card>
      )}
    </Card>
  );
}
