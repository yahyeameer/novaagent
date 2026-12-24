import { ArrowRight, Plus } from "lucide-react";
import type { State } from "@/components/glass";
import { MetricCard } from "@/components/panel";
import { WorkforceMap } from "@/components/workforce-map";
import { plural, type Loaded } from "@/lib/api";
import type { Agent, Channel, KnowledgeSource, Task } from "./types";

/** The first thing anyone sees: one sentence that says whether they are needed, the
 *  workforce drawn beside it, and the four figures under both. */
export function OverviewHero({
  agents, tasks, channels, knowledge, go,
}: {
  agents: Loaded<{ agents: Agent[] }>; tasks: Loaded<{ tasks: Task[] }>;
  channels: Loaded<{ channels: Channel[] }>; knowledge: KnowledgeSource[];
  go: (route: string) => void;
}) {
  const agentRows = agents.state === "ok" ? agents.data.agents : [];
  const channelRows = channels.state === "ok" ? channels.data.channels : [];
  const taskRows = tasks.state === "ok" ? tasks.data.tasks : [];
  const held = taskRows.filter((t) => t.needs_attention);
  const running = taskRows.filter((t) => ["running", "ready"].includes(String(t.runtime_status)));
  const connected = channelRows.filter((c) => c.status === "connected");

  const stateOf = (agent: Agent): State =>
    agent.enabled === false ? "neutral"
    : held.some((t) => t.agent_id === agent.id) ? "waiting"
    : running.some((t) => t.agent_id === agent.id) ? "running"
    : "neutral";

  // Unknown is said as unknown. "All clear" over a board that could not be read would be
  // the most expensive sentence on the page.
  const [headline, detail] =
    tasks.state === "loading" ? ["Reading the board…", "Checking what your workforce is doing."]
    : tasks.state !== "ok" ? ["The board could not be read", "What is running, and what is waiting on you, is unknown right now."]
    : held.length ? [
        `${plural(held.length, "decision")} ${held.length === 1 ? "is" : "are"} waiting on you`,
        running.length ? `Everything else is moving: ${plural(running.length, "task")} in progress.`
          : "Nothing else is running.",
      ]
    : running.length ? [`${plural(running.length, "task")} in progress`, "Nothing needs you right now."]
    : ["Nothing needs you right now", "Your workforce is idle and ready for work."];

  return (
    <section aria-label="Workforce status" className="stage stage-hero grain rounded-[22px] p-5 sm:p-7">
      <div className="grid items-center gap-x-10 gap-y-7 xl:grid-cols-[minmax(250px,0.62fr)_1.38fr]">
        <div>
          <h2 className="text-[30px] leading-[1.12] font-bold tracking-[-0.03em] text-balance sm:text-[36px]">
            {headline}
          </h2>
          <p className="text-ink-muted mt-3 max-w-[38ch] text-[14.5px] leading-relaxed">{detail}</p>
          <div className="mt-6 flex flex-wrap gap-2.5">
            {held.length ? (
              <button type="button" onClick={() => go("approvals")}
                className="btn btn-primary group inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-[13px] font-bold">
                Review now
                <ArrowRight className="size-4 transition-transform group-hover:translate-x-0.5" />
              </button>
            ) : null}
            <button type="button" onClick={() => go("agents/new")}
              className={`btn inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-[13px] font-bold ${
                held.length ? "" : "btn-primary"}`}>
              <Plus className="size-4" /> New agent
            </button>
          </div>
        </div>
        {agentRows.length ? (
          <div className="hidden min-w-0 md:block">
            <WorkforceMap agents={agentRows} channels={channelRows} knowledge={knowledge}
                          stateOf={stateOf} onOpen={go} />
          </div>
        ) : null}
      </div>

      <div className="enter mt-7 grid grid-cols-2 gap-3 xl:grid-cols-4">
        <MetricCard label="Working now" value={running.length} tone="running" source={tasks.state}
          caption={running.length ? "running or ready to start" : "nothing running"}
          onClick={() => go("work")} hint="Items a worker is running or ready to pick up." />
        <MetricCard label="Needs a human" value={held.length} tone="waiting" source={tasks.state}
          caption={held.length ? "held until someone decides" : "nothing is held"}
          onClick={() => go("approvals")}
          hint="Work the runtime stopped and will not resume without a decision." />
        <MetricCard label="Agents" value={agentRows.length} source={agents.state}
          caption={`${agentRows.filter((a) => a.in_sync !== false).length} in sync with the bundle`}
          onClick={() => go("agents")}
          hint="Declared in the tenant bundle and materialized into the runtime." />
        <MetricCard label="Channels live" value={connected.length} source={channels.state}
          caption={channelRows.length ? `of ${plural(channelRows.length, "connection")}` : "none connected"}
          onClick={() => go("channels")}
          hint="Connected and holding every credential the provider needs." />
      </div>
    </section>
  );
}
