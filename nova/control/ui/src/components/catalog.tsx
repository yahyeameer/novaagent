/* The pieces a catalogue is made of: something to pick from, shown as a tile with a mark, a
 * name and one honest sentence. Shared by MCP servers, toolsets and channels, so a list of
 * sixty things reads the same wherever it appears. */

import * as React from "react";
import {
  Bot, Brain, Camera, Check, Clock, Code2, FileText, Globe, Image, ListTodo, type LucideIcon,
  MessageSquare, Monitor, Network, Plug, Search, Sparkles, Terminal, Video, Volume2, Wrench,
} from "lucide-react";

import { initials, phrase } from "@/lib/naming";
import { useMarker } from "@/lib/hooks";
import { cn } from "@/lib/utils";

export function Monogram({ name, className }: { name: string; className?: string }) {
  return (
    <span aria-hidden className={cn(
      "mark grid size-9 shrink-0 place-items-center rounded-[10px] text-[12px] font-bold", className,
    )}>
      {initials(name)}
    </span>
  );
}

/* Matched on the words in a toolset's id, first hit wins. A toolset nobody has drawn an icon
 * for gets a wrench, so a new one upstream still looks finished. */
const ICONS: [RegExp, LucideIcon][] = [
  [/browser|^web$/, Globe], [/video/, Video], [/image/, Image], [/vision/, Camera],
  [/tts|voice|audio/, Volume2], [/search/, Search], [/terminal|debug/, Terminal],
  [/cod(e|ing)/, Code2], [/file|project/, FileText], [/desktop|computer/, Monitor],
  [/cron/, Clock], [/todo|kanban/, ListTodo], [/memory|context/, Brain],
  [/delegat|bot/, Bot], [/skill|onboard/, Sparkles], [/connection|catalog/, Plug],
  [/gateway/, Network], [/discord|clarify|^hermes-/, MessageSquare],
];

const iconFor = (id: string) => ICONS.find(([pattern]) => pattern.test(id))?.[1] ?? Wrench;

export type Choice = { id: string; description: string; tools: string[]; includes: string[] };

const holds = ({ tools, includes }: Choice) =>
  tools.length ? `${tools.length} ${tools.length === 1 ? "tool" : "tools"}`
    : includes.length ? `${includes.length} groups` : "";

function ToolTile({ choice, on, onToggle }: { choice: Choice; on: boolean; onToggle: () => void }) {
  const Icon = iconFor(choice.id);
  return (
    <button
      type="button" aria-pressed={on} onClick={onToggle}
      title={choice.tools.join(", ") || undefined}
      className={cn("glass lucent interactive tile flex w-full items-start gap-3 rounded-lg p-3 text-left",
        on && "tile-on")}
    >
      <span aria-hidden className="mark grid size-9 shrink-0 place-items-center rounded-[10px]">
        <Icon className="size-4" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex items-baseline gap-2">
          <span className="text-ink truncate text-[13px] font-semibold">{phrase(choice.id)}</span>
          <span className="text-ink-faint shrink-0 text-[11.5px]">{holds(choice)}</span>
        </span>
        <span className="text-ink-muted mt-0.5 line-clamp-2 text-[12px] leading-snug">
          {choice.description}
        </span>
      </span>
      <span aria-hidden className="tick mt-0.5 grid size-5 shrink-0 place-items-center rounded-full">
        <Check className="size-3" strokeWidth={3} />
      </span>
    </button>
  );
}

/** Toolsets to switch on. The `hermes-*` ones are ready-made bundles, most of them
 *  forty-odd tools, so they sit apart: next to "File" they look like the same size of decision. */
export function ToolPicker({
  choices, selected, onChange,
}: { choices: Choice[]; selected: string[]; onChange: (next: string[]) => void }) {
  const bundles = choices.filter((c) => c.id.startsWith("hermes-"));
  const single = choices.filter((c) => !c.id.startsWith("hermes-"));
  const held = bundles.filter((c) => selected.includes(c.id)).length;
  const [open, setOpen] = React.useState(held > 0);

  if (!choices.length) {
    return <p className="text-ink-faint text-[12px]">This runtime does not publish a toolset registry.</p>;
  }

  const tiles = (list: Choice[]) => (
    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-3">
      {list.map((choice) => {
        const on = selected.includes(choice.id);
        return (
          <ToolTile key={choice.id} choice={choice} on={on}
            onToggle={() => onChange(
              on ? selected.filter((s) => s !== choice.id) : [...selected, choice.id])} />
        );
      })}
    </div>
  );

  return (
    <div role="group" aria-label="Toolsets" className="space-y-4">
      {tiles(single)}
      {bundles.length ? (
        <div className="space-y-3">
          <button
            type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)}
            className="btn rounded-lg px-3 py-1.5 text-[12.5px] font-semibold"
          >
            {open ? "Hide" : "Show"} {bundles.length} ready-made bundles{held ? ` (${held} on)` : ""}
          </button>
          {open ? (
            <>
              <p className="text-ink-faint text-[12px]">
                Each of these switches on a whole set of tools at once, for one channel or one way of running.
              </p>
              {tiles(bundles)}
            </>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/** Two or three answers to one question, exactly one of them true. */
export function Segmented<Id extends string>({
  label, options, value, onChange, disabled,
}: {
  label: string; value: Id; onChange: (id: Id) => void; disabled?: boolean;
  options: ReadonlyArray<{ id: Id; label: string }>;
}) {
  const [rail, marker] = useMarker<HTMLDivElement>(value);
  return (
    <div className="well shrink-0 rounded-lg p-[3px]">
      <div ref={rail} role="group" aria-label={label} className="relative isolate flex">
        <span aria-hidden className="marker glass-solid rounded-[9px]" style={marker} />
        {options.map((option) => (
          <button
            key={option.id} type="button" disabled={disabled}
            aria-pressed={option.id === value} onClick={() => onChange(option.id)}
            className={cn(
              "rounded-[9px] px-2.5 py-1 text-[12px] font-semibold transition-colors",
              option.id === value ? "text-ink" : "text-ink-muted hover:text-ink",
            )}
          >
            {option.label}
          </button>
        ))}
      </div>
    </div>
  );
}
