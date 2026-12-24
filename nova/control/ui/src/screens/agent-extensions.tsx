/* What one agent can reach beyond its own tools: MCP servers and runtime plugins.
 *
 * Both are capabilities the runtime already ships. This screen grants them per agent; it
 * does not invent either, and every row comes from the runtime's own catalogue.
 *
 * **Granting is not the same as working, and the screen says which.** Most catalogue
 * servers authenticate with OAuth — a browser consent on the host that the Control Centre
 * cannot perform. A granted OAuth server is configured and uncallable until somebody runs
 * `hermes mcp login`, so it is labelled that way rather than given a green tick.
 *
 * **Saved is not the same as applied.** The grant is written to the bundle; the profile is
 * written by apply. Both are reported, as everywhere else in this Control Centre.
 *
 * **A plugin has three states, not two.** A bundled backend loads unless it is disabled, so
 * "not listed" and "disabled" are genuinely different answers for it. A checkbox would make
 * one of them unreachable.
 */

import * as React from "react";
import {
  AlertTriangle, Blocks, Check, ExternalLink, KeyRound, Loader2, Plug, Search, ShieldAlert,
} from "lucide-react";

import { Monogram, Segmented } from "@/components/catalog";
import { GlassCard, GlassPanel, SectionHeader, StatusPill } from "@/components/glass";
import { Tabs } from "@/components/tabs";
import { post } from "@/lib/api";
import { usePanel } from "@/lib/hooks";
import { phrase, spelled } from "@/lib/naming";

type Credential = { name: string; prompt: string; required: boolean; secret: boolean };
type Server = {
  id: string; description: string; source: string; transport: string; auth: string;
  url: string; installs: boolean; toolset: string; needs_interactive_auth: boolean;
  credentials: Credential[]; granted: boolean;
};
type Plugin = {
  id: string; name: string; description: string; kind: string; source: string;
  version: string; tools: string[]; credentials: Credential[];
  state: "enable" | "disable" | "default"; loads_by_default: boolean;
};
type Applied = {
  known: boolean; mcp: string[]; enabled: string[]; disabled: string[]; detail: string;
};
type Payload = {
  agent_id: string; mcp: Server[]; plugins: Plugin[];
  granted: { mcp: string[]; enable: string[]; disable: string[] };
  applied: Applied; detail: string;
};

type Result =
  | { kind: "idle" }
  | { kind: "busy"; what: string }
  | { kind: "done"; message: string; warning: string }
  | { kind: "error"; message: string };

const STATES: { id: Plugin["state"]; label: string }[] = [
  { id: "default", label: "Default" },
  { id: "enable", label: "On" },
  { id: "disable", label: "Off" },
];

export function AgentExtensions({ agentId }: { agentId: string }) {
  const [nonce, setNonce] = React.useState(0);
  const loaded = usePanel<Payload>(
    `/agents/${encodeURIComponent(agentId)}/extensions`, 0, nonce,
  );
  const [result, setResult] = React.useState<Result>({ kind: "idle" });

  const busy = result.kind === "busy";

  async function act(what: string, path: string, body: Record<string, unknown>) {
    if (busy) return;
    setResult({ kind: "busy", what });
    try {
      const response: any = await post(`/agents/${encodeURIComponent(agentId)}/${path}`, body);
      const runtime = response?.runtime ?? {};
      const warnings: string[] = runtime?.warnings ?? [];
      // Only the warnings about THIS agent, and only the ones about extensions. The apply
      // report covers every agent in the tenant, and showing an operator a note about
      // somebody else's missing model key after they clicked a toggle here is noise.
      const mine = warnings.filter(
        (w) => w.startsWith(`${agentId}:`) && /MCP|plugin|mcp/.test(w),
      );
      setResult({
        kind: "done",
        message: runtime?.applied ? "Saved and applied" : "Saved",
        warning: mine.length ? mine[0].replace(`${agentId}: `, "") : "",
      });
      setNonce((n) => n + 1);
    } catch (cause) {
      setResult({
        kind: "error",
        message: cause instanceof Error ? cause.message : "the request did not complete",
      });
    }
  }

  if (loaded.state === "loading") {
    return <GlassPanel className="p-5"><p className="text-ink-faint text-[13px]">reading…</p></GlassPanel>;
  }
  if (loaded.state === "forbidden") {
    return <GlassPanel className="p-5"><p className="text-ink-muted text-[13px]">Not visible to your role.</p></GlassPanel>;
  }
  if (loaded.state === "error") {
    return (
      <GlassPanel className="p-5">
        <p className="text-blocked text-[13px]"><b>Extensions could not be read.</b> {loaded.message}</p>
      </GlassPanel>
    );
  }

  const data = loaded.data;

  return (
    <div className="space-y-5">
      {result.kind === "error" ? (
        <GlassPanel className="border-blocked/30 p-3">
          <p className="text-blocked flex items-start gap-1.5 text-[12.5px]">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            <span><b>Nothing changed.</b> {result.message}</span>
          </p>
        </GlassPanel>
      ) : null}
      {result.kind === "done" ? (
        <GlassPanel className="p-3">
          <p className="text-running flex items-center gap-1.5 text-[12.5px]">
            <Check className="size-3.5" /> {result.message}
          </p>
          {result.warning ? (
            <p className="text-waiting mt-1 flex items-start gap-1.5 text-[12px]">
              <AlertTriangle className="mt-0.5 size-3 shrink-0" /> {result.warning}
            </p>
          ) : null}
        </GlassPanel>
      ) : null}

      <ServersPanel
        data={data} busy={busy ? result.what : ""}
        onGrant={(server, granted) => void act(server, "mcp", { server, granted })}
      />
      <PluginsPanel
        plugins={data.plugins} busy={busy}
        onSet={(plugin, state) => void act(plugin, "plugins", { plugin, state })}
      />
    </div>
  );
}

/** How many of the catalogue to show before somebody asks for the rest: enough to see what
 *  kind of thing is on offer, few enough that search stays the obvious next step. */
const FIRST = 9;

const ACCESS = [
  { id: "all", label: "All" },
  { id: "open", label: "No sign-in needed" },
  { id: "account", label: "Needs an account" },
] as const;
type Access = (typeof ACCESS)[number]["id"];

const needsAccount = (s: Server) => s.needs_interactive_auth || s.credentials.length > 0;

function matching(servers: Server[], needle: string, access: Access) {
  return servers.filter((s) =>
    !s.granted
    && (access === "all" || needsAccount(s) === (access === "account"))
    && `${s.id} ${spelled(s.id, s.description)} ${s.description}`.toLowerCase().includes(needle));
}

function ServersPanel({
  data, busy, onGrant,
}: { data: Payload; busy: string; onGrant: (server: string, granted: boolean) => void }) {
  const [filter, setFilter] = React.useState("");
  const [access, setAccess] = React.useState<Access>("all");
  const [showAll, setShowAll] = React.useState(false);

  const needle = filter.trim().toLowerCase();
  const granted = data.mcp.filter((s) => s.granted);
  const rest = matching(data.mcp, needle, access);
  const visible = showAll || needle ? rest : rest.slice(0, FIRST);

  return (
    <GlassPanel className="p-5">
      <SectionHeader
        icon={Plug} title="MCP servers"
        detail={`${granted.length} granted of ${data.mcp.length} in this runtime's catalogue`}
      />
      <p className="text-ink-faint mb-4 max-w-[78ch] text-[12.5px] leading-relaxed">
        A server's tools arrive as a toolset named <span className="font-mono">mcp-&lt;server&gt;</span> and
        follow this deployment's policy like every other tool. Your agent's data flows through
        each one, so only servers in this catalogue can be granted.
      </p>

      {granted.length ? (
        <ul className="mb-5 space-y-2.5">
          {granted.map((server) => (
            <li key={server.id}>
              <GrantedServer
                server={server} applied={data.applied} busy={busy}
                onRevoke={() => onGrant(server.id, false)}
              />
            </li>
          ))}
        </ul>
      ) : null}

      <div className="mb-3 flex flex-wrap items-center gap-2.5">
        <div className="relative min-w-[220px] flex-1">
          <Search aria-hidden className="text-ink-faint pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2" />
          <input
            type="search" value={filter} onChange={(e) => setFilter(e.target.value)}
            placeholder={`Search ${data.mcp.length} servers`} aria-label="Search MCP servers"
            className="border-glass-border bg-glass text-ink w-full rounded-lg border py-2 pr-3 pl-9 text-[13px]"
          />
        </div>
        <Segmented label="Sign-in" options={ACCESS} value={access} onChange={setAccess} />
      </div>

      {visible.length ? (
        <ul className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-3">
          {visible.map((server) => (
            <ServerCard
              key={server.id} server={server} busy={busy}
              onGrant={() => onGrant(server.id, true)}
            />
          ))}
        </ul>
      ) : (
        <p className="text-ink-muted py-6 text-center text-[13px]">
          {needle ? `Nothing here matches “${filter}”.` : "Nothing left to grant here."}
        </p>
      )}

      {!needle && rest.length > FIRST ? (
        <button
          type="button" onClick={() => setShowAll((v) => !v)} aria-expanded={showAll}
          className="btn mt-4 rounded-lg px-3 py-1.5 text-[12.5px] font-semibold"
        >
          {showAll ? "Show fewer" : `Show all ${rest.length}`}
        </button>
      ) : null}

      {data.detail ? (
        <p className="text-waiting mt-3 flex items-start gap-1.5 text-[12px]">
          <AlertTriangle className="mt-0.5 size-3 shrink-0" /> {data.detail}
        </p>
      ) : null}
    </GlassPanel>
  );
}

function hostOf(url: string) {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

function Documentation({ server, name }: { server: Server; name: string }) {
  return server.source ? (
    <a
      href={server.source} target="_blank" rel="noreferrer noopener"
      aria-label={`${name} documentation`} title="Documentation"
      className="text-ink-faint hover:text-ink inline-grid size-6 shrink-0 place-items-center transition-colors"
    >
      <ExternalLink className="size-3.5" />
    </a>
  ) : null;
}

/** One server on offer. Where the data goes is on the card itself, not behind a click: it is
 *  the part of this decision that cannot be taken back. */
function ServerCard({
  server, busy, onGrant,
}: { server: Server; busy: string; onGrant: () => void }) {
  const name = spelled(server.id, server.description);
  return (
    <li className="flex">
      <GlassCard interactive={false} className="tile flex w-full flex-col rounded-lg p-3.5">
        <div className="flex items-center gap-3">
          <Monogram name={name} />
          <div className="min-w-0 flex-1">
            <h3 className="text-ink truncate text-[13.5px] font-semibold">{name}</h3>
            {server.url ? (
              <p className="text-ink-faint truncate text-[11.5px]" title={`Data goes to ${server.url}`}>
                {hostOf(server.url)}
              </p>
            ) : null}
          </div>
          <Documentation server={server} name={name} />
        </div>
        <p className="text-ink-muted mt-2.5 mb-3 line-clamp-2 flex-1 text-[12.5px] leading-snug">
          {server.description}
        </p>
        <div className="flex items-center gap-2">
          <span className="text-ink-faint flex min-w-0 flex-1 items-center gap-1.5 text-[11.5px]">
            {server.installs ? (
              <><AlertTriangle className="text-blocked size-3 shrink-0" /> Host install required</>
            ) : needsAccount(server) ? (
              <><KeyRound className="size-3 shrink-0" /> Needs an account</>
            ) : (
              <><Check className="text-running size-3 shrink-0" /> No sign-in needed</>
            )}
          </span>
          <button
            type="button" disabled={Boolean(busy)} onClick={onGrant} aria-label={`Grant ${name}`}
            className="btn btn-offer rounded-lg px-3 py-1.5 text-[12px] font-semibold disabled:opacity-40"
          >
            {busy === server.id ? <Loader2 className="size-3.5 animate-spin" /> : "Grant"}
          </button>
        </div>
      </GlassCard>
    </li>
  );
}

function GrantedServer({
  server, applied, busy, onRevoke,
}: { server: Server; applied: Applied; busy: string; onRevoke: () => void }) {
  const name = spelled(server.id, server.description);
  const live = applied.known && applied.mcp.includes(server.id);
  return (
    <GlassCard interactive={false} className="tile tile-on flex flex-wrap items-start gap-3 rounded-lg p-3.5">
      <Monogram name={name} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-ink text-[13.5px] font-semibold">{name}</h3>
          {live
            ? <StatusPill state="running">Applied</StatusPill>
            : <StatusPill state="waiting">Saved, not applied</StatusPill>}
          {server.needs_interactive_auth ? (
            <StatusPill state="waiting">Needs authorization</StatusPill>
          ) : null}
          {server.installs ? <StatusPill state="blocked">Host install required</StatusPill> : null}
        </div>
        <p className="text-ink-muted mt-1 text-[12.5px] leading-relaxed">{server.description}</p>
        <p className="text-ink-faint mt-1 text-[12px] leading-relaxed">
          {server.transport === "http" && server.url ? (
            <>Data goes to <span className="font-mono">{server.url}</span>. </>
          ) : null}
          Tools arrive as <span className="font-mono">{server.toolset}</span>.
          {server.needs_interactive_auth ? (
            <> Authorize it on the host with{" "}
              <span className="font-mono">hermes mcp login {server.id}</span>. Until then it
              is configured but cannot be called.</>
          ) : null}
          {server.credentials.length ? (
            <> Set <span className="font-mono">
              {server.credentials.map((c) => c.name).join(", ")}
            </span> under Channels → Credentials.</>
          ) : null}
        </p>
      </div>
      <Documentation server={server} name={name} />
      <button
        type="button" disabled={Boolean(busy)} onClick={onRevoke} aria-label={`Revoke ${name}`}
        className="btn btn-danger shrink-0 rounded-lg px-3 py-1.5 text-[12px] font-semibold disabled:opacity-40"
      >
        {busy === server.id ? <Loader2 className="size-3.5 animate-spin" /> : "Revoke"}
      </button>
    </GlassCard>
  );
}

const GROUPS: Record<string, string> = {
  changed: "Changed", web: "Web search", image_gen: "Images", video_gen: "Video",
  dashboard_auth: "Dashboard sign-in", other: "Other",
};

/** Plugins by what they do. The runtime names them "web/exa", so the first half is already
 *  the answer; a group of one is not worth a tab and joins "Other". Anything this agent has
 *  set for itself is gathered first, because that is what somebody comes here to check. */
function grouped(plugins: Plugin[]) {
  const groups = new Map<string, Plugin[]>();
  for (const plugin of plugins) {
    const kind = plugin.id.includes("/") ? plugin.id.split("/")[0] : "other";
    const shared = plugins.filter((p) => p.id.startsWith(`${kind}/`)).length > 1;
    const key = shared ? kind : "other";
    groups.set(key, [...(groups.get(key) ?? []), plugin]);
  }
  const changed = plugins.filter((p) => p.state !== "default");
  const sorted = [...groups].sort(([a, x], [b, y]) =>
    Number(a === "other") - Number(b === "other") || y.length - x.length);
  return changed.length ? [["changed", changed] as const, ...sorted] : sorted;
}

function PluginsPanel({
  plugins, busy, onSet,
}: { plugins: Plugin[]; busy: boolean; onSet: (id: string, state: Plugin["state"]) => void }) {
  const groups = grouped(plugins);
  // Settled when the tab opens: a first change must not whisk the reader off to "Changed".
  const [chosen, setChosen] = React.useState(() => groups[0]?.[0] ?? "");
  // Reverting the last change removes the "Changed" group from under the reader.
  const [group, shown] = groups.find(([id]) => id === chosen) ?? groups[0] ?? ["", []];

  return (
    <GlassPanel className="p-5">
      <SectionHeader
        icon={Blocks} title="Plugins" detail={`${plugins.length} available to this runtime`}
      />
      <p className="text-ink-faint mb-4 max-w-[78ch] text-[12.5px] leading-relaxed">
        Default is what the runtime does on its own: a bundled provider loads, everything
        else stays off. Channels are plugins too, and are set up on the Channels tab.
      </p>
      {groups.length ? (
        <Tabs
          label="Plugin groups" value={group} onChange={setChosen}
          tabs={groups.map(([id, list]) => ({ id, label: GROUPS[id] ?? phrase(id), count: list.length }))}
        />
      ) : null}
      <ul key={group} className="mt-3.5 grid grid-cols-1 gap-2.5 lg:grid-cols-2">
        {shown.map((plugin) => (
          <PluginCard key={plugin.id} plugin={plugin} busy={busy}
                      onSet={(state) => onSet(plugin.id, state)} />
        ))}
      </ul>
    </GlassPanel>
  );
}

function PluginStatus({ plugin }: { plugin: Plugin }) {
  if (plugin.state === "disable") return <StatusPill state="blocked">Off for this agent</StatusPill>;
  if (plugin.state === "enable") return <StatusPill state="running">On for this agent</StatusPill>;
  return plugin.loads_by_default
    ? <StatusPill state="running">Loads by default</StatusPill>
    : <StatusPill state="neutral">Off by default</StatusPill>;
}

function PluginCard({
  plugin, busy, onSet,
}: { plugin: Plugin; busy: boolean; onSet: (state: Plugin["state"]) => void }) {
  const [open, setOpen] = React.useState(false);
  const name = spelled(plugin.id.split("/").pop() ?? plugin.id, plugin.description);
  const long = plugin.description.length > 130;
  return (
    <li className="flex">
      <GlassCard interactive={false} className="tile flex w-full flex-col rounded-lg p-3.5">
        <div className="flex flex-wrap items-center gap-3">
          <Monogram name={name} />
          <div className="min-w-0 flex-1">
            <h3 className="text-ink truncate text-[13.5px] font-semibold">{name}</h3>
            <p className="text-ink-faint truncate font-mono text-[11px]">{plugin.id}</p>
          </div>
          <PluginStatus plugin={plugin} />
        </div>
        <p className={`text-ink-muted mt-2.5 text-[12.5px] leading-snug ${open ? "" : "line-clamp-2"}`}>
          {plugin.description}
        </p>
        {long ? (
          <button
            type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)}
            className="text-ink-faint hover:text-ink mt-1 self-start text-[12px] font-semibold transition-colors"
          >
            {open ? "Less" : "More"}
          </button>
        ) : null}
        {plugin.credentials.length ? (
          <p className="text-ink-faint mt-2 flex items-start gap-1.5 text-[11.5px]">
            <ShieldAlert className="mt-0.5 size-3 shrink-0" />
            <span className="min-w-0 break-words">Needs <span className="font-mono break-all">
              {plugin.credentials.map((c) => c.name).join(", ")}
            </span> on the host.</span>
          </p>
        ) : null}
        <div className="mt-auto flex pt-3">
          <Segmented label={`${name} state`} options={STATES} value={plugin.state}
                     disabled={busy} onChange={onSet} />
        </div>
      </GlassCard>
    </li>
  );
}
