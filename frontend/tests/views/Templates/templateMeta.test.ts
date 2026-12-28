import { describe, it, expect } from "vitest";
import { BookOpen, Headphones, FileText, Mail, Sparkles, TrendingUp, Users, Zap } from "lucide-react";
import {
  CATEGORIES,
  categoryChips,
  categoryChoices,
  categoryColor,
  categoryKey,
  defaultIconName,
  ICON_CHOICES,
  iconFor,
} from "@/views/Templates/templateMeta";

const PRIMARY = "hsl(var(--primary))";

describe("categoryColor", () => {
  it("returns the brand primary for nullish/empty and support categories", () => {
    expect(categoryColor(undefined)).toBe(PRIMARY);
    expect(categoryColor(null)).toBe(PRIMARY);
    expect(categoryColor("")).toBe(PRIMARY);
    expect(categoryColor("customer support")).toBe(PRIMARY);
    expect(categoryColor("Support")).toBe(PRIMARY);
  });

  it("looks up known categories case- and whitespace-insensitively", () => {
    expect(categoryColor("  Knowledge  ")).toBe("#6366F1");
    expect(categoryColor("HR")).toBe("#8B5CF6");
    expect(categoryColor("human resources")).toBe("#8B5CF6");
    expect(categoryColor("productivity")).toBe("#F59E0B");
    expect(categoryColor("messaging")).toBe("#10B981");
    expect(categoryColor("sales")).toBe("#F43F5E");
  });

  it("falls back to the primary token for unknown categories", () => {
    expect(categoryColor("does-not-exist")).toBe(PRIMARY);
  });

  it("gives each category with its own look a different color", () => {
    const colors = CATEGORIES.map((category) => category.color);
    expect(new Set(colors).size).toBe(colors.length);
  });
});

describe("iconFor", () => {
  it("returns the mapped icon component by name", () => {
    expect(iconFor("Headphones")).toBe(Headphones);
    expect(iconFor("Mail")).toBe(Mail);
    expect(iconFor("FileText")).toBe(FileText);
  });

  it("maps the FileUser alias to FileText", () => {
    expect(iconFor("FileUser")).toBe(FileText);
  });

  it("falls back to Sparkles for unknown / nullish names", () => {
    expect(iconFor(undefined)).toBe(Sparkles);
    expect(iconFor(null)).toBe(Sparkles);
    expect(iconFor("")).toBe(Sparkles);
    expect(iconFor("Nonexistent")).toBe(Sparkles);
  });

  it("uses the category's icon when the template has none", () => {
    expect(iconFor(null, "Knowledge")).toBe(BookOpen);
    expect(iconFor(undefined, " support ")).toBe(Headphones);
    expect(iconFor(null, "Onboarding")).toBe(Sparkles);
  });

  it("keeps a template's own icon over its category's", () => {
    expect(iconFor("Mail", "Knowledge")).toBe(Mail);
  });

  it("treats a name that is only a built-in object key as unknown", () => {
    expect(iconFor("constructor", "Sales")).toBe(TrendingUp);
    expect(iconFor("__proto__")).toBe(Sparkles);
    expect(iconFor("valueOf", "HR")).toBe(Users);
  });
});

describe("ICON_CHOICES", () => {
  it("offers each category's own icon, so a template can pick any icon a card draws", () => {
    const offered = ICON_CHOICES.map((choice) => choice.icon);
    for (const category of CATEGORIES) expect(offered).toContain(category.icon);
    expect(offered).toContain(Sparkles);
  });

  it("offers every icon once, under a name the card draws it by", () => {
    const names = ICON_CHOICES.map((choice) => choice.name);
    expect(new Set(names).size).toBe(names.length);
    expect(new Set(ICON_CHOICES.map((choice) => choice.icon)).size).toBe(names.length);
    for (const choice of ICON_CHOICES) expect(iconFor(choice.name)).toBe(choice.icon);
  });

  it("draws the icons that had no name before", () => {
    expect(iconFor("Users")).toBe(Users);
    expect(iconFor("Zap", "Knowledge")).toBe(Zap);
    expect(iconFor("TrendingUp")).toBe(TrendingUp);
  });
});

describe("defaultIconName", () => {
  it("names the category's icon, which the picker shows until one is picked", () => {
    expect(defaultIconName("Customer Support")).toBe("Headphones");
    expect(defaultIconName(" hr ")).toBe("Users");
    expect(defaultIconName("Sales")).toBe("TrendingUp");
  });

  it("names the default icon without a known category", () => {
    expect(defaultIconName("")).toBe("Sparkles");
    expect(defaultIconName(null)).toBe("Sparkles");
    expect(defaultIconName("Onboarding")).toBe("Sparkles");
  });

  it("names an icon the card draws for that category", () => {
    for (const category of CATEGORIES) {
      expect(iconFor(defaultIconName(category.name))).toBe(iconFor(null, category.name));
    }
  });
});

describe("categoryKey", () => {
  it("is the same whatever the case or spacing", () => {
    expect(categoryKey("Billing  Ops ")).toBe(categoryKey("billing ops"));
    expect(categoryKey("BILLING OPS")).toBe("billing ops");
  });

  it("puts a known category's other names under its key", () => {
    expect(categoryKey("Support")).toBe(categoryKey("Customer Support"));
    expect(categoryKey("human resources")).toBe(categoryKey("HR"));
  });

  it("matches a Turkish capital I as the database does", () => {
    expect(categoryKey("PRODUCTİVİTY")).toBe(categoryKey("Productivity"));
  });
});

describe("categoryChips", () => {
  it("makes one chip for a category saved in several cases", () => {
    expect(categoryChips(["Customer Support", "customer support", "Support", "Billing", "billing", null, ""])).toEqual([
      { key: "customer support", name: "Customer Support", count: 3, color: categoryColor("Customer Support") },
      { key: "billing", name: "Billing", count: 2, color: categoryColor("Billing") },
    ]);
  });

  it("names a chip by its most used spelling, the first one on a tie", () => {
    expect(categoryChips(["billing ops", "Billing Ops", "Billing Ops"])[0].name).toBe("Billing Ops");
    expect(categoryChips(["billing ops", "Billing Ops"])[0].name).toBe("billing ops");
  });

  it("puts the most used category first and keeps the order of a tie", () => {
    const chips = categoryChips(["Sales", "Onboarding", "Billing", "Billing"]);
    expect(chips.map((chip) => chip.name)).toEqual(["Billing", "Sales", "Onboarding"]);
  });

  it("gives each template's category the key of its chip", () => {
    const saved = ["Field service", "FIELD  SERVICE", "Support"];
    const keys = new Set(categoryChips(saved).map((chip) => chip.key));
    for (const category of saved) expect(keys.has(categoryKey(category))).toBe(true);
  });
});

describe("categoryChoices", () => {
  const known = CATEGORIES.map((category) => category.name);

  it("offers the categories with their own look first", () => {
    expect(categoryChoices([])).toEqual(known);
  });

  it("adds the other categories templates use, once each", () => {
    expect(categoryChoices(["Onboarding", " onboarding ", "Billing", null, "", "  "])).toEqual([
      ...known,
      "Billing",
      "Onboarding",
    ]);
  });

  it("doesn't repeat a category under another name or case", () => {
    expect(categoryChoices(["knowledge", "Support", "Human Resources"])).toEqual(known);
  });
});
