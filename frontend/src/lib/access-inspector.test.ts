import { describe, expect, it } from "vitest";

import { BOB_RESULT, FIN_RESULT } from "./access-inspector-fixture";
import { SNAPSHOT } from "./access-matrix-fixture";
import { EMPTY_STATE, MAX_WHO, addWho, canText, collectionDiffers, collectionsSummary, legacyNote, organizationCardVisible, shortSources, encodeState, grantRequest, groupRoles, groupRolesText, indirectText, inspectorPath, subjectPath, pageCount, parseState, reachSentence, sourceText, sourcesText, withChange, withPage, type ScreenState } from "./access-inspector";

const parse = (query: string) => parseState(new URLSearchParams(query));

describe("screen state in the address", () => {
  it("is the default Overview for an empty address, and an empty address for the default", () => {
    expect(parse("")).toEqual(EMPTY_STATE);
    expect(encodeState(EMPTY_STATE)).toBe("");
  });

  it("round-trips everything that can be chosen", () => {
    const state: ScreenState = { tab: "check", who: [{ kind: "group", id: "group_HR" }], projects: ["p1", "organization", "p 2"], scope: "selected", q: "pay roll", page: 3 };
    const query = encodeState(state);
    expect(query).toBe("?tab=check&who=group%3Agroup_HR&project=p1&project=organization&project=p+2&scope=selected&q=pay+roll&page=3");
    expect(parse(query.slice(1))).toEqual(state);
  });

  it("keeps a colon inside the id", () => {
    expect(parse("who=person:user:01").who).toEqual([{ kind: "person", id: "user:01" }]);
  });

  it("drops what is malformed instead of failing", () => {
    expect(parse("who=robot:1").who).toEqual([]);
    expect(parse("who=person:").who).toEqual([]);
    expect(parse("who=person").who).toEqual([]);
    expect(parse("page=0").page).toBe(1);
    expect(parse("page=abc").page).toBe(1);
    expect(parse("tab=other").tab).toBe("overview");
    expect(parse("project=p1&project=p1&project=").projects).toEqual(["p1"]);
  });

  it("keeps scope=selected (the show-everything switch) with or without a workspace filter", () => {
    expect(parse("scope=selected").scope).toBe("selected");
    expect(parse("scope=selected&project=p1").scope).toBe("selected");
    expect(parse("project=p1").scope).toBe("access");
    expect(encodeState({ ...EMPTY_STATE, scope: "selected" })).toBe("?scope=selected");
  });

  it("goes back to page 1 when who, the filter or the search changes, and only then keeps a page you ask for", () => {
    const here: ScreenState = { ...EMPTY_STATE, tab: "check", who: [{ kind: "person", id: "bob" }], projects: ["p1"], scope: "selected", page: 4 };
    expect(withChange(here, { who: [{ kind: "group", id: "fin" }] }).page).toBe(1);
    expect(withChange(here, { projects: ["p2"] }).page).toBe(1);
    expect(withChange(here, { q: "pay" }).page).toBe(1);
    expect(withChange(here, { scope: "access" }).page).toBe(1);
    expect(withChange(here, { page: 5 }).page).toBe(5);
  });

  it("keeps the show-everything switch when the last workspace is removed from the filter", () => {
    const here: ScreenState = { ...EMPTY_STATE, projects: ["p1"], scope: "selected" };
    expect(withChange(here, { projects: [] }).scope).toBe("selected");
  });
});

describe("inspectorPath", () => {
  const bob = { kind: "person" as const, id: "bob" };

  it("asks for the subject with page size 10, repeating project", () => {
    const path = inspectorPath(bob, { tab: "check", who: [bob], projects: ["p1", "organization"], scope: "selected", q: " pay ", page: 2 });
    expect(path).toBe("/org/access/subject?kind=person&id=bob&project=p1&project=organization&scope=selected&q=pay&page=2&page_size=10");
  });

  it("with show-everything and no filter names every workspace and the organization-wide part", () => {
    const path = inspectorPath(bob, { ...EMPTY_STATE, who: [bob], scope: "selected" }, ["p1", "p2"]);
    expect(path).toBe("/org/access/subject?kind=person&id=bob&project=p1&project=p2&project=organization&scope=selected&page=1&page_size=10");
  });

  it("with show-everything but nothing to name still says scope=access", () => {
    expect(inspectorPath(bob, { ...EMPTY_STATE, who: [bob], scope: "selected" }, [])).toContain("&project=organization&scope=selected");
    expect(inspectorPath(bob, { ...EMPTY_STATE, who: [bob] }, ["p1"])).toBe("/org/access/subject?kind=person&id=bob&scope=access&page=1&page_size=10");
  });

  it("leaves out the search when empty and says scope=access without a filter", () => {
    const group = { kind: "group" as const, id: "g/1" };
    expect(inspectorPath(group, { ...EMPTY_STATE, who: [group] })).toBe("/org/access/subject?kind=group&id=g%2F1&scope=access&page=1&page_size=10");
  });
});

describe("pageCount", () => {
  it("rounds up, and is at least one", () => {
    expect(pageCount({ total: 0, page_size: 10 })).toBe(1);
    expect(pageCount({ total: 10, page_size: 10 })).toBe(1);
    expect(pageCount({ total: 11, page_size: 10 })).toBe(2);
    expect(pageCount({ total: 12, page_size: 0 })).toBe(2);
  });
});

describe("words", () => {
  it("names each kind of source", () => {
    expect(sourceText({ kind: "direct", label: null, role: "viewer" })).toBe("direct");
    expect(sourceText({ kind: "group", label: "HR team", role: null })).toBe("via group HR team");
    expect(sourceText({ kind: "workspace", label: "Finance", role: null })).toBe("via workspace Finance");
    expect(sourceText({ kind: "organization", label: null, role: null })).toBe("organization role");
    expect(sourceText({ kind: "open", label: null, role: null })).toBe("not in a workspace (legacy)");
    expect(sourceText({ kind: "group", label: null, role: null })).toBe("via a group");
  });

  it("joins sources, and lists only the indirect ones for 'granted through'", () => {
    const sources = [{ kind: "direct", label: null, role: null }, { kind: "group", label: "HR team", role: null }, { kind: "workspace", label: "Finance", role: null }] as const;
    expect(sourcesText([...sources])).toBe("direct · via group HR team · via workspace Finance");
    expect(indirectText([...sources])).toBe("group HR team, workspace Finance");
    expect(indirectText([sources[0]])).toBe("");
  });

  it("says what is allowed", () => {
    expect(canText(["read", "edit"])).toBe("Can read, edit");
    expect(canText([])).toBe("Cannot open");
  });
});

describe("grantRequest", () => {
  it("sets a person's direct role on a workspace, or removes it", () => {
    expect(grantRequest({ kind: "person", id: "bob" }, { kind: "project", id: "p1" }, "editor")).toEqual({ method: "POST", path: "/projects/p1/members", body: { user_id: "bob", role: "editor" } });
    expect(grantRequest({ kind: "person", id: "bob" }, { kind: "project", id: "p1" }, null)).toEqual({ method: "DELETE", path: "/projects/p1/members/bob" });
  });

  it("does the same for a group", () => {
    expect(grantRequest({ kind: "group", id: "fin" }, { kind: "project", id: "p1" }, "viewer")).toEqual({ method: "POST", path: "/projects/p1/groups", body: { group_id: "fin", role: "viewer" } });
    expect(grantRequest({ kind: "group", id: "fin" }, { kind: "project", id: "p1" }, null)).toEqual({ method: "DELETE", path: "/projects/p1/groups/fin" });
  });

  it("can no longer build a collection grant: there are no such routes", () => {
    const collection = { kind: "collection", id: "c1" } as unknown as { kind: "project"; id: string };
    expect(() => grantRequest({ kind: "person", id: "bob" }, collection, "reader")).toThrow("Only a workspace");
    expect(() => grantRequest({ kind: "group", id: "fin" }, collection, null)).toThrow("Only a workspace");
  });

  it("encodes ids", () => {
    expect(grantRequest({ kind: "person", id: "a/b" }, { kind: "project", id: "p 1" }, null).path).toBe("/projects/p%201/members/a%2Fb");
  });
});

describe("the result in plain language", () => {
  it("says how far a person reaches, with the counts folded in", () => {
    expect(reachSentence(BOB_RESULT)).toBe("Bob Roy (member) can reach 1 of 2 workspaces and 3 folders.");
  });

  it("says a group gives access, and that someone with nothing has no access", () => {
    expect(reachSentence(FIN_RESULT)).toBe("Finance team (group) gives access to 1 of 2 workspaces and 1 folder.");
    expect(reachSentence({ ...BOB_RESULT, summary: { ...BOB_RESULT.summary, workspaces_with_access: 0, collections_with_access: 0 } })).toBe("Bob Roy (member) has no access to any workspace.");
  });

  it("lists the roles a group holds, or says it holds none", () => {
    const [fin, none] = groupRoles(SNAPSHOT, [{ id: "fin", name: "Finance team" }, { id: "nobody", name: "Nobody" }]);
    expect(groupRolesText(fin)).toBe("Viewer on Finance");
    expect(groupRolesText(none)).toBe("no role on any workspace");
  });
});

describe("several people or groups, one card each", () => {
  const bob = { kind: "person" as const, id: "bob" };
  const ada = { kind: "person" as const, id: "ada" };
  const fin = { kind: "group" as const, id: "fin" };

  it("reads each who entry, in order, and drops repeats and malformed ones", () => {
    expect(parse("who=person%3Abob").who).toEqual([bob]);
    expect(parse("who=person%3Abob&who=person%3Aada&who=group%3Afin&who=person%3Abob&who=nonsense").who).toEqual([bob, ada, fin]);
  });

  it("keeps at most five", () => {
    const query = [1, 2, 3, 4, 5, 6, 7].map((n) => `who=person%3Au${n}`).join("&");
    expect(parse(query).who).toHaveLength(MAX_WHO);
  });

  it("round-trips one subject and several, and an old single link still reads the same", () => {
    const one: ScreenState = { ...EMPTY_STATE, tab: "check", who: [bob], scope: "selected" };
    expect(encodeState(one)).toBe("?tab=check&who=person%3Abob&scope=selected");
    expect(parse(encodeState(one).slice(1))).toEqual(one);
    const several: ScreenState = { ...EMPTY_STATE, tab: "check", who: [bob, ada, fin] };
    expect(encodeState(several)).toBe("?tab=check&who=person%3Abob&who=person%3Aada&who=group%3Afin");
    expect(parse(encodeState(several).slice(1))).toEqual(several);
  });

  it("adds a subject at the end only when it is new and there is room", () => {
    expect(addWho([bob], ada)).toEqual([bob, ada]);
    expect(addWho([bob, ada], bob)).toEqual([bob, ada]);
    const full = [1, 2, 3, 4, 5].map((n) => ({ kind: "person" as const, id: `u${n}` }));
    expect(addWho(full, fin)).toBe(full);
  });
});

describe("the short wording of a card", () => {
  const [organization, finance] = BOB_RESULT.items;

  it("writes where access comes from in a few words, without repeating", () => {
    expect(shortSources([{ kind: "direct", label: null, role: "member" }, { kind: "organization", label: null, role: null }])).toBe("direct · via organization role");
    expect(shortSources([{ kind: "group", label: "Finance team", role: "viewer" }])).toBe("via Finance team");
    expect(shortSources([{ kind: "organization", label: null, role: "admin" }, { kind: "organization", label: null, role: "admin" }])).toBe("via admin role");
    expect(shortSources([{ kind: "open", label: null, role: null }])).toBe("outside any workspace");
  });

  it("calls a collection different only when its access is not simply the workspace's", () => {
    const [payroll] = finance.collections;
    expect(collectionDiffers(payroll, finance)).toBe(false);
    expect(collectionDiffers({ ...payroll, sources: [{ kind: "direct", label: null, role: "viewer" }] }, finance)).toBe(true);
    expect(collectionDiffers({ ...payroll, has_access: false, sources: [] }, finance)).toBe(true);
  });

  it("sums a workspace's collections up in one line", () => {
    expect(collectionsSummary(finance, finance.collections)).toBe("1 folder, access through the workspace");
    expect(collectionsSummary({ ...finance, collections_total: 0 }, [])).toBe("No folders here.");
    const direct = { ...finance.collections[0], sources: [{ kind: "direct" as const, label: null, role: "viewer" }] };
    expect(collectionsSummary(finance, [direct])).toBe("1 folder: 1 differs from the workspace");
  });

  it("hides the organization-wide card unless there is an organization role, and notes the legacy collections instead", () => {
    expect(organizationCardVisible(organization)).toBe(true);
    const legacyOnly = { ...organization, role: null };
    expect(organizationCardVisible(legacyOnly)).toBe(false);
    expect(organizationCardVisible(finance)).toBe(true);
    expect(legacyNote([legacyOnly, finance])).toBe("2 legacy folders outside any workspace");
    expect(legacyNote([organization, finance])).toBeNull();
  });
});

describe("subjectPath", () => {
  it("builds the request for one subject, with the filter and the page", () => {
    expect(subjectPath({ kind: "person", id: "bob" }, { projects: ["p1"], scope: "access", q: "" }, [], { page: 2 })).toBe("/org/access/subject?kind=person&id=bob&project=p1&scope=access&page=2&page_size=10");
  });
});

describe("withPage", () => {
  it("asks for the same request on another page", () => {
    expect(withPage("/org/access/subject?kind=person&id=bob&page=1&page_size=10", 3)).toBe("/org/access/subject?kind=person&id=bob&page=3&page_size=10");
  });
});
