import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Conversation, DocumentRecord, User } from "@/lib/types";

import { CLOCK_ZONES, clockParts } from "@/lib/clock-zones";

import OverviewPage, { greetingFor, mergeActivity, partOfDay } from "./overview-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const conversation = (over: Partial<Conversation>): Conversation => ({
  id: "c1", title: "Quarterly retention", origin: "chat", message_count: 2,
  created_at: "2026-10-30T10:00:00Z", updated_at: "2026-10-30T11:00:00Z", owner_id: "u", shared: false, ...over
});
const doc = (over: Partial<DocumentRecord>): DocumentRecord => ({
  document_id: "d1", filename: "handbook.pdf", size_bytes: 10, chunk_count: 3, latest_version: 1, published_version: 1,
  page_count: 2, file_type: "pdf", updated_at: "2026-10-30T09:00:00Z", created_at: "2026-10-30T09:00:00Z", ...over
});
const user = (features?: User["features"]): User => ({ workos_id: "u", tenant_id: "o", role: "admin", first_name: "Pritam", features });

function serve(conversations: Conversation[], documents: DocumentRecord[]) {
  apiRequest.mockImplementation(async (path: string) => {
    if (path.startsWith("/conversations")) return conversations;
    if (path === "/rag/documents") return documents;
    if (path === "/projects" || path === "/agents" || path === "/rag/collections") return [];
    throw new Error(`unexpected ${path}`);
  });
}

beforeEach(() => { apiRequest.mockReset(); });
afterEach(cleanup);

describe("mergeActivity", () => {
  it("interleaves newest first and keeps five", () => {
    const conversations = [1, 2, 3, 4].map((n) => conversation({ id: `c${n}`, updated_at: `2026-10-0${n}T00:00:00Z` }));
    const merged = mergeActivity(conversations, [doc({ updated_at: "2026-10-02T12:00:00Z" }), doc({ document_id: "d2", updated_at: null, created_at: "2026-09-01T00:00:00Z" })]);
    expect(merged.map((m) => m.id)).toEqual(["c4", "c3", "d1", "c2", "c1"]);
  });
});

const openActivity = () => fireEvent.click(screen.getByRole("button", { name: /Recent activity/ }));

describe("greetingFor", () => {
  const at = (hour: number) => greetingFor(new Date(2026, 10, 3, hour, 30));
  it("says morning from 5 to 11, afternoon from 12 to 16, and evening otherwise", () => {
    expect([5, 8, 11].map(at)).toEqual(["Good morning", "Good morning", "Good morning"]);
    expect([12, 14, 16].map(at)).toEqual(["Good afternoon", "Good afternoon", "Good afternoon"]);
    expect([17, 21, 23, 0, 4].map(at)).toEqual(Array(5).fill("Good evening"));
  });
});

describe("partOfDay", () => {
  it("shows sunrise 5-7, day 8-16, sunset 17-19 and night 20-4", () => {
    const at = (hour: number) => partOfDay(new Date(2026, 10, 3, hour, 0));
    expect([5, 7].map(at)).toEqual(["sunrise", "sunrise"]);
    expect([8, 12, 16].map(at)).toEqual(["day", "day", "day"]);
    expect([17, 19].map(at)).toEqual(["sunset", "sunset"]);
    expect([20, 23, 0, 4].map(at)).toEqual(["night", "night", "night", "night"]);
  });
});

describe("clockParts", () => {
  it("gives the time, its AM/PM, the short weekday, the day and month, and the time zone of the date it is given", () => {
    const parts = clockParts(new Date(2026, 10, 4, 2, 44));
    expect(parts.time).toMatch(/^0?2[:.]44$|^02[:.]44$/);
    expect(parts.weekday).toMatch(/^Wed/);
    expect(parts.day).toBe("04 Nov");
    expect(typeof parts.zoneName).toBe("string");
  });

  it("shows the same moment in the chosen zone", () => {
    const moment = new Date(Date.UTC(2026, 10, 4, 12, 0));
    const at = (id: string) => clockParts(moment, CLOCK_ZONES.find((zone) => zone.id === id)!);
    expect(at("gmt").time).toMatch(/12[:.]00/);
    expect(at("et").time).toMatch(/0?7[:.]00/);
    expect(at("ct").time).toMatch(/0?6[:.]00/);
    expect(at("au").time).toMatch(/0?11[:.]00/);
    expect(at("gmt").zoneName).toBe("GMT");
    expect(at("et").zoneName).toBe("EST");
  });
});

describe("OverviewPage", () => {
  it("greets, shows recent activity, and navigates", async () => {
    serve([conversation({})], [doc({ published_version: null })]);
    const navigate = vi.fn();
    render(<OverviewPage user={user()} onNavigate={navigate} />);
    await waitFor(() => expect(screen.getByRole("heading", { name: /^Good (morning|afternoon|evening), Pritam$/ })).toBeTruthy());
    expect(screen.getByRole("img", { name: /^(Sunrise|Daytime|Sunset|Night)$/ })).toBeTruthy();
    expect(document.querySelector(".overview-clock__time strong")?.textContent).toMatch(/\d{1,2}[:.]\d{2}/);
    expect(screen.getByText(/Local time/)).toBeInTheDocument();
    openActivity();
    await screen.findByText("Quarterly retention");
    expect(screen.getByText("handbook.pdf")).toBeTruthy();
    expect(screen.getByText("Draft")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Resume" }));
    expect(navigate).toHaveBeenCalledWith("chat", "c1");
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(navigate).toHaveBeenCalledWith("documents", "d1");
    fireEvent.click(screen.getByRole("button", { name: /Start chat/ }));
    expect(navigate).toHaveBeenLastCalledWith("chat");
  });

  it("no longer shows a system status strip or asks for the health", async () => {
    serve([], []);
    render(<OverviewPage user={user()} onNavigate={vi.fn()} />);
    openActivity();
    await screen.findByText(/Nothing yet/);
    expect(screen.queryByText("System status")).toBeNull();
    expect(apiRequest).not.toHaveBeenCalledWith("/health");
  });

  it("shows the platform architecture diagram in a card that starts closed, without asking the API for anything", async () => {
    serve([], []);
    const { container } = render(<OverviewPage user={user()} onNavigate={vi.fn()} />);
    expect(screen.getByText("Workspace architecture")).toBeTruthy();
    expect(screen.getByText("How the platform's services connect")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Workspace architecture/ })).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelectorAll("[data-node]").length).toBeGreaterThan(10);
    expect(apiRequest).not.toHaveBeenCalledWith("/projects");
    expect(apiRequest).not.toHaveBeenCalledWith("/agents");
  });

  it("has a closed access card below the architecture card that asks the API for nothing", async () => {
    serve([], []);
    const { container } = render(<OverviewPage user={user()} onNavigate={vi.fn()} />);
    expect(screen.getByText("Organizations, workspaces and access")).toBeTruthy();
    expect(screen.getByText("How people, groups and roles connect")).toBeTruthy();
    const cards = container.querySelectorAll("section.collapsible");
    expect(cards).toHaveLength(3);
    expect(screen.getByRole("button", { name: /Organizations, workspaces and access/ })).toHaveAttribute("aria-expanded", "false");
    expect(cards[2].textContent).toMatch(/Everything below belongs to one organization/);
    expect(cards[2].textContent).not.toMatch(/Tenant|wall|MLflow|SeaweedFS/);
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("opens and closes a card with its header button, keeping the closed content out of reach", async () => {
    serve([], []);
    const { container } = render(<OverviewPage user={user()} onNavigate={vi.fn()} />);
    const header = screen.getByRole("button", { name: /Workspace architecture/ });
    const inner = container.querySelectorAll(".collapsible__inner")[1];
    expect(inner).toHaveAttribute("inert");
    fireEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "true");
    expect(inner).not.toHaveAttribute("inert");
    fireEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "false");
    expect(inner).toHaveAttribute("inert");
  });

  it("lets the clock be shown in another time zone and remembers the choice", async () => {
    window.localStorage.removeItem("overview.clockZone");
    serve([], []);
    render(<OverviewPage user={user()} onNavigate={vi.fn()} />);
    const button = await screen.findByRole("button", { name: /Local time/ });
    fireEvent.click(button);
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Australia (Sydney)" }));
    expect(screen.queryByRole("menu")).toBeNull();
    expect(screen.getByRole("button", { name: /Australia/ })).toBeInTheDocument();
    expect(window.localStorage.getItem("overview.clockZone")).toBe("au");
    window.localStorage.removeItem("overview.clockZone");
  });

  it("says so when there is no activity", async () => {
    serve([], []);
    render(<OverviewPage user={user()} onNavigate={vi.fn()} />);
    openActivity();
    await screen.findByText(/Nothing yet/);
  });

  it("asks for the recent activity only when the card is first opened, and not again when it is reopened", async () => {
    serve([conversation({})], [doc({})]);
    render(<OverviewPage user={user()} onNavigate={vi.fn()} />);
    expect(screen.getByText("Recent activity")).toBeTruthy();
    expect(apiRequest).not.toHaveBeenCalledWith("/rag/documents");
    expect(apiRequest).not.toHaveBeenCalledWith("/conversations?scope=mine");
    openActivity();
    await screen.findByText("Quarterly retention");
    const calls = apiRequest.mock.calls.length;
    openActivity();
    openActivity();
    expect(apiRequest.mock.calls.length).toBe(calls);
  });

  it("hides documents everywhere, and never asks for them, when the feature is off", async () => {
    serve([conversation({})], [doc({})]);
    render(<OverviewPage user={user({ documents: false })} onNavigate={vi.fn()} />);
    openActivity();
    await screen.findByText("Quarterly retention");
    expect(screen.queryByText("handbook.pdf")).toBeNull();
    expect(screen.queryByRole("button", { name: /Upload documents/ })).toBeNull();
    expect(screen.queryByText("Ask your documents")).toBeNull();
    expect(apiRequest).not.toHaveBeenCalledWith("/rag/documents");
  });

  it("still renders when a source of activity fails", async () => {
    apiRequest.mockImplementation(async (path: string) => {
        if (path === "/rag/documents") return [doc({})];
      throw new Error("down");
    });
    render(<OverviewPage user={user()} onNavigate={vi.fn()} />);
    openActivity();
    await screen.findByText("handbook.pdf");
  });
});
