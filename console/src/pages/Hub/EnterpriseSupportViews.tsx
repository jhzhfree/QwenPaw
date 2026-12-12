import { useRef, useState } from "react";
import { Alert, Button, Card, Input, Popconfirm, Select, Space } from "antd";
import { useTranslation } from "react-i18next";

import {
  hubApi,
  type HubSupportFilters,
  type HubSupportView,
} from "../../api/modules/hub";
import { useSupportAction } from "./EnterpriseSupportWorkflow";

export default function EnterpriseSupportViews({
  admin,
  filters,
  disabled,
  validFilters,
  apply,
}: {
  admin: boolean;
  filters: HubSupportFilters;
  disabled: boolean;
  validFilters: boolean;
  apply: (filters: HubSupportFilters) => void;
}) {
  const { t } = useTranslation();
  const { busy, error, run } = useSupportAction();
  const [items, setItems] = useState<HubSupportView[]>();
  const [selectedId, setSelectedId] = useState<string>();
  const [name, setName] = useState("");
  const creation = useRef<{ fingerprint: string; id: string } | undefined>(
    undefined,
  );
  const selected = items?.find((view) => view.view_id === selectedId);
  const locked = disabled || busy;
  const validName = name.trim().length > 0;

  function load() {
    void run(async () => {
      const next = (await hubApi.supportViews(admin)).items;
      setItems(next);
      const current = next.find((view) => view.view_id === selectedId);
      setSelectedId(current?.view_id);
      setName(current?.name ?? "");
    });
  }

  function save(replace?: HubSupportView) {
    if (locked || !validFilters || !validName) return;
    void run(async () => {
      const label = name.trim();
      const fingerprint = JSON.stringify([label, filters]);
      let key = replace?.view_id;
      if (!key) {
        if (creation.current?.fingerprint !== fingerprint) {
          creation.current = { fingerprint, id: crypto.randomUUID() };
        }
        key = creation.current.id;
      }
      const saved = await hubApi.saveSupportView(admin, key, {
        name: label,
        revision: replace?.revision ?? 0,
        filters,
      });
      if (!replace) creation.current = undefined;
      setItems((current) =>
        [...(current ?? []).filter((view) => view.view_id !== key), saved].sort(
          (a, b) => a.name.localeCompare(b.name),
        ),
      );
      setSelectedId(saved.view_id);
      setName(saved.name);
    });
  }

  function remove(view: HubSupportView) {
    void run(async () => {
      await hubApi.deleteSupportView(admin, view.view_id, view.revision);
      setItems(
        (current) => current?.filter((item) => item.view_id !== view.view_id),
      );
      setSelectedId(undefined);
      setName("");
    });
  }

  return (
    <Card size="small" title={t("hub.support.views.title")}>
      <Space direction="vertical" style={{ width: "100%" }}>
        <Space wrap>
          <Button disabled={locked} onClick={load}>
            {t("hub.support.views.load")}
          </Button>
          {items && (
            <>
              <Select<string>
                aria-label={t("hub.support.views.choose")}
                placeholder={t("hub.support.views.choose")}
                notFoundContent={t("hub.support.views.empty")}
                allowClear
                disabled={locked}
                value={selectedId}
                options={items.map((view) => ({
                  value: view.view_id,
                  label: view.name,
                }))}
                onChange={(id) => {
                  setSelectedId(id);
                  setName(
                    items.find((view) => view.view_id === id)?.name ?? "",
                  );
                }}
              />
              {selected && (
                <Button
                  disabled={locked}
                  onClick={() => apply(selected.filters)}
                >
                  {t("hub.support.views.apply")}
                </Button>
              )}
              <Input
                aria-label={t("hub.support.views.name")}
                placeholder={t("hub.support.views.name")}
                disabled={locked}
                maxLength={48}
                value={name}
                onChange={(event) => setName(event.target.value)}
              />
              <Button
                disabled={locked || !validName || !validFilters}
                onClick={() => save()}
              >
                {t("hub.support.views.save")}
              </Button>
              {selected && (
                <>
                  <Button
                    disabled={locked || !validName || !validFilters}
                    onClick={() => save(selected)}
                  >
                    {t("hub.support.views.replace")}
                  </Button>
                  <Popconfirm
                    title={t("hub.support.views.confirmDelete")}
                    onConfirm={() => remove(selected)}
                  >
                    <Button disabled={locked}>
                      {t("hub.support.views.delete")}
                    </Button>
                  </Popconfirm>
                </>
              )}
            </>
          )}
        </Space>
        {error && <Alert type="error" message={error} />}
      </Space>
    </Card>
  );
}
