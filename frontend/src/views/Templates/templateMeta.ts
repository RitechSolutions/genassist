import type { ElementType } from "react";
import {
  BookOpen,
  FileText,
  Headphones,
  Mail,
  MessageCircle,
  MessageSquare,
  Sparkles,
  TrendingUp,
  Users,
  Zap,
} from "lucide-react";

const BRAND = "hsl(var(--primary))";

export interface TemplateCategory {
  name: string;
  color: string;
  icon: ElementType;
}

// Categories with their own color and icon. Any other category gets the brand color and the default icon.
export const CATEGORIES: TemplateCategory[] = [
  { name: "Customer Support", color: BRAND, icon: Headphones },
  { name: "Knowledge", color: "#6366F1", icon: BookOpen },
  { name: "HR", color: "#8B5CF6", icon: Users },
  { name: "Productivity", color: "#F59E0B", icon: Zap },
  { name: "Messaging", color: "#10B981", icon: MessageSquare },
  { name: "Sales", color: "#F43F5E", icon: TrendingUp },
];

// Other names templates were saved under for the same categories.
const ALIASES: Record<string, string> = { support: "customer support", "human resources": "hr" };

const findCategory = (category?: string | null): TemplateCategory | undefined => {
  const key = (category ?? "").trim().toLowerCase();
  const name = ALIASES[key] ?? key;
  return CATEGORIES.find((known) => known.name.toLowerCase() === name);
};

export function categoryColor(category?: string | null): string {
  return findCategory(category)?.color ?? BRAND;
}

const ICONS: Record<string, ElementType> = {
  Headphones,
  BookOpen,
  MessageSquare,
  MessageCircle,
  Mail,
  FileUser: FileText,
  FileText,
  Sparkles,
};

// A template's own icon, else its category's, else the default.
export function iconFor(name?: string | null, category?: string | null): ElementType {
  return (name && ICONS[name]) || findCategory(category)?.icon || Sparkles;
}

// What saving a template offers: the categories above, then any other one a template uses.
export function categoryChoices(inUse: (string | null | undefined)[]): string[] {
  const seen = new Set<string>();
  const others: string[] = [];
  for (const raw of inUse) {
    const name = raw?.trim().replace(/\s+/g, " ");
    if (!name || findCategory(name) || seen.has(name.toLowerCase())) continue;
    seen.add(name.toLowerCase());
    others.push(name);
  }
  others.sort((a, b) => a.localeCompare(b));
  return [...CATEGORIES.map((category) => category.name), ...others];
}

/** Human-readable capability labels for raw workflow node types. */
const NODE_LABELS: Record<string, string> = {
  agentNode: "Agent",
  externalAgentNode: "Agent",
  voiceAgentNode: "Voice",
  llmModelNode: "LLM",
  knowledgeBaseNode: "Knowledge",
  threadRAGNode: "RAG",
  slackMessageNode: "Slack",
  whatsappToolNode: "WhatsApp",
  whatsappMessageNode: "WhatsApp",
  gmailNode: "Email",
  readMailsNode: "Email",
  zendeskTicketNode: "Zendesk",
  salesforceCaseNode: "Salesforce",
  jiraNode: "Jira",
  calendarEventNode: "Calendar",
  routerNode: "Router",
  switchNode: "Router",
  sqlNode: "SQL",
  apiToolNode: "API",
  openApiNode: "API",
  pythonCodeNode: "Python",
  pythonToolNode: "Python",
  toolBuilderNode: "Tools",
  mcpNode: "MCP",
  ttsNode: "Voice",
  sttNode: "Voice",
  nlpNode: "NLP",
  webScraperNode: "Web",
  humanInTheLoopNode: "Human",
  guardrailNode: "Guardrail",
  guardrailNliNode: "Guardrail",
  guardrailProvenanceNode: "Guardrail",
  workflowExecutorNode: "Sub-flow",
  webhookTriggerNode: "Webhook",
};

export function nodeLabel(type: string): string {
  return NODE_LABELS[type] ?? type.replace(/Node$/, "");
}

// Structural/plumbing nodes that don't communicate a capability to a buyer.
const STRUCTURAL = new Set([
  "filterNode",
  "loopNode",
  "chatInputNode",
  "chatOutputNode",
  "templateNode",
  "setStateNode",
  "dataMapperNode",
  "aggregatorNode",
  "finalizeConversationNode",
]);

export function capabilities(nodeTypes: string[]): string[] {
  const pick = (types: string[]): string[] => {
    const out: string[] = [];
    const seen = new Set<string>();
    for (const type of types) {
      const label = nodeLabel(type);
      if (!seen.has(label)) {
        seen.add(label);
        out.push(label);
      }
    }
    return out;
  };
  const meaningful = pick(nodeTypes.filter((type) => !STRUCTURAL.has(type)));
  return meaningful.length ? meaningful : pick(nodeTypes);
}
