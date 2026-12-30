import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { MessageContent } from "./message-content";

afterEach(cleanup);

describe("MessageContent", () => {
  it("renders a code block as code with its language and a Copy button, not as backticks", () => {
    const { container } = render(<MessageContent text={"Here you go:\n```python\nprint('hi')\n```"} />);
    expect(container.querySelector("pre code")?.textContent).toBe("print('hi')");
    expect(screen.getByText("python")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    expect(container.textContent).not.toContain("```");
  });

  it("does not offer Copy while a code block is still streaming", () => {
    render(<MessageContent text={"```js\nconst a = 1"} />);
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
  });

  it("syntax-highlights code while preserving exactly what the model wrote", () => {
    const code = "def add(a, b):\n    # combine the values\n    return a + b\n\nprint(add(3, 5))";
    const { container } = render(<MessageContent text={`\`\`\`python\n${code}\n\`\`\``} />);
    expect(container.querySelector("pre code")?.textContent).toBe(code);
    expect(container.querySelector(".syntax-keyword")?.textContent).toBe("def");
    expect(container.querySelector(".syntax-function")?.textContent).toBe("add");
    expect(container.querySelector(".syntax-comment")?.textContent).toBe("# combine the values");
    expect(container.querySelector(".syntax-builtin")?.textContent).toBe("print");
    expect(container.querySelector(".syntax-number")?.textContent).toBe("3");
  });

  it("detects and highlights Python when the model omits the fence language", () => {
    const code = "def add(a, b):\n    return a + b\n\nprint(add(3, 5))  # 8";
    const { container } = render(<MessageContent text={`\`\`\`\n${code}\n\`\`\``} />);
    expect(container.querySelector("pre code")?.textContent).toBe(code);
    expect([...container.querySelectorAll(".syntax-keyword")].map((node) => node.textContent)).toEqual(["def", "return"]);
    expect([...container.querySelectorAll(".syntax-function")].map((node) => node.textContent)).toContain("add");
    expect(container.querySelector(".syntax-builtin")?.textContent).toBe("print");
    expect(container.querySelector(".syntax-comment")?.textContent).toBe("# 8");
  });

  it("shows HTML a model wrote as text, and creates no elements from it", () => {
    const { container } = render(<MessageContent text={'<img src=x onerror=alert(1)> <script>alert(1)</script>'} />);
    expect(container.querySelector("img, script")).toBeNull();
    expect(container.textContent).toContain("<script>alert(1)</script>");
  });

  it("opens a safe link in a new tab without leaking the opener, and drops an unsafe one", () => {
    const { container } = render(<MessageContent text={"[ok](https://example.org) [bad](javascript:alert(1))"} />);
    const link = screen.getByRole("link", { name: "ok" });
    expect(link).toHaveAttribute("href", "https://example.org");
    expect(link).toHaveAttribute("rel", "noreferrer noopener");
    expect(container.querySelectorAll("a")).toHaveLength(1);
    expect(container.textContent).toContain("bad");
  });

  it("renders lists", () => {
    render(<MessageContent text={"- one\n- two"} />);
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["one", "two"]);
  });
});
