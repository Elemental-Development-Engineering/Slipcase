import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  createInitialStageState, STAGE_TABS, transitionStage, type StageEvent, type StageState, type StageTabId,
} from "../src/lib/stage-machine";
import { benchmark, commands, filters, mcpCall, models, people, proposal, samples, transports } from "../src/data/stage-demos";
import { entries, matches } from "../src/components/stage/bindings";

const initial = (initialTab: StageTabId) => createInitialStageState({ initialTab });
const paused = { status: "paused", reason: "interaction" };
const events: Record<StageTabId, StageEvent[]> = {
  model: [{ type: "MODEL_SELECT_EXAMPLE", example: "tv_boxset" }, { type: "MODEL_SELECT_HOLDING", index: 0 }],
  scan: [{ type: "SCAN_RUN_SAMPLE", sample: "bluray_upc" }, { type: "SCAN_CONFIRM" }, { type: "SCAN_RESET" }],
  agents: [{ type: "AGENT_SET_TRANSPORT", transport: "cli" }, { type: "AGENT_DECIDE_PROPOSAL", decision: "approved" }, { type: "AGENT_RESET_PROPOSAL" }],
  history: [{ type: "HISTORY_SET_PERSON", person: "devon" }, { type: "HISTORY_SET_FILTER", filter: "active" }],
  ops: [{ type: "OPS_SELECT_COMMAND", command: "backup" }],
};

describe("navigation and playback", () => {
  it("starts on the first copy of the novel, in the published tab order", () => {
    expect(createInitialStageState()).toEqual({
      vignette: { tab: "model", example: "novel", selectedHoldingIndex: 0 },
      playback: { status: "playing" }, tabOrder: ["model", "scan", "agents", "history", "ops"],
    });
  });

  it.each(STAGE_TABS)("opens %s directly, and ignores all other panels' events", tab => {
    const state = initial(tab);
    expect(state.vignette.tab).toBe(tab);
    for (const [other, actions] of entries(events)) {
      if (other !== tab) for (const action of actions) expect(transitionStage(state, action)).toBe(state);
    }
  });

  it.each(STAGE_TABS)("steps and wraps from %s in all four directions", tab => {
    const state = initial(tab);
    const index = STAGE_TABS.indexOf(tab);
    const next = STAGE_TABS[(index + 1) % 5];
    const prev = STAGE_TABS[(index + 4) % 5];
    for (const [direction, dest] of entries({ first: "model", last: "ops", next, prev })) {
      const stepped = transitionStage(state, { type: "STEP_TAB", direction });
      expect(stepped.vignette.tab).toBe(dest);
      expect(stepped.playback).toEqual(paused);
    }
    expect(transitionStage(state, {type: "TICK_NEXT"})).toEqual(initial(next));
  });

  it("follows the supplied tab order, including wraparound", () => {
    const state: StageState = { ...initial("model"), tabOrder: ["history", "model", "ops"] };
    const next = transitionStage(state, {type: "TICK_NEXT"});
    expect(next.vignette.tab).toBe("ops");
    expect(transitionStage(next, {type: "TICK_NEXT"}).vignette.tab).toBe("history");
    expect(transitionStage(state, {type: "SELECT_TAB", source: "user", tab: "scan"})).toBe(state);
  });

  it.each(STAGE_TABS)("selects every destination from %s and pauses on manual navigation", from => {
    const state = initial(from);
    for (const tab of STAGE_TABS) {
      expect(transitionStage(state, {type: "SELECT_TAB", tab, source: "auto"})).toEqual(initial(tab));
      const manual = transitionStage(state, {type: "SELECT_TAB", tab, source: "user"});
      expect(manual.vignette).toEqual(initial(tab).vignette);
      expect(manual.playback).toEqual(paused);
    }
  });

  it("honors each pause reason, ignores late ticks and allows an explicit restart", () => {
    const playing = initial("history");
    const states = [
      createInitialStageState({initialTab: "history", reducedMotion: true}),
      transitionStage(playing, { type: "TOGGLE_PLAYBACK" }),
      transitionStage(playing, { type: "PAUSE", reason: "interaction" }),
      transitionStage(playing, { type: "PAUSE", reason: "reduced_motion" }),
    ];
    expect(states.map(s => s.playback)).toEqual([
      {status: "paused", reason: "reduced_motion"}, {status: "paused", reason: "user"}, paused,
      {status: "paused", reason: "reduced_motion"},
    ]);
    for (const state of states) {
      expect(transitionStage(state, {type: "TICK_NEXT"})).toBe(state);
      expect(transitionStage(state, {type: "SELECT_TAB", source: "auto", tab: "ops"})).toBe(state);
      expect(transitionStage(state, {type: "PAUSE", reason: "interaction"})).toBe(state);
      expect(transitionStage(state, {type: "TOGGLE_PLAYBACK"})).toEqual(playing);
    }
  });
});

describe("catalog model", () => {
  for (const [example, demo] of entries(models)) {
    it(`selects each holding and release in ${example} and rejects out-of-range indices`, () => {
      const state = transitionStage(initial("model"), {type: "MODEL_SELECT_EXAMPLE", example});
      expect(state.playback).toEqual(paused);
      for (const [index] of demo.holdings.entries()) {
        const selected = transitionStage({...state, playback: {status: "playing"}}, {type: "MODEL_SELECT_HOLDING", index});
        expect(selected.vignette).toEqual({tab: "model", example, selectedHoldingIndex: index});
        expect(selected.playback).toEqual(paused);
        for (const [dest] of entries(models)) {
          expect(transitionStage(selected, {type: "MODEL_SELECT_EXAMPLE", example: dest}).vignette)
            .toEqual({tab: "model", example: dest, selectedHoldingIndex: dest === example ? index : 0});
        }
        expect(transitionStage(selected, {type: "SELECT_TAB", tab: "model", source: "user"}).vignette).toEqual(selected.vignette);
      }
      for (const index of [-1, 0.5, NaN, Infinity, demo.holdings.length]) {
        expect(transitionStage(state, {type: "MODEL_SELECT_HOLDING", index})).toBe(state);
      }
    });
  }
});

describe("scan workflow", () => {
  for (const [sample] of entries(samples)) {
    it.each(["ready", "resolved", "confirmed"] as const)(`${sample} validates every action from %s`, phase => {
      const state: StageState = { ...initial("scan"), vignette: {tab: "scan", sample, phase} };
      const confirm = transitionStage(state, {type: "SCAN_CONFIRM"});
      if (phase === "resolved" && sample !== "mass_market_upc") {
        expect(confirm.vignette).toEqual({tab: "scan", sample, phase: "confirmed"});
        expect(confirm.playback).toEqual(paused);
      } else expect(confirm).toBe(state);
      const reset = transitionStage(state, {type: "SCAN_RESET"});
      if (phase === "ready") expect(reset).toBe(state);
      else {
        expect(reset.vignette).toEqual({tab: "scan", sample, phase: "ready"});
        expect(reset.playback).toEqual(paused);
      }
      for (const [target] of entries(samples)) {
        const run = transitionStage(state, {type: "SCAN_RUN_SAMPLE", sample: target});
        if (target === sample && phase === "confirmed") expect(run).toBe(state);
        else {
          expect(run.vignette).toEqual({tab: "scan", sample: target, phase: "resolved"});
          expect(run.playback).toEqual(paused);
        }
      }
    });
  }
});

describe("human review", () => {
  for (const [transport] of entries(transports)) {
    it.each(["pending", "approved", "rejected"] as const)(`${transport} guards every decision from %s`, review => {
      const state: StageState = {...initial("agents"), vignette: {tab: "agents", transport, review}};
      for (const [other] of entries(transports)) {
        const selected = transitionStage(state, {type: "AGENT_SET_TRANSPORT", transport: other});
        expect(selected.vignette).toEqual({tab: "agents", transport: other, review});
        expect(selected.playback).toEqual(paused);
      }
      for (const decision of ["approved", "rejected"] as const) {
        const result = transitionStage(state, {type: "AGENT_DECIDE_PROPOSAL", decision});
        if (review !== "pending") expect(result).toBe(state);
        else {
          expect(result.vignette).toEqual({tab: "agents", transport, review: decision});
          expect(result.playback).toEqual(paused);
        }
      }
      const reset = transitionStage(state, {type: "AGENT_RESET_PROPOSAL"});
      if (review === "pending") expect(reset).toBe(state);
      else {
        expect(reset.vignette).toEqual({tab: "agents", transport, review: "pending"});
        expect(reset.playback).toEqual(paused);
      }
    });
  }
});

describe("history and operations", () => {
  for (const [person] of entries(people)) for (const [filter] of entries(filters)) {
    it(`preserves the other journal selection from ${person}/${filter}`, () => {
      const state: StageState = {...initial("history"), vignette: {tab: "history", person, filter}};
      for (const [next] of entries(people)) {
        const switched = transitionStage(state, {type: "HISTORY_SET_PERSON", person: next});
        expect(switched.vignette).toEqual({tab: "history", person: next, filter});
        expect(switched.playback).toEqual(paused);
      }
      for (const [next] of entries(filters)) {
        const switched = transitionStage(state, {type: "HISTORY_SET_FILTER", filter: next});
        expect(switched.vignette).toEqual({tab: "history", person, filter: next});
        expect(switched.playback).toEqual(paused);
      }
    });
  }
  for (const [command] of entries(commands)) {
    it(`switches from ${command} to every documented command`, () => {
      const state: StageState = {...initial("ops"), vignette: {tab: "ops", command}};
      for (const [target] of entries(commands)) {
        const result = transitionStage(state, {type: "OPS_SELECT_COMMAND", command: target});
        expect(result.vignette).toEqual({tab: "ops", command: target});
        expect(result.playback).toEqual(paused);
      }
    });
  }
});

describe("demo records", () => {
  it("references real release rows, preserves format quantity and marks unknown coverage", () => {
    for (const demo of Object.values(models)) for (const holding of demo.holdings) {
      expect(demo.releases[holding.release]).toBeDefined();
    }
    expect(models.novel.releases[0].identifier.replace(/\D/g, "")).toBe(samples.isbn_book.code);
    expect(models.combo_4k.releases[0].formats).toEqual(["UHD_4K_BLURAY ×1", "BLU_RAY ×1", "DIGITAL_VIDEO_LICENSE ×1"]);
    expect(models.tv_boxset.releases[0].coverage).toContain("Specials UNKNOWN");
  });
  it("uses valid check digits and preserves candidate uncertainty", () => {
    for (const {code} of Object.values(samples)) {
      const sum = Array.from(code).reverse().reduce((n, digit, i) => n + Number(digit) * (i % 2 ? 3 : 1), 0);
      expect(sum % 10).toBe(0);
    }
    expect(samples.mass_market_upc.badge).toBe("TRY_INSIDE_ISBN");
    expect(samples.bluray_upc.detail).toContain("unverified");
    expect(samples.isbn_book.badge).toContain("candidate");
  });
  it("uses separate scopes and filing responses for the two transports", () => {
    const {tools} = JSON.parse(readFileSync(new URL("../../docs/agent-tools.json", import.meta.url), "utf8")) as {
      tools: { name: string; inputSchema: { properties: Record<string, unknown> } }[];
    };
    const tool = tools.find(t => t.name === mcpCall.params.name);
    expect(tool).toBeDefined();
    for (const arg of Object.keys(mcpCall.params.arguments)) expect(tool!.inputSchema.properties).toHaveProperty(arg);
    const operation = mcpCall.params.arguments.operations[0];
    const preview = transports.mcp.request.split("\n");
    expect(preview).toHaveLength(4);
    expect(preview[0]).toContain(mcpCall.params.name);
    expect(preview[1]).toContain(operation.command);
    expect(preview[2]).toContain(operation.target_id.slice(0, 8));
    expect(preview[3]).toContain(operation.payload.edition_name);
    expect(transports.mcp.scopes).toBe("catalog:read, proposals:write");
    expect(transports.cli.request).toContain("--review-fallback proposal");
    expect(transports.cli.response).toBe("202 Accepted");
    expect(transports.mcp.response).toBe("201 Created");
    for (const {token} of Object.values(transports)) expect(token).toMatch(/^slp_[a-z0-9]{12}_…$/);
    expect(proposal.field).toBe("release.edition_name");
  });
  it("keeps household sessions, measured host numbers and verify-only restore distinct", () => {
    expect(people.maya.sessions.some(s => s.context.includes("Reread"))).toBe(true);
    expect(people.devon.sessions.some(s => !s.owned)).toBe(true);
    expect(people.leo.role).toContain("No login");
    expect(benchmark.metrics.map(m => m.value)).toEqual(["6.7 ms", "3.9 ms", "151 MB", "0"]);
    expect(benchmark.host).toContain("M1 Pro");
    expect(commands.restore.command).toBe("slipcase restore archive.zip --verify-only");
  });
  it("uses the same selection predicates for first paint and client updates", () => {
    const v = initial("model").vignette;
    expect(matches(v, "example", "novel")).toBe(true);
    expect(matches(v, "example", "combo_4k tv_boxset")).toBe(false);
    expect(matches(v, "selectedHoldingIndex", "0")).toBe(true);
    expect(matches(v, "sample", "isbn_book")).toBe(false);
    expect(matches(initial("history").vignette, "filter", "all active")).toBe(true);
  });
});
