export const BUILTIN_TOOL_GROUPS = [
  {
    key: "analytics",
    name: "Analytics",
    description:
      "Agent stats such as conversations, containment, satisfaction and topics. No transcripts.",
  },
];

export const builtinToolGroupName = (key: string): string =>
  BUILTIN_TOOL_GROUPS.find((group) => group.key === key)?.name ?? key;
