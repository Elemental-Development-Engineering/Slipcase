import { StabilityGate } from "@/lib/scanner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useCameraScanner } from "@/features/scan/useCameraScanner";
import { resetSessionForTests } from "@/features/scan/session";
import { clearSession } from "@/features/scan/session";
import { loggedIn, mockApi, renderApp } from "./helpers";

// The decoder returns whatever `camera.hits` holds, so a test can "show a barcode to the camera".
const camera = vi.hoisted(() => ({ hits: [] as Array<{ rawValue: string; format: string }> }));
vi.mock("@/lib/scanner/decoder", () => ({
  loadDecoder: async () => ({ label: "fake", native: false, decode: async () => camera.hits }),
}));

const resolvedBody = (extra: Record<string, unknown> = {}) => ({
  input: { raw: "x", symbology: null, addon: null, media_hint: null, scheme: null },
  classification: { input_scheme: "EAN_13", scheme: "ISBN_13", normalized_value: "x", validation_state: "VALID", isbn_10: null },
  normalized_identifiers: [],
  match_status: "NONE",
  matches: [],
  candidates: [],
  needs_review: false,
  warnings: [],
  ...extra,
});

const releaseMatch = {
  kind: "RELEASE",
  release_id: "r2",
  work_ids: ["w1"],
  label: "Hardcover",
  metadata_state: "VERIFIED",
  confidence: "EXACT_IDENTIFIER",
  source: "local",
  identifier_id: "i1",
  scheme: "ISBN_13",
  normalized_value: "9780000000033",
  owned_holding_count: 0,
  ui_url: "https://x/releases/r2",
};

const committed = {
  status: 201,
  body: {
    work: { id: "w9", type: "BOOK", title: "Fresh Title", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/works/w9" },
    additional_works: [],
    release: { id: "r9", label: "Paperback", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/releases/r9" },
    holding: { id: "h9", ownership_kind: "PHYSICAL", status: "OWNED", revision: 1, ui_url: "/holdings/h9" },
    identifier: {},
    created: { work: true, release: true, holding: true, additional_works: [], identifier: true },
    warnings: [],
  },
};

function fakeCameraEnvironment() {
  vi.spyOn(window, "isSecureContext", "get").mockReturnValue(true);
  const track = { stop: vi.fn(), getCapabilities: () => ({ torch: true }), getSettings: () => ({ deviceId: "c1" }), applyConstraints: vi.fn(async () => {}) };
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] };
  Object.defineProperty(navigator, "mediaDevices", {
    value: { getUserMedia: vi.fn(async () => stream), enumerateDevices: async () => [{ deviceId: "c1", kind: "videoinput" }] },
    configurable: true,
  });
  vi.spyOn(HTMLMediaElement.prototype, "readyState", "get").mockReturnValue(4);
  vi.spyOn(HTMLVideoElement.prototype, "videoWidth", "get").mockReturnValue(640);
  vi.spyOn(HTMLVideoElement.prototype, "videoHeight", "get").mockReturnValue(480);
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  return track;
}

beforeEach(() => {
  camera.hits = [];
  resetSessionForTests();
});
afterEach(() => {
  Object.defineProperty(document, "hidden", { value: false, configurable: true });
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function typeCode(user: ReturnType<typeof userEvent.setup>, code: string) {
  const open = screen.queryByRole("button", { name: "Enter code", expanded: false });
  if (open) await user.click(open);
  const box = screen.getByRole("textbox", { name: "Enter code" });
  await user.clear(box);
  await user.type(box, code);
  await user.click(screen.getByRole("button", { name: "Look up" }));
}

describe("R1-02: one input owns the current item", () => {
  it("a camera read during an open typed-result confirmation is ignored", async () => {
    fakeCameraEnvironment();
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": { body: resolvedBody() }, "POST /api/v1/intake/commit": committed });
    const user = userEvent.setup();
    renderApp("/scan");
    await screen.findByTestId("viewfinder");

    await typeCode(user, "9780000000026");
    await user.click(await screen.findByRole("button", { name: "Create manually" }));
    await user.type(await screen.findByLabelText("Title"), "Half typed");

    camera.hits = [{ rawValue: "9780000000033", format: "ean_13" }]; // the camera now sees another barcode
    const gate = vi.spyOn(StabilityGate.prototype, "isLatched", "get");
    await waitFor(() => expect(gate.mock.results.filter((r) => r.value === true).length).toBeGreaterThanOrEqual(3));
    expect(screen.getByLabelText("Title")).toHaveValue("Half typed");
    expect(api.callsTo("POST /api/v1/intake/resolve")).toHaveLength(1);

    // Finishing the item re-arms the camera, which then reads the new code.
    await user.click(screen.getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/resolve")).toHaveLength(2), { timeout: 3000 });
  });

  it("holds the live camera for the entire photo decode", async () => {
    fakeCameraEnvironment();
    let deliver!: (bitmap: { close(): void }) => void;
    vi.stubGlobal("createImageBitmap", () => new Promise((resolve) => { deliver = resolve; }));
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": { body: resolvedBody() } });
    const user = userEvent.setup();
    renderApp("/scan");
    await waitFor(() => expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled());
    await user.upload(screen.getByLabelText("Barcode photo"), new File(["x"], "code.jpg", { type: "image/jpeg" }));
    const gate = vi.spyOn(StabilityGate.prototype, "isLatched", "get");
    camera.hits = [{ rawValue: "camera", format: "ean_13" }];
    await waitFor(() => expect(gate.mock.results.filter((r) => r.value === true).length).toBeGreaterThanOrEqual(2));
    expect(api.callsTo("POST /api/v1/intake/resolve")).toHaveLength(0);
    camera.hits = [{ rawValue: "photo", format: "ean_13" }];
    await act(async () => deliver({ close: () => {} }));
    await screen.findByTestId("state-none");
    expect(api.callsTo("POST /api/v1/intake/resolve").map((call) => call.body)).toEqual([expect.objectContaining({ raw_code: "photo" })]);
  });

  it("a slow earlier lookup cannot overwrite a newer one", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": { body: resolvedBody() } });
    const mocked = globalThis.fetch;
    let release!: () => void;
    const slow = new Promise<void>((r) => (release = r));
    let n = 0;
    vi.stubGlobal("fetch", async (input: Request | string) => {
      const req = input instanceof Request ? input : new Request(input);
      if (new URL(req.url, "http://localhost").pathname.endsWith("/intake/resolve")) {
        n++;
        if (n === 1) {
          await slow; // the first lookup answers last, with "no match"
          return mocked(req);
        }
        api.set("POST /api/v1/intake/resolve", { body: resolvedBody({ match_status: "KNOWN_RELEASE", matches: [releaseMatch] }) });
      }
      return mocked(req);
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await screen.findByLabelText("Enter code");

    await typeCode(user, "9780000000026"); // slow
    const loading = screen.getByRole("dialog", { name: "Barcode lookup" });
    expect(within(loading).getByRole("status")).toHaveTextContent("Looking up 9780000000026");
    await typeCode(user, "9780000000033"); // newer, answers first
    expect(await screen.findByTestId("state-known")).toBeInTheDocument();
    api.set("POST /api/v1/intake/resolve", { body: resolvedBody() });
    await act(async () => {
      release();
      await waitFor(() => expect(api.callsTo("POST /api/v1/intake/resolve")).toHaveLength(2));
    });
    expect(screen.getByTestId("state-known")).toBeInTheDocument();
    expect(screen.queryByTestId("state-none")).not.toBeInTheDocument();
  });

  it("closing the lookup drops a response that arrives afterwards", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": { body: resolvedBody() } });
    const mocked = globalThis.fetch;
    let release!: () => void;
    const slow = new Promise<void>((resolve) => { release = resolve; });
    vi.stubGlobal("fetch", async (input: Request | string) => {
      const req = input instanceof Request ? input : new Request(input);
      if (new URL(req.url, "http://localhost").pathname.endsWith("/intake/resolve")) await slow;
      return mocked(req);
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await screen.findByLabelText("Enter code");
    await typeCode(user, "9780000000026");
    const dialog = screen.getByRole("dialog", { name: "Barcode lookup" });
    await user.keyboard("{Escape}");
    expect(dialog).not.toBeInTheDocument();
    expect(screen.getByTestId("toast")).toHaveTextContent("Ready to scan");
    await act(async () => {
      release();
      await waitFor(() => expect(api.callsTo("POST /api/v1/intake/resolve")).toHaveLength(1));
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Enter code" })).toBeVisible();
  });
});

describe("R1-04: the confirm form survives Clear list", () => {
  it("keeps the typed values", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": { body: resolvedBody() }, "POST /api/v1/intake/commit": committed });
    const user = userEvent.setup();
    renderApp("/scan");
    await screen.findByLabelText("Enter code");
    await typeCode(user, "9780000000026");
    await user.click(await screen.findByRole("button", { name: "Create manually" }));
    await user.type(await screen.findByLabelText("Title"), "First");
    await user.click(screen.getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(screen.getByTestId("added-count")).toHaveTextContent("1"));

    await typeCode(user, "9780000000033");
    await user.click(await screen.findByRole("button", { name: "Create manually" }));
    await user.type(await screen.findByLabelText("Title"), "Second, in progress");
    expect(screen.queryByRole("button", { name: /^Recent/ })).not.toBeInTheDocument();
    act(() => clearSession());
    expect(screen.getByLabelText("Title")).toHaveValue("Second, in progress");
  });
});

const noop = () => {};

function CameraHarness() {
  const { videoRef, state, actions } = useCameraScanner(true, noop);
  return (
    <div>
      <video ref={videoRef} />
      <p data-testid="status">
        {state.status}:{state.status === "error" ? state.error.kind : ""}
      </p>
      <button onClick={() => void actions.toggleTorch()}>torch</button>
      <button onClick={() => void actions.togglePause()}>pause</button>
    </div>
  );
}

describe("R1-07: camera actions never escape as unhandled rejections", () => {
  it("a torch failure is routed to the error state", async () => {
    const track = fakeCameraEnvironment();
    track.applyConstraints.mockRejectedValue(Object.assign(new Error("no"), { name: "OverconstrainedError" }));
    const user = userEvent.setup();
    render(<CameraHarness />);
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("live"));
    await user.click(screen.getByText("torch"));
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("error:unsatisfiable"));
  });

  it("a failed resume is routed to the error state", async () => {
    fakeCameraEnvironment();
    const user = userEvent.setup();
    render(<CameraHarness />);
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("live"));
    await user.click(screen.getByText("pause"));
    // Tab hidden while paused releases the stream; reacquiring on resume then fails.
    Object.defineProperty(document, "hidden", { value: true, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    Object.defineProperty(document, "hidden", { value: false, configurable: true });
    (navigator.mediaDevices.getUserMedia as ReturnType<typeof vi.fn>).mockRejectedValue(Object.assign(new Error("x"), { name: "NotReadableError" }));
    await user.click(screen.getByText("pause"));
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("error:in_use"));
  });
});

describe("R2-07: a corrected code replaces an invalid one", () => {
  it("typing the fixed code after a wrong check digit looks it up without Rescan first", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": {
        status: 400,
        body: { error: { code: "INVALID_IDENTIFIER", message: "The check digit is wrong.", details: { expected_check_digit: "6" }, hint: null, request_id: "r" } },
      },
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await screen.findByLabelText("Enter code");
    await typeCode(user, "9780000000027");
    expect(await screen.findByTestId("state-invalid")).toBeInTheDocument();

    api.set("POST /api/v1/intake/resolve", { body: resolvedBody() });
    await typeCode(user, "9780000000026");
    expect(await screen.findByTestId("state-none")).toBeInTheDocument();
    expect(screen.queryByText(/Finish or skip the current item/)).not.toBeInTheDocument();
  });
});
