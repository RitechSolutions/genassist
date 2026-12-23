import type { TemplateListItem } from "@/interfaces/template.interface";
import { caseless, tidyCategory } from "@/views/TestSuites/helpers/categories";
import { categoryKey } from "./templateMeta";

// Checked on the server as well.
export const TAG_LIMIT = 5;
export const TAG_MAX_LENGTH = 24;
export const CATEGORY_MAX_LENGTH = 60;

// The tags with the typed ones added: split on commas, tidied, cut to length, repeats in any case and extras left out.
export function addTags(tags: string[], typed: string): string[] {
  const next = [...tags];
  const seen = new Set(tags.map(caseless));
  for (const part of typed.split(",")) {
    // Cut by whole characters, as the server counts them, so an emoji is never split in half.
    const tag = tidyCategory(Array.from(tidyCategory(part)).slice(0, TAG_MAX_LENGTH).join(""));
    if (!tag || seen.has(caseless(tag)) || next.length >= TAG_LIMIT) continue;
    seen.add(caseless(tag));
    next.push(tag);
  }
  return next;
}

// Whether a template matches the search: its title, description, category or a tag, whatever the case.
export function matchesSearch(
  template: Pick<TemplateListItem, "title" | "description" | "category" | "tags">,
  query: string
): boolean {
  const wanted = caseless(tidyCategory(query));
  if (!wanted) return true;
  const texts = [template.title, template.description, template.category, ...(template.tags ?? [])];
  return texts.some((text) => caseless(tidyCategory(text ?? "")).includes(wanted));
}

export interface ListingForm {
  title: string;
  description: string;
  category: string;
  // null: the template shows its category's icon.
  icon: string | null;
  tags: string[];
}

// Picking another category brings back its own icon; picking the same one keeps the picked icon.
export function iconAfterCategoryPick(icon: string | null, from: string, to: string): string | null {
  return categoryKey(from) === categoryKey(to) ? icon : null;
}

// What saving sends: text tidied, blanks left out, the icon only once one is picked.
export function listingPayload(form: ListingForm) {
  return {
    title: form.title.trim(),
    description: form.description.trim() || undefined,
    category: tidyCategory(form.category) || undefined,
    icon: form.icon ?? undefined,
    tags: form.tags,
  };
}
