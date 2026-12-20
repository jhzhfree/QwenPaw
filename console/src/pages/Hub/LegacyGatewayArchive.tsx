import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type ArchiveOutcome,
  type LegacyArchivePage,
  type LegacyArchiveService,
} from "../../api/modules/hub";

type Review = { outcome: ArchiveOutcome; evidence_reference: string };
type Entry = LegacyArchivePage["items"][number];
const key = "hub.legacyArchive";

export default function LegacyGatewayArchive({
  services,
  offline,
}: {
  services: LegacyArchiveService[];
  offline: boolean;
}) {
  const { t } = useTranslation();
  const [form] = Form.useForm<Review>();
  const [service, setService] = useState(services[0]);
  const [after, setAfter] = useState(0);
  const [reviewOnly, setReviewOnly] = useState(false);
  const [page, setPage] = useState<LegacyArchivePage>();
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [collecting, setCollecting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [selection, setSelection] = useState<Entry>();
  const busy = loading || collecting || saving;

  useEffect(() => {
    let active = true;
    setLoading(true);
    setPage(undefined);
    void hubApi.legacyArchive(service, after, reviewOnly).then(
      (result) => {
        if (active) {
          setPage(result);
          setLoading(false);
        }
      },
      (failure: Error) => {
        if (active) {
          setError(failure.message);
          setLoading(false);
        }
      },
    );
    return () => {
      active = false;
    };
  }, [service, after, reviewOnly, revision]);

  function refresh() {
    setAfter(0);
    setRevision((value) => value + 1);
  }

  async function collect() {
    setCollecting(true);
    setError("");
    try {
      let cursor: number | null = 0;
      while (cursor !== null) {
        const result = await hubApi.collectLegacyArchive(service, cursor);
        cursor = result.next_cursor;
      }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setCollecting(false);
      refresh();
    }
  }

  async function reconcile(values: Review) {
    if (!selection) return;
    setSaving(true);
    setError("");
    try {
      await hubApi.reconcileLegacyArchive(service, selection.sequence, {
        ...values,
        evidence_reference: values.evidence_reference.trim(),
      });
      setSelection(undefined);
      refresh();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      <Space wrap>
        <Select
          aria-label={t(`${key}.service`)}
          disabled={busy || !!selection}
          value={service}
          onChange={(value) => {
            setService(value);
            setAfter(0);
            setError("");
          }}
          options={services.map((value) => ({
            value,
            label: t(`hub.enterprise.${value}`),
          }))}
        />
        {offline ? (
          <Tag>{t(`${key}.offline`)}</Tag>
        ) : (
          <Button
            type="primary"
            loading={collecting}
            disabled={busy}
            onClick={() => void collect()}
          >
            {t(`${key}.collect`)}
          </Button>
        )}
        <Checkbox
          checked={reviewOnly}
          disabled={busy}
          onChange={(event) => {
            setReviewOnly(event.target.checked);
            setAfter(0);
          }}
        >
          {t(`${key}.pendingOnly`)}
        </Checkbox>
        <Button
          disabled={busy}
          onClick={() => {
            setError("");
            refresh();
          }}
        >
          {t("hub.enterprise.refreshRequests")}
        </Button>
      </Space>
      {page && (
        <Typography.Text>
          {t(`${key}.coverage`, {
            total: page.total,
            captured: page.captured,
            sealed: page.sealed,
            pending_review: page.pending_review,
          })}
        </Typography.Text>
      )}
      {error && !selection && <Alert type="error" message={error} />}
      <Table<Entry>
        loading={loading}
        dataSource={page?.items ?? []}
        rowKey="sequence"
        pagination={false}
        size="small"
        columns={[
          { title: t(`${key}.asset`), dataIndex: "asset" },
          {
            title: t(`${key}.approval`),
            render: (_, item) => (
              <Typography.Text copyable>
                {item.approval?.id ?? item.request_key}
              </Typography.Text>
            ),
          },
          {
            title: t(`${key}.status`),
            render: (_, item) => (
              <Space wrap>
                <Tag>
                  {item.sealed_at
                    ? t(`${key}.sealed`)
                    : item.approval
                    ? t(`${key}.collected`)
                    : t(`${key}.uncollected`)}
                </Tag>
                {item.outcome ? (
                  <Tag color="blue">{t(`${key}.outcomes.${item.outcome}`)}</Tag>
                ) : (
                  !!item.needs_review && (
                    <Tag color="orange">{t(`${key}.needsReview`)}</Tag>
                  )
                )}
                {item.evidence_reference && (
                  <Typography.Text>{item.evidence_reference}</Typography.Text>
                )}
              </Space>
            ),
          },
          {
            render: (_, item) =>
              item.sealed_at &&
              item.needs_review === 1 &&
              !item.outcome && (
                <Button
                  onClick={() => {
                    form.resetFields();
                    setError("");
                    setSelection(item);
                  }}
                >
                  {t(`${key}.review`)}
                </Button>
              ),
          },
        ]}
      />
      <Space>
        {after > 0 && (
          <Button disabled={busy} onClick={() => setAfter(0)}>
            {t(`${key}.first`)}
          </Button>
        )}
        {page?.next_cursor != null && (
          <Button disabled={busy} onClick={() => setAfter(page.next_cursor!)}>
            {t("hub.enterprise.moreRequests")}
          </Button>
        )}
      </Space>
      <Modal
        open={!!selection}
        title={t(`${key}.review`)}
        okText={t(`${key}.confirm`)}
        confirmLoading={saving}
        onCancel={() => {
          if (!saving) setSelection(undefined);
        }}
        onOk={form.submit}
      >
        {error && <Alert type="error" message={error} />}
        <Form
          form={form}
          layout="vertical"
          onFinish={reconcile}
          disabled={saving}
        >
          <Form.Item
            name="outcome"
            label={t(`${key}.outcome`)}
            rules={[{ required: true }]}
          >
            <Select
              options={["APPLIED", "NOT_APPLIED"].map((value) => ({
                value,
                label: t(`${key}.outcomes.${value}`),
              }))}
            />
          </Form.Item>
          <Form.Item
            name="evidence_reference"
            label={t(`${key}.evidence`)}
            rules={[{ required: true, whitespace: true, max: 240 }]}
          >
            <Input maxLength={240} />
          </Form.Item>
        </Form>
      </Modal>
    </Space>
  );
}
