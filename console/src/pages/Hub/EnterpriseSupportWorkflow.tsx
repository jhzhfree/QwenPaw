import { useState } from "react";
import {
  Alert,
  Button,
  Card,
  Input,
  List,
  Select,
  Space,
  Switch,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type HubSupportAnswer,
  type HubSupportCaseDetail,
  type HubSupportInbox,
  type HubSupportPrompt,
  type HubSupportTransition,
} from "../../api/modules/hub";

const prompts = ["confirm_restored", "retry_query", "check_access"] as const;
const answers = ["confirmed", "still_affected", "unable_to_check"] as const;

export function useSupportAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(operation: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await operation();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

export function EnterpriseSupportWorkflow({
  admin,
  detail,
  busy,
  submit,
}: {
  admin: boolean;
  detail: HubSupportCaseDetail;
  busy: boolean;
  submit: (transition: HubSupportTransition) => void;
}) {
  const { t } = useTranslation();
  const lookup = useSupportAction();
  const [prompt, setPrompt] = useState<HubSupportPrompt>();
  const [answer, setAnswer] = useState<HubSupportAnswer>();
  const [query, setQuery] = useState("");
  const [candidates, setCandidates] =
    useState<{ user_id: string; username: string }[]>();
  const [assignee, setAssignee] = useState<string>();
  const { followup } = detail;
  const isHandler =
    admin && detail.state === "assigned" && detail.assigned_to_me;
  const pending = followup?.status === "pending";
  if (!followup && !isHandler) return null;

  function findAssignees() {
    setAssignee(undefined);
    setCandidates(undefined);
    void lookup.run(async () => {
      setCandidates((await hubApi.supportAssignees(query.trim())).items);
    });
  }

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {followup && (
        <Space wrap>
          <Typography.Text strong>
            {t("hub.support.followup.title")}
          </Typography.Text>
          <Tag>{t(`hub.support.followup.status.${followup.status}`)}</Tag>
          <Typography.Text>
            {t(`hub.support.followup.prompt.${followup.prompt}`)}
          </Typography.Text>
          {followup.answer && (
            <Typography.Text>
              {t(`hub.support.followup.answer.${followup.answer}`)}
            </Typography.Text>
          )}
        </Space>
      )}
      {isHandler && (
        <>
          <Space wrap>
            {pending ? (
              <Button
                disabled={busy}
                onClick={() => submit({ action: "cancel_followup" })}
              >
                {t("hub.support.action.cancel_followup")}
              </Button>
            ) : (
              <>
                <Select<HubSupportPrompt>
                  aria-label={t("hub.support.followup.promptLabel")}
                  placeholder={t("hub.support.followup.promptLabel")}
                  disabled={busy}
                  value={prompt}
                  onChange={setPrompt}
                  options={prompts.map((value) => ({
                    value,
                    label: t(`hub.support.followup.prompt.${value}`),
                  }))}
                />
                <Button
                  disabled={busy || !prompt}
                  onClick={() => submit({ action: "request_followup", prompt })}
                >
                  {t("hub.support.action.request_followup")}
                </Button>
              </>
            )}
          </Space>
          <Space wrap>
            <Input
              aria-label={t("hub.support.handoff.search")}
              placeholder={t("hub.support.handoff.search")}
              maxLength={80}
              value={query}
              disabled={busy || lookup.busy}
              onChange={(event) => {
                setQuery(event.target.value);
                setAssignee(undefined);
                setCandidates(undefined);
              }}
              onPressEnter={findAssignees}
            />
            <Button disabled={busy || lookup.busy} onClick={findAssignees}>
              {t("hub.support.handoff.lookup")}
            </Button>
            {candidates && (
              <Select<string>
                aria-label={t("hub.support.handoff.choose")}
                placeholder={t("hub.support.handoff.choose")}
                notFoundContent={t("hub.support.handoff.empty")}
                disabled={busy || !candidates.length}
                value={assignee}
                onChange={setAssignee}
                options={candidates.map((item) => ({
                  value: item.user_id,
                  label: item.username,
                }))}
              />
            )}
            {candidates?.length === 0 && (
              <Typography.Text>
                {t("hub.support.handoff.empty")}
              </Typography.Text>
            )}
            {assignee && (
              <Button
                disabled={busy}
                onClick={() =>
                  submit({ action: "handoff", assignee_id: assignee })
                }
              >
                {t("hub.support.action.handoff")}
              </Button>
            )}
          </Space>
          {lookup.error && <Alert type="error" message={lookup.error} />}
        </>
      )}
      {!admin && detail.state === "assigned" && pending && (
        <Space wrap>
          <Select<HubSupportAnswer>
            aria-label={t("hub.support.followup.answerLabel")}
            placeholder={t("hub.support.followup.answerLabel")}
            disabled={busy}
            value={answer}
            onChange={setAnswer}
            options={answers.map((value) => ({
              value,
              label: t(`hub.support.followup.answer.${value}`),
            }))}
          />
          <Button
            disabled={busy || !answer}
            onClick={() => submit({ action: "answer_followup", answer })}
          >
            {t("hub.support.action.answer_followup")}
          </Button>
        </Space>
      )}
    </Space>
  );
}

export function EnterpriseSupportInbox({
  admin,
  disabled,
  showCase,
}: {
  admin: boolean;
  disabled: boolean;
  showCase: (id: string) => void;
}) {
  const { t } = useTranslation();
  const { busy, error, run } = useSupportAction();
  const [unreadOnly, setUnreadOnly] = useState(true);
  const [before, setBefore] = useState<number>();
  const [page, setPage] = useState<HubSupportInbox>();
  const visibleUnread =
    page?.items
      .filter((item) => !item.read_at)
      .map((item) => item.notification_id) ?? [];
  const locked = busy || disabled;

  function load(cursor?: number) {
    void run(async () => {
      const result = await hubApi.supportInbox(admin, unreadOnly, cursor);
      setBefore(cursor);
      setPage(result);
    });
  }

  function acknowledge(ids: number[]) {
    if (!ids.length) return;
    void run(async () => {
      await hubApi.acknowledgeSupportNotices(admin, ids);
      setPage(await hubApi.supportInbox(admin, unreadOnly, before));
    });
  }

  return (
    <Card size="small" title={t("hub.support.inbox.title")}>
      <Space direction="vertical" style={{ width: "100%" }}>
        <Space wrap>
          <Button disabled={locked} onClick={() => load()}>
            {t("hub.support.inbox.load")}
          </Button>
          <label>
            <Switch
              size="small"
              aria-label={t("hub.support.inbox.unreadOnly")}
              checked={unreadOnly}
              disabled={locked}
              onChange={(value) => {
                setUnreadOnly(value);
                setPage(undefined);
                setBefore(undefined);
              }}
            />{" "}
            {t("hub.support.inbox.unreadOnly")}
          </label>
          {page && (
            <Tag>{t("hub.support.inbox.count", { count: page.unread })}</Tag>
          )}
          {visibleUnread.length > 0 && (
            <Button
              disabled={locked}
              onClick={() => acknowledge(visibleUnread)}
            >
              {t("hub.support.inbox.readPage")}
            </Button>
          )}
          {page?.next_before && (
            <Button
              disabled={locked}
              onClick={() => load(page.next_before ?? undefined)}
            >
              {t("hub.support.older")}
            </Button>
          )}
        </Space>
        {error && <Alert type="error" message={error} />}
        {page && (
          <List
            rowKey="notification_id"
            size="small"
            dataSource={page.items}
            locale={{ emptyText: t("hub.support.inbox.empty") }}
            renderItem={(item) => (
              <List.Item
                actions={[
                  <Button
                    key="open"
                    type="link"
                    disabled={locked}
                    onClick={() => showCase(item.case_id)}
                  >
                    {t("hub.support.inbox.openCase")}
                  </Button>,
                  ...(!item.read_at
                    ? [
                        <Button
                          key="read"
                          type="link"
                          disabled={locked}
                          onClick={() => acknowledge([item.notification_id])}
                        >
                          {t("hub.support.inbox.readOne")}
                        </Button>,
                      ]
                    : []),
                ]}
              >
                <Space wrap>
                  <Tag color={item.read_at ? "default" : "blue"}>
                    {t(
                      item.read_at
                        ? "hub.support.inbox.read"
                        : "hub.support.inbox.unread",
                    )}
                  </Tag>
                  {t(`hub.support.action.${item.action}`)}
                  <time dateTime={item.occurred_at}>
                    {new Date(item.occurred_at).toLocaleString()}
                  </time>
                </Space>
              </List.Item>
            )}
          />
        )}
      </Space>
    </Card>
  );
}
