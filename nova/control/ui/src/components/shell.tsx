/* The application shell: atmosphere, navigation, command bar.
 *
 * Navigation lists only what the backend actually serves. The brief suggested
 * Integrations and Organization; neither has an endpoint, and a nav item that leads
 * nowhere is worse than an absent one — it teaches people the product is a mock-up.
 */
import * as React from "react";
import {
  Activity, Blocks, BookOpen, CalendarClock, Boxes, CircleCheck, Command, Gauge,
  LayoutDashboard, ListChecks, Moon, Phone, Search, ScrollText, ShieldCheck, Sun, Target, X, Settings2 } from "lucide-react";
import { GlassPanel, StatusDot } from "@/components/glass";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/tooltip";
import { useMarker } from "@/lib/hooks";
import { cn } from "@/lib/utils";

export type NavItem = {
  id: string;
  label: string;
  /** Heading this item starts in the rail. Items without one follow the previous. */
  group?: string;
  icon: React.ComponentType<{ className?: string }>;
  /** Admin-only routes are shown but marked, so a viewer learns the surface exists
   *  and why they cannot see it — rather than wondering what they are missing. */
  admin?: boolean;
  count?: number;
  /** Set when the count is something a human must act on. */
  urgent?: boolean;
};

export const NAV: NavItem[] = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "agents", label: "Agents", icon: Boxes },
  { id: "objectives", label: "Objectives", icon: Target },
  { id: "work", label: "Work", icon: ListChecks },
  { id: "approvals", label: "Approvals", icon: CircleCheck },
  { id: "knowledge", label: "Knowledge", icon: BookOpen, group: "Connections" },
  { id: "channels", label: "Channels", icon: Blocks },
  { id: "communications", label: "Communications", icon: Phone, admin: true },
  { id: "automations", label: "Automations", icon: CalendarClock },
  { id: "activity", label: "Activity", icon: Activity, admin: true, group: "Oversight" },
  { id: "policies", label: "Policies", icon: ShieldCheck, admin: true },
  { id: "usage", label: "Usage", icon: Gauge, admin: true },
  { id: "settings", label: "Settings", icon: Settings2 },
];

/** The page behind the glass. Fixed and still; see `.canvas` for why it does not move. */
export function Atmosphere() {
  return <div aria-hidden className="canvas grain pointer-events-none fixed inset-0 -z-10 overflow-hidden" />;
}

export function Sidebar({
  route, go, items, tenant, product, logo,
}: {
  route: string; go: (id: string) => void; items: NavItem[];
  tenant?: string; product?: string;
  /** Same-origin URL for the tenant's stored logo, or undefined for the monogram. */
  logo?: string;
}) {
  const [list, marker] = useMarker<HTMLDivElement>(route);
  return (
    <nav aria-label="Sections" className="flex h-full flex-col p-3">
      <div className="mb-5 flex items-center gap-3 px-2 pt-2">
        {logo ? (
          // Contained, not cropped: a customer's wordmark is not square and cropping one to
          // fit a monogram slot is a worse look than no logo at all.
          <img
            src={logo} alt={product ? `${product} logo` : "Logo"}
            className="size-9 shrink-0 rounded-[10px] object-contain"
          />
        ) : (
          <div
            className="grid size-9 shrink-0 place-items-center rounded-[10px] text-[15px] font-extrabold"
            style={{ background: "var(--action)", color: "var(--action-ink)" }}
            aria-hidden
          >
            {(product ?? "N").slice(0, 1).toUpperCase()}
          </div>
        )}
        <div className="min-w-0">
          <div className="text-ink truncate text-[14.5px] leading-tight font-bold tracking-tight">
            {product ?? "Control Center"}
          </div>
          <div className="text-ink-faint truncate font-mono text-[10px]">{tenant ?? ""}</div>
        </div>
      </div>

      <div ref={list} className="no-scrollbar relative isolate flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto">
        <span aria-hidden className="marker nav-marker rounded-[10px]" style={marker} />
        {items.map((item) => {
          const active = route === item.id || route.startsWith(`${item.id}/`);
          return (
            <React.Fragment key={item.id}>
              {item.group ? (
                <p className="text-ink-faint px-2.5 pt-4 pb-1.5 text-[11px] font-medium">{item.group}</p>
              ) : null}
              <button
                type="button"
                onClick={() => go(item.id)}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "group flex shrink-0 items-center gap-3 rounded-[10px] px-2.5 py-2 text-[13px] font-semibold transition-colors duration-200",
                  active ? "text-ink" : "text-ink-muted hover:text-ink hover:bg-white/6",
                )}
              >
                <item.icon className={cn("size-[17px] shrink-0 transition-[color,transform] duration-300",
                  active ? "text-[var(--stage-spark)]" : "group-hover:translate-x-0.5")} />
                <span className="truncate">{item.label}</span>
                {item.count ? (
                  <span
                    className={cn(
                      "ml-auto min-w-5 rounded-full px-1.5 py-1 text-center text-[10.5px] leading-none font-bold",
                      item.urgent ? "bg-waiting text-[oklch(0.2_0.05_70)]" : "bg-white/10 text-ink",
                    )}
                  >
                    {item.count}
                  </span>
                ) : null}
              </button>
            </React.Fragment>
          );
        })}
      </div>
    </nav>
  );
}

export function TopBar({
  title, subtitle, runtime, healthy, theme, onToggleTheme, onOpenCommand,
}: {
  title: string; subtitle?: string; runtime?: string; healthy?: boolean;
  theme: "dark" | "light"; onToggleTheme: (from: { x: number; y: number }) => void; onOpenCommand: () => void;
}) {
  return (
    <header className="topbar sticky top-0 z-30">
      <div className="mx-auto flex max-w-[1400px] items-center gap-3 px-4 py-4 sm:px-6">
        <div className="min-w-0 flex-1">
          <h1 className="text-ink truncate text-[21px] leading-tight font-bold tracking-[-0.02em]">
            {title}
          </h1>
          {subtitle ? (
            <p className="text-ink-faint mt-0.5 truncate text-[13px] leading-snug">{subtitle}</p>
          ) : null}
        </div>

        <button
          type="button"
          onClick={onOpenCommand}
          className="btn hidden h-9 items-center gap-2 rounded-[10px] pr-2 pl-3 text-[12.5px] font-medium md:flex"
        >
          <Search className="text-ink-faint size-4" />
          <span className="text-ink-muted pr-6">Jump to…</span>
          <kbd className="well text-ink-muted rounded-md px-1.5 py-1 text-[10.5px] leading-none font-semibold">⌘K</kbd>
        </button>

        {runtime ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <div className="glass-solid hidden h-9 items-center gap-2.5 rounded-[10px] px-3 text-[12.5px] font-medium sm:flex">
                <StatusDot state={healthy === false ? "blocked" : "running"} />
                <span className="text-ink-muted">{runtime}</span>
              </div>
            </TooltipTrigger>
            <TooltipContent>
              {healthy === false
                ? "The platform cannot reach the runtime. Agents will not start."
                : "The runtime is reachable and serving this tenant."}
            </TooltipContent>
          </Tooltip>
        ) : null}

        <button
          type="button"
          onClick={(event) => {
            const box = event.currentTarget.getBoundingClientRect();
            onToggleTheme({ x: box.left + box.width / 2, y: box.top + box.height / 2 });
          }}
          aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
          className="btn grid size-9 shrink-0 place-items-center rounded-[10px]"
        >
          {theme === "dark" ? <Sun className="size-4" /> : <Moon className="size-4" />}
        </button>
      </div>
    </header>
  );
}

/** Jump-to palette over sections and whatever the page has already loaded. It searches
 *  real, already-fetched data only — it never queries an endpoint that does not exist. */
export function CommandBar({
  open, onClose, items, onPick,
}: {
  open: boolean; onClose: () => void;
  items: Array<{ id: string; label: string; group: string; hint?: string }>;
  onPick: (id: string) => void;
}) {
  const [query, setQuery] = React.useState("");
  const [cursor, setCursor] = React.useState(0);
  const inputRef = React.useRef<HTMLInputElement>(null);

  const matches = React.useMemo(() => {
    const needle = query.trim().toLowerCase();
    const pool = needle
      ? items.filter((i) => `${i.label} ${i.group} ${i.hint ?? ""}`.toLowerCase().includes(needle))
      : items;
    return pool.slice(0, 40);
  }, [items, query]);

  React.useEffect(() => {
    if (open) {
      setQuery("");
      setCursor(0);
      requestAnimationFrame(() => inputRef.current?.focus());
    }
  }, [open]);

  React.useEffect(() => setCursor(0), [query]);

  // Arrowing past the fold brings the row with it.
  const listRef = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    listRef.current?.children[cursor]?.scrollIntoView({ block: "nearest" });
  }, [cursor]);

  if (!open) return null;

  const choose = (index: number) => {
    const picked = matches[index];
    if (picked) {
      onPick(picked.id);
      onClose();
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Jump to"
      className="fixed inset-0 z-50 flex items-start justify-center px-4 pt-[12vh]"
    >
      <button
        type="button"
        aria-label="Close"
        onClick={onClose}
        className="fade absolute inset-0 cursor-default bg-[oklch(0.14_0.05_264/46%)] backdrop-blur-[3px]"
      />
      <GlassPanel elevated className="pop relative w-full max-w-xl overflow-hidden rounded-2xl">
        <div className="border-glass-border flex items-center gap-3 border-b px-4 py-3">
          <Search className="text-ink-faint size-[18px] shrink-0" />
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") { e.preventDefault(); setCursor((c) => Math.min(c + 1, matches.length - 1)); }
              if (e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(c - 1, 0)); }
              if (e.key === "Enter") { e.preventDefault(); choose(cursor); }
              if (e.key === "Escape") { e.preventDefault(); onClose(); }
            }}
            placeholder="Jump to a section, agent, objective or channel…"
            aria-label="Search sections and loaded records"
            className="text-ink placeholder:text-ink-faint flex-1 bg-transparent py-1 text-[15px] font-medium outline-none"
          />
          <button type="button" onClick={onClose} aria-label="Close" className="text-ink-faint hover:text-ink">
            <X className="size-4" />
          </button>
        </div>
        <div ref={listRef} className="max-h-[52vh] overflow-y-auto p-2">
          {matches.length === 0 ? (
            <p className="text-ink-faint px-3 py-6 text-center text-[13px]">
              Nothing loaded matches “{query}”.
            </p>
          ) : (
            matches.map((item, index) => (
              <button
                key={`${item.group}-${item.id}-${item.label}`}
                type="button"
                onMouseEnter={() => setCursor(index)}
                onClick={() => choose(index)}
                className={cn(
                  "flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-[13.5px] font-medium",
                  index === cursor ? "palette-on text-ink" : "text-ink-muted",
                )}
              >
                <GroupIcon id={item.id} group={item.group} />
                <span className="truncate">{item.label}</span>
                {item.hint ? (
                  <span className="text-ink-faint ml-auto truncate text-[11px]">{item.hint}</span>
                ) : null}
                <span className={cn("text-ink-faint shrink-0 text-[11.5px]", !item.hint && "ml-auto")}>
                  {item.group}
                </span>
              </button>
            ))
          )}
        </div>
      </GlassPanel>
    </div>
  );
}

function GroupIcon({ id, group }: { id: string; group: string }) {
  const Icon = NAV.find((n) => (group === "Section" ? n.id === id : id.startsWith(n.id)))?.icon ?? Command;
  return <Icon className="text-ink-faint size-4 shrink-0" />;
}

export { ScrollText };
