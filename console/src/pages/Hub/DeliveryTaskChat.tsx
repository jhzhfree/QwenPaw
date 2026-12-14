import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import {
  Alert,
  Button,
  Empty,
  Input,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
  theme,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type DeliveryEvents,
  type DeliveryEvent,
  type DeliveryMember,
  type DeliveryMessageKind,
  type DeliveryRole,
  type DeliverySpecialistRole,
} from "../../api/modules/hub";
import { ApiError } from "../../api/request";
import { formatDate } from "./pageUtils";
import {
  DelegationDialog,
  SubtaskList,
  SubtaskStatus,
} from "./DeliverySpecialists";
import DeliveryTestRuns, { TestRunReceipt } from "./DeliveryTestRuns";

const BOT = "delivery-task-bot";
const specialistRoles: DeliverySpecialistRole[] = [
  "product",
  "engineering",
  "qa",
];
const specialistTarget = (role: string) => `agent:${role}`;
const POLL_MS = 4000;
const CHAT_MESSAGES = [
  "discussion",
  "question",
  "feedback",
  "reply",
  "file",
  "bot",
  "bot_reminder",
  "subtask",
  "test_run",
];

function errorText(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function requestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (value) =>
    value.toString(16).padStart(2, "0"),
  ).join("");
}

function mergeMessages(current: DeliveryEvent[], incoming: DeliveryEvent[]) {
  const entries = new Map(
    current.map((message) => [message.revision, message]),
  );
  for (const message of incoming) entries.set(message.revision, message);
  return [...entries.values()].sort((a, b) => a.revision - b.revision);
}

function GroupMessage({
  event,
  user,
  members,
  reply,
  download,
}: {
  event: DeliveryEvent;
  user: string;
  members: DeliveryMember[];
  reply: () => void;
  download: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { token } = theme.useToken();
  const actorIsBot = event.actor_id === BOT;
  const own = event.actor_id === user;
  const activity = !CHAT_MESSAGES.includes(event.kind);
  const mentions = event.detail.mentions ?? [];
  const subtask = event.detail.subtask;
  const stages = event.detail.blocked?.map((stage) =>
    t(`hub.delivery.stages.${stage}`),
  );
  let text = event.text;
  if (event.kind === "bot" && event.detail.command) {
    text = t(`hub.deliveryChat.bot.${event.detail.command}`, {
      done: event.detail.done,
      total: event.detail.total,
      stages: stages?.join(" / ") || t("hub.deliveryChat.noBlocked"),
    });
  }
  if (event.kind === "bot_reminder") {
    text = t("hub.deliveryChat.bot.reminder", {
      stage: t(`hub.delivery.stages.${event.stage_key}`),
    });
  }
  const assignee = event.detail.assignee_id;

  if (activity) {
    const receipt = event.detail.gitlab;
    const reference = event.detail.reference;
    const receiptLabel = receipt?.pipeline_id
      ? `${t("hub.delivery.gitlabEvidence.verified")} · #${receipt.pipeline_id}`
      : t("hub.delivery.gitlabEvidence.verified");
    return (
      <div
        style={{
          textAlign: "center",
          margin: "12px 0",
          color: token.colorTextSecondary,
        }}
      >
        <Space size={[4, 2]} wrap>
          <Tag>{t(`hub.delivery.events.${event.kind}`)}</Tag>
          {event.stage_key && (
            <span>{t(`hub.delivery.stages.${event.stage_key}`)}</span>
          )}
          <span>{event.actor_name}</span>
          {event.kind === "assign" && (
            <span>
              →{" "}
              {assignee
                ? members.find((member) => member.user_id === assignee)
                    ?.username ?? t("hub.delivery.formerMember")
                : t("hub.delivery.unassigned")}
            </span>
          )}
          <span>{formatDate(event.created_at, i18n.language)}</span>
        </Space>
        {text && (
          <div style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
            {text}
          </div>
        )}
        {receipt && (
          <div>
            {reference?.startsWith("https://") ? (
              <Typography.Link
                href={reference}
                target="_blank"
                rel="noopener noreferrer"
              >
                {receiptLabel}
              </Typography.Link>
            ) : (
              <Tag>{receiptLabel}</Tag>
            )}
          </div>
        )}
        {!!event.detail.reset?.length && (
          <div>
            {t("hub.delivery.resetStages", {
              stages: event.detail.reset
                .map((stage) => t(`hub.delivery.stages.${stage}`))
                .join(" / "),
            })}
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      style={{
        display: "flex",
        justifyContent: own ? "flex-end" : "flex-start",
        marginBottom: 10,
      }}
    >
      <div style={{ maxWidth: "min(100%, 620px)", minWidth: 0 }}>
        <Space size={[6, 4]} wrap style={{ marginBottom: 4 }}>
          <Typography.Text strong>
            {subtask
              ? t(`hub.deliveryAgents.roles.${subtask.role}`)
              : actorIsBot
              ? t("hub.deliveryChat.botName")
              : event.actor_name}
          </Typography.Text>
          {actorIsBot && (
            <Tag color="geekblue">{t("hub.deliveryChat.botBadge")}</Tag>
          )}
          {(event.kind === "question" || event.kind === "feedback") && (
            <Tag>{t(`hub.delivery.events.${event.kind}`)}</Tag>
          )}
          <Typography.Text type="secondary">
            {formatDate(event.created_at, i18n.language)}
          </Typography.Text>
        </Space>
        <div
          style={{
            borderRadius: token.borderRadiusLG,
            padding: "8px 12px",
            background: own ? token.colorPrimaryBg : token.colorFillQuaternary,
            overflowWrap: "anywhere",
          }}
        >
          {event.reply_to != null && (
            <div>
              <Typography.Text type="secondary">
                {t("hub.delivery.replyReference", { revision: event.reply_to })}
              </Typography.Text>
            </div>
          )}
          <Space size={[4, 4]} wrap>
            {event.detail.mentions_bot && (
              <Tag color="geekblue">@{t("hub.deliveryChat.botName")}</Tag>
            )}
            {event.detail.delegated && (
              <Tag color="purple">{t("hub.deliveryAgents.delegated")}</Tag>
            )}
            {event.detail.agents?.map((role) => (
              <Tag key={role} color="geekblue">
                @{t(`hub.deliveryAgents.roles.${role}`)}
              </Tag>
            ))}
            {mentions.map((person) => (
              <Tag
                key={person.user_id}
                color={person.user_id === user ? "gold" : "blue"}
              >
                @{person.username}
              </Tag>
            ))}
          </Space>
          {subtask && (
            <div>
              <SubtaskStatus task={subtask} members={members} />
            </div>
          )}
          {event.detail.test_run && <TestRunReceipt run={event.detail.test_run} />}
          {text && <div style={{ whiteSpace: "pre-wrap" }}>{text}</div>}
          {event.detail.subtask_counts && (
            <Space wrap size={[5, 2]}>
              <Typography.Text type="secondary">
                {t("hub.deliveryAgents.tasks")}
              </Typography.Text>
              {Object.entries(event.detail.subtask_counts).map(
                ([state, count]) => (
                  <Tag key={state}>
                    {t(`hub.deliveryAgents.states.${state}`)} {count}
                  </Tag>
                ),
              )}
            </Space>
          )}
          {event.detail.deliverable && (
            <details>
              <summary>{t("hub.deliveryAgents.result")}</summary>
              <div style={{ whiteSpace: "pre-wrap" }}>
                {event.detail.deliverable}
              </div>
            </details>
          )}
          {event.attachment && (
            <Button type="link" size="small" onClick={download}>
              {t("hub.deliveryChat.download", { name: event.attachment.name })}
            </Button>
          )}
        </div>
        <Button type="text" size="small" onClick={reply}>
          {t("hub.delivery.events.reply")}
        </Button>
      </div>
    </div>
  );
}

export default function DeliveryTaskChat({
  project,
  work,
  user,
  members,
  canDelegate,
  active,
  refresh,
  onMentionsRead,
  testDelivery,
}: {
  project: string;
  work: string;
  user: string;
  members: DeliveryMember[];
  canDelegate: boolean;
  active: boolean;
  refresh: number;
  onMentionsRead: () => void;
  testDelivery?: { assets: string[]; roles: DeliveryRole[] };
}) {
  const { t } = useTranslation();
  const { token } = theme.useToken();
  const [history, setHistory] = useState<DeliveryEvents>();
  const [loadError, setLoadError] = useState("");
  const [actionError, setActionError] = useState("");
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [olderBusy, setOlderBusy] = useState(false);
  const [draft, setDraft] = useState("");
  const [kind, setKind] = useState<DeliveryMessageKind>("discussion");
  const [targets, setTargets] = useState<string[]>([]);
  const [showMentions, setShowMentions] = useState(false);
  const [delegating, setDelegating] = useState(false);
  const [viewSubtasks, setViewSubtasks] = useState(false);
  const [viewTestRuns, setViewTestRuns] = useState(false);
  const [reply, setReply] = useState<DeliveryEvent>();
  const newest = useRef<number>();
  const read = useRef(0);
  const posting = useRef(false);
  const following = useRef(true);
  const previousHeight = useRef<number>();
  const scroll = useRef<HTMLDivElement>(null);
  const filePicker = useRef<HTMLInputElement>(null);
  const sendAttempt = useRef<{ body: string; id: string }>();
  const uploadAttempt = useRef<{ file: string; id: string }>();

  useEffect(() => {
    if (!active) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    async function poll() {
      let delay = POLL_MS;
      if (!document.hidden) {
        try {
          const cursor = newest.current;
          const page =
            cursor === undefined
              ? await hubApi.deliveryEvents(project, work)
              : await hubApi.deliveryNewEvents(
                  project,
                  work,
                  cursor,
                  controller.signal,
                );
          if (!live) return;
          setLoadError("");
          if (cursor === undefined || page.items.length) {
            newest.current = Math.max(
              cursor ?? 0,
              ...page.items.map((item) => item.revision),
            );
            setHistory((current) => ({
              items: mergeMessages(current?.items ?? [], page.items),
              next_before: current ? current.next_before : page.next_before,
            }));
          }
          delay = page.more_after ? 0 : POLL_MS;
        } catch (error) {
          if (!live) return;
          setLoadError(errorText(error));
          if (
            error instanceof ApiError &&
            [401, 403, 404].includes(error.status)
          ) {
            setHistory(undefined);
            newest.current = undefined;
            return;
          }
        }
      }
      if (live) timer = setTimeout(() => void poll(), delay);
    }
    void poll();
    return () => {
      live = false;
      controller.abort();
      clearTimeout(timer);
    };
  }, [project, work, active, reload, refresh]);

  const acknowledge = useCallback(() => {
    const through = newest.current;
    if (
      !through ||
      document.hidden ||
      !following.current ||
      read.current >= through
    )
      return;
    read.current = through;
    void hubApi
      .readDeliveryGroup(project, work, through)
      .then(onMentionsRead, () => {
        if (read.current === through) read.current = 0;
      });
  }, [project, work, onMentionsRead]);

  useLayoutEffect(() => {
    const element = scroll.current;
    if (!active || !element) return;
    if (previousHeight.current !== undefined) {
      element.scrollTop += element.scrollHeight - previousHeight.current;
      previousHeight.current = undefined;
    } else if (following.current) {
      element.scrollTop = element.scrollHeight;
    }
    acknowledge();
  }, [active, history, acknowledge]);

  async function perform(action: () => Promise<void>) {
    if (posting.current) return;
    posting.current = true;
    setBusy(true);
    setActionError("");
    try {
      await action();
      following.current = true;
      setReload((value) => value + 1);
    } catch (error) {
      setActionError(errorText(error));
    } finally {
      posting.current = false;
      setBusy(false);
    }
  }

  function send(text: string, to: string[], clear: boolean, delegate = false) {
    const trimmed = text.trim();
    if (!trimmed) return;
    void perform(async () => {
      const agents = specialistRoles.filter((role) =>
        to.includes(specialistTarget(role)),
      );
      const message = {
        kind:
          clear && reply
            ? ("reply" as const)
            : clear
            ? kind
            : ("discussion" as const),
        text: trimmed,
        reply_to: clear ? reply?.revision : undefined,
        mentions: to.filter(
          (person) => person !== BOT && !person.startsWith("agent:"),
        ),
        notify_bot: to.includes(BOT),
        ...(agents.length ? { agents } : {}),
        ...(delegate ? { delegate: true } : {}),
      };
      const body = JSON.stringify(message);
      if (sendAttempt.current?.body !== body)
        sendAttempt.current = { body, id: requestId() };
      await hubApi.sendDeliveryMessage(project, work, {
        ...message,
        request_id: sendAttempt.current.id,
      });
      sendAttempt.current = undefined;
      if (delegate) setDelegating(false);
      if (clear) {
        setDraft("");
        setTargets([]);
        setReply(undefined);
        setShowMentions(false);
      }
    });
  }

  function upload(file?: File) {
    if (!file) return;
    if (!file.size || file.size > 2 * 1024 * 1024) {
      setActionError(t("hub.deliveryChat.fileLimit"));
      return;
    }
    void perform(async () => {
      const identity = JSON.stringify([
        file.name,
        file.size,
        file.lastModified,
      ]);
      if (uploadAttempt.current?.file !== identity)
        uploadAttempt.current = { file: identity, id: requestId() };
      await hubApi.uploadDeliveryFile(
        project,
        work,
        file,
        uploadAttempt.current.id,
      );
      uploadAttempt.current = undefined;
    });
  }

  async function download(event: DeliveryEvent) {
    try {
      const data = await hubApi.downloadDeliveryFile(
        project,
        work,
        event.revision,
      );
      const url = URL.createObjectURL(data);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = event.attachment?.name ?? "attachment";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      setActionError(errorText(error));
    }
  }

  async function older() {
    const cursor = history?.next_before;
    if (cursor == null || olderBusy) return;
    setOlderBusy(true);
    setActionError("");
    try {
      const page = await hubApi.deliveryEvents(project, work, cursor);
      if (scroll.current) previousHeight.current = scroll.current.scrollHeight;
      setHistory(
        (current) =>
          current && {
            items: mergeMessages(current.items, page.items),
            next_before: page.next_before,
          },
      );
    } catch (error) {
      setActionError(errorText(error));
    } finally {
      setOlderBusy(false);
    }
  }

  return (
    <Space direction="vertical" size="small" style={{ width: "100%" }}>
      {loadError && (
        <Alert
          type="error"
          message={loadError}
          action={
            <Button onClick={() => setReload((value) => value + 1)}>
              {t("hub.delivery.refresh")}
            </Button>
          }
        />
      )}
      {actionError && <Alert type="error" message={actionError} />}
      {history === undefined && !loadError && <Spin />}
      {history && (
        <>
          <div
            ref={scroll}
            aria-label={t("hub.deliveryChat.title")}
            role="log"
            onScroll={() => {
              const element = scroll.current;
              following.current =
                !element ||
                element.scrollHeight -
                  element.scrollTop -
                  element.clientHeight <
                  72;
              acknowledge();
            }}
            style={{
              minHeight: 210,
              maxHeight: "min(55vh, 520px)",
              overflowY: "auto",
              border: `1px solid ${token.colorBorderSecondary}`,
              borderRadius: token.borderRadiusLG,
              padding: 12,
            }}
          >
            {history.next_before !== null && (
              <Button
                loading={olderBusy}
                type="link"
                onClick={() => void older()}
              >
                {t("hub.delivery.older")}
              </Button>
            )}
            {!history.items.length && (
              <Empty description={t("hub.deliveryChat.empty")} />
            )}
            {history.items.map((event) => (
              <GroupMessage
                key={event.revision}
                event={event}
                user={user}
                members={members}
                reply={() => setReply(event)}
                download={() => void download(event)}
              />
            ))}
          </div>
          <Space wrap>
            {canDelegate && (
              <Button
                size="small"
                type="primary"
                disabled={busy}
                onClick={() => {
                  setActionError("");
                  setDelegating(true);
                }}
              >
                {t("hub.deliveryAgents.delegate")}
              </Button>
            )}
            <Button size="small" onClick={() => setViewSubtasks(true)}>
              {t("hub.deliveryAgents.tasks")}
            </Button>
            {testDelivery && (
              <Button size="small" onClick={() => setViewTestRuns(true)}>
                {t("hub.deliveryTestRuns.title")}
              </Button>
            )}
            <Button
              size="small"
              aria-label={t("hub.deliveryChat.mention")}
              disabled={busy}
              onClick={() => setShowMentions((value) => !value)}
            >
              @
            </Button>
            <Button
              size="small"
              disabled={busy}
              onClick={() => filePicker.current?.click()}
            >
              {t("hub.deliveryChat.attach")}
            </Button>
            <input
              ref={filePicker}
              type="file"
              hidden
              aria-label={t("hub.deliveryChat.attach")}
              onChange={(event) => {
                upload(event.target.files?.[0]);
                event.target.value = "";
              }}
            />
            <Button
              size="small"
              disabled={busy}
              onClick={() => send("/status", [BOT], false)}
            >
              {t("hub.deliveryChat.status")}
            </Button>
            <Button
              size="small"
              disabled={busy}
              onClick={() => send("/blocked", [BOT], false)}
            >
              {t("hub.deliveryChat.blocked")}
            </Button>
            <Button
              size="small"
              disabled={busy}
              onClick={() => send("/report", [BOT], false)}
            >
              {t("hub.deliveryChat.report")}
            </Button>
          </Space>
          {(showMentions || targets.length > 0) && (
            <Select
              mode="multiple"
              allowClear
              showSearch
              optionFilterProp="label"
              aria-label={t("hub.deliveryChat.mention")}
              placeholder={t("hub.deliveryChat.mention")}
              value={targets}
              disabled={busy}
              maxCount={20}
              style={{ width: "100%" }}
              onChange={setTargets}
              options={[
                { value: BOT, label: `@${t("hub.deliveryChat.botName")}` },
                ...specialistRoles.map((role) => ({
                  value: specialistTarget(role),
                  label: `@${t(`hub.deliveryAgents.roles.${role}`)}`,
                })),
                ...members
                  .filter(
                    (person) =>
                      person.roles.length > 0 && person.user_id !== user,
                  )
                  .map((person) => ({
                    value: person.user_id,
                    label: `@${person.username}`,
                  })),
              ]}
            />
          )}
          {delegating && canDelegate && (
            <DelegationDialog
              busy={busy}
              error={actionError}
              specialists={specialistRoles}
              onClose={() => setDelegating(false)}
              onSubmit={(text, roles) =>
                send(text, roles.map(specialistTarget), false, true)
              }
            />
          )}
          {viewSubtasks && (
            <SubtaskList
              project={project}
              work={work}
              members={members}
              refresh={history.items.length}
              onClose={() => setViewSubtasks(false)}
            />
          )}
          {testDelivery && viewTestRuns && (
            <DeliveryTestRuns
              project={project}
              work={work}
              assets={testDelivery.assets}
              roles={testDelivery.roles}
              refresh={newest.current ?? 0}
              newRequestId={requestId}
              onClose={() => setViewTestRuns(false)}
              onStarted={() => setReload((value) => value + 1)}
            />
          )}
          {reply && (
            <Alert
              type="info"
              closable
              onClose={() => setReply(undefined)}
              message={t("hub.delivery.replyTo", {
                revision: reply.revision,
                name:
                  reply.actor_id === BOT
                    ? t("hub.deliveryChat.botName")
                    : reply.actor_name,
              })}
            />
          )}
          <Input.TextArea
            rows={3}
            maxLength={4000}
            disabled={busy}
            aria-label={t("hub.delivery.message")}
            placeholder={t("hub.delivery.message")}
            value={draft}
            onChange={(event) => {
              setDraft(event.target.value);
              if (event.target.value.endsWith("@")) setShowMentions(true);
            }}
            onPressEnter={(event) => {
              if (
                (event.ctrlKey || event.metaKey) &&
                !event.nativeEvent.isComposing
              ) {
                event.preventDefault();
                send(draft, targets, true);
              }
            }}
          />
          <Space wrap>
            {!reply && (
              <Select<DeliveryMessageKind>
                value={kind}
                onChange={setKind}
                disabled={busy}
                aria-label={t("hub.delivery.messageKind")}
                options={(["discussion", "question", "feedback"] as const).map(
                  (value) => ({
                    value,
                    label: t(`hub.delivery.events.${value}`),
                  }),
                )}
              />
            )}
            <Button
              type="primary"
              loading={busy}
              disabled={!draft.trim()}
              onClick={() => send(draft, targets, true)}
            >
              {t("hub.delivery.send")}
            </Button>
          </Space>
        </>
      )}
    </Space>
  );
}
