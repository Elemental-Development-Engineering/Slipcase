import { describe, expect, it } from "vitest";
import { age, canonical, conflicts, decide, deletedBases, draftKey, editText, emptyDraft, fieldKey, fieldStates, formatValue, parseEdit, sameValue, seenRevisions, targetPath, unacknowledged } from "@/features/review/model";
import { op, view } from "./fixtures-proposals";

/** A person retitled the work (a field the proposal sets) and set its year (one it does not). */
const staleOp = () =>
  op({
    current_revision: 4,
    stale: true,
    diff: [
      { field: "title", original: "Old title", current: "Person title", proposed: "Agent title" },
      { field: "description", original: null, current: null, proposed: "Agent blurb" },
    ],
    base_revisions: [{ entity_type: "work", id: "w1", revision: 3, current_revision: 4 }],
  });

describe("equality", () => {
  it("ignores object key order but not list order", () => {
    expect(canonical({ b: 1, a: [{ y: 2, x: 1 }] })).toBe(canonical({ a: [{ x: 1, y: 2 }], b: 1 }));
    expect(sameValue([{ code: "DVD" }, { code: "BLU_RAY" }], [{ code: "BLU_RAY" }, { code: "DVD" }])).toBe(false);
    expect(sameValue(null, undefined)).toBe(true);
  });
});

describe("fieldStates", () => {
  it("flags a field a person changed, and a conflict only where the proposal wants something else", () => {
    const s = fieldStates(
      op({
        stale: true,
        diff: [
          { field: "title", original: "A", current: "B", proposed: "C" },
          { field: "subtitle", original: "A", current: "C", proposed: "C" },
          { field: "description", original: null, current: null, proposed: "x" },
        ],
      }),
      true,
    );
    expect(s.map((f) => [f.field, f.changedByPerson, f.conflict])).toEqual([
      ["title", true, true],
      ["subtitle", true, false],
      ["description", false, false],
    ]);
  });

  it("never flags creates or decided proposals (current is not computed then)", () => {
    const create = op({ command: "AddWork", target_entity_type: null, target_id: null, expected_revision: null, current_revision: null, diff: [{ field: "title", original: null, current: null, proposed: "T" }] });
    expect(fieldStates(create, true).some((f) => f.changedByPerson)).toBe(false);
    expect(fieldStates(staleOp(), false).some((f) => f.changedByPerson)).toBe(false);
    expect(conflicts(view([staleOp()], { status: "APPROVED" }))).toEqual([]);
  });

  it("compares structured values, so a reordered object is not a change", () => {
    const s = fieldStates(op({ diff: [{ field: "formats", original: [{ code: "DVD", quantity: 1 }], current: [{ quantity: 1, code: "DVD" }], proposed: [{ code: "BLU_RAY", quantity: 1 }] }] }), true);
    expect(s[0]!.changedByPerson).toBe(false);
  });
});

describe("decide", () => {
  const approve = (resolutions: unknown[] = [], modified = false) => ({ kind: "approve", resolutions, modified });

  it("approves as filed when nothing is stale or edited", () => {
    expect(decide(view([op()]), emptyDraft())).toEqual(approve());
  });

  it("blocks a stale proposal until every conflicting field has an explicit choice", () => {
    const d = decide(view([staleOp()]), emptyDraft());
    expect(d).toEqual({ kind: "blocked", problems: ["Choose which value to keep for Title."] });
  });

  it("keeping the person's value sends that choice, and nothing about revisions", () => {
    const d = decide(view([staleOp()]), { choices: { [fieldKey(1, "title")]: "current" }, edits: {} });
    expect(d).toEqual(approve([{ seq: 1, skip: false, fields: { title: "current" } }], true));
  });

  it("taking the proposed value is recorded as that choice, and is not a change", () => {
    const d = decide(view([staleOp()]), { choices: { [fieldKey(1, "title")]: "proposed" }, edits: {} });
    expect(d).toEqual(approve([{ seq: 1, skip: false, fields: { title: "proposed" } }], false));
  });

  it("a stale operation with no conflicting field (a person edited something else) is approved as filed", () => {
    const o = op({ current_revision: 5, stale: true, base_revisions: [{ entity_type: "work", id: "w1", revision: 3, current_revision: 5 }] });
    expect(decide(view([o]), emptyDraft())).toEqual(approve());
  });

  describe("several changes to one record need no client arithmetic (R2-01, R3-01, R3-02)", () => {
    // Filed at release revision 3; a person has since edited the release: revision 4.
    const base = [{ entity_type: "release", id: "r1", revision: 3, current_revision: 4 }];
    const release = (seq: number, field: string, current: unknown, proposed: unknown, original: unknown = null) =>
      op({
        seq,
        command: "UpdateRelease",
        target_entity_type: "release",
        target_id: "r1",
        expected_revision: 2 + seq,
        current_revision: 4,
        stale: true,
        base_revisions: base,
        payload: { [field]: proposed },
        diff: [{ field, original, current, proposed }],
      });

    it("a change a person already made is left to the server, and the next one is not touched", () => {
      const done = { ...release(1, "notes", "Signed", "Signed"), already_applied: true };
      expect(decide(view([done, release(2, "edition_name", null, "Second printing")]), emptyDraft())).toEqual(approve());
    });

    it("a revert inside the proposal is sent as filed, not dropped (R3-01 i)", () => {
      // Change 2 puts back what the record has now; change 1 sets something else first.
      const ops = [release(1, "notes", null, "Temp"), release(2, "notes", null, null)];
      expect(decide(view(ops), emptyDraft())).toEqual(approve());
    });

    it("a repeated field is sent as filed: the server skips the no-op (R3-01 ii)", () => {
      const ops = [release(1, "title", "X", "S", "X"), release(2, "title", "X", "S", "X"), release(3, "description", null, "d")];
      expect(decide(view(ops), emptyDraft())).toEqual(approve());
    });

    it("keeping the person's value for change 1 leaves change 2 as filed", () => {
      const v = view([release(1, "notes", "Human note", "Signed"), release(2, "edition_name", null, "Second printing")]);
      const d = decide(v, { choices: { [fieldKey(1, "notes")]: "current" }, edits: {} });
      expect(d).toEqual(approve([{ seq: 1, skip: false, fields: { notes: "current" } }], true));
    });

    it("an edited value is sent as such, even when it equals the record's value (the server leaves it out)", () => {
      const d = decide(view([release(1, "notes", "Human note", "Signed"), release(2, "edition_name", null, "Second printing")]), {
        choices: { [fieldKey(1, "notes")]: "proposed" },
        edits: { [fieldKey(1, "notes")]: "Human note" },
      });
      expect(d).toEqual(approve([{ seq: 1, skip: false, fields: { notes: { edited: "Human note" } } }], true));
    });
  });

  it("keeping every field of every update leaves nothing: reject instead", () => {
    const o = staleOp();
    o.payload = { title: "Agent title" };
    o.diff = [o.diff[0]!];
    expect(decide(view([o]), { choices: { [fieldKey(1, "title")]: "current" }, edits: {} })).toEqual({ kind: "empty" });
    const other = op({ seq: 2, target_id: "w2", payload: { title: "Other" }, diff: [{ field: "title", original: "X", current: "X", proposed: "Other" }] });
    const d = decide(view([o, other]), { choices: { [fieldKey(1, "title")]: "current" }, edits: {} });
    expect(d).toEqual(approve([{ seq: 1, skip: false, fields: { title: "current" } }], true));
  });

  it("everything already done by a person is still approvable (the server records the skips)", () => {
    const done = { ...op(), already_applied: true };
    expect(decide(view([done]), emptyDraft())).toEqual(approve());
  });

  it("keeping an identifier a person already changed skips the identifier operation", () => {
    const del = op({
      command: "DeleteIdentifier",
      target_entity_type: "identifier",
      target_id: "i1",
      expected_revision: 2,
      current_revision: 3,
      stale: true,
      payload: {},
      diff: [{ field: "identifier", original: { scheme: "UPC_A", value: "1" }, current: { scheme: "UPC_A", value: "2" }, proposed: null }],
    });
    expect(decide(view([del, op({ seq: 2 })]), { choices: { [fieldKey(1, "identifier")]: "current" }, edits: {} })).toEqual(approve([{ seq: 1, skip: true }], true));
  });

  it("an edited proposed value is a modified approval; an unchanged edit is not sent", () => {
    expect(decide(view([op()]), { choices: {}, edits: { [fieldKey(1, "title")]: "Agent title" } })).toEqual(approve());
    const d = decide(view([op()]), { choices: {}, edits: { [fieldKey(1, "title")]: "Reviewer title" } });
    expect(d).toEqual(approve([{ seq: 1, skip: false, fields: { title: { edited: "Reviewer title" } } }], true));
  });

  it("ignores an edit to a field the reviewer chose to keep", () => {
    const d = decide(view([staleOp()]), { choices: { [fieldKey(1, "title")]: "current" }, edits: { [fieldKey(1, "title")]: "Typed anyway" } });
    expect(d).toEqual(approve([{ seq: 1, skip: false, fields: { title: "current" } }], true));
  });

  it("reports unreadable edits instead of sending them", () => {
    const o = op({ payload: { formats: [{ code: "DVD", quantity: 1 }], year: 1999 }, diff: [] });
    const d = decide(view([o]), { choices: {}, edits: { [fieldKey(1, "formats")]: "[{", [fieldKey(1, "year")]: "soon" } });
    expect(d).toEqual({ kind: "blocked", problems: ["Formats is not valid JSON.", "Year must be a number."] });
  });

  it("edits a create's values", () => {
    const create = op({ command: "AddHolding", target_entity_type: null, target_id: null, expected_revision: null, current_revision: null, stale: true, payload: { release_id: "r1", notes: "n" }, diff: [] });
    const d = decide(view([create]), { choices: {}, edits: { [fieldKey(1, "notes")]: "edited" } });
    expect(d).toEqual(approve([{ seq: 1, skip: false, fields: { notes: { edited: "edited" } } }], true));
  });
});

describe("seenRevisions", () => {
  it("names each moved base once, at the revision shown, so it is acknowledged; unmoved ones are left out (R1-04, R4-01)", () => {
    const base = { entity_type: "release", id: "r1", revision: 2, current_revision: 3 };
    const create = op({ command: "AddHolding", target_entity_type: null, target_id: null, expected_revision: null, current_revision: null, stale: true, payload: { release_id: "r1" }, diff: [], base_revisions: [base] });
    const moved = { ...base, operation_seqs: [1], needs_acknowledgement: true, ui_url: "/releases/r1" };
    const v = view([create, op({ seq: 2 }), op({ seq: 3, base_revisions: [base] })], { moved_bases: [moved] });
    expect(seenRevisions(v)).toEqual([{ entity_type: "release", id: "r1", revision: 3 }]);
    expect(decide(v, emptyDraft())).toEqual({ kind: "approve", resolutions: [], modified: false });
    expect(unacknowledged(v)).toEqual([moved]);
    expect(unacknowledged(view([create], { moved_bases: [moved], status: "APPROVED" }))).toEqual([]);
    expect(seenRevisions(view([create], { status: "APPROVED" }))).toEqual([]);
    expect(deletedBases(v)).toEqual([]);
  });

  it("a deleted record is reported, and has no revision to name (R2-06)", () => {
    const gone = { entity_type: "release", id: "r1", revision: 2, current_revision: null, operation_seqs: [1], needs_acknowledgement: true, ui_url: "/releases/r1" };
    const moved = { entity_type: "work", id: "w9", revision: 1, current_revision: 2, operation_seqs: [1], needs_acknowledgement: true, ui_url: "/works/w9" };
    const create = op({
      command: "AddHolding",
      target_entity_type: null,
      target_id: null,
      expected_revision: null,
      current_revision: null,
      stale: true,
      payload: { release_id: "r1", work_id: "w9" },
      diff: [],
      base_revisions: [
        { entity_type: "release", id: "r1", revision: 2, current_revision: null },
        { entity_type: "work", id: "w9", revision: 1, current_revision: 2 },
      ],
    });
    const v = view([create], { moved_bases: [gone, moved] });
    expect(deletedBases(v)).toEqual([gone]);
    expect(seenRevisions(v)).toEqual([{ entity_type: "work", id: "w9", revision: 2 }]);
    expect(deletedBases(view([create], { moved_bases: [gone], status: "REJECTED" }))).toEqual([]);
  });
});

describe("draftKey", () => {
  it("changes with any target revision or current value, not only the proposal revision (R1-07)", () => {
    const k = draftKey(view([staleOp()]));
    expect(draftKey(view([staleOp()]))).toBe(k);
    expect(draftKey(view([{ ...staleOp(), current_revision: 5 }]))).not.toBe(k);
    const newer = staleOp();
    newer.diff = [{ ...newer.diff[0]!, current: "Another title" }, newer.diff[1]!];
    expect(draftKey(view([newer]))).not.toBe(k);
    const moved = staleOp();
    moved.base_revisions = [{ entity_type: "work", id: "w1", revision: 3, current_revision: 6 }];
    expect(draftKey(view([moved]))).not.toBe(k);
    expect(draftKey(view([staleOp()], { revision: 2 }))).not.toBe(k);
    expect(draftKey(view([{ ...staleOp(), already_applied: true }]))).not.toBe(k);
  });
});

describe("editing and display helpers", () => {
  it("round-trips values through their editors", () => {
    expect(parseEdit(editText("x"), "x")).toEqual({ ok: true, value: "x" });
    expect(parseEdit("", "x")).toEqual({ ok: true, value: null });
    expect(parseEdit("2001", 1999)).toEqual({ ok: true, value: 2001 });
    expect(parseEdit("false", true)).toEqual({ ok: true, value: false });
    const formats = [{ code: "DVD", quantity: 2 }];
    expect(parseEdit(editText(formats), formats)).toEqual({ ok: true, value: formats });
  });

  it("formats values as plain text, one list item per line", () => {
    expect(formatValue(null)).toBe("(none)");
    expect(formatValue("<b>x</b>")).toBe("<b>x</b>");
    expect(formatValue([{ code: "DVD", quantity: 1 }, { code: "BLU_RAY", quantity: 2 }])).toBe("Code: DVD, Quantity: 1\nCode: BLU_RAY, Quantity: 2");
    expect(formatValue(true)).toBe("Yes");
  });

  it("links targets that have a page and ages timestamps", () => {
    expect(targetPath("release", "r1")).toBe("/releases/r1");
    expect(targetPath("identifier", "i1")).toBeNull();
    const now = Date.parse("2026-11-08T12:00:00.000Z");
    expect(age("2026-11-08T11:59:30.000Z", now)).toBe("just now");
    expect(age("2026-11-08T11:00:00.000Z", now)).toBe("1 h ago");
    expect(age("2026-11-06T12:00:00.000Z", now)).toBe("2 days ago");
  });
});
