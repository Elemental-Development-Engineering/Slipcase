import { createInitialStageState, STAGE_TABS, transitionStage, type StageEvent } from "../../lib/stage-machine";
import { models, people, proposal, samples } from "../../data/stage-demos";
import { matches } from "./bindings";

const INTERVAL_MS = 12000;
const keys = { ArrowLeft: "prev", ArrowRight: "next", Home: "first", End: "last" } as const;

class ProductStage extends HTMLElement {
  private dispose?: () => void;

  connectedCallback() {
    this.dispose?.();
    const controller = new AbortController();
    const options = { signal: controller.signal };
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    let state = createInitialStageState({ reducedMotion: motion.matches });
    let timer: number | undefined;
    const panels = Array.from(this.querySelectorAll<HTMLElement>("[data-panel]"));
    const tabs = Array.from(this.querySelectorAll<HTMLButtonElement>("[data-tab]"));
    const playback = this.querySelector<HTMLButtonElement>("[data-playback]")!;
    const announcement = this.querySelector<HTMLElement>("[data-announcement]")!;
    this.style.setProperty("--ps-interval", INTERVAL_MS + "ms");

    function schedule() {
      window.clearTimeout(timer);
      if (state.playback.status === "playing") timer = window.setTimeout(() => dispatch({type: "TICK_NEXT"}), INTERVAL_MS);
    }

    const render = () => {
      const v = state.vignette;
      const index = state.tabOrder.indexOf(v.tab);
      const panel = panels.find(el => el.dataset.panel === v.tab)!;
      for (const el of panels) el.hidden = el !== panel;
      for (const tab of tabs) {
        const selected = tab.dataset.tab === v.tab;
        tab.tabIndex = selected ? 0 : -1;
        tab.setAttribute("aria-selected", String(selected));
      }
      for (const el of panel.querySelectorAll<HTMLElement>("[data-show-field]")) {
        el.hidden = !matches(v, el.dataset.showField!, el.dataset.values!);
      }
      for (const el of panel.querySelectorAll<HTMLButtonElement>("[data-select-field]")) {
        el.setAttribute("aria-pressed", String(matches(v, el.dataset.selectField!, el.dataset.values!)));
      }
      const playing = state.playback.status === "playing";
      this.dataset.playing = String(playing);
      playback.setAttribute("aria-pressed", String(playing));
      playback.title = playing ? "Pause automatic playback" : "Play automatic preview";
      playback.setAttribute("aria-label", playback.title);
      playback.querySelector<HTMLElement>('[data-icon="play"]')!.hidden = playing;
      playback.querySelector<HTMLElement>('[data-icon="pause"]')!.hidden = !playing;
      this.querySelector<HTMLElement>("[data-current-label]")!.textContent = panel.dataset.label!;
      this.querySelector<HTMLElement>("[data-counter]")!.textContent = `${index + 1} / ${state.tabOrder.length}`;
    };

    function dispatch(event: StageEvent) {
      const previous = state;
      state = transitionStage(state, event);
      if (state === previous) return;
      const focused = document.activeElement;
      render();
      if (state.playback.status !== previous.playback.status || state.vignette.tab !== previous.vignette.tab) schedule();
      const v = state.vignette;
      if (v === previous.vignette || event.type === "TICK_NEXT") return;
      const panel = panels.find(el => !el.hidden)!;
      if (focused instanceof HTMLElement && panel.contains(focused) && focused.closest("[hidden]")) {
        // Keep keyboard users in the next step when its predecessor disappears.
        const next = Array.from(panel.querySelectorAll<HTMLButtonElement>("[data-show-field=phase] button, [data-show-field=review] button"))
          .find(el => !el.closest("[hidden]"));
        (next ?? panel).focus({preventScroll: true});
      }
      if (previous.vignette.tab !== v.tab) announcement.textContent = panel.dataset.label!;
      else switch (v.tab) {
        case "model": announcement.textContent = models[v.example].holdings[v.selectedHoldingIndex].location; break;
        case "scan": announcement.textContent = v.phase === "resolved" ? samples[v.sample].detail : `Scan ${v.phase}.`; break;
        case "agents": announcement.textContent = v.review === "pending" ? "Pending human review." : proposal[v.review]; break;
        case "history": announcement.textContent = `${people[v.person].name}, ${v.filter} sessions.`; break;
        case "ops": announcement.textContent = `Showing slipcase ${v.command}.`; break;
        default: v satisfies never;
      }
    }

    this.addEventListener("click", event => {
      if (!(event.target instanceof Element)) return;
      const button = event.target.closest("button");
      if (!button || !this.contains(button)) return;
      const tab = STAGE_TABS.find(id => id === button.dataset.tab);
      const step = button.dataset.step;
      if (tab) dispatch({type: "SELECT_TAB", tab, source: "user"});
      else if (step === "prev" || step === "next") dispatch({type: "STEP_TAB", direction: step});
      else if (button === playback) dispatch({type: "TOGGLE_PLAYBACK"});
      else if (button.dataset.event) dispatch(JSON.parse(button.dataset.event) as StageEvent);
    }, options);

    this.addEventListener("keydown", event => {
      if (!(event.target instanceof Element) || !event.target.closest('[role="tab"]') || !Object.hasOwn(keys, event.key)) return;
      event.preventDefault();
      dispatch({type: "STEP_TAB", direction: keys[event.key as keyof typeof keys]});
      tabs.find(tab => tab.tabIndex === 0)?.focus();
    }, options);

    this.addEventListener("focusin", event => {
      if (event.target instanceof Element && event.target.closest('[role="tab"], [role="tabpanel"]')) {
        dispatch({type: "PAUSE", reason: "interaction"});
      }
    }, options);
    motion.addEventListener("change", e => {
      if (e.matches) dispatch({type: "PAUSE", reason: "reduced_motion"});
    }, options);
    this.dispose = () => { controller.abort(); window.clearTimeout(timer); };
    render();
    schedule();
  }

  disconnectedCallback() { this.dispose?.(); }
}

if (!customElements.get("slipcase-product-stage")) customElements.define("slipcase-product-stage", ProductStage);
