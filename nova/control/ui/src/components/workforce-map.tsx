/* The workforce, drawn as what it is: channels on one side, documents on the other, and
 * the agents that stand between them.
 *
 * Every line is a grant the control plane reports — a channel that admits an agent, a
 * corpus an agent may read. A dashed line is a channel still missing its credential.
 * Nothing moves by itself: there is no feed of live traffic to draw, so a line that
 * flowed on its own would be a lie. Pointing at a node lights what it can reach.
 */
import * as React from "react";
import { BookOpen, MessageCircle } from "lucide-react";
import { AgentMark, type State } from "@/components/glass";
import { initials } from "@/lib/state";
import { cn } from "@/lib/utils";
import type { Agent, Channel, KnowledgeSource } from "@/screens/types";

const ROWS = 5;
/** Column edges as fractions of the width. The gaps are where the wires run. */
const COLUMN = { channel: [0, 0.27], agent: [0.36, 0.67], corpus: [0.76, 1] } as const;

type Wire = { from: string; to: string; x1: number; y1: number; x2: number; y2: number; pending: boolean };

export function WorkforceMap({
  agents, channels, knowledge, stateOf, onOpen,
}: {
  agents: Agent[]; channels: Channel[]; knowledge: KnowledgeSource[];
  stateOf: (agent: Agent) => State; onOpen: (route: string) => void;
}) {
  const host = React.useRef<HTMLDivElement>(null);
  const [size, setSize] = React.useState({ width: 0, height: 0 });
  const [focus, setFocus] = React.useState<string | null>(null);

  React.useLayoutEffect(() => {
    if (!host.current) return;
    const observer = new ResizeObserver(([entry]) => setSize({
      width: entry.contentRect.width, height: entry.contentRect.height,
    }));
    observer.observe(host.current);
    return () => observer.disconnect();
  }, []);

  const shown = {
    channel: channels.slice(0, ROWS), agent: agents.slice(0, ROWS), corpus: knowledge.slice(0, ROWS),
  };
  const centre = (index: number, count: number) => (index + 0.5) / count;

  const wires: Wire[] = [];
  shown.agent.forEach((agent, a) => {
    const y = centre(a, shown.agent.length);
    shown.channel.forEach((channel, c) => {
      const admits = (channel.allowed_agents ?? []).includes(agent.id)
        || (channel.derived_agents ?? []).some((d: any) => d.base_agent === agent.id);
      if (admits) {
        wires.push({
          from: `channel:${channel.id}`, to: `agent:${agent.id}`, pending: channel.status !== "connected",
          x1: COLUMN.channel[1], y1: centre(c, shown.channel.length), x2: COLUMN.agent[0], y2: y,
        });
      }
    });
    shown.corpus.forEach((source, k) => {
      if ((source.readable_by ?? []).includes(agent.id)) {
        wires.push({
          from: `agent:${agent.id}`, to: `corpus:${source.id}`, pending: false,
          x1: COLUMN.agent[1], y1: y, x2: COLUMN.corpus[0], y2: centre(k, shown.corpus.length),
        });
      }
    });
  });

  // An agent lights its own wires. A channel or a corpus lights the agents it touches.
  const touches = (wire: Wire) => wire.from === focus || wire.to === focus;
  const reached = new Set(focus ? [focus, ...wires.filter(touches).flatMap((w) => [w.from, w.to])] : []);
  const lit = (on: boolean) => (focus ? on : undefined);

  const path = (w: Wire) => {
    const [x1, x2] = [w.x1 * size.width, w.x2 * size.width];
    const [y1, y2] = [w.y1 * size.height, w.y2 * size.height];
    const bend = (x2 - x1) * 0.55;
    return `M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`;
  };

  const node = (
    key: string, column: keyof typeof COLUMN, index: number, count: number, route: string,
    name: string, body: React.ReactNode,
  ) => (
    <button
      key={key} type="button" aria-label={name} title={name}
      onClick={() => onOpen(route)}
      onPointerEnter={() => setFocus(key)} onPointerLeave={() => setFocus(null)}
      onFocus={() => setFocus(key)} onBlur={() => setFocus(null)}
      data-lit={lit(reached.has(key))}
      className="node glass absolute flex -translate-y-1/2 items-center gap-2.5 rounded-xl px-2.5 py-2 text-left"
      style={{
        left: `${COLUMN[column][0] * 100}%`,
        width: `${(COLUMN[column][1] - COLUMN[column][0]) * 100}%`,
        top: `${centre(index, count) * 100}%`,
      }}
    >
      {body}
    </button>
  );

  const hidden = [
    [agents.length - ROWS, "agents"], [channels.length - ROWS, "channels"], [knowledge.length - ROWS, "corpora"],
  ].filter(([n]) => Number(n) > 0).map(([n, what]) => `${n} more ${what}`);

  const tallest = Math.max(shown.agent.length, shown.channel.length, shown.corpus.length, 3);

  return (
    <div>
      <div ref={host} className="relative" style={{ height: tallest * 70 }}>
        <svg aria-hidden className="absolute inset-0 size-full" viewBox={`0 0 ${size.width || 1} ${size.height || 1}`}>
          {size.width ? wires.map((wire) => (
            <path key={`${wire.from}>${wire.to}`} className="wire" d={path(wire)}
                  data-pending={wire.pending} data-lit={lit(touches(wire))} />
          )) : null}
          {focus ? wires.filter((w) => touches(w) && !w.pending).map((wire) => (
            <path key={`pulse ${focus} ${wire.from}>${wire.to}`} className="wire-pulse" d={path(wire)} />
          )) : null}
        </svg>

        {shown.channel.map((channel, i) => node(
          `channel:${channel.id}`, "channel", i, shown.channel.length, "channels",
          channel.display_name ?? channel.provider_label ?? channel.id,
          <>
            <MessageCircle className="text-ink-muted size-4 shrink-0" />
            <Label title={channel.provider_label ?? channel.provider}
                   detail={channel.status === "connected" ? "Connected"
                     : channel.status === "needs_credentials" ? "Needs a key" : "Off"} />
          </>,
        ))}
        {shown.agent.map((agent, i) => node(
          `agent:${agent.id}`, "agent", i, shown.agent.length, `agents/${agent.id}`,
          agent.display_name ?? agent.id,
          <>
            <AgentMark text={initials(agent.display_name ?? agent.id)} state={stateOf(agent)} />
            <Label strong title={agent.display_name ?? agent.id} detail={STATE_WORD[stateOf(agent)]} />
          </>,
        ))}
        {shown.corpus.map((source, i) => node(
          `corpus:${source.id}`, "corpus", i, shown.corpus.length, "knowledge",
          source.title ?? source.id,
          <>
            <BookOpen className="text-ink-muted size-4 shrink-0" />
            <Label title={source.title ?? source.id}
                   detail={source.indexed ? `${source.documents ?? 0} documents` : "Not indexed"} />
          </>,
        ))}
      </div>
      {hidden.length ? <p className="text-ink-faint mt-2 text-center text-[11.5px]">{hidden.join(" · ")}</p> : null}
    </div>
  );
}

const STATE_WORD: Record<State, string> = {
  running: "Working", waiting: "Needs a human", blocked: "Blocked", info: "Idle", neutral: "Idle",
};

function Label({ title, detail, strong }: { title: string; detail: string; strong?: boolean }) {
  return (
    <span className="min-w-0 flex-1">
      <span dir="auto" className={cn("text-ink block truncate text-[12.5px] leading-tight", strong ? "font-bold" : "font-semibold")}>
        {title}
      </span>
      <span className="text-ink-faint mt-0.5 block truncate text-[11px] leading-tight">{detail}</span>
    </span>
  );
}
