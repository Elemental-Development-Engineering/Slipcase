import { uploadImage, variantSrc } from "@/lib/api/images";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { PHOTO_POLL } from "@/features/images/PhotoPanel";
import { isHostBlocked, resetHostBlocked, setCsrfToken, type Schemas } from "@/lib/api/client";
import { apiError, loggedIn, mockApi, renderApp } from "./helpers";
import { noImages, releaseDetail } from "./fixtures";
import { candidatePage, jobView } from "./fixtures-metadata";

/** Minimal XMLHttpRequest double: records the request, lets a test script progress and the reply. */
class FakeXHR {
  static all: FakeXHR[] = [];
  static script: (x: FakeXHR) => void = () => {};
  upload: { onprogress: ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null } = { onprogress: null };
  headers: Record<string, string> = {};
  resHeaders: Record<string, string> = {};
  status = 0;
  statusText = "";
  responseText = "";
  withCredentials = false;
  method = "";
  url = "";
  form: FormData | null = null;
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  onabort: (() => void) | null = null;
  open(m: string, u: string) {
    this.method = m;
    this.url = u;
  }
  setRequestHeader(k: string, v: string) {
    this.headers[k] = v;
  }
  getResponseHeader(k: string) {
    return this.resHeaders[k] ?? null;
  }
  send(f: FormData) {
    this.form = f;
    FakeXHR.all.push(this);
    queueMicrotask(() => FakeXHR.script(this));
  }
  abort = vi.fn(() => this.onabort?.());
  reply(status: number, body: unknown, headers: Record<string, string> = {}) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.resHeaders = headers;
    this.onload?.();
  }
}

const imageView = (over: Record<string, unknown> = {}): Schemas["ImageResponse"] & Record<string, unknown> => ({
  id: "i1",
  owner: { kind: "RELEASE", id: "r1" },
  role: "COVER",
  is_primary: false,
  position: 0,
  mime_type: "image/jpeg",
  width: 1600,
  height: 2400,
  byte_size: 1000,
  sha256: "x",
  source: "USER_UPLOAD",
  provider: null,
  attribution: null,
  source_url: null,
  variants: [
    { size: 320, width: 320, height: 480, mime_type: "image/webp", byte_size: 1, url: "/api/v1/images/i1/variant/320" },
    { size: 1200, width: 1200, height: 1800, mime_type: "image/webp", byte_size: 1, url: "/api/v1/images/i1/variant/1200" },
  ],
  variants_job_id: null,
  created_by: "user:ada",
  created_at: "2026-11-07T16:00:00.000Z",
  updated_at: "2026-11-07T16:00:00.000Z",
  warnings: [],
  ...over,
});

const base = () => ({
  ...loggedIn,
  "GET /api/v1/releases/r1": { body: releaseDetail() },
  "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
});

const jpeg = (name = "cover.jpg", size = 2000) => {
  const f = new File(["x"], name, { type: "image/jpeg" });
  Object.defineProperty(f, "size", { value: size });
  return f;
};

const original = { ...PHOTO_POLL };
beforeEach(() => {
  FakeXHR.all = [];
  FakeXHR.script = () => {};
  vi.stubGlobal("XMLHttpRequest", FakeXHR);
  Object.assign(PHOTO_POLL, { first: 5, base: 5, cap: 10, maxMs: 3000 });
});
afterEach(() => {
  Object.assign(PHOTO_POLL, original);
  vi.unstubAllGlobals();
});

async function open() {
  renderApp("/releases/r1?tab=photos");
  return screen.findByRole("region", { name: "Photos" });
}

async function uploadSheet(panel: HTMLElement, user = userEvent.setup()) {
  await user.click(within(panel).getByRole("button", { name: "Add photo" }));
  return screen.findByRole("dialog", { name: "Add photo" });
}

async function manageSheet(panel: HTMLElement, index: number, user = userEvent.setup()) {
  await user.click((await within(panel).findAllByRole("button", { name: /^Open / }))[index]!);
  return screen.findByRole("dialog");
}

describe("image transport", () => {
  const fields = { owner: { kind: "WORK", id: "w1" }, role: "COVER", is_primary: false, position: 0 } as const;

  it("refreshes CSRF once and replays the same upload with its original key", async () => {
    setCsrfToken("expired");
    const api = mockApi({ "GET /api/v1/auth/me": { body: { csrf_token: "fresh" } } });
    FakeXHR.script = (x) => x.reply(403, { error: { code: "CSRF_FAILED" } });
    await expect(uploadImage(jpeg(), fields, "one-upload", () => {})).rejects.toMatchObject({ code: "CSRF_FAILED" });
    expect(FakeXHR.all.map((x) => x.headers["X-CSRF-Token"])).toEqual(["expired", "fresh"]);
    expect(FakeXHR.all.map((x) => x.headers["Idempotency-Key"])).toEqual(["one-upload", "one-upload"]);
    expect(api.callsTo("GET /api/v1/auth/me")).toHaveLength(1);
  });

  it("publishes host rejection and skips already-aborted requests", async () => {
    resetHostBlocked();
    FakeXHR.script = (x) => x.reply(400, { error: { code: "HOST_NOT_ALLOWED" } });
    await expect(uploadImage(jpeg(), fields, "key", () => {})).rejects.toMatchObject({ status: 400 });
    expect(isHostBlocked()).toBe(true);
    resetHostBlocked();
    await expect(uploadImage(jpeg(), fields, "key", () => {}, AbortSignal.abort())).rejects.toMatchObject({ name: "AbortError" });
    expect(FakeXHR.all).toHaveLength(1);
  });

  it.each(["javascript:void(0)", "//example.com/image", location.origin + "//example.com/image"])("rejects unsafe variant URL %s", (url) => {
    expect(variantSrc({ variants: [{ ...imageView().variants[0]!, url }] }, 320)).toBeUndefined();
  });
});

describe("phone photos", () => {
  it("aborts the active upload and discards queued files on unmount", async () => {
    mockApi(base());
    const { unmount } = renderApp("/releases/r1?tab=photos");
    const picker = await screen.findByTestId("photo-input-library");
    await userEvent.upload(picker, [jpeg("first.jpg"), jpeg("second.jpg")]);
    await screen.findByText("Queued…");
    unmount();
    expect(FakeXHR.all).toHaveLength(1);
    expect(FakeXHR.all[0]!.abort).toHaveBeenCalledTimes(1);
  });

  it("keeps an upload running while the reader checks a different tab", async () => {
    mockApi(base());
    const panel = await open();
    await userEvent.upload(within(panel).getByTestId("photo-input-library"), jpeg());
    await within(panel).findByRole("progressbar");
    await userEvent.click(screen.getByRole("tab", { name: "Details & Copies" }));
    expect(FakeXHR.all[0]!.abort).not.toHaveBeenCalled();
    await act(async () => FakeXHR.all[0]!.reply(201, imageView()));
    await userEvent.click(screen.getByRole("tab", { name: "Photos 0" }));
    expect(await within(panel).findByTestId("photo-notice")).toHaveTextContent("Photo added");
  });

  it("queues a lost response only once when retry is pressed twice", async () => {
    mockApi(base());
    FakeXHR.script = (xhr) => { if (FakeXHR.all.length === 1) xhr.onerror?.(); };
    const panel = await open();
    await userEvent.upload(within(panel).getByTestId("photo-input-library"), jpeg());
    const retry = await within(panel).findByRole("button", { name: "Try again" });
    act(() => { fireEvent.click(retry); fireEvent.click(retry); });
    await waitFor(() => expect(FakeXHR.all).toHaveLength(2));
    await act(async () => FakeXHR.all[1]!.reply(201, imageView()));
    await screen.findByText(/Photo added/);
    expect(FakeXHR.all).toHaveLength(2);
    expect(FakeXHR.all[1]!.headers["Idempotency-Key"]).toBe(FakeXHR.all[0]!.headers["Idempotency-Key"]);
  });

  it("offers camera capture and library pick for images", async () => {
    mockApi(base());
    const panel = await open();
    const cam = within(panel).getByTestId("photo-input-camera");
    expect(cam).toHaveAttribute("capture", "environment");
    expect(cam).toHaveAttribute("accept", "image/*");
    expect(within(panel).getByTestId("photo-input-library")).toHaveAttribute("multiple");
    expect(within(panel).queryByRole("button", { name: /Take photo/ })).not.toBeInTheDocument();
    const sheet = await uploadSheet(panel);
    expect(within(sheet).getByRole("button", { name: /Take photo/ })).toBeVisible();
    expect(within(sheet).getByText(/JPEG, PNG, WebP or HEIC/)).toBeVisible();
    const pick = vi.spyOn(within(panel).getByTestId("photo-input-library"), "click");
    await userEvent.click(within(sheet).getByRole("button", { name: /Choose from library/ }));
    expect(pick).toHaveBeenCalledOnce();
    await userEvent.keyboard("{Escape}");
    expect(sheet).not.toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Add photo" })).toHaveFocus();
  });

  it("uploads with role, owner, progress and an idempotency key, then shows a pending state until the 320 variant exists", async () => {
    let polls = 0;
    let finishUpload!: () => void;
    let uploaded = false;
    const api = mockApi({
      ...base(),
      "GET /api/v1/releases/r1": () => ({
        body: releaseDetail({ images: noImages(uploaded ? [imageView({ variants: polls < 2 ? [] : imageView().variants, is_primary: true })] : [], uploaded ? "i1" : null) }),
      }),
      "GET /api/v1/images/i1": () => {
        polls += 1;
        return { body: imageView({ variants: polls < 2 ? [] : imageView().variants }) };
      },
    });
    FakeXHR.script = (x) => {
      x.upload.onprogress?.({ lengthComputable: true, loaded: 50, total: 100 });
      finishUpload = () => {
        uploaded = true;
        x.reply(201, imageView({ variants: [], variants_job_id: "job1", is_primary: true }));
      };
    };
    const user = userEvent.setup();
    const panel = await open();
    const sheet = await uploadSheet(panel, user);
    await user.selectOptions(within(sheet).getByLabelText("What the photo shows"), "BACK");
    await user.click(within(sheet).getByRole("checkbox", { name: /main photo/ }));
    await user.upload(within(panel).getByTestId("photo-input-camera"), jpeg());

    expect(await within(panel).findByRole("progressbar", { name: /Uploading cover.jpg/ })).toHaveAttribute("value", "0.5");
    await act(async () => finishUpload());
    expect(await within(panel).findByText("Preparing preview…")).toBeInTheDocument();
    const x = FakeXHR.all[0]!;
    expect(x.method).toBe("POST");
    expect(x.url).toBe("/api/v1/images");
    expect(x.headers["Idempotency-Key"]).toBeTruthy();
    expect(x.form!.get("release_id")).toBe("r1");
    expect(x.form!.get("role")).toBe("BACK");
    expect(x.form!.get("is_primary")).toBe("true");
    expect((x.form!.get("file") as File).name).toBe("cover.jpg");

    const img = await within(panel).findByRole("img", { name: "Cover (front) photo" });
    expect(img).toHaveAttribute("src", "/api/v1/images/i1/variant/320");
    expect(polls).toBeGreaterThanOrEqual(2);
    expect(api.callsTo("GET /api/v1/images/i1").length).toBeGreaterThanOrEqual(2);
    // The upload refreshed the owner detail, which is where the list of photos comes from.
    expect(api.callsTo("GET /api/v1/releases/r1").length).toBeGreaterThanOrEqual(2);
  });

  it("refuses files over 15 MB before sending anything", async () => {
    mockApi(base());
    const user = userEvent.setup();
    const panel = await open();
    await user.upload(within(panel).getByTestId("photo-input-library"), jpeg("huge.jpg", 16 * 1024 * 1024));
    expect(await within(panel).findByRole("alert")).toHaveTextContent(/huge.jpg.*16\.0 MB.*limit is 15 MB/);
    expect(FakeXHR.all).toHaveLength(0);
    expect(within(panel).queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  it.each([
    [413, "UPLOAD_TOO_LARGE", { limit_bytes: 15728640 }, /too large.*15 MB/],
    [415, "UNSUPPORTED_MEDIA_TYPE", { accepted: ["image/jpeg"] }, /JPEG, PNG, WebP or HEIC/],
    [422, "image_decode_failed", {}, /could not be read as a photo/],
    [422, "image_too_many_pixels", {}, /too many pixels/],
    [422, "image_limit_reached", {}, /maximum of 50 photos/],
    [429, "RATE_LIMITED", {}, /Too many uploads/],
  ])("explains a %i %s answer", async (status, code, details, text) => {
    mockApi(base());
    FakeXHR.script = (x) => x.reply(status, { error: { code, message: code, details, hint: null, request_id: "r" } });
    const user = userEvent.setup();
    const panel = await open();
    await user.upload(within(panel).getByTestId("photo-input-library"), jpeg());
    expect(await within(panel).findByRole("alert")).toHaveTextContent(text);
  });

  it("reads 422 VALIDATION_FAILED field codes too", async () => {
    mockApi(base());
    FakeXHR.script = (x) =>
      x.reply(422, { error: { code: "VALIDATION_FAILED", message: "bad", details: { errors: [{ loc: ["body", "file"], code: "image_decode_failed", message: "bad" }] }, hint: null, request_id: "r" } });
    const user = userEvent.setup();
    const panel = await open();
    await user.upload(within(panel).getByTestId("photo-input-library"), jpeg());
    expect(await within(panel).findByRole("alert")).toHaveTextContent(/could not be read as a photo/);
  });

  it("reuses the key when the response was lost, and uses a fresh key after a definitive error", async () => {
    let added = false;
    mockApi({
      ...base(),
      "GET /api/v1/releases/r1": () => ({ body: releaseDetail({ images: noImages(added ? [imageView()] : []) }) }),
    });
    let n = 0;
    FakeXHR.script = (x) => {
      n += 1;
      if (n === 1) return x.onerror?.();
      if (n === 2) return x.reply(422, { error: { code: "image_decode_failed", message: "bad", details: {}, hint: null, request_id: "r" } });
      added = true;
      x.reply(201, imageView());
    };
    const user = userEvent.setup();
    const panel = await open();
    await user.upload(within(panel).getByTestId("photo-input-library"), jpeg());
    await within(panel).findByText(/Could not reach the server/);
    await user.click(within(panel).getByRole("button", { name: "Try again" }));
    await within(panel).findByText(/could not be read as a photo/);
    await user.click(within(panel).getByRole("button", { name: "Try again" }));
    await within(panel).findByRole("img", { name: /photo/ });
    const keys = FakeXHR.all.map((x) => x.headers["Idempotency-Key"]);
    expect(keys).toHaveLength(3);
    expect(keys[1]).toBe(keys[0]); // lost response: same attempt
    expect(keys[2]).not.toBe(keys[1]); // answered with an error: new attempt
  });
});

describe("upload retries keep the idempotent form", () => {
  it("a lost-response retry after a sibling upload sends the same position, role, primary flag and key", async () => {
    const added: Schemas["ImageResponse"][] = [];
    mockApi({
      ...base(),
      "GET /api/v1/releases/r1": () => ({ body: releaseDetail({ images: noImages(added) }) }),
    });
    let n = 0;
    FakeXHR.script = (x) => {
      n += 1;
      if (n === 1) return x.onerror?.(); // a.jpg: the response is lost
      const img = imageView({ id: `i${n}` });
      added.push(img);
      x.reply(201, img);
    };
    const user = userEvent.setup();
    const panel = await open();
    const sheet = await uploadSheet(panel, user);
    await user.selectOptions(within(sheet).getByLabelText("What the photo shows"), "BACK");
    await user.upload(within(panel).getByTestId("photo-input-library"), [jpeg("a.jpg"), jpeg("b.jpg")]);
    await within(panel).findByText(/Could not reach the server/);
    await waitFor(() => expect(within(panel).getAllByTestId("photo")).toHaveLength(1)); // b.jpg landed
    // Changing the form now must not leak into the retry of a.jpg.
    const reopened = await uploadSheet(panel, user);
    await user.selectOptions(within(reopened).getByLabelText("What the photo shows"), "SPINE");
    await user.keyboard("{Escape}");
    await user.click(within(panel).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(within(panel).getAllByTestId("photo")).toHaveLength(2));
    const [first, , retry] = FakeXHR.all;
    expect(retry!.headers["Idempotency-Key"]).toBe(first!.headers["Idempotency-Key"]);
    for (const field of ["position", "role", "is_primary", "release_id"]) expect(retry!.form!.get(field)).toBe(first!.form!.get(field));
    expect(retry!.form!.get("position")).toBe("0");
  });

  it("'Use as the main photo' applies to the first file of a multi-select only", async () => {
    const added: Schemas["ImageResponse"][] = [];
    mockApi({ ...base(), "GET /api/v1/releases/r1": () => ({ body: releaseDetail({ images: noImages(added) }) }) });
    FakeXHR.script = (x) => {
      const img = imageView({ id: `i${FakeXHR.all.length}` });
      added.push(img);
      x.reply(201, img);
    };
    const user = userEvent.setup();
    const panel = await open();
    const sheet = await uploadSheet(panel, user);
    await user.click(within(sheet).getByRole("checkbox", { name: /main photo/ }));
    await user.upload(within(panel).getByTestId("photo-input-library"), [jpeg("a.jpg"), jpeg("b.jpg"), jpeg("c.jpg")]);
    await waitFor(() => expect(FakeXHR.all).toHaveLength(3));
    expect(FakeXHR.all.map((x) => x.form!.get("is_primary"))).toEqual(["true", "false", "false"]);
    expect(within(await uploadSheet(panel, user)).getByRole("checkbox", { name: /main photo/ })).not.toBeChecked();
  });

  it("409 IDEMPOTENCY_MISMATCH means the photo may exist: refresh the photos, keep the key, offer no blind retry", async () => {
    const api = mockApi(base());
    FakeXHR.script = (x) => x.reply(409, { error: { code: "IDEMPOTENCY_MISMATCH", message: "mismatch", details: { original_request_id: "r0" }, hint: null, request_id: "r" } });
    const user = userEvent.setup();
    const panel = await open();
    const before = api.callsTo("GET /api/v1/releases/r1").length;
    await user.upload(within(panel).getByTestId("photo-input-library"), jpeg());
    expect(await within(panel).findByRole("alert")).toHaveTextContent(/may already have been added/);
    expect(api.callsTo("GET /api/v1/releases/r1").length).toBeGreaterThan(before);
    expect(within(panel).queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Dismiss" })).toBeInTheDocument();
    expect(FakeXHR.all).toHaveLength(1);
  });
});

describe("photo management", () => {
  const i1 = () => imageView({ is_primary: true });
  const i2 = () => imageView({ id: "i2", role: "BACK", position: 1, variants: imageView().variants.map((v) => ({ ...v, url: v.url.replace("i1", "i2") })) });
  let deleted = false;
  const seed = () => {
    deleted = false;
    return mockApi({
      ...base(),
      "GET /api/v1/releases/r1": () => ({ body: releaseDetail({ images: noImages(deleted ? [i1()] : [i1(), i2()], "i1") }) }),
    });
  };

  it("lists photos from the owner detail and does not poll photos that already have variants", async () => {
    const api = seed();
    const panel = await open();
    expect(await within(panel).findAllByTestId("photo")).toHaveLength(2);
    expect(within(panel).getAllByRole("img").map((i) => i.getAttribute("src"))).toEqual(["/api/v1/images/i1/variant/320", "/api/v1/images/i2/variant/320"]);
    // Only the cover_id photo carries the Main badge.
    expect(within(within(panel).getAllByTestId("photo")[0]!).getByText("Main")).toBeInTheDocument();
    expect(within(within(panel).getAllByTestId("photo")[1]!).queryByText("Main")).not.toBeInTheDocument();
    vi.useFakeTimers();
    try {
      await act(() => vi.advanceTimersByTimeAsync(PHOTO_POLL.first * 2));
    } finally {
      vi.useRealTimers();
    }
    expect(api.calls.filter((c) => c.path.startsWith("/api/v1/images/"))).toHaveLength(0);
  });

  it("polls only the photo whose variants are still empty, then stops", async () => {
    let polls = 0;
    const api = seed();
    api.set("GET /api/v1/releases/r1", { body: releaseDetail({ images: noImages([i1(), imageView({ id: "i2", position: 1, variants: [] })], "i1") }) });
    api.set("GET /api/v1/images/i2", () => {
      polls += 1;
      return { body: imageView({ id: "i2", variants: imageView().variants.map((v) => ({ ...v, url: v.url.replace("i1", "i2") })) }) };
    });
    const panel = await open();
    await waitFor(() => expect(within(panel).getAllByRole("img").map((i) => i.getAttribute("src"))).toContain("/api/v1/images/i2/variant/320"));
    expect(polls).toBe(1);
    expect(api.callsTo("GET /api/v1/images/i1")).toHaveLength(0);
  });

  const stuck = () => imageView({ id: "i2", role: "BACK", position: 4, variants: [], variants_job_id: "job9" });

  it("a FAILED variants job shows 'Preview could not be made' with Replace and Delete; Replace keeps role, main flag and position", async () => {
    const api = seed();
    api.set("GET /api/v1/releases/r1", { body: releaseDetail({ images: noImages([i1(), stuck()], "i1") }) });
    api.set("GET /api/v1/images/i2", { body: stuck() });
    api.set("GET /api/v1/jobs/job9", { body: jobView({ id: "job9", type: "IMAGE_VARIANTS", state: "FAILED", last_error: "decode failed" }) });
    FakeXHR.script = (x) => x.reply(201, imageView({ id: "i3", role: "BACK", position: 4 }));
    const user = userEvent.setup();
    const panel = await open();
    expect(await within(panel).findByText("Preview could not be made")).toBeInTheDocument();
    expect(within(panel).queryByText("Preparing preview…")).not.toBeInTheDocument();
    const failed = within(panel).getByTestId("photo-failed");
    expect(within(failed).getByRole("button", { name: "Delete photo 2" })).toBeInTheDocument();
    expect(within(panel).getAllByRole("button", { name: "Delete photo 2" })).toHaveLength(1);

    await user.click(within(failed).getByRole("button", { name: "Replace photo 2" }));
    await user.upload(within(panel).getByTestId("photo-input-replace"), jpeg("again.jpg"));
    await within(panel).findByText("Photo replaced.");
    const x = FakeXHR.all[0]!;
    expect(x.form!.get("replaces_image_id")).toBe("i2");
    expect(x.form!.get("role")).toBe("BACK");
    expect(x.form!.get("is_primary")).toBe("false");
    expect(x.form!.get("position")).toBe("4");
  });

  it("when polling gives up while the job is only PENDING, it says the preview is still being prepared and offers no failure actions", async () => {
    Object.assign(PHOTO_POLL, { maxMs: 30 });
    const api = seed();
    api.set("GET /api/v1/releases/r1", { body: releaseDetail({ images: noImages([i1(), stuck()], "i1") }) });
    api.set("GET /api/v1/images/i2", { body: stuck() });
    api.set("GET /api/v1/jobs/job9", { body: jobView({ id: "job9", type: "IMAGE_VARIANTS", state: "PENDING" }) });
    const panel = await open();
    expect(await within(panel).findByText("Still preparing the preview — reload later")).toBeInTheDocument();
    expect(within(panel).queryByText("Preview could not be made")).not.toBeInTheDocument();
    expect(within(panel).queryByTestId("photo-failed")).not.toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Replace photo 2" })).not.toBeInTheDocument();
  });

  it("when polling gives up and the job cannot be read, it is not reported as a failure either", async () => {
    Object.assign(PHOTO_POLL, { maxMs: 30 });
    const api = seed();
    api.set("GET /api/v1/releases/r1", { body: releaseDetail({ images: noImages([i1(), stuck()], "i1") }) });
    api.set("GET /api/v1/images/i2", { body: stuck() });
    api.set("GET /api/v1/jobs/job9", apiError(404, "NOT_FOUND", "Job not found.", { resource_type: "job" }));
    const panel = await open();
    expect(await within(panel).findByText("Still preparing the preview — reload later")).toBeInTheDocument();
    expect(within(panel).queryByTestId("photo-failed")).not.toBeInTheDocument();
  });

  it("a CANCELLED variants job also shows 'Preview could not be made'", async () => {
    const api = seed();
    api.set("GET /api/v1/releases/r1", { body: releaseDetail({ images: noImages([i1(), stuck()], "i1") }) });
    api.set("GET /api/v1/images/i2", { body: stuck() });
    api.set("GET /api/v1/jobs/job9", { body: jobView({ id: "job9", type: "IMAGE_VARIANTS", state: "CANCELLED" }) });
    const panel = await open();
    expect(await within(panel).findByText("Preview could not be made")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Replace photo 2" })).toBeInTheDocument();
  });

  it("opens the 1200 variant in a lightbox, traps focus, closes on Escape and restores focus", async () => {
    seed();
    const user = userEvent.setup();
    const panel = await open();
    const opener = await within(panel).findByRole("button", { name: "Open cover (front) photo 1 of 2" });
    // Each thumbnail has its own name.
    expect(within(panel).getByRole("button", { name: "Open back photo 2 of 2" })).toBeInTheDocument();
    await user.click(opener);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("img")).toHaveAttribute("src", "/api/v1/images/i1/variant/1200");
    expect(within(dialog).getByRole("button", { name: "Close" })).toHaveFocus();
    await user.tab({ shift: true });
    expect(within(dialog).getByRole("button", { name: "Delete photo" })).toHaveFocus();
    await user.tab();
    expect(within(dialog).getByRole("button", { name: "Close" })).toHaveFocus();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(opener).toHaveFocus();
  });

  it("deletes only after confirmation", async () => {
    const api = seed();
    api.set("DELETE /api/v1/images/i2", () => {
      deleted = true;
      return { body: { id: "i2", deleted: true, warnings: [] } };
    });
    const user = userEvent.setup();
    const panel = await open();
    expect(within(panel).queryByRole("button", { name: /Delete photo/ })).not.toBeInTheDocument();
    const opener = within(panel).getByRole("button", { name: /^Open back/ });
    const viewer = await manageSheet(panel, 1, user);
    await user.click(within(viewer).getByRole("button", { name: "Delete photo" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete this photo?" });
    expect(api.callsTo("DELETE /api/v1/images/i2")).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(api.callsTo("DELETE /api/v1/images/i2")).toHaveLength(0);
    expect(await screen.findByRole("dialog", { name: "Back photo" })).toBeVisible();
    await user.keyboard("{Escape}");
    expect(opener).toHaveFocus();
    await user.click(opener);
    await user.click(within(screen.getByRole("dialog", { name: "Back photo" })).getByRole("button", { name: "Delete photo" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete photo" }));
    await waitFor(() => expect(api.callsTo("DELETE /api/v1/images/i2")).toHaveLength(1));
    expect(api.callsTo("DELETE /api/v1/images/i2")[0]!.headers.get("Idempotency-Key")).toBeTruthy();
    await waitFor(() => expect(within(panel).queryByRole("button", { name: /^Open back/ })).not.toBeInTheDocument());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.callsTo("GET /api/v1/releases/r1").length).toBeGreaterThanOrEqual(2); // owner detail refetched
  });

  it("makes a photo the main one and re-roles it", async () => {
    const api = seed();
    api.set("PATCH /api/v1/images/i1", { body: imageView() });
    api.set("PATCH /api/v1/images/i2", { body: imageView({ id: "i2" }) });
    const user = userEvent.setup();
    const panel = await open();
    const viewer = await manageSheet(panel, 1, user);
    await user.click(within(viewer).getByRole("button", { name: "Make main photo" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/images/i2")).toHaveLength(1));
    expect(api.callsTo("PATCH /api/v1/images/i2")[0]!.body).toEqual({ is_primary: true });

    await waitFor(() => expect(within(viewer).getByRole("button", { name: "Make main photo" })).toBeEnabled());
    await user.keyboard("{Escape}");
    const first = await manageSheet(panel, 0, user);
    await user.selectOptions(within(first).getByLabelText("Role of photo 1"), "SPINE");
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/images/i1")).toHaveLength(1));
    expect(api.callsTo("PATCH /api/v1/images/i1")[0]!.body).toEqual({ role: "SPINE" });
  });

  const img = (id: string, position: number, over: Record<string, unknown> = {}) =>
    imageView({ id, position, variants: imageView().variants.map((v) => ({ ...v, url: v.url.replace("i1", id) })), ...over });

  it("reorders by renumbering the non-primary photos, even when stored positions have gaps", async () => {
    const api = seed();
    // Display order: the primary first, then position ascending (5, 9).
    api.set("GET /api/v1/releases/r1", { body: releaseDetail({ images: noImages([img("i1", 0, { is_primary: true }), img("i2", 5), img("i3", 9)], "i1") }) });
    api.set("PATCH /api/v1/images/i2", { body: img("i2", 1) });
    api.set("PATCH /api/v1/images/i3", { body: img("i3", 0) });
    const user = userEvent.setup();
    const panel = await open();
    // The primary always sorts first, so it cannot move and nothing can move above it.
    const main = await manageSheet(panel, 0, user);
    expect(within(main).getByRole("button", { name: "Move later (photo 1)" })).toBeDisabled();
    expect(within(main).getByRole("button", { name: "Move earlier (photo 1)" })).toBeDisabled();
    await user.keyboard("{Escape}");
    const second = await manageSheet(panel, 1, user);
    expect(within(second).getByRole("button", { name: "Move earlier (photo 2)" })).toBeDisabled();
    await user.keyboard("{Escape}");
    const third = await manageSheet(panel, 2, user);
    expect(within(third).getByRole("button", { name: "Move later (photo 3)" })).toBeDisabled();

    await user.click(within(third).getByRole("button", { name: "Move earlier (photo 3)" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/images/i2")).toHaveLength(1));
    expect(api.callsTo("PATCH /api/v1/images/i3")[0]!.body).toEqual({ position: 0 });
    expect(api.callsTo("PATCH /api/v1/images/i2")[0]!.body).toEqual({ position: 1 });
    expect(api.callsTo("PATCH /api/v1/images/i1")).toHaveLength(0);
  });

  it("refetches the release after a partially applied reorder", async () => {
    const api = seed();
    const route = "GET /api/v1/releases/r1";
    api.set(route, { body: releaseDetail({ images: noImages([img("i2", 5), img("i3", 9)]) }) });
    api.set("PATCH /api/v1/images/i3", { body: img("i3", 0) });
    api.set("PATCH /api/v1/images/i2", apiError(503, "MAINTENANCE_IN_PROGRESS", "maintenance"));
    const panel = await open();
    const viewer = await manageSheet(panel, 1);
    const earlier = within(viewer).getByRole("button", { name: "Move earlier (photo 2)" });
    const reads = api.callsTo(route).length;
    await userEvent.click(earlier);
    expect(await within(viewer).findByTestId("photo-notice")).toHaveTextContent(/maintenance/);
    expect(api.callsTo("PATCH /api/v1/images/i3")).toHaveLength(1);
    expect(api.callsTo("PATCH /api/v1/images/i2")).toHaveLength(1);
    expect(api.callsTo(route).length).toBeGreaterThan(reads);
  });

  it("patches only the photos whose position changes", async () => {
    const api = seed();
    api.set("GET /api/v1/releases/r1", { body: releaseDetail({ images: noImages([img("i1", 0), img("i2", 1), img("i3", 2)], "i1") }) });
    api.set("PATCH /api/v1/images/i2", { body: img("i2", 2) });
    api.set("PATCH /api/v1/images/i3", { body: img("i3", 1) });
    const user = userEvent.setup();
    const panel = await open();
    const second = await manageSheet(panel, 1, user);
    expect(within(second).getByRole("button", { name: "Move earlier (photo 2)" })).toBeEnabled(); // no primary: all movable
    await user.keyboard("{Escape}");
    const third = await manageSheet(panel, 2, user);
    await user.click(within(third).getByRole("button", { name: "Move earlier (photo 3)" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/images/i2")).toHaveLength(1));
    expect(api.callsTo("PATCH /api/v1/images/i3")[0]!.body).toEqual({ position: 1 });
    expect(api.callsTo("PATCH /api/v1/images/i2")[0]!.body).toEqual({ position: 2 });
    expect(api.callsTo("PATCH /api/v1/images/i1")).toHaveLength(0);
  });

  it("shows a server error from a photo edit instead of failing silently", async () => {
    const api = seed();
    api.set("PATCH /api/v1/images/i2", apiError(503, "MAINTENANCE_IN_PROGRESS", "maintenance"));
    const user = userEvent.setup();
    const panel = await open();
    const viewer = await manageSheet(panel, 1, user);
    await user.click(within(viewer).getByRole("button", { name: "Make main photo" }));
    expect(await within(viewer).findByTestId("photo-notice")).toHaveTextContent(/maintenance/);
  });
});
