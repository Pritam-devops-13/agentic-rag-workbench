import { describe, expect, it } from "vitest";

import type { Workspace } from "@/lib/channels";
import type { DocumentRecord } from "@/lib/types";

import { LEGACY_NOTE, canMove, collectionMoveSummary, documentCountOf, documentsInGeneral, documentsMoveSummary, isGeneral, moveDocumentBody, moveKind, createBody, defaultCollection, editableWorkspaces, isLegacy, isWatchCollection, moveBody, moveTargets, placeText, uploadChoices, validName, type Collection } from "./collections";

const coll = (id: string, project_id: string | null | undefined, over: Partial<Collection> = {}): Collection => ({ id, name: id, project_id, document_count: 0, can: { write: true, manage: true }, ...over });
const space = (id: string, edit?: boolean): Workspace => ({ id, name: `Space ${id}`, description: "", collection_count: 0, can: edit === undefined ? null : { edit, manage: edit } });

describe("legacy collections", () => {
  it("are the ones with no workspace, whether the field is null or absent", () => {
    expect(isLegacy(coll("a", null))).toBe(true);
    expect(isLegacy(coll("a", undefined))).toBe(true);
    expect(isLegacy(coll("a", "p1"))).toBe(false);
  });
  it("carry a note that says an administrator moves them into a workspace", () => {
    expect(LEGACY_NOTE).toBe("Not in a workspace (legacy). An administrator moves it into one.");
  });
});

describe("uploadChoices", () => {
  const all = [coll("w1", "p1"), coll("w2", "p1", { can: { write: false, manage: false } }), coll("general", null), coll("old", null)];
  it("gives only the workspace collections the caller may write to, and never a legacy one", () => {
    expect(uploadChoices(all).map((item) => item.id)).toEqual(["w1"]);
  });
});

describe("canMove", () => {
  it("is for an administrator on a legacy collection, and never for a member", () => {
    expect(canMove(coll("g", null, { can: { write: true, manage: true } }), false)).toBe(false);
    expect(canMove(coll("g", null), true)).toBe(true);
  });
  it("is for whoever manages a workspace collection", () => {
    expect(canMove(coll("w", "p1"), false)).toBe(true);
    expect(canMove(coll("w", "p1", { can: { write: true, manage: false } }), false)).toBe(false);
  });
});

describe("workspaces to offer", () => {
  it("keeps the ones the caller may edit, and the ones that do not say", () => {
    expect(editableWorkspaces([space("a", true), space("b", false), space("c")]).map((item) => item.id)).toEqual(["a", "c"]);
  });
  it("leaves out the workspace a collection is already in when moving it, and never offers the organization", () => {
    const targets = moveTargets(coll("w", "p1"), [space("p1", true), space("p2", true), space("p3", false)]);
    expect(targets.map((item) => item.id)).toEqual(["p2"]);
    expect(moveTargets(coll("g", null), [space("p1", true)]).map((item) => item.id)).toEqual(["p1"]);
  });
});

describe("requests", () => {
  it("create sends a name and a workspace and nothing else", () => {
    expect(createBody("p1", "Contracts")).toEqual({ name: "Contracts", project_id: "p1" });
    expect(Object.keys(createBody("p1", "Contracts")).sort()).toEqual(["name", "project_id"]);
  });
  it("move sends a workspace only", () => {
    expect(moveBody("p2")).toEqual({ project_id: "p2" });
  });
  it("accept a name of 1 to 80 characters, trimmed", () => {
    expect(validName("  Contracts ")).toBe("Contracts");
    expect(validName("   ")).toBeNull();
    expect(validName("x".repeat(80))).not.toBeNull();
    expect(validName("x".repeat(81))).toBeNull();
  });
});

describe("placeText", () => {
  it("names the workspace, or says the collection is not in one", () => {
    expect(placeText(coll("w", "p1"), [space("p1")])).toBe("Space p1");
    expect(placeText(coll("w", "gone"), [])).toBe("A workspace");
    expect(placeText(coll("g", null), [])).toBe("Not in a workspace");
  });
});

describe("the watched-folder collection", () => {
  const spaces = [{ id: "p1", name: "Finance", description: "", collection_count: 2, watch_collection_id: "watch" }, { id: "p2", name: "People", description: "", collection_count: 1 }];
  const cs = [coll("a", "p1"), coll("watch", "p1"), coll("b", "p2")];
  it("is recognised by the id the workspace names", () => {
    expect(isWatchCollection(cs[1], spaces)).toBe(true);
    expect(isWatchCollection(cs[0], spaces)).toBe(false);
  });
  it("is where an administrator starts in a workspace, else the first collection there", () => {
    expect(defaultCollection(cs, spaces[0])?.id).toBe("watch");
    expect(defaultCollection(cs, spaces[1])?.id).toBe("b");
    expect(defaultCollection(cs, undefined)).toBeUndefined();
  });
});

const doc = (id: string, collection_id?: string): DocumentRecord => ({ document_id: id, filename: `${id}.pdf`, size_bytes: 1, chunk_count: 1, latest_version: 1, published_version: 1, page_count: 1, file_type: "pdf", updated_at: null, created_at: "2026-10-24T00:00:00Z", collection_id });

describe("moving what is outside a workspace", () => {
  it("knows the default collection and the documents in it (no collection counts as General)", () => {
    expect(isGeneral(coll("general", null))).toBe(true);
    expect(isGeneral(coll("old", null))).toBe(false);
    expect(documentsInGeneral([doc("a"), doc("b", "general"), doc("c", "c1")]).map((item) => item.document_id)).toEqual(["a", "b"]);
  });

  it("counts General from the loaded documents and any other collection from its own count", () => {
    const docs = [doc("a"), doc("b", "c1")];
    expect(documentCountOf(coll("general", null, { document_count: 9 }), docs)).toBe(1);
    expect(documentCountOf(coll("general", null, { document_count: 9 }), null)).toBe(9);
    expect(documentCountOf(coll("old", null, { document_count: 4 }), docs)).toBe(4);
  });

  it("offers nothing for an empty collection, the documents for General and the whole collection for another", () => {
    expect(moveKind(coll("general", null), [])).toBe("none");
    expect(moveKind(coll("old", null, { document_count: 0 }), [])).toBe("none");
    expect(moveKind(coll("general", null), [doc("a")])).toBe("documents");
    expect(moveKind(coll("old", null, { document_count: 2 }), [])).toBe("collection");
  });

  it("builds the document move body and the two confirmation texts with the real numbers", () => {
    expect(moveDocumentBody("d1")).toEqual({ document_id: "d1" });
    expect(documentsMoveSummary(1, "Contracts", "Finance")).toBe("Moves 1 document from General into Contracts in Finance. Everyone in that workspace will be able to read them; people outside it will not.");
    expect(collectionMoveSummary("Old files", 4, "People")).toBe("Moves Old files and its 4 documents into People. Access will follow that workspace's people from now on.");
  });
});
