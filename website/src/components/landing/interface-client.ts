import { createInitialInterfaceState, transitionInterface, type InterfaceEvent } from "../../lib/ui-machines";

const keys = { ArrowLeft: "prev", ArrowRight: "next", Home: "first", End: "last" } as const;

class SlipcaseInterface extends HTMLElement {
  private controller?: AbortController;

  connectedCallback() {
    this.controller?.abort();
    const controller = new AbortController();
    this.controller = controller;
    const options = { signal: controller.signal };
    const tabs = Array.from(this.querySelectorAll<HTMLButtonElement>("[data-screen-tab]"));
    const panels = this.querySelectorAll<HTMLElement>("[data-screen-panel]");
    let state = createInitialInterfaceState();

    function render() {
      for (const tab of tabs) {
        const selected = tab.dataset.screenTab === state.screen;
        tab.tabIndex = selected ? 0 : -1;
        tab.setAttribute("aria-selected", String(selected));
      }
      for (const panel of panels) panel.hidden = panel.dataset.screenPanel !== state.screen;
    }

    function dispatch(event: InterfaceEvent) {
      const next = transitionInterface(state, event);
      if (next === state) return;
      state = next;
      render();
    }

    for (const tab of tabs) {
      tab.addEventListener("click", () => {
        dispatch({ type: "SELECT_SCREEN", screen: tab.dataset.screenTab ?? "" });
      }, options);
      tab.addEventListener("keydown", event => {
        if (!Object.hasOwn(keys, event.key)) return;
        event.preventDefault();
        dispatch({ type: "STEP_SCREEN", direction: keys[event.key as keyof typeof keys] });
        tabs.find(button => button.dataset.screenTab === state.screen)?.focus();
      }, options);
    }
    render();
  }

  disconnectedCallback() {
    this.controller?.abort();
  }
}

if (!customElements.get("slipcase-interface")) customElements.define("slipcase-interface", SlipcaseInterface);
