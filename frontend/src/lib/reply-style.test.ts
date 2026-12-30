import { describe, expect, it } from "vitest";

import { agentRequestFields, approxWords, DEFAULT_AGENT_CHOICE, DEFAULT_CHOICE, DEFAULT_CUSTOM, DEFAULT_DOCUMENT_CHOICE, DOCUMENT_STANDARD, documentRequestFields, LIMITS, parseAgentChoice, parseChoice, parseDocumentChoice, PRESETS, requestFields, snapToStep, styleLabel } from "@/lib/reply-style";

describe("reply style", () => {
  it("has the three presets and Custom, in plain words", () => {
    expect(PRESETS.map((p) => p.label)).toEqual(["Precise", "Balanced", "Creative", "Custom"]);
    for (const preset of PRESETS) expect(`${preset.label} ${preset.hint}`).not.toMatch(/temperature|top.?p|top.?k|tokens/i);
  });

  it("starts on Balanced", () => expect(DEFAULT_CHOICE.style).toBe("balanced"));

  it("sends only the style for a preset, and all three values for Custom", () => {
    expect(requestFields({ style: "precise", custom: { temperature: 0.9, top_p: 0.5, max_tokens: 200 } })).toEqual({ style: "precise" }); // Custom's values never leak into a preset
    expect(requestFields({ style: "custom", custom: DEFAULT_CUSTOM })).toEqual({ style: "custom", custom: { temperature: 0.8, top_p: 0.9, max_tokens: 1024 } });
    expect(requestFields({ style: "custom", custom: { temperature: 0, top_p: 0.5, max_tokens: 208 } })).toEqual({ style: "custom", custom: { temperature: 0, top_p: 0.5, max_tokens: 208 } }); // zero is a value
  });

  it("says a length in words people know", () => {
    expect(approxWords(512)).toBe(380);
    expect(approxWords(16)).toBe(10);
  });

  it("labels a style", () => expect(styleLabel("creative")).toBe("Creative"));

  describe("snapToStep", () => {
    it("puts a value on the nearest step, inside the range", () => {
      expect(snapToStep(100, LIMITS.max_tokens)).toBe(96);
      expect(snapToStep(0.52, LIMITS.top_p)).toBe(0.5);
      expect(snapToStep(9, LIMITS.temperature)).toBe(2);
      expect(snapToStep(-3, LIMITS.temperature)).toBe(0);
    });

    it("leaves every starting value exactly on a step, so the form stays valid", () => {
      for (const range of Object.values(LIMITS)) expect(snapToStep(range.start, range)).toBe(range.start);
    });
  });

  describe("a remembered choice", () => {
    it.each([null, "", "not json", "{}", '{"style":"wild"}', '{"style":7}'])("falls back to the default for %s", (raw) => expect(parseChoice(raw)).toEqual(DEFAULT_CHOICE));

    it("keeps a valid one", () => expect(parseChoice('{"style":"creative"}')).toEqual({ style: "creative", custom: DEFAULT_CUSTOM }));

    it("drops only the values outside the server's ranges", () => {
      expect(parseChoice(JSON.stringify({ style: "custom", custom: { temperature: 2.5, top_p: 0.5, max_tokens: 99999 } }))).toEqual({ style: "custom", custom: { temperature: 0.8, top_p: 0.5, max_tokens: 1024 } }); // out of range: back to where it starts
      expect(parseChoice(JSON.stringify({ style: "custom", custom: { temperature: "hot", top_p: 0.01 } })).custom).toEqual(DEFAULT_CUSTOM);
    });
  });

  describe("for an agent", () => {
    it("starts on the agent's own, and sends nothing for it", () => {
      expect(DEFAULT_AGENT_CHOICE.style).toBe("own");
      expect(agentRequestFields(DEFAULT_AGENT_CHOICE)).toEqual({});
    });

    it("sends a preset by name, and Custom as creativity and a length only", () => {
      expect(agentRequestFields({ style: "precise", custom: DEFAULT_CUSTOM })).toEqual({ style: "precise" });
      expect(agentRequestFields({ style: "custom", custom: { temperature: 0.4, top_p: 0.5, max_tokens: 512 } })).toEqual({ style: "custom", custom: { temperature: 0.4, max_tokens: 512 } });
    });

    it("labels the agent's own", () => expect(styleLabel("own")).toBe("Agent's own"));

    describe("a remembered choice", () => {
      it.each([null, "", "not json", "{}", '{"style":"wild"}'])("is the agent's own for %s", (raw) => expect(parseAgentChoice(raw).style).toBe("own"));

      it("keeps the agent's own, and a valid preset", () => {
        expect(parseAgentChoice('{"style":"own"}').style).toBe("own");
        expect(parseAgentChoice('{"style":"creative"}').style).toBe("creative");
        expect(parseAgentChoice('{"style":"balanced"}').style).toBe("balanced"); // Balanced is a choice here, not the default
      });
    });
  });

  describe("for a question to documents", () => {
    it("starts on Standard, the answer as it has always been written, and sends nothing for it", () => {
      expect(DEFAULT_DOCUMENT_CHOICE.style).toBe("own");
      expect(DOCUMENT_STANDARD.label).toBe("Standard");
      expect(documentRequestFields(DEFAULT_DOCUMENT_CHOICE)).toEqual({});
    });

    it("sends a preset by name, and Custom with all three values (variety of wording applies to one plain call)", () => {
      expect(documentRequestFields({ style: "creative", custom: DEFAULT_CUSTOM })).toEqual({ style: "creative" });
      expect(documentRequestFields({ style: "custom", custom: { temperature: 0.4, top_p: 0.5, max_tokens: 512 } })).toEqual({ style: "custom", custom: { temperature: 0.4, top_p: 0.5, max_tokens: 512 } });
    });

    it.each([null, "", "not json", "{}", '{"style":"wild"}'])("is Standard for a remembered %s that does not fit", (raw) => expect(parseDocumentChoice(raw).style).toBe("own"));

    it("keeps a remembered preset, Balanced included", () => {
      expect(parseDocumentChoice('{"style":"precise"}').style).toBe("precise");
      expect(parseDocumentChoice('{"style":"balanced"}').style).toBe("balanced");
      expect(parseDocumentChoice('{"style":"own"}').style).toBe("own");
    });
  });
});
