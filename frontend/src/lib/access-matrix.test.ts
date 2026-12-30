import { describe, expect, it } from "vitest";

import { roleLabel } from "./access-matrix";
import { SNAPSHOT } from "./access-matrix-fixture";

describe("roleLabel", () => {
  it("uses the server's words for a workspace role", () => {
    expect(roleLabel(SNAPSHOT, "project", "editor")).toBe("Editor");
  });
  it("has no roles to offer for a collection: they follow the workspace", () => {
    expect(SNAPSHOT.roles.collection).toBeUndefined();
    expect(SNAPSHOT.grants.some((grant) => grant.resource.kind === "collection")).toBe(false);
  });
  it("shows a role the server did not list as it is", () => {
    expect(roleLabel(SNAPSHOT, "project", "auditor")).toBe("auditor");
  });
  it("names a workspace's member and owner roles even when the server's list does not", () => {
    const bare = { ...SNAPSHOT, roles: { ...SNAPSHOT.roles, project: [] } };
    expect(roleLabel(bare, "project", "member")).toBe("Member");
    expect(roleLabel(bare, "project", "owner")).toBe("Owner");
    expect(roleLabel(bare, "collection", "member")).toBe("member");
  });
});
