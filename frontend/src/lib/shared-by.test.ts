import { describe, expect, it } from "vitest";

import { isSharedWithMe, roleText, sharedByName } from "./shared-by";

describe("sharedByName", () => {
  it("prefers the name, then the e-mail, then 'A colleague'", () => {
    expect(sharedByName({ owner_name: "Pritam Prachurya", owner_email: "p@x.io" })).toBe("Pritam Prachurya");
    expect(sharedByName({ owner_name: "  ", owner_email: "p@x.io" })).toBe("p@x.io");
    expect(sharedByName({ owner_name: null, owner_email: null })).toBe("A colleague");
    expect(sharedByName({})).toBe("A colleague");
  });
});

describe("roleText", () => {
  it("words the role and says nothing when it is missing", () => {
    expect(roleText("editor")).toBe("Can edit");
    expect(roleText("viewer")).toBe("Can view");
    expect(roleText(null)).toBeNull();
    expect(roleText(undefined)).toBeNull();
  });
});

describe("isSharedWithMe", () => {
  it("is true only when the server named an owner or a role", () => {
    expect(isSharedWithMe({ my_role: "viewer" })).toBe(true);
    expect(isSharedWithMe({ owner_email: "p@x.io" })).toBe(true);
    expect(isSharedWithMe({})).toBe(false);
  });
});
