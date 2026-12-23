import * as ToggleGroupPrimitive from "@radix-ui/react-toggle-group";
import { cn } from "@/helpers/utils";
import { ICON_CHOICES } from "../templateMeta";

interface IconPickerProps {
  // The id of the label that names the picker.
  labelledBy: string;
  // The icon shown as picked: the template's own, else its category's.
  value: string;
  // The category's color, as the card draws the icon.
  color: string;
  onChange: (name: string) => void;
}

export function IconPicker({ labelledBy, value, color, onChange }: IconPickerProps) {
  return (
    <ToggleGroupPrimitive.Root
      type="single"
      value={value}
      // Clicking the picked icon again keeps it picked.
      onValueChange={(name) => name && onChange(name)}
      aria-labelledby={labelledBy}
      className="flex flex-wrap gap-1.5"
    >
      {ICON_CHOICES.map(({ name, label, icon: Icon }) => (
        <ToggleGroupPrimitive.Item
          key={name}
          value={name}
          aria-label={label}
          title={label}
          className={cn(
            "grid h-9 w-9 place-items-center rounded-lg border bg-background text-muted-foreground transition-colors",
            "hover:border-foreground/30 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          )}
          style={
            name === value
              ? {
                  color,
                  borderColor: color,
                  background: `color-mix(in srgb, ${color} 12%, hsl(var(--background)))`,
                }
              : undefined
          }
        >
          <Icon className="h-4 w-4" aria-hidden="true" />
        </ToggleGroupPrimitive.Item>
      ))}
    </ToggleGroupPrimitive.Root>
  );
}
