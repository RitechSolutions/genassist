import { categoryColor, iconFor } from "../templateMeta";

// A category with the icon and color its templates get.
export function CategoryLabel({ name }: { name: string }) {
  const Icon = iconFor(null, name);
  return (
    <span className="flex min-w-0 items-center gap-2">
      <Icon className="h-4 w-4 flex-none" style={{ color: categoryColor(name) }} aria-hidden="true" />
      <span className="truncate">{name}</span>
    </span>
  );
}
