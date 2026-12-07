import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import { api, type GuardrailRuleSets, type KeyRow, type WorkspaceDetail } from "../lib/api";
import { useAuth } from "../lib/auth";
import { keyStatus } from "../lib/keyOptions";
import { readRemembered, writeRemembered } from "../lib/remembered";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { InlineAlert } from "../components/ui/InlineAlert";
import type { PanelStatus } from "../components/ui/PanelState";
import { PageHeader } from "../components/ui/PageHeader";
import { Tab, TabList, TabPanel, Tabs } from "../components/ui/Tabs";
import { ContentLoggingCard } from "./workspace/ContentLoggingCard";
import { GuardrailsTab } from "./workspace/guardrails/GuardrailsTab";
import { KeysTab } from "./workspace/KeysTab";
import { MembersCard } from "./workspace/MembersCard";
import { ProvidersCard } from "./workspace/ProvidersCard";
import { SettingsCard } from "./workspace/SettingsCard";

const TABS = ["keys", "guardrails", "providers", "team", "settings"] as const;
type TabId = (typeof TABS)[number];

const TAB_MEMORY = "workspace-tab";

/** The tab is in the address (?tab=), so a plain click on "Workspace" in the menu would land on Keys. This opens the
 *  tab the person was last on, the first time the page opens without one. A link with its own ?tab= is left alone. */
export function Workspace() {
  const [params] = useSearchParams();
  const settled = useRef(false);
  if (!settled.current) {
    const saved = readRemembered(TAB_MEMORY);
    if (!params.has("tab") && saved !== "keys" && TABS.some((t) => t === saved)) {
      return <Navigate to={{ search: `?tab=${saved}` }} replace />;
    }
    settled.current = true;
  }
  return <WorkspacePage />;
}

function WorkspacePage() {
  const { isWorkspaceAdmin, loading } = useAuth();
  const [params, setParams] = useSearchParams();
  const [ws, setWs] = useState<WorkspaceDetail | null>(null);
  const [keys, setKeys] = useState<KeyRow[]>([]);
  const [defaultCap, setDefaultCap] = useState<number | null>(null); // no default limit
  const [ruleSets, setRuleSets] = useState<GuardrailRuleSets | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Whether each fetch has come back once. A later refresh keeps showing what it has instead of going back to loading.
  const [wsLoaded, setWsLoaded] = useState(false);
  const [keysLoaded, setKeysLoaded] = useState(false);

  // The tab is in the URL (?tab=), so a section can be linked to and survives a reload. Keys is the default.
  const asked = params.get("tab");
  const tab: TabId = TABS.find((t) => t === asked) ?? "keys";
  const setTab = (next: TabId) => setParams(next === "keys" ? {} : { tab: next });
  useEffect(() => writeRemembered(TAB_MEMORY, tab), [tab]);

  const refresh = useCallback(() => {
    setError(null);
    api
      .getWorkspace()
      .then((w) => {
        setWs(w);
        setWsLoaded(true);
      })
      .catch((e: Error) => setError(e.message));
    api
      .listKeys()
      .then((k) => {
        setKeys(k);
        setKeysLoaded(true);
      })
      .catch((e: Error) => setError(e.message));
    api.getAccount().then((a) => setDefaultCap(a.live_cap_default_usd)).catch(() => {});
    // content rules are secondary here: if they cannot be loaded the keys page still works without them
    Promise.resolve()
      .then(() => api.guardrails.ruleSets())
      .then(setRuleSets)
      .catch(() => {});
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  if (loading) {
    return <div className="mx-auto max-w-md p-6 text-sm text-fg-muted">Loading…</div>;
  }
  if (!isWorkspaceAdmin) return <Navigate to="/dashboard" replace />;

  const providers = ws?.providers ?? [];
  const configured = providers.filter((p) => p.configured).map((p) => p.provider);
  const members = (ws?.members ?? []).filter((m) => m.role === "member");
  const activeCount = keys.filter((k) => keyStatus(k) === "active").length;
  const keysStatus: PanelStatus = wsLoaded && keysLoaded ? "ready" : error ? "error" : "loading";

  return (
    <div>
      <PageHeader
        title={ws?.name ?? "Workspace"}
        description={
          <Badge variant="brand" className="align-middle">
            Workspace Admin
          </Badge>
        }
      />

      {error && (
        <InlineAlert
          tone="error"
          title="Couldn't load the workspace"
          className="mb-4"
          action={
            <Button size="sm" onClick={refresh}>
              Retry
            </Button>
          }
        >
          {error}
        </InlineAlert>
      )}

      <Tabs value={tab} onValueChange={(v) => setTab(v as TabId)}>
        <TabList aria-label="Workspace sections">
          <Tab value="keys" count={keys.length ? activeCount : undefined}>
            Keys
          </Tab>
          <Tab value="guardrails" count={ruleSets?.items.length || undefined}>
            Guardrails
          </Tab>
          <Tab value="providers">Providers</Tab>
          <Tab value="team" count={(ws?.members ?? []).length || undefined}>
            Team
          </Tab>
          <Tab value="settings">Settings</Tab>
        </TabList>

        <TabPanel value="keys">
          <KeysTab
            ws={ws}
            keys={keys}
            configured={configured}
            members={members}
            refresh={refresh}
            onError={setError}
            onTab={setTab}
            ruleSets={ruleSets}
            status={keysStatus}
          />
        </TabPanel>
        <TabPanel value="guardrails" className="max-w-4xl">
          <GuardrailsTab keys={keys} onChange={refresh} />
        </TabPanel>
        <TabPanel value="providers" className="max-w-5xl">
          <ProvidersCard providers={providers} defaultCap={defaultCap} onChange={refresh} />
        </TabPanel>
        <TabPanel value="team" className="max-w-3xl">
          {ws && <MembersCard ws={ws} onChange={refresh} />}
        </TabPanel>
        <TabPanel value="settings" className="max-w-3xl space-y-4">
          {ws && <ContentLoggingCard ws={ws} onChange={refresh} />}
          {ws && <SettingsCard ws={ws} onChange={refresh} />}
        </TabPanel>
      </Tabs>
    </div>
  );
}
