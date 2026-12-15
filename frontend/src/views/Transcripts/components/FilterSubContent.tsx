import type { ComponentPropsWithoutRef } from "react";
import { DropdownMenuSubContent } from "@/components/dropdown-menu";
import { useIsMobile } from "@/hooks/useMobile";

// Below 768 px each submenu overlaps its parent so three levels stay on screen
export function FilterSubContent(
  props: ComponentPropsWithoutRef<typeof DropdownMenuSubContent>,
) {
  const narrow = useIsMobile();
  return (
    <DropdownMenuSubContent
      sideOffset={narrow ? -128 : 0}
      collisionPadding={8}
      {...props}
    />
  );
}
