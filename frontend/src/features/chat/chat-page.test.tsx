import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import ChatPage from "./chat-page";

describe("ChatPage", () => {
  it("moves a suggested prompt into the composer", () => {
    render(<ChatPage />);
    fireEvent.click(screen.getByRole("button", { name: "Explain the architecture of this project" }));
    expect(screen.getByPlaceholderText("Message the assistant…")).toHaveValue(
      "Explain the architecture of this project"
    );
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  });
});
