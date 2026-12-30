import { describe, expect, it } from "vitest";

import { consoleUrl, isConsoleConfigured } from "./consoles";

const none = { mlflow: undefined, seaweedfs: undefined, rabbitmq: undefined, grafana: undefined, alertmanager: undefined };

describe("consoleUrl", () => {
  it("uses the host the UI was opened on, not a fixed localhost", () => {
    expect(consoleUrl("grafana", { protocol: "http:", hostname: "lab.example.internal" }, none)).toBe("http://lab.example.internal:3001");
    expect(consoleUrl("rabbitmq", { protocol: "https:", hostname: "10.0.0.7" }, none)).toBe("https://10.0.0.7:15672/#/queues");
  });

  it("brackets an IPv6 host", () => {
    expect(consoleUrl("mlflow", { protocol: "http:", hostname: "::1" }, none)).toBe("http://[::1]:5000");
  });

  it("prefers a configured address, and ignores one that is not http(s)", () => {
    const where = { protocol: "http:", hostname: "localhost" };
    expect(consoleUrl("mlflow", where, { ...none, mlflow: "https://mlflow.example.org/ui" })).toBe("https://mlflow.example.org/ui");
    expect(consoleUrl("mlflow", where, { ...none, mlflow: "javascript:alert(1)" })).toBe("http://localhost:5000");
    expect(consoleUrl("mlflow", where, { ...none, mlflow: "mailto:a@b.c" })).toBe("http://localhost:5000");
  });
});

describe("isConsoleConfigured", () => {
  const none = { mlflow: undefined, seaweedfs: undefined, rabbitmq: undefined, grafana: undefined, alertmanager: undefined };

  it("is true only for an http or https address that was set for the console", () => {
    expect(isConsoleConfigured("mlflow", { ...none, mlflow: "https://mlflow.example.org/ui" })).toBe(true);
    expect(isConsoleConfigured("mlflow", none)).toBe(false);
    expect(isConsoleConfigured("mlflow", { ...none, mlflow: "javascript:alert(1)" })).toBe(false);
    expect(isConsoleConfigured("grafana", { ...none, mlflow: "https://mlflow.example.org" })).toBe(false);
  });
});
