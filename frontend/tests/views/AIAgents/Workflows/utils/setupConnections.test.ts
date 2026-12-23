import { describe, expect, it } from "vitest";
import type { Node } from "reactflow";
import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";
import {
  ConnectionLists,
  LookedUpIds,
  autoFillIsLoading,
  fillConnections,
  kindsToLoad,
  kindsToReload,
} from "@/views/AIAgents/Workflows/utils/setupConnections";
import type { ReferenceTarget } from "@/views/AIAgents/Workflows/utils/workflowReferences";

const node = (id: string, type: string, data: Record<string, unknown> = {}): Node =>
  ({ id, type, position: { x: 0, y: 0 }, data }) as Node;

const select = (name: string, required = true): FieldSchema =>
  ({ name, label: name, type: "select", required }) as FieldSchema;

const target = (id: string, type: string, isActive = true): ReferenceTarget => ({
  id,
  name: id,
  label: id,
  isActive,
  type,
});

const schemas = {
  slackMessageNode: [select("app_settings_id")],
  zendeskTicketNode: [select("app_settings_id")],
  gmailNode: [select("dataSourceId")],
  calendarEventNode: [select("dataSourceId")],
};

const lists: ConnectionLists = {
  appSetting: [target("slackOff", "Slack", false), target("slack", "Slack"), target("slack2", "Slack")],
  dataSource: [target("mail", "gmail")],
};

const filledIds = (nodes: Node[], with_: ConnectionLists = lists) =>
  fillConnections(nodes, schemas, with_).map(({ data }) => data.app_settings_id ?? data.dataSourceId);

describe("fillConnections", () => {
  it("fills an empty connection with the tenant's first active one of the block's type", () => {
    expect(
      filledIds([
        node("s", "slackMessageNode"),
        node("blank", "slackMessageNode", { app_settings_id: " " }),
        node("g", "gmailNode", { dataSourceId: "" }),
      ])
    ).toEqual(["slack", "slack", "mail"]);
  });

  it("treats an id left over from another tenant, or of a deleted connection, as empty", () => {
    expect(
      filledIds([
        node("s", "slackMessageNode", { app_settings_id: "from-another-tenant" }),
        node("g", "gmailNode", { dataSourceId: "deleted" }),
      ])
    ).toEqual(["slack", "mail"]);
  });

  it("keeps a connection that exists, active or not, and a variable", () => {
    const nodes = [
      node("a", "slackMessageNode", { app_settings_id: "slack2" }),
      node("b", "slackMessageNode", { app_settings_id: "slackOff" }),
      node("c", "slackMessageNode", { app_settings_id: "{{session.slack}}" }),
    ];
    expect(fillConnections(nodes, schemas, lists)).toBe(nodes);
  });

  it("leaves the id when nothing here matches the block", () => {
    const nodes = [
      node("z", "zendeskTicketNode", { app_settings_id: "old" }),
      node("c", "calendarEventNode", { dataSourceId: "old" }),
    ];
    expect(fillConnections(nodes, schemas, lists)).toBe(nodes);
  });

  it("changes nothing when the lists can't be read", () => {
    const nodes = [node("s", "slackMessageNode", { app_settings_id: "old" }), node("g", "gmailNode")];
    expect(fillConnections(nodes, schemas, { appSetting: null })).toBe(nodes);
  });

  it("keeps the block's other data", () => {
    const [filled] = fillConnections(
      [node("s", "slackMessageNode", { app_settings_id: "old", channel: "C1" })],
      schemas,
      lists
    );
    expect(filled.data).toEqual({ app_settings_id: "slack", channel: "C1" });
  });
});

describe("kindsToLoad", () => {
  it("lists each kind once, however many blocks use it", () => {
    expect(
      kindsToLoad([
        node("a", "agentNode", { providerId: "p1", compactingModel: "p2" }),
        node("b", "agentNode", { providerId: "p1", fallbackChainId: "f1" }),
        node("c", "llmModelNode", { providerId: "p3" }),
      ])
    ).toEqual(["fallbackChain", "llmProvider"]);
  });

  it("loads what auto-fill needs for a block with nothing set, and nothing for the rest", () => {
    expect(
      kindsToLoad([node("s", "slackMessageNode"), node("g", "gmailNode"), node("a", "agentNode")])
    ).toEqual(["appSetting", "dataSource"]);
  });

  it("leaves out the kinds whose feature is off", () => {
    const nodes = [node("a", "agentNode", { providerId: "p1", fallbackChainId: "f1" })];
    expect(kindsToLoad(nodes, ["fallbackChain"])).toEqual(["llmProvider"]);
  });
});

describe("kindsToReload", () => {
  const nodes = [
    node("s", "slackMessageNode", { app_settings_id: "justCreated" }),
    node("g", "gmailNode", { dataSourceId: "mail" }),
  ];

  const loadedWith = (...appSettings: string[]): LookedUpIds =>
    new Map([
      ["appSetting", new Set(appSettings)],
      ["dataSource", new Set(["mail"])],
    ]);

  it("asks again, once, for a kind whose list doesn't have an id picked since", () => {
    const lookedUp = loadedWith("slack");
    expect(kindsToReload(nodes, lists, lookedUp)).toEqual(["appSetting"]);
    expect(kindsToReload(nodes, lists, lookedUp)).toEqual([]);
  });

  it("doesn't ask again for the ids the list was loaded for", () => {
    const lookedUp: LookedUpIds = new Map();
    expect(kindsToReload(nodes, { appSetting: "loading", dataSource: "loading" }, lookedUp)).toEqual([]);
    expect(kindsToReload(nodes, lists, lookedUp)).toEqual([]);
  });

  it("asks again for the first id of a kind that was loaded for an empty field", () => {
    const lookedUp: LookedUpIds = new Map();
    const empty = [node("s", "slackMessageNode")];
    expect(kindsToReload(empty, { appSetting: "loading" }, lookedUp)).toEqual([]);
    expect(kindsToReload(empty, lists, lookedUp)).toEqual([]);
    expect(kindsToReload(nodes, lists, lookedUp)).toEqual(["appSetting"]);
  });

  it("asks again for an id picked while the list was loading", () => {
    const lookedUp = loadedWith("slack");
    expect(kindsToReload(nodes, { ...lists, appSetting: "loading" }, lookedUp)).toEqual([]);
    expect(kindsToReload(nodes, lists, lookedUp)).toEqual(["appSetting"]);
  });

  it("doesn't ask when the list can't be read", () => {
    expect(kindsToReload(nodes, { appSetting: null }, loadedWith("slack"))).toEqual([]);
  });
});

describe("autoFillIsLoading", () => {
  it("waits only for the lists auto-fill reads", () => {
    expect(autoFillIsLoading({ appSetting: "loading", dataSource: [] })).toBe(true);
    expect(autoFillIsLoading({ appSetting: [], dataSource: null, llmProvider: "loading" })).toBe(false);
    expect(autoFillIsLoading({})).toBe(false);
  });
});
