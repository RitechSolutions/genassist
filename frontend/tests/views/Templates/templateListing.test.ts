import { describe, it, expect } from "vitest";
import {
  addTags,
  iconAfterCategoryPick,
  listingPayload,
  matchesSearch,
  TAG_LIMIT,
  TAG_MAX_LENGTH,
} from "@/views/Templates/templateListing";

describe("addTags", () => {
  it("adds a typed tag with its spaces tidied", () => {
    expect(addTags([], "  order   status ")).toEqual(["order status"]);
  });

  it("adds each tag of a comma-separated list", () => {
    expect(addTags(["refunds"], "returns, , exchanges")).toEqual(["refunds", "returns", "exchanges"]);
  });

  it("leaves out a tag already there in another case", () => {
    expect(addTags(["Refunds"], "refunds,REFUNDS,returns")).toEqual(["Refunds", "returns"]);
  });

  it("stops at the limit", () => {
    expect(TAG_LIMIT).toBe(5);
    expect(addTags(["a", "b", "c", "d"], "e,f,g")).toEqual(["a", "b", "c", "d", "e"]);
    expect(addTags(["a", "b", "c", "d", "e"], "f")).toEqual(["a", "b", "c", "d", "e"]);
  });

  it("cuts a pasted tag to the longest length the server takes", () => {
    expect(TAG_MAX_LENGTH).toBe(24);
    const [tag] = addTags([], "x".repeat(30));
    expect(tag).toHaveLength(TAG_MAX_LENGTH);
  });

  it("doesn't end a cut tag in a space", () => {
    expect(addTags([], `${"x".repeat(23)} yz`)).toEqual(["x".repeat(23)]);
  });

  it("never cuts an emoji in half", () => {
    // An emoji is one character to the server but two to a plain JS slice.
    expect(addTags([], `${"x".repeat(23)}😀, b`)).toEqual([`${"x".repeat(23)}😀`, "b"]);
    expect(addTags([], `${"x".repeat(24)}😀`)).toEqual(["x".repeat(24)]);
  });

  it("adds nothing for blank text", () => {
    expect(addTags(["refunds"], " ,  , ")).toEqual(["refunds"]);
  });
});

describe("matchesSearch", () => {
  const template = {
    title: "Support desk",
    description: "Answers order questions",
    category: "Customer Support",
    tags: ["Refunds", "order status"],
  };

  it("finds a template by a tag, whatever the case", () => {
    expect(matchesSearch(template, "refunds")).toBe(true);
    expect(matchesSearch(template, "  ORDER   status ")).toBe(true);
    expect(matchesSearch(template, "fund")).toBe(true);
  });

  it("still finds it by its title, description and category", () => {
    expect(matchesSearch(template, "DESK")).toBe(true);
    expect(matchesSearch(template, "questions")).toBe(true);
    expect(matchesSearch(template, "customer")).toBe(true);
  });

  it("leaves out a template where nothing matches", () => {
    expect(matchesSearch(template, "invoices")).toBe(false);
  });

  it("matches everything for a blank search", () => {
    expect(matchesSearch(template, "   ")).toBe(true);
  });

  it("handles a template without a description, category or tags", () => {
    const bare = { title: "Bare", description: null, category: null, tags: [] };
    expect(matchesSearch(bare, "bare")).toBe(true);
    expect(matchesSearch(bare, "refunds")).toBe(false);
  });

  it("matches a Turkish capital I as the database does", () => {
    expect(matchesSearch({ ...template, tags: ["İADE"] }, "iade")).toBe(true);
  });
});

describe("listingPayload", () => {
  const form = { title: " Support desk ", description: "  ", category: "  Billing   ops ", icon: null, tags: [] };

  it("trims the text and leaves blanks out", () => {
    expect(listingPayload(form)).toEqual({
      title: "Support desk",
      description: undefined,
      category: "Billing ops",
      icon: undefined,
      tags: [],
    });
  });

  it("sends no icon until one is picked, so the category's icon shows", () => {
    expect(listingPayload(form).icon).toBeUndefined();
    expect(listingPayload({ ...form, icon: "Mail" }).icon).toBe("Mail");
  });

  it("sends the tags", () => {
    expect(listingPayload({ ...form, tags: ["Refunds", "returns"] }).tags).toEqual(["Refunds", "returns"]);
  });

  it("sends no category for a blank one", () => {
    expect(listingPayload({ ...form, category: "   " }).category).toBeUndefined();
  });
});

describe("iconAfterCategoryPick", () => {
  it("drops a picked icon when another category is picked, so that category's icon shows", () => {
    expect(iconAfterCategoryPick("Mail", "Sales", "Knowledge")).toBeNull();
    expect(iconAfterCategoryPick("Mail", "", "Billing ops")).toBeNull();
    expect(iconAfterCategoryPick("Mail", "Billing ops", "Field service")).toBeNull();
  });

  it("drops a picked icon when the category is cleared", () => {
    expect(iconAfterCategoryPick("Mail", "Sales", "")).toBeNull();
  });

  it("keeps a picked icon when the same category is picked again, whatever its spelling", () => {
    expect(iconAfterCategoryPick("Mail", "Sales", "Sales")).toBe("Mail");
    expect(iconAfterCategoryPick("Mail", "sales", "  SALES ")).toBe("Mail");
    expect(iconAfterCategoryPick("Mail", "Support", "Customer Support")).toBe("Mail");
  });

  it("leaves an icon nobody picked following the category", () => {
    expect(iconAfterCategoryPick(null, "Sales", "Sales")).toBeNull();
    expect(iconAfterCategoryPick(null, "Sales", "HR")).toBeNull();
  });
});
