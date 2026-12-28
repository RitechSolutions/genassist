import { cn } from "@/helpers/utils";

interface TemplateTagsProps {
  tags: string[];
  className?: string;
}

export function TemplateTags({ tags, className }: TemplateTagsProps) {
  if (!tags.length) return null;
  return (
    <ul aria-label="Tags" className={cn("flex flex-wrap gap-1.5", className)}>
      {tags.map((tag, index) => (
        // Bordered, so it shows on the white card and on the grey page alike.
        <li
          key={`${tag}-${index}`}
          className="max-w-full truncate rounded-full border bg-card px-2 py-0.5 text-[11px] font-medium text-muted-foreground"
        >
          {tag}
        </li>
      ))}
    </ul>
  );
}
