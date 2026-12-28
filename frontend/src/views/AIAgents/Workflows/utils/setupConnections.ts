import type { Node } from "reactflow";
import type { NodeSchemas } from "@/services/workflows";
import {
  REFERENCE_FIELDS,
  ReferenceKind,
  ReferenceTarget,
  getFilledReferences,
} from "./workflowReferences";

// What this tenant has of each kind. null or absent when the list can't be read here.
export type ConnectionLists = Partial<Record<ReferenceKind, ReferenceTarget[] | "loading" | null>>;

// The fields the wizard fills by itself
const AUTO_FILLED: Partial<Record<string, ReferenceKind>> = {
  app_settings_id: "appSetting",
  dataSourceId: "dataSource",
};
const AUTO_FILLED_KINDS = Object.values(AUTO_FILLED);

export const autoFillIsLoading = (lists: ConnectionLists): boolean =>
  AUTO_FILLED_KINDS.some((kind) => lists[kind] === "loading");

// Kinds the blocks use, plus the ones auto-fill needs for their empty fields
export const kindsToLoad = (nodes: Node[], skipKinds: ReferenceKind[] = []): ReferenceKind[] => {
  const kinds = new Set<ReferenceKind>();
  for (const node of nodes) {
    for (const { field } of getFilledReferences(node)) kinds.add(field.kind);
    for (const { kind } of REFERENCE_FIELDS[node.type ?? ""] ?? []) {
      if (AUTO_FILLED_KINDS.includes(kind)) kinds.add(kind);
    }
  }
  return [...kinds].filter((kind) => !skipKinds.includes(kind)).sort();
};

// The ids each kind's list was asked for, i.e. the ones in the blocks when it last started loading
export type LookedUpIds = Map<ReferenceKind, Set<string>>;

// A connection created from a block's dialog is newer than the list, so its kind is loaded again,
// once per id. An id picked while the list loads waits, since that list may not have it either.
// Keeps `lookedUp` up to date.
export const kindsToReload = (
  nodes: Node[],
  lists: ConnectionLists,
  lookedUp: LookedUpIds
): ReferenceKind[] => {
  const picked: LookedUpIds = new Map();
  for (const { field, ids } of nodes.flatMap(getFilledReferences)) {
    picked.set(field.kind, new Set([...(picked.get(field.kind) ?? []), ...ids]));
  }

  const reload: ReferenceKind[] = [];
  for (const kind of Object.keys(lists) as ReferenceKind[]) {
    const ids = picked.get(kind) ?? new Set<string>();
    const list = lists[kind];
    const asked = lookedUp.get(kind);
    if (!asked) {
      // The first load, which started with these ids
      lookedUp.set(kind, ids);
      continue;
    }
    if (!Array.isArray(list)) continue;
    const isNew = (id: string) => !asked.has(id) && !list.some((target) => target.id === id);
    if ([...ids].some(isNew)) {
      lookedUp.set(kind, new Set([...asked, ...ids]));
      reload.push(kind);
    }
  }
  return reload;
};

// Puts the tenant's own connection where a required one is empty or doesn't exist here.
export const fillConnections = (
  nodes: Node[],
  nodeSchemas: NodeSchemas,
  lists: ConnectionLists
): Node[] => {
  let changed = false;
  const filled = nodes.map((node) => {
    const nodeType = node.type ?? "";
    const data = (node.data ?? {}) as Record<string, unknown>;
    const patch: Record<string, string> = {};
    for (const field of nodeSchemas[nodeType] ?? []) {
      const kind = AUTO_FILLED[field.name];
      const list = kind && lists[kind];
      if (!field.required || field.type !== "select" || !Array.isArray(list)) continue;

      const current = data[field.name];
      const isSet = typeof current === "string" && current.trim() !== "";
      if (isSet && (current.includes("{{") || list.some((target) => target.id === current))) continue;

      // "slackMessageNode" takes the first active connection of type "Slack"
      const match = list.find(
        ({ isActive, type }) => isActive && type && nodeType.toLowerCase().includes(type.toLowerCase())
      );
      if (match) patch[field.name] = match.id;
    }
    if (Object.keys(patch).length === 0) return node;
    changed = true;
    return { ...node, data: { ...data, ...patch } };
  });
  return changed ? filled : nodes;
};
