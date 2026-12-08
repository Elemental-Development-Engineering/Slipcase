import { randomUUID } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";
import { apiJson, asAgent, issueAgentToken, login } from "./support";

// M6-06 through the UI, against the real backend: an agent token files a proposal over REST and the
// admin (its sponsor) decides it in /review. The verify line of the plan is the stale path: a person's
// edits made after the proposal are never silently overwritten.

interface Work {
  id: string;
  revision: number;
  title: string;
  description: string | null;
  original_year: number | null;
}

async function arrange(page: Page, title: string): Promise<{ token: string; work: Work }> {
  await login(page);
  const token = await issueAgentToken(page, `e2e-rev-${randomUUID().slice(0, 8)}`, ["catalog:read", "proposals:write"]);
  const work = await apiJson<Work>(page, "POST", "/api/v1/works", { type: "BOOK", title, metadata_state: "PROVISIONAL" });
  return { token, work };
}

/** The agent proposes a new title and description for `work`, filed at its current revision. */
async function propose(page: Page, token: string, work: Work, rationale: string): Promise<string> {
  const filed = await asAgent<{ id: string; status: string; ui_url: string }>(
    page,
    token,
    "POST",
    "/api/v1/proposals",
    {
      rationale,
      evidence: { identifiers: [{ scheme: "ISBN_13", value: "9780000000002" }], notes: "Read off the title page." },
      operations: [
        {
          command: "UpdateWork",
          target_entity_type: "work",
          target_id: work.id,
          expected_revision: work.revision,
          payload: { title: `${work.title} (agent)`, description: "Agent blurb" },
        },
      ],
    },
    201,
  );
  expect(filed.status).toBe("PENDING");
  expect(filed.ui_url).toMatch(new RegExp(`/review/${filed.id}$`));
  return filed.id;
}

const getWork = (page: Page, id: string) => apiJson<Work>(page, "GET", `/api/v1/works/${id}`);
interface Applied {
  seq: number;
  expected_revision: number | null;
  payload: Record<string, unknown>;
}
const getProposal = (page: Page, id: string) =>
  apiJson<{
    status: string;
    modified_by_reviewer: boolean;
    review_note: string | null;
    applied_result: { operations: Applied[]; skipped: { seq: number; reason: string }[] } | null;
  }>(page, "GET", `/api/v1/proposals/${id}`);

test("an agent's proposal is approved from the queue and the change appears", async ({ page }) => {
  const { token, work } = await arrange(page, "E2E Review Approve");
  const rationale = `Approve me ${randomUUID().slice(0, 6)}`;
  const id = await propose(page, token, work, rationale);

  await page.goto("/library");
  const review = page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /^Review, \d+ waiting$/ });
  await expect(review).toBeVisible();
  await review.click();
  await expect(page.getByRole("heading", { level: 1, name: "Review" })).toBeVisible();
  const row = page.getByRole("list", { name: "Proposals" }).getByRole("listitem").filter({ hasText: rationale });
  await expect(row).toContainText(/From e2e-rev-\w+ \(agent\), sponsored by e2e/);
  await expect(row).toContainText("Changes a field a person entered");
  await row.getByRole("link", { name: "Edit a title" }).click();
  await expect(page).toHaveURL(new RegExp(`/review/${id}$`));

  const fields = page.getByRole("table", { name: "Change 1 fields" });
  await expect(fields.getByRole("row", { name: /^Title/ })).toContainText("E2E Review Approve (agent)");
  await expect(page.getByRole("region", { name: "Evidence" })).toContainText("ISBN_13 9780000000002");
  await expect(page.getByRole("region", { name: "Evidence" })).toContainText("Read off the title page.");

  const decisions = page.getByRole("group", { name: "Proposal decisions" });
  const approved = page.waitForResponse((r) => r.url().endsWith(`/api/v1/proposals/${id}/approve`));
  await page.getByLabel("Note (optional)").fill("Matches the book.");
  await decisions.getByRole("button", { name: "Approve", exact: true }).click();
  const res = await approved;
  expect(res.status()).toBe(200);
  expect(res.request().headers()["if-match"]).toBe('"1"');
  await expect(page.getByText("Approved and applied.")).toBeVisible();
  // Approved as filed (no resolutions sent), by the sponsor, with the note.
  expect(await getProposal(page, id)).toMatchObject({ status: "APPROVED", modified_by_reviewer: false, review_note: "Matches the book." });

  await page.getByRole("link", { name: "Open the title" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("E2E Review Approve (agent)");
  expect((await getWork(page, work.id)).description).toBe("Agent blurb");

  await page.goto("/review");
  const filters = page.getByRole("group", { name: "Proposal status" });
  await expect(filters.getByRole("button", { name: "Waiting for review", pressed: true })).toBeVisible();
  await filters.getByRole("button", { name: "Approved" }).click();
  await expect(page).toHaveURL(/status=APPROVED/);
  await expect(page.getByRole("list", { name: "Proposals" })).toContainText(rationale);
});

test("a rejected proposal changes nothing", async ({ page }) => {
  const { token, work } = await arrange(page, "E2E Review Reject");
  const id = await propose(page, token, work, "Reject me");
  await page.goto(`/review/${id}`);
  await page.getByRole("button", { name: "Reject" }).click();
  const dialog = page.getByRole("dialog", { name: "Reject this proposal?" });
  await dialog.getByLabel("Reason").fill("The title page says otherwise.");
  await dialog.getByRole("button", { name: "Reject proposal" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Rejected");
  await expect(page.getByText("The title page says otherwise.")).toBeVisible();
  const after = await getWork(page, work.id);
  expect(after.title).toBe("E2E Review Reject");
  expect(after.revision).toBe(work.revision);
  // The agent sees its decision.
  const seen = await asAgent<{ status: string; review_note: string }>(page, token, "GET", `/api/v1/proposals/${id}`);
  expect(seen).toMatchObject({ status: "REJECTED", review_note: "The title page says otherwise." });
});

test("stale: a person's edits since the proposal survive approval, also through a second conflict", async ({ page }) => {
  const { token, work } = await arrange(page, "E2E Review Stale");
  const id = await propose(page, token, work, "Stale me");

  // A person edits the same Work: the title (which the proposal also sets) and the year (which it does not).
  const edited = await apiJson<Work>(page, "PATCH", `/api/v1/works/${work.id}`, { title: "E2E Review Stale (person)", original_year: 1999 }, { headers: { "If-Match": `"${work.revision}"` } });

  await page.goto(`/review/${id}`);
  await expect(page.getByText(/A person changed a record this proposal edits after it was made/)).toBeVisible();
  const fields = page.getByRole("table", { name: "Change 1 fields" });
  const titleRow = fields.getByRole("row", { name: /^Title/ });
  await expect(titleRow).toContainText("E2E Review Stale (person)");
  await expect(titleRow).toContainText("Changed by a person since this was proposed");
  await expect(fields.getByRole("row", { name: /^Description/ })).not.toContainText("Changed by a person");
  const approve = page.getByRole("button", { name: "Approve with changes" });
  await expect(approve).toBeDisabled();

  const resolve = page.getByRole("group", { name: "Resolve Title" });
  await resolve.getByRole("radio", { name: /Keep the current value/ }).check();
  await expect(approve).toBeEnabled();

  // Before the reviewer presses Approve, the person edits again (the year once more): the server
  // answers 409, the page reloads, nothing was applied, and the reviewer has to choose again.
  await apiJson(page, "PATCH", `/api/v1/works/${work.id}`, { original_year: 2001 }, { headers: { "If-Match": `"${edited.revision}"` } });
  const first = page.waitForResponse((r) => r.url().endsWith(`/api/v1/proposals/${id}/approve`));
  await approve.click();
  expect((await first).status()).toBe(409);
  await expect(page.getByText(/Nothing was applied/)).toBeVisible();
  await expect(resolve.getByRole("radio", { name: /Keep the current value/ })).not.toBeChecked();
  await expect(approve).toBeDisabled();
  expect((await getWork(page, work.id)).title).toBe("E2E Review Stale (person)");

  await resolve.getByRole("radio", { name: /Keep the current value/ }).check();
  const second = page.waitForResponse((r) => r.url().endsWith(`/api/v1/proposals/${id}/approve`));
  await approve.click();
  const res = await second;
  expect(res.status()).toBe(200);
  await expect(page.getByText("Approved and applied.")).toBeVisible();
  // The server applied the description alone (the reviewer kept the title), at the revision the reviewer saw.
  const decided = await getProposal(page, id);
  expect(decided.modified_by_reviewer).toBe(true);
  expect(decided.applied_result?.operations).toEqual([expect.objectContaining({ seq: 1, expected_revision: edited.revision + 1, payload: { description: "Agent blurb" } })]);

  const after = await getWork(page, work.id);
  expect(after.title).toBe("E2E Review Stale (person)"); // the touched field the reviewer kept
  expect(after.original_year).toBe(2001); // the person's edit the proposal never touched
  expect(after.description).toBe("Agent blurb"); // the rest of the proposal applied
});

test("stale with two changes to one record: one a person already made is skipped and the other still applies (R2-01, R3-01)", async ({ page }) => {
  const { token, work } = await arrange(page, "E2E Review Two");
  // Change 1 sets the description at the filed revision; change 2 sets the year at the one change 1 leaves.
  const filed = await asAgent<{ id: string }>(
    page,
    token,
    "POST",
    "/api/v1/proposals",
    {
      rationale: "Two changes",
      operations: [
        { command: "UpdateWork", target_entity_type: "work", target_id: work.id, expected_revision: work.revision, payload: { description: "Agent blurb" } },
        { command: "UpdateWork", target_entity_type: "work", target_id: work.id, expected_revision: work.revision + 1, payload: { original_year: 1984 } },
      ],
    },
    201,
  );
  // A person makes change 1 themselves, so at approval it changes nothing and bumps nothing.
  const edited = await apiJson<Work>(page, "PATCH", `/api/v1/works/${work.id}`, { description: "Agent blurb" }, { headers: { "If-Match": `"${work.revision}"` } });

  await page.goto(`/review/${filed.id}`);
  await expect(page.getByRole("region", { name: "Change 1" })).toContainText("Already in the record");
  await expect(page.getByRole("region", { name: "Change 2" })).not.toContainText("Already done");
  const approve = page.getByRole("button", { name: "Approve", exact: true });
  await expect(approve).toBeEnabled();
  const res = page.waitForResponse((r) => r.url().endsWith(`/api/v1/proposals/${filed.id}/approve`));
  await approve.click();
  expect((await res).status()).toBe(200);
  await expect(page.getByText("Approved and applied.")).toBeVisible();
  await expect(page.getByRole("region", { name: "Change 1" })).toContainText("Not applied: the record already had these values.");
  // The server skipped change 1 and ran change 2 at the revision the record really was at.
  const decided = await getProposal(page, filed.id);
  expect(decided.modified_by_reviewer).toBe(false);
  expect(decided.applied_result?.skipped).toEqual([{ seq: 1, reason: "NO_CHANGE" }]);
  expect(decided.applied_result?.operations).toEqual([expect.objectContaining({ seq: 2, expected_revision: edited.revision, payload: { original_year: 1984 } })]);
  const after = await getWork(page, work.id);
  expect([after.description, after.original_year, after.revision]).toEqual(["Agent blurb", 1984, edited.revision + 1]);
});
