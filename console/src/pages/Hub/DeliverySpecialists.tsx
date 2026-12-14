import { useEffect, useState } from "react";
import {
  Alert,
  Empty,
  Form,
  Input,
  List,
  Modal,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  hubApi,
  type DeliveryMember,
  type DeliverySpecialistRole,
  type DeliverySubtask,
} from "../../api/modules/hub";

export function SubtaskStatus({
  task,
  members,
}: {
  task: DeliverySubtask;
  members: DeliveryMember[];
}) {
  const { t } = useTranslation();
  const person = members.find((member) => member.user_id === task.assignee_id);
  return (
    <Space wrap size={[5, 2]}>
      <Tag
        color={
          {
            queued: "default",
            running: "processing",
            delivered: "success",
            blocked: "warning",
          }[task.state]
        }
      >
        {t(`hub.deliveryAgents.states.${task.state}`)}
      </Tag>
      <Typography.Text type="secondary">
        #{task.subtask_id.slice(0, 8)}
      </Typography.Text>
      <Typography.Text type="secondary">
        {t("hub.deliveryAgents.assignee", {
          name: person?.username ?? t("hub.delivery.unassigned"),
        })}
      </Typography.Text>
      {task.reason && (
        <Typography.Text>
          {t(`hub.deliveryAgents.reasons.${task.reason}`)}
        </Typography.Text>
      )}
    </Space>
  );
}

export function DelegationDialog({
  busy,
  error,
  specialists,
  onClose,
  onSubmit,
}: {
  busy: boolean;
  error: string;
  specialists: DeliverySpecialistRole[];
  onClose: () => void;
  onSubmit: (text: string, roles: DeliverySpecialistRole[]) => void;
}) {
  const { t } = useTranslation();
  const [form] = Form.useForm<{
    text: string;
    roles: DeliverySpecialistRole[];
  }>();
  return (
    <Modal
      open
      title={t("hub.deliveryAgents.delegate")}
      closable={!busy}
      maskClosable={!busy}
      keyboard={!busy}
      onCancel={onClose}
      okText={t("hub.deliveryAgents.dispatch")}
      confirmLoading={busy}
      cancelButtonProps={{ disabled: busy }}
      onOk={() => form.submit()}
    >
      {error && <Alert type="error" message={error} />}
      <Form
        form={form}
        layout="vertical"
        disabled={busy}
        initialValues={{ roles: specialists }}
        onFinish={({ text, roles }) => onSubmit(text, roles)}
      >
        <Form.Item
          name="text"
          label={t("hub.deliveryAgents.brief")}
          rules={[{ required: true, whitespace: true }]}
        >
          <Input.TextArea rows={4} maxLength={4000} />
        </Form.Item>
        <Form.Item
          name="roles"
          label={t("hub.deliveryAgents.specialists")}
          rules={[{ required: true, type: "array", min: 1 }]}
        >
          <Select
            mode="multiple"
            options={specialists.map((role) => ({
              value: role,
              label: t(`hub.deliveryAgents.roles.${role}`),
            }))}
          />
        </Form.Item>
      </Form>
      <Typography.Text type="secondary">
        {t("hub.deliveryAgents.order")}
      </Typography.Text>
    </Modal>
  );
}

export function SubtaskList({
  project,
  work,
  refresh,
  members,
  onClose,
}: {
  project: string;
  work: string;
  refresh: number;
  members: DeliveryMember[];
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [items, setItems] = useState<DeliverySubtask[]>();
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    void hubApi.deliverySubtasks(project, work).then(
      ({ items: found }) => {
        if (active) {
          setItems(found);
          setError("");
        }
      },
      (failure: Error) => {
        if (active) {
          setItems(undefined);
          setError(failure.message);
        }
      },
    );
    return () => {
      active = false;
    };
  }, [project, work, refresh]);

  return (
    <Modal
      open
      title={t("hub.deliveryAgents.tasks")}
      footer={null}
      onCancel={onClose}
    >
      {error && <Alert type="error" message={error} />}
      {!items && !error && <Spin />}
      {items && (
        <List
          dataSource={items}
          locale={{
            emptyText: <Empty description={t("hub.deliveryAgents.empty")} />,
          }}
          rowKey="subtask_id"
          renderItem={(task) => (
            <List.Item>
              <List.Item.Meta
                title={t(`hub.deliveryAgents.roles.${task.role}`)}
                description={<SubtaskStatus task={task} members={members} />}
              />
            </List.Item>
          )}
        />
      )}
    </Modal>
  );
}
