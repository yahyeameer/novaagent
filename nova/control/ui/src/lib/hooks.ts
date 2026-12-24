import * as React from "react";
import { flushSync } from "react-dom";
import { load, type Loaded } from "@/lib/api";

/** One panel's data, refreshed on an interval, each panel independent of the others.
 *  Independent on purpose: one 403 (a viewer reading an admin route) must blank its own
 *  card and nothing else. */
export function usePanel<T>(path: string, refreshMs = 15000, nonce = 0): Loaded<T> {
  // `nonce` lets a caller re-read immediately after a write instead of waiting out the
  // poll interval. Appended to the effect deps, so existing call sites are unaffected.
  const [state, setState] = React.useState<Loaded<T>>({ state: "loading" });

  React.useEffect(() => {
    let alive = true;
    const tick = async () => {
      const next = await load<T>(path);
      if (alive) setState(next);
    };
    void tick();
    // A non-positive interval means "read once, then only on a nonce bump". Guarded here
    // rather than at each call site: setInterval(fn, 0) is a tight loop that pins a core
    // and floods the control plane, and it is one typo away at every usePanel call.
    const id = refreshMs > 0 ? window.setInterval(tick, refreshMs) : 0;
    return () => {
      alive = false;
      if (id) window.clearInterval(id);
    };
  }, [path, refreshMs, nonce]);

  return state;
}

export function useReducedMotion() {
  const [reduced, setReduced] = React.useState(
    () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false,
  );
  React.useEffect(() => {
    const query = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!query) return;
    const onChange = () => setReduced(query.matches);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);
  return reduced;
}

/** Counts to a target. Animates only when the value CHANGES, so a metric that is
 *  steady stays still — constant motion on a dashboard reads as instability. */
export function useCountUp(target: number, durationMs = 650) {
  const reduced = useReducedMotion();
  const [value, setValue] = React.useState(target);
  const previous = React.useRef(target);

  React.useEffect(() => {
    if (reduced || !Number.isFinite(target) || previous.current === target) {
      previous.current = target;
      setValue(target);
      return;
    }
    const from = previous.current;
    previous.current = target;
    let frame = 0;
    const started = performance.now();
    const step = (now: number) => {
      const progress = Math.min(1, (now - started) / durationMs);
      const eased = 1 - Math.pow(1 - progress, 3);
      setValue(Math.round(from + (target - from) * eased));
      if (progress < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [target, durationMs, reduced]);

  return value;
}

/** One light, carried by the pointer, falling on every pane near it.
 *
 *  A single listener for the page rather than one per card, so the neighbour of the card
 *  you are on lights along its near edge too. At most one pass per frame, all reads before
 *  all writes, and only panes on screen within reach are touched. Touch and pen get
 *  nothing: a light that stays where you last tapped is a stain. */
export function usePointerLight() {
  React.useEffect(() => {
    const REACH = 140;
    let frame = 0;
    let x = 0;
    let y = 0;
    let lit = new Set<HTMLElement>();

    const paint = () => {
      frame = 0;
      const near: Array<[HTMLElement, DOMRect]> = [];
      for (const pane of document.querySelectorAll<HTMLElement>(".lucent")) {
        const box = pane.getBoundingClientRect();
        if (x > box.left - REACH && x < box.right + REACH && y > box.top - REACH && y < box.bottom + REACH) {
          near.push([pane, box]);
        }
      }
      const next = new Set<HTMLElement>();
      for (const [pane, box] of near) {
        pane.style.setProperty("--px", `${x - box.left}px`);
        pane.style.setProperty("--py", `${y - box.top}px`);
        pane.style.setProperty("--lit", "1");
        next.add(pane);
      }
      for (const pane of lit) if (!next.has(pane)) pane.style.setProperty("--lit", "0");
      lit = next;
    };
    const onMove = (event: PointerEvent) => {
      if (event.pointerType !== "mouse") return;
      x = event.clientX;
      y = event.clientY;
      frame ||= requestAnimationFrame(paint);
    };
    const onLeave = () => {
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
      for (const pane of lit) pane.style.setProperty("--lit", "0");
      lit = new Set();
    };
    window.addEventListener("pointermove", onMove, { passive: true });
    document.documentElement.addEventListener("pointerleave", onLeave);
    return () => {
      onLeave();
      window.removeEventListener("pointermove", onMove);
      document.documentElement.removeEventListener("pointerleave", onLeave);
    };
  }, []);
}

/** Position for a marker that slides to whichever child of `ref` is current.
 *
 *  The current child is found by its own aria state, so what the eye follows and what a
 *  screen reader announces cannot disagree. Re-measured when the container or a label
 *  changes size, because the web font arrives after the first paint. */
export function useMarker<E extends HTMLElement>(current: string) {
  const ref = React.useRef<E>(null);
  const [box, setBox] = React.useState<React.CSSProperties>({ opacity: 0 });

  React.useLayoutEffect(() => {
    const host = ref.current;
    if (!host) return;
    const measure = () => {
      const target = host.querySelector<HTMLElement>("[aria-current='page'], [aria-selected='true'], [aria-pressed='true']");
      setBox(target ? {
        width: target.offsetWidth, height: target.offsetHeight,
        transform: `translate(${target.offsetLeft}px, ${target.offsetTop}px)`,
      } : { opacity: 0 });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(host);
    for (const child of host.querySelectorAll("button")) observer.observe(child);
    return () => observer.disconnect();
  }, [current]);

  return [ref, box] as const;
}

export function useTheme() {
  // An explicit choice always wins. Absent one, follow the operating system: an operator
  // who runs their machine in light mode should not be handed a dark dashboard and have
  // to go find the toggle. Dark remains the fallback when neither is available.
  const [chosen, setChosen] = React.useState<"dark" | "light" | null>(() => {
    try {
      const stored = localStorage.getItem("nova-theme");
      return stored === "dark" || stored === "light" ? stored : null;
    } catch {
      return null;
    }
  });
  const [system, setSystem] = React.useState<"dark" | "light">(() => {
    try {
      return window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
    } catch {
      return "dark";
    }
  });

  // Keep following the system while no explicit choice has been made, so a machine that
  // switches at sunset switches the dashboard with it.
  React.useEffect(() => {
    let mq: MediaQueryList;
    try {
      mq = window.matchMedia("(prefers-color-scheme: light)");
    } catch {
      return;
    }
    const onChange = (e: MediaQueryListEvent) => setSystem(e.matches ? "light" : "dark");
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const theme = chosen ?? system;

  React.useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
  }, [theme]);

  const toggle = React.useCallback((from?: { x: number; y: number }) => {
    const next = theme === "dark" ? "light" : "dark";
    try {
      // Only an explicit toggle is persisted. Writing the system-derived value on mount
      // would freeze the first observed preference forever.
      localStorage.setItem("nova-theme", next);
    } catch {
      /* storage blocked: the toggle still works, it just does not persist */
    }
    const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (!from || still || typeof document.startViewTransition !== "function") {
      setChosen(next);
      return;
    }
    // The class is set here as well as in the effect above: the browser photographs the
    // page as soon as this callback returns, which can be before the effect has run.
    const wipe = document.startViewTransition(() => {
      flushSync(() => setChosen(next));
      document.documentElement.classList.toggle("dark", next === "dark");
    });
    const reach = Math.hypot(Math.max(from.x, innerWidth - from.x), Math.max(from.y, innerHeight - from.y));
    wipe.ready.then(() => {
      document.documentElement.animate(
        { clipPath: [`circle(0 at ${from.x}px ${from.y}px)`, `circle(${reach}px at ${from.x}px ${from.y}px)`] },
        { duration: 520, easing: "cubic-bezier(0.22, 1, 0.36, 1)", pseudoElement: "::view-transition-new(root)" },
      );
    }).catch(() => { /* skipped by the browser; the theme has already changed */ });
  }, [theme]);

  return { theme, toggle };
}


/** Screen routing through the hash, so a deep link survives a refresh and the browser's
 *  back button works — without adding a router to a single-page control plane. */
export function useRoute(): [string, (next: string) => void] {
  const read = () => window.location.hash.replace(/^#\/?/, "") || "overview";
  const [route, setRoute] = React.useState(read);

  React.useEffect(() => {
    const onHash = () => setRoute(read());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  return [route, (next: string) => { window.location.hash = `/${next}`; }];
}
