import React, { useState } from "react";

import { Button } from "@/components/button";
import { Checkbox } from "@/components/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/dialog";
import { Input } from "@/components/ui/input";
import type { MLModel } from "@/interfaces/ml-model.interface";
import { modelTypeLabel } from "@/views/MLModels/helpers/modelTypes";

interface Props {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  models: MLModel[];
  onCompare: (modelIds: string[]) => void;
}

/** Picks different models to compare: the only way to compare them in Evaluations (GEN-102). */
export const NewComparisonDialog: React.FC<Props> = ({ isOpen, onOpenChange, ...rest }) => (
  <Dialog open={isOpen} onOpenChange={onOpenChange}>
    <DialogContent className="max-w-lg">
      <DialogHeader>
        <DialogTitle>New comparison</DialogTitle>
        <DialogDescription>Pick two or more models to compare their live versions.</DialogDescription>
      </DialogHeader>
      {/* Mounted while open, so every comparison starts with nothing picked. */}
      <ModelPicker {...rest} />
    </DialogContent>
  </Dialog>
);

function ModelPicker({ models, onCompare }: Pick<Props, "models" | "onCompare">) {
  const [picked, setPicked] = useState<string[]>([]);
  const [search, setSearch] = useState("");
  const query = search.trim().toLowerCase();
  const shown = models.filter((m) => m.name.toLowerCase().includes(query));
  const toggle = (id: string) =>
    setPicked((prev) => (prev.includes(id) ? prev.filter((p) => p !== id) : [...prev, id]));

  return (
    <div className="space-y-4">
      <Input
        value={search}
        onChange={(e) => setSearch(e.target.value)}
        placeholder="Search models..."
        aria-label="Search models to compare"
      />
      <div className="max-h-72 divide-y overflow-y-auto rounded-md border">
        {shown.map((model) => (
          <label key={model.id} className="flex cursor-pointer items-center gap-3 px-4 py-3 text-sm hover:bg-muted">
            <Checkbox checked={picked.includes(model.id)} onCheckedChange={() => toggle(model.id)} />
            <span className="min-w-0 flex-1 truncate font-medium">{model.name}</span>
            <span className="text-xs text-muted-foreground">{modelTypeLabel(model.model_type)}</span>
          </label>
        ))}
        {shown.length === 0 && <p className="px-4 py-3 text-sm text-muted-foreground">No models match your search.</p>}
      </div>
      <DialogFooter className="items-center gap-2">
        <span className="mr-auto text-sm text-muted-foreground">{picked.length} selected</span>
        <Button disabled={picked.length < 2} onClick={() => onCompare(picked)}>
          Compare
        </Button>
      </DialogFooter>
    </div>
  );
}
