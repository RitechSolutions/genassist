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
import { caseless, tidyCategory } from "@/views/TestSuites/helpers/categories";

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
  const key = caseless(tidyCategory(category ?? ""));
  const name = ALIASES[key] ?? key;
  return CATEGORIES.find((known) => caseless(known.name) === name);
};

export function categoryColor(category?: string | null): string {
  return findCategory(category)?.color ?? BRAND;
}

export interface IconChoice {
  // The name a template is saved with.
  name: string;
  label: string;
  icon: ElementType;
}

// The icons a template can pick, the categories' own first.
export const ICON_CHOICES: IconChoice[] = [
  { name: "Headphones", label: "Headphones", icon: Headphones },
  { name: "BookOpen", label: "Book", icon: BookOpen },
  { name: "Users", label: "People", icon: Users },
  { name: "Zap", label: "Lightning", icon: Zap },
  { name: "MessageSquare", label: "Message", icon: MessageSquare },
  { name: "TrendingUp", label: "Trend", icon: TrendingUp },
  { name: "MessageCircle", label: "Chat", icon: MessageCircle },
  { name: "Mail", label: "Mail", icon: Mail },
  { name: "FileText", label: "Document", icon: FileText },
  { name: "Sparkles", label: "Sparkles", icon: Sparkles },
];

// A Map, so only these names count and never an inherited object key.
const ICONS = new Map<string, ElementType>([
  ...ICON_CHOICES.map((choice): [string, ElementType] => [choice.name, choice.icon]),
  // An older name for the document icon.
  ["FileUser", FileText],
]);

// A template's own icon, else its category's, else the default.
export function iconFor(name?: string | null, category?: string | null): ElementType {
  return (name ? ICONS.get(name) : undefined) || findCategory(category)?.icon || Sparkles;
}

// The icon a template without its own shows, by name: its category's, else the default.
export function defaultIconName(category?: string | null): string {
  const icon = findCategory(category)?.icon ?? Sparkles;
  return ICON_CHOICES.find((choice) => choice.icon === icon)?.name ?? "Sparkles";
}

// What saving a template offers: the categories above, then any other one a template uses.
export function categoryChoices(inUse: (string | null | undefined)[]): string[] {
  const seen = new Set<string>();
  const others: string[] = [];
  for (const raw of inUse) {
    const name = tidyCategory(raw ?? "");
    if (!name || findCategory(name) || seen.has(caseless(name))) continue;
    seen.add(caseless(name));
    others.push(name);
  }
  others.sort((a, b) => a.localeCompare(b));
  return [...CATEGORIES.map((category) => category.name), ...others];
}

// One key per category whatever its case or spacing; a known category's other names share its key.
export function categoryKey(category?: string | null): string {
  const name = tidyCategory(category ?? "");
  return caseless(findCategory(name)?.name ?? name);
}

export interface CategoryChip {
  key: string;
  name: string;
  count: number;
  color: string;
}

// The gallery's category filter: one chip per category, named by its known or most used spelling.
export function categoryChips(categories: (string | null | undefined)[]): CategoryChip[] {
  const groups = new Map<string, { count: number; spellings: Map<string, number> }>();
  for (const raw of categories) {
    const spelling = tidyCategory(raw ?? "");
    if (!spelling) continue;
    const key = categoryKey(spelling);
    const group = groups.get(key) ?? { count: 0, spellings: new Map<string, number>() };
    group.count += 1;
    group.spellings.set(spelling, (group.spellings.get(spelling) ?? 0) + 1);
    groups.set(key, group);
  }
  return [...groups.entries()]
    .map(([key, group]) => {
      let name = "";
      let most = 0;
      // A tie goes to the spelling seen first.
      for (const [spelling, count] of group.spellings) {
        if (count > most) [name, most] = [spelling, count];
      }
      name = findCategory(name)?.name ?? name;
      return { key, name, count: group.count, color: categoryColor(name) };
    })
    .sort((a, b) => b.count - a.count);
}
