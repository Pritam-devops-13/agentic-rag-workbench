/** The platform's services and how they connect: the data behind the Overview "Workspace architecture" diagram.
 *
 *  Every node is a real piece of the stack (docker/docker-compose*.yml) and every edge is a connection the code or the
 *  compose/APISIX/Prometheus configuration makes. Positions are in SVG user units (the diagram's viewBox). */

export type GroupId = "edge" | "application" | "ai" | "data" | "async" | "identity" | "observability";

export type Group = { id: GroupId; label: string; fill: string; stroke: string };

export const GROUPS: Group[] = [
  { id: "edge", label: "Edge", fill: "#eaeef8", stroke: "#4a5d8f" },
  { id: "application", label: "Application", fill: "#e3f6ec", stroke: "#0f8a5f" },
  { id: "ai", label: "AI", fill: "#efeafb", stroke: "#6b4fc4" },
  { id: "data", label: "Data", fill: "#e5f0fb", stroke: "#2f6fb5" },
  { id: "async", label: "Async jobs", fill: "#fdf1dc", stroke: "#b8741a" },
  { id: "identity", label: "Identity", fill: "#fbe8ee", stroke: "#b5365d" },
  { id: "observability", label: "Observability", fill: "#fdebdd", stroke: "#d9631f" }
];

export type DiagramNode = {
  id: string;
  label: string;
  /** A short line under the label. */
  sub: string;
  group: GroupId;
  x: number;
  y: number;
  /** What it is and what it does in this project (shown in the info panel). */
  description: string;
};

export const NODE_W = 200;
export const NODE_H = 60;
export const VIEW_W = 1300;
export const VIEW_H = 1130;

export const NODES: DiagramNode[] = [
  { id: "browser", label: "Browser", sub: "Where people work", group: "edge", x: 20, y: 90,
    description: "Where people work. It loads the pages from the Next.js UI and is sent to WorkOS to sign in." },
  { id: "ui", label: "Next.js UI", sub: "Pages and /backend", group: "edge", x: 20, y: 210,
    description: "The web application. Its /backend path is forwarded to the APISIX gateway, so the browser never talks to the API directly." },
  { id: "apisix", label: "APISIX gateway", sub: "Only public port", group: "edge", x: 20, y: 330,
    description: "Receives every API call. Balances them round-robin across the two API replicas, health-checks them, and caps concurrent chats and request rates so the model is not overloaded." },

  { id: "workos", label: "WorkOS", sub: "Sign-in and access", group: "identity", x: 360, y: 90,
    description: "Identity provider. AuthKit signs people in; organizations, roles, groups and invitations live here; fine-grained permissions (FGA) decide who may open which workspace, folder, channel or agent." },
  { id: "api", label: "FastAPI API", sub: "api, api-2 replicas", group: "application", x: 360, y: 330,
    description: "The application server, run as two identical replicas. Every route goes through one permission check, input and output guardrails, and token budgets before the model is asked." },

  { id: "agents", label: "Agents", sub: "Registry agents", group: "ai", x: 700, y: 90,
    description: "Agents an administrator builds: instructions, tools, model, hand-offs and generation settings. They are versioned (staging, then live) and stored in the MLflow Prompt Registry." },
  { id: "langgraph", label: "LangGraph", sub: "Agent graphs", group: "ai", x: 700, y: 210,
    description: "Runs inside the API. The supervisor picks an agent, the agent calls tools and the model, and hand-offs follow the agent's allowed list." },
  { id: "prompts", label: "Prompt templates", sub: "Versioned templates", group: "ai", x: 700, y: 330,
    description: "Prompt text the platform and the prompt lab use. Each template has versions; promoting one makes it live. Stored in the MLflow Prompt Registry." },

  { id: "postgres", label: "PostgreSQL", sub: "Vectors, history", group: "data", x: 700, y: 510,
    description: "The system of record: documents and their vector chunks (pgvector), saved conversations, access requests, ledgers, the job queue and its outbox, and MLflow's own backend store." },
  { id: "redis", label: "Redis", sub: "Cache, rate limits", group: "data", x: 700, y: 630,
    description: "Fast, disposable state: the response cache and the per-person token budgets and rate counters." },
  { id: "seaweed", label: "SeaweedFS", sub: "Originals, folders", group: "data", x: 700, y: 750,
    description: "S3-compatible file storage. Keeps the original of every uploaded document, and each workspace's uploads and watch folders." },

  { id: "providers", label: "Model providers", sub: "Ollama or hosted", group: "ai", x: 1040, y: 90,
    description: "The models that write answers: Ollama on the host today, or hosted models (such as Azure OpenAI) added as gateway endpoints." },
  { id: "mlflow", label: "MLflow", sub: "Tracking, registry", group: "ai", x: 1040, y: 210,
    description: "Records every run and trace, stores agents and prompt templates in its Prompt Registry, keeps model snapshots, and its AI Gateway is the single door to the model providers." },

  { id: "relay", label: "Job relay", sub: "Outbox to broker", group: "async", x: 1040, y: 510,
    description: "Moves job rows from the PostgreSQL outbox into RabbitMQ, records dead letters, and recovers jobs whose worker died." },
  { id: "rabbit", label: "RabbitMQ", sub: "Job messages", group: "async", x: 1040, y: 630,
    description: "The message broker. It only wakes workers up; PostgreSQL stays the record of every job." },
  { id: "workers", label: "Workers", sub: "Ingest and eval", group: "async", x: 1040, y: 750,
    description: "Pick jobs off the queues: index documents (small and large lanes) and run evaluations. They read the job from PostgreSQL and write chunks, vectors and results back." },
  { id: "watcher", label: "Folder watcher", sub: "Folders to jobs", group: "async", x: 1040, y: 870,
    description: "Scans each workspace's watch folder in SeaweedFS. A new file becomes an indexing job, so it can be searched without anyone using the upload screen." },

  { id: "grafana", label: "Grafana", sub: "Dashboards", group: "observability", x: 360, y: 1010,
    description: "Dashboards over the metrics Prometheus collects: traffic, latency, queues, errors." },
  { id: "prometheus", label: "Prometheus", sub: "Metrics scraper", group: "observability", x: 700, y: 1010,
    description: "Collects metrics from the gateway, the API replicas, the broker, the folder watcher, and through exporters from PostgreSQL and Redis. It also probes MLflow and Ollama health." },
  { id: "alertmanager", label: "Alertmanager", sub: "Coming soon", group: "observability", x: 1040, y: 1010,
    description: "Coming soon. It will receive alerts from Prometheus rules (for example a service down or a queue backing up) and route them to the right people." }
];

export type EdgeKind = "request" | "async" | "monitor";
/** Primary edges are the main path and are always drawn; secondary ones appear when a box they touch is hovered, pinned or
 *  in a followed request, or with "Show all connections". */
export type EdgeEmphasis = "primary" | "secondary";

export type DiagramEdge = {
  id: string;
  from: string;
  to: string;
  /** Short text on the line. */
  label: string;
  kind: EdgeKind;
  emphasis: EdgeEmphasis;
  /** The API's links to its data stores share one line out of the API: it runs to this x, then branches to each box. */
  trunk?: number;
  /** From the left edge of the source, straight over to the target's column, then up into the target's bottom. */
  elbow?: "up";
  /** Nudges the label off the middle of its line to keep it clear of other labels. */
  labelShift?: { dx: number; dy: number };
  /** A connector between non-neighbours in one column bows out to this side instead of running behind the boxes. */
  bow?: "left" | "right";
  bowDepth?: number;
  /** Leaves the bottom of the source, runs along this y (a gap between rows) and enters the bottom of the target. */
  lane?: number;
  /** Leaves the bottom of the source, runs along y to the right margin at x, then goes up and enters the right side of the target. */
  detour?: { x: number; y: number };
};

const P = "primary" as const;
const S = "secondary" as const;

export const EDGES: DiagramEdge[] = [
  { id: "browser-ui", from: "browser", to: "ui", label: "HTTPS", kind: "request", emphasis: P },
  { id: "ui-apisix", from: "ui", to: "apisix", label: "/backend", kind: "request", emphasis: P },
  { id: "apisix-api", from: "apisix", to: "api", label: "round-robin", kind: "request", emphasis: P },
  { id: "browser-workos", from: "browser", to: "workos", label: "sign-in page", kind: "request", emphasis: P },
  { id: "api-workos", from: "api", to: "workos", label: "sign-in, permissions", kind: "request", emphasis: P, labelShift: { dx: -12, dy: 0 } },
  { id: "api-langgraph", from: "api", to: "langgraph", label: "runs graph", kind: "request", emphasis: P },
  { id: "langgraph-agents", from: "langgraph", to: "agents", label: "loads", kind: "request", emphasis: P },
  { id: "langgraph-prompts", from: "langgraph", to: "prompts", label: "reads", kind: "request", emphasis: P },
  { id: "langgraph-mlflow", from: "langgraph", to: "mlflow", label: "model calls", kind: "request", emphasis: P },
  { id: "agents-mlflow", from: "agents", to: "mlflow", label: "registry", kind: "request", emphasis: S },
  { id: "prompts-mlflow", from: "prompts", to: "mlflow", label: "registry", kind: "request", emphasis: S },
  { id: "mlflow-providers", from: "mlflow", to: "providers", label: "AI Gateway", kind: "request", emphasis: P },
  { id: "mlflow-postgres", from: "mlflow", to: "postgres", label: "store", kind: "request", emphasis: S },
  { id: "api-postgres", from: "api", to: "postgres", label: "reads, writes", kind: "request", emphasis: P, trunk: 630 },
  { id: "api-redis", from: "api", to: "redis", label: "cache, limits", kind: "request", emphasis: P, trunk: 630 },
  { id: "api-seaweed", from: "api", to: "seaweed", label: "originals", kind: "request", emphasis: P, trunk: 630 },
  { id: "api-mlflow", from: "api", to: "mlflow", label: "traces, registry", kind: "request", emphasis: S, lane: 450 },
  { id: "postgres-relay", from: "postgres", to: "relay", label: "outbox rows", kind: "async", emphasis: P },
  { id: "relay-rabbit", from: "relay", to: "rabbit", label: "publish jobs", kind: "async", emphasis: P },
  { id: "rabbit-workers", from: "rabbit", to: "workers", label: "deliver jobs", kind: "async", emphasis: P },
  { id: "workers-postgres", from: "workers", to: "postgres", label: "indexes", kind: "async", emphasis: S },
  { id: "workers-seaweed", from: "workers", to: "seaweed", label: "originals", kind: "async", emphasis: P },
  { id: "workers-mlflow", from: "workers", to: "mlflow", label: "runs", kind: "async", emphasis: S, bow: "left", bowDepth: 30 },
  { id: "watcher-seaweed", from: "watcher", to: "seaweed", label: "scans folders", kind: "async", emphasis: P, elbow: "up" },
  { id: "watcher-postgres", from: "watcher", to: "postgres", label: "creates jobs", kind: "async", emphasis: S },
  { id: "prometheus-apisix", from: "prometheus", to: "apisix", label: "scrape", kind: "monitor", emphasis: S },
  { id: "prometheus-api", from: "prometheus", to: "api", label: "scrape", kind: "monitor", emphasis: S },
  { id: "prometheus-postgres", from: "prometheus", to: "postgres", label: "exporter", kind: "monitor", emphasis: S, bow: "left", bowDepth: 70, labelShift: { dx: 0, dy: 60 } },
  { id: "prometheus-redis", from: "prometheus", to: "redis", label: "exporter", kind: "monitor", emphasis: S, bow: "left", bowDepth: 40, labelShift: { dx: 0, dy: 50 } },
  { id: "prometheus-rabbit", from: "prometheus", to: "rabbit", label: "scrape", kind: "monitor", emphasis: S },
  { id: "prometheus-watcher", from: "prometheus", to: "watcher", label: "scrape", kind: "monitor", emphasis: S },
  { id: "prometheus-mlflow", from: "prometheus", to: "mlflow", label: "health probe", kind: "monitor", emphasis: S, labelShift: { dx: 0, dy: -35 } },
  { id: "prometheus-providers", from: "prometheus", to: "providers", label: "probe (Ollama)", kind: "monitor", emphasis: S, detour: { x: 1275, y: 1095 } },
  { id: "prometheus-alertmanager", from: "prometheus", to: "alertmanager", label: "alerts", kind: "monitor", emphasis: P },
  { id: "grafana-prometheus", from: "grafana", to: "prometheus", label: "queries", kind: "monitor", emphasis: P }
];

export type FlowStep = { edge: string; caption: string };
export type Flow = { id: string; label: string; steps: FlowStep[] };

export const FLOWS: Flow[] = [
  {
    id: "chat",
    label: "A chat message",
    steps: [
      { edge: "browser-ui", caption: "The browser sends the message to the Next.js UI." },
      { edge: "ui-apisix", caption: "The UI forwards the /backend call to the APISIX gateway." },
      { edge: "apisix-api", caption: "APISIX picks a healthy API replica, applying its rate limits." },
      { edge: "api-workos", caption: "The API checks the session and what the person may do with WorkOS." },
      { edge: "api-langgraph", caption: "The API runs the LangGraph supervisor or agent graph." },
      { edge: "langgraph-mlflow", caption: "The graph asks the model through the MLflow AI Gateway, and the trace is recorded." },
      { edge: "mlflow-providers", caption: "The gateway calls the model provider, such as Ollama." },
      { edge: "api-postgres", caption: "The answer and the saved conversation are written to PostgreSQL." }
    ]
  },
  {
    id: "upload",
    label: "A document upload",
    steps: [
      { edge: "browser-ui", caption: "The browser uploads the file through the Next.js UI." },
      { edge: "ui-apisix", caption: "The UI forwards it to the APISIX gateway." },
      { edge: "apisix-api", caption: "APISIX hands it to an API replica." },
      { edge: "api-seaweed", caption: "The API keeps the original in SeaweedFS." },
      { edge: "api-postgres", caption: "It writes an indexing job, with its outbox row, to PostgreSQL." },
      { edge: "postgres-relay", caption: "The job relay picks up the outbox row." },
      { edge: "relay-rabbit", caption: "It publishes the job to RabbitMQ." },
      { edge: "rabbit-workers", caption: "A worker receives the job." },
      { edge: "workers-postgres", caption: "The worker writes the chunks and vectors to PostgreSQL." }
    ]
  },
  {
    id: "watch",
    label: "A file dropped in a watch folder",
    steps: [
      { edge: "watcher-seaweed", caption: "The folder watcher notices a new file in a workspace's watch folder." },
      { edge: "watcher-postgres", caption: "It creates an indexing job in PostgreSQL." },
      { edge: "postgres-relay", caption: "The job relay picks up the outbox row." },
      { edge: "relay-rabbit", caption: "It publishes the job to RabbitMQ." },
      { edge: "rabbit-workers", caption: "A worker receives the job." },
      { edge: "workers-seaweed", caption: "The worker reads the file and keeps its original in SeaweedFS." },
      { edge: "workers-postgres", caption: "It writes the chunks and vectors, so members of the workspace can search them." }
    ]
  },
  {
    id: "auth",
    label: "Sign-in and permissions",
    steps: [
      { edge: "browser-workos", caption: "The browser is sent to WorkOS AuthKit to sign in." },
      { edge: "browser-ui", caption: "It returns to the app, served by the Next.js UI." },
      { edge: "ui-apisix", caption: "Calls from the UI go to the APISIX gateway." },
      { edge: "apisix-api", caption: "APISIX passes them to an API replica." },
      { edge: "api-workos", caption: "The API verifies the session and asks WorkOS which roles and workspace permissions apply to every request." }
    ]
  },
  {
    id: "monitoring",
    label: "Monitoring",
    steps: [
      { edge: "prometheus-apisix", caption: "Prometheus scrapes metrics from the gateway." },
      { edge: "prometheus-api", caption: "It scrapes both API replicas." },
      { edge: "prometheus-rabbit", caption: "It scrapes the broker's queues." },
      { edge: "prometheus-watcher", caption: "It scrapes the folder watcher." },
      { edge: "prometheus-postgres", caption: "It reads PostgreSQL metrics through an exporter." },
      { edge: "prometheus-redis", caption: "It reads Redis metrics through an exporter." },
      { edge: "prometheus-mlflow", caption: "It probes that MLflow is healthy." },
      { edge: "prometheus-providers", caption: "It probes that the local Ollama model server answers." },
      { edge: "prometheus-alertmanager", caption: "Rules that fire are sent to Alertmanager." },
      { edge: "grafana-prometheus", caption: "Grafana queries Prometheus to draw the dashboards." }
    ]
  }
];

const NODE_BY_ID = new Map(NODES.map((node) => [node.id, node]));
const GROUP_BY_ID = new Map(GROUPS.map((group) => [group.id, group]));

export const nodeById = (id: string): DiagramNode | undefined => NODE_BY_ID.get(id);
export const groupById = (id: GroupId): Group => GROUP_BY_ID.get(id) as Group;
export const edgeById = (id: string): DiagramEdge | undefined => EDGES.find((edge) => edge.id === id);

/** The edges that start or end at a node. */
export const edgesOf = (nodeId: string): DiagramEdge[] => EDGES.filter((edge) => edge.from === nodeId || edge.to === nodeId);

/** The nodes directly connected to a node. */
export const neighboursOf = (nodeId: string): string[] =>
  edgesOf(nodeId).map((edge) => (edge.from === nodeId ? edge.to : edge.from));

export type Connection = { direction: "to" | "from"; other: DiagramNode; label: string };

/** What a node connects to, in words for the info panel. */
export function connectionsOf(nodeId: string): Connection[] {
  return edgesOf(nodeId).flatMap((edge): Connection[] => {
    const outgoing = edge.from === nodeId;
    const other = nodeById(outgoing ? edge.to : edge.from);
    return other ? [{ direction: outgoing ? "to" : "from", other, label: edge.label }] : [];
  });
}

export type Point = { x: number; y: number };
export type Route = { d: string; label: Point; labelAnchor: "middle" | "start" | "end" };
export type Rect = { x: number; y: number; w: number; h: number };

export const PILL_H = 26;
/** The width of a connector's label pill: about one character at the label font size, plus its padding. */
export const pillWidth = (text: string): number => Math.round(text.length * 9.9 + 18);

const centre = (node: DiagramNode): Point => ({ x: node.x + NODE_W / 2, y: node.y + NODE_H / 2 });

function shifted(route: Route, edge: DiagramEdge): Route {
  const by = edge.labelShift;
  return by ? { ...route, label: { x: route.label.x + by.dx, y: route.label.y + by.dy } } : route;
}

/** The SVG path of an edge and where its label sits. Neighbouring boxes are joined side to side (or top to bottom in a
 *  column); a connector between non-neighbours in one column bows out to one side; the API's data links share a trunk. */
export function routeOf(edge: DiagramEdge): Route {
  const from = nodeById(edge.from) as DiagramNode;
  const to = nodeById(edge.to) as DiagramNode;
  const a = centre(from);
  const b = centre(to);
  if (edge.trunk !== undefined) {
    const x1 = from.x + NODE_W;
    return shifted({ d: `M ${x1} ${a.y} H ${edge.trunk} V ${b.y} H ${to.x}`, label: { x: edge.trunk - 8, y: b.y + 5 }, labelAnchor: "end" }, edge);
  }
  if (edge.lane !== undefined) {
    return shifted({ d: `M ${a.x} ${from.y + NODE_H} V ${edge.lane} H ${b.x} V ${to.y + NODE_H}`, label: { x: (a.x + b.x) / 2, y: edge.lane + 5 }, labelAnchor: "middle" }, edge);
  }
  if (edge.detour) {
    const { x, y } = edge.detour;
    return shifted({ d: `M ${a.x} ${from.y + NODE_H} V ${y} H ${x} V ${b.y} H ${to.x + NODE_W}`, label: { x: (a.x + x) / 2, y: y + 5 }, labelAnchor: "middle" }, edge);
  }
  if (edge.elbow === "up") {
    return shifted({ d: `M ${from.x} ${a.y} H ${b.x} V ${to.y + NODE_H}`, label: { x: (from.x + b.x) / 2, y: a.y + 5 }, labelAnchor: "middle" }, edge);
  }
  if (from.x === to.x) {
    const adjacent = Math.abs(from.y - to.y) <= NODE_H + 70;
    if (!edge.bow || adjacent) {
      const down = to.y > from.y;
      const y1 = down ? from.y + NODE_H : from.y;
      const y2 = down ? to.y : to.y + NODE_H;
      // A label that would run off the right side goes to the left of the line.
      const reachesOut = a.x + 4 + pillWidth(edge.label) > VIEW_W - 6;
      return shifted({
        d: `M ${a.x} ${y1} L ${b.x} ${y2}`,
        label: { x: reachesOut ? a.x - 10 : a.x + 10, y: (y1 + y2) / 2 + 5 },
        labelAnchor: reachesOut ? "end" : "start"
      }, edge);
    }
    const depth = edge.bowDepth ?? 50;
    const side = edge.bow === "left" ? -1 : 1;
    const x = side === 1 ? from.x + NODE_W : from.x;
    const bend = x + side * depth;
    return shifted({
      d: `M ${x} ${a.y} C ${bend} ${a.y}, ${bend} ${b.y}, ${x} ${b.y}`,
      label: { x: x + side * (depth * 0.75) + (side === 1 ? 8 : -8), y: (a.y + b.y) / 2 },
      labelAnchor: side === 1 ? "start" : "middle"
    }, edge);
  }
  const rightward = to.x > from.x;
  const x1 = rightward ? from.x + NODE_W : from.x;
  const x2 = rightward ? to.x : to.x + NODE_W;
  const mid = (x1 + x2) / 2;
  return shifted({
    d: `M ${x1} ${a.y} C ${mid} ${a.y}, ${mid} ${b.y}, ${x2} ${b.y}`,
    label: { x: mid, y: (a.y + b.y) / 2 + 5 },
    labelAnchor: "middle"
  }, edge);
}

/** The pill a connector's label is drawn in. A followed request's step number is a small badge on its corner, so it never
 *  widens the pill. */
export function labelRect(edge: DiagramEdge): Rect & { text: string } {
  const route = routeOf(edge);
  const text = edge.label;
  const w = pillWidth(text);
  const x = route.labelAnchor === "middle" ? route.label.x - w / 2 : route.labelAnchor === "end" ? route.label.x - w : route.label.x - 6;
  return { x, y: route.label.y - 18, w, h: PILL_H, text };
}
