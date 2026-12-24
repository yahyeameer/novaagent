import * as React from "react";
import { useMarker } from "@/lib/hooks";
import { cn } from "@/lib/utils";

/** A tab rail with one marker that slides, so the eye is carried to the new section
 *  instead of finding it. Left and right move between tabs; narrow screens scroll. */
export function Tabs<Id extends string>({
  label, tabs, value, onChange,
}: {
  label: string; value: Id; onChange: (id: Id) => void;
  tabs: ReadonlyArray<{ id: Id; label: string; count?: number }>;
}) {
  const [rail, marker] = useMarker<HTMLDivElement>(value);

  const onKeyDown = (event: React.KeyboardEvent) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const at = tabs.findIndex((t) => t.id === value);
    const next = (at + step + tabs.length) % tabs.length;
    onChange(tabs[next].id);
    rail.current?.querySelectorAll<HTMLElement>("[role='tab']")[next]?.focus();
  };

  return (
    <div className="well no-scrollbar w-fit max-w-full overflow-x-auto rounded-xl p-1">
      <div ref={rail} role="tablist" aria-label={label} onKeyDown={onKeyDown}
           className="relative isolate flex w-max">
        <span aria-hidden className="marker glass-solid rounded-lg" style={marker} />
        {tabs.map((tab) => {
          const on = tab.id === value;
          return (
            <button
              key={tab.id} type="button" role="tab" aria-selected={on} tabIndex={on ? 0 : -1}
              onClick={() => onChange(tab.id)}
              className={cn(
                "rounded-lg px-3 py-1.5 text-[12.5px] font-semibold whitespace-nowrap transition-colors",
                on ? "text-ink" : "text-ink-muted hover:text-ink",
              )}
            >
              {tab.label}
              {tab.count !== undefined ? <span className="text-ink-muted ml-1.5 font-medium">{tab.count}</span> : null}
            </button>
          );
        })}
      </div>
    </div>
  );
}
