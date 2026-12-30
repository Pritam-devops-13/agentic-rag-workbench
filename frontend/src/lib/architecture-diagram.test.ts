import { describe, expect, it } from "vitest";

import { EDGES, FLOWS, GROUPS, NODES, NODE_H, NODE_W, VIEW_H, VIEW_W, connectionsOf, edgeById, edgesOf, labelRect, neighboursOf, nodeById, routeOf, type Rect } from "./architecture-diagram";

describe("architecture diagram data", () => {
  it("has no duplicate node or edge ids", () => {
    expect(new Set(NODES.map((node) => node.id)).size).toBe(NODES.length);
    expect(new Set(EDGES.map((edge) => edge.id)).size).toBe(EDGES.length);
  });

  it("only connects nodes that exist", () => {
    for (const edge of EDGES) {
      expect(nodeById(edge.from), `${edge.id} from`).toBeDefined();
      expect(nodeById(edge.to), `${edge.id} to`).toBeDefined();
      expect(edge.from).not.toBe(edge.to);
    }
  });

  it("has a node in every group", () => {
    for (const group of GROUPS) expect(NODES.some((node) => node.group === group.id), group.id).toBe(true);
  });

  it("only follows edges that exist in a flow, with a caption for each step", () => {
    for (const flow of FLOWS) {
      expect(flow.steps.length).toBeGreaterThan(1);
      for (const step of flow.steps) {
        expect(edgeById(step.edge), `${flow.id}: ${step.edge}`).toBeDefined();
        expect(step.caption.length).toBeGreaterThan(10);
      }
    }
  });

  it("keeps every node inside the view box", () => {
    for (const node of NODES) {
      expect(node.x).toBeGreaterThanOrEqual(0);
      expect(node.y).toBeGreaterThanOrEqual(0);
      expect(node.x + NODE_W).toBeLessThanOrEqual(VIEW_W);
      expect(node.y + NODE_H).toBeLessThanOrEqual(VIEW_H);
    }
  });

  it("has no two nodes on top of each other", () => {
    for (const a of NODES) for (const b of NODES) {
      if (a.id >= b.id) continue;
      const apart = a.x + NODE_W <= b.x || b.x + NODE_W <= a.x || a.y + NODE_H <= b.y || b.y + NODE_H <= a.y;
      expect(apart, `${a.id} overlaps ${b.id}`).toBe(true);
    }
  });

  it("describes every node and names every connection", () => {
    for (const node of NODES) {
      expect(node.description.length).toBeGreaterThan(30);
      expect(edgesOf(node.id).length, `${node.id} is connected`).toBeGreaterThan(0);
    }
    for (const edge of EDGES) expect(edge.label.length).toBeGreaterThan(0);
  });

  it("lists neighbours and connections in both directions", () => {
    expect(neighboursOf("apisix").sort()).toEqual(["api", "prometheus", "ui"]);
    const api = connectionsOf("api");
    expect(api.some((c) => c.direction === "from" && c.other.id === "apisix")).toBe(true);
    expect(api.some((c) => c.direction === "to" && c.other.id === "postgres")).toBe(true);
  });

  it("routes every edge to a path and a label point inside the view box", () => {
    for (const edge of EDGES) {
      const route = routeOf(edge);
      expect(route.d.startsWith("M "), edge.id).toBe(true);
      expect(route.label.x).toBeGreaterThan(0);
      expect(route.label.x).toBeLessThan(VIEW_W);
      expect(route.label.y).toBeGreaterThan(0);
      expect(route.label.y).toBeLessThan(VIEW_H);
    }
  });

  it("joins neighbouring columns side to side and bows a far connector out of its column", () => {
    expect(routeOf(edgeById("apisix-api")!).d).toContain("C");
    expect(routeOf(edgeById("browser-ui")!).d).toContain("L");
    expect(routeOf(edgeById("workers-mlflow")!).labelAnchor).toBe("middle");
  });
});

const meets = (a: Rect, b: Rect) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

describe("architecture diagram layout", () => {
  const labels = EDGES.map((edge) => ({ id: edge.id, ...labelRect(edge) }));

  it("keeps every connector label inside the view box", () => {
    for (const label of labels) {
      expect(label.x, label.id).toBeGreaterThanOrEqual(0);
      expect(label.x + label.w, label.id).toBeLessThanOrEqual(VIEW_W);
    }
  });

  it("never lets two connector labels overlap", () => {
    const clashes: string[] = [];
    for (const a of labels) for (const b of labels) if (a.id < b.id && meets(a, b)) clashes.push(`${a.id} / ${b.id}`);
    expect(clashes).toEqual([]);
  });

  it("never puts a connector label on top of a component", () => {
    const clashes: string[] = [];
    for (const label of labels) for (const node of NODES) if (meets(label, { x: node.x, y: node.y, w: NODE_W, h: NODE_H })) clashes.push(`${label.id} / ${node.id}`);
    expect(clashes).toEqual([]);
  });

  it("marks the main path as primary and keeps the monitoring scrapes secondary", () => {
    expect(edgeById("api-postgres")!.emphasis).toBe("primary");
    expect(edgeById("grafana-prometheus")!.emphasis).toBe("primary");
    expect(edgeById("prometheus-alertmanager")!.emphasis).toBe("primary");
    for (const id of ["prometheus-apisix", "prometheus-api", "prometheus-postgres", "prometheus-redis", "prometheus-rabbit", "prometheus-watcher", "prometheus-mlflow", "mlflow-postgres", "workers-postgres", "watcher-postgres"]) {
      expect(edgeById(id)!.emphasis, id).toBe("secondary");
    }
  });

  it("draws the API's data links over one shared trunk and keeps SeaweedFS next to the others", () => {
    const trunks = ["api-postgres", "api-redis", "api-seaweed"].map((id) => edgeById(id)!);
    expect(new Set(trunks.map((edge) => edge.trunk)).size).toBe(1);
    for (const edge of trunks) expect(routeOf(edge).d).toMatch(/^M \d+ \d+ H 630 V \d+ H 700$/);
    expect(nodeById("seaweed")!.x).toBe(nodeById("postgres")!.x);
    expect(routeOf(edgeById("workers-seaweed")!).d).toContain("C");
  });

  it("shows the API's link to MLflow and Prometheus's probe of the model providers when those boxes are hovered", () => {
    for (const id of ["api-mlflow", "prometheus-providers"]) expect(edgeById(id)!.emphasis, id).toBe("secondary");
    expect(connectionsOf("api").some((c) => c.direction === "to" && c.other.id === "mlflow" && c.label === "traces, registry")).toBe(true);
    expect(neighboursOf("mlflow")).toContain("api");
    expect(connectionsOf("providers").some((c) => c.direction === "from" && c.other.id === "prometheus" && c.label === "probe (Ollama)")).toBe(true);
    expect(neighboursOf("prometheus")).toContain("providers");
  });

  it("routes the two added links through clear space, not behind a component", () => {
    const rectOf = (id: string) => ({ x: nodeById(id)!.x, y: nodeById(id)!.y, w: NODE_W, h: NODE_H });
    const segments = (d: string) => {
      const tokens = d.split(" ");
      const out: Array<[number, number, number, number]> = [];
      let x = 0;
      let y = 0;
      for (let i = 0; i < tokens.length; i++) {
        if (tokens[i] === "M") { x = Number(tokens[i + 1]); y = Number(tokens[i + 2]); i += 2; }
        else if (tokens[i] === "V") { const ny = Number(tokens[i + 1]); out.push([x, y, x, ny]); y = ny; i += 1; }
        else if (tokens[i] === "H") { const nx = Number(tokens[i + 1]); out.push([x, y, nx, y]); x = nx; i += 1; }
      }
      return out;
    };
    for (const [id, ends] of [["api-mlflow", ["api", "mlflow"]], ["prometheus-providers", ["prometheus", "providers"]]] as const) {
      for (const [x1, y1, x2, y2] of segments(routeOf(edgeById(id)!).d)) {
        const line: Rect = { x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.abs(x2 - x1) || 0.01, h: Math.abs(y2 - y1) || 0.01 };
        for (const node of NODES) {
          if (ends.includes(node.id as never)) continue;
          expect(meets(line, rectOf(node.id)), `${id} crosses ${node.id}`).toBe(false);
        }
      }
    }
    expect(routeOf(edgeById("prometheus-providers")!).d.endsWith(`H ${nodeById("providers")!.x + NODE_W}`)).toBe(true);
  });

  it("gives the rows 25% more room than before and lets the text stay at least 13px at a 1000px card", () => {
    const rowGap = nodeById("ui")!.y - nodeById("browser")!.y;
    expect(rowGap).toBeGreaterThanOrEqual(120);
    const scale = (1000 - 38) / VIEW_W; // the card's padding and border
    expect(18 * scale).toBeGreaterThanOrEqual(13);
  });
});
