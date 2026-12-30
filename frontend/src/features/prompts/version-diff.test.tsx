import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { VersionDiff } from "./version-diff";

afterEach(cleanup);

describe("VersionDiff", () => {
  it("says so when the two versions have the same text", () => {
    render(<VersionDiff from={"a\nb"} to={"a\nb"} fromLabel="v1" toLabel="v2" />);
    expect(screen.getByText("v2 has the same text as v1.")).toBeInTheDocument();
  });

  it("marks each added and removed line, for a screen reader as well as the eye", () => {
    render(<VersionDiff from={"Hello\nWorld"} to={"Hello\nThere"} fromLabel="v1" toLabel="v2" />);
    const diff = screen.getByLabelText("Changes from v1 to v2");
    expect(diff.querySelector(".text-diff__line--removed")).toHaveTextContent("Removed: World");
    expect(diff.querySelector(".text-diff__line--added")).toHaveTextContent("Added: There");
    expect(diff.querySelector(".text-diff__line--same")).toHaveTextContent("Hello");
    expect(diff.querySelector(".text-diff__line--same")).not.toHaveTextContent("Added");
  });
});
