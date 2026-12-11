import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "react-hot-toast";

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/dialog";
import { Button } from "@/components/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/label";
import { createTemplateFromAgent, getTemplates } from "@/services/templates";
import { extractErrorMessage } from "@/helpers/apiError";
import { CategoryLabel } from "@/views/Templates/components/CategoryLabel";
import { categoryChoices } from "@/views/Templates/templateMeta";
import { CategoryPicker } from "@/views/TestSuites/components/CategoryPicker";

const CATEGORY_MAX_LENGTH = 60;
const showCategory = (name: string) => <CategoryLabel name={name} />;

interface SaveAsTemplateDialogProps {
  agent: { id: string; name: string } | null;
  onClose: () => void;
  onSaved?: () => void;
}

export function SaveAsTemplateDialog({
  agent,
  onClose,
  onSaved,
}: SaveAsTemplateDialogProps) {
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [category, setCategory] = useState("");
  const [saving, setSaving] = useState(false);
  const queryClient = useQueryClient();
  // Without access to the library, only the categories with their own look are offered.
  const templatesQuery = useQuery({
    queryKey: ["templates"],
    queryFn: getTemplates,
    enabled: !!agent,
    retry: false,
  });
  const categories = useMemo(
    () => categoryChoices((templatesQuery.data ?? []).map((template) => template.category)),
    [templatesQuery.data]
  );

  useEffect(() => {
    if (agent) {
      setTitle(agent.name ? `${agent.name} Template` : "");
      setDescription("");
      setCategory("");
    }
  }, [agent]);

  const handleSave = async () => {
    if (!agent || !title.trim()) return;
    setSaving(true);
    try {
      await createTemplateFromAgent({
        agent_id: agent.id,
        title: title.trim(),
        description: description.trim() || undefined,
        category: category.trim() || undefined,
      });
      toast.success("Saved as template");
      // So a category added here is offered next time.
      queryClient.invalidateQueries({ queryKey: ["templates"] });
      onSaved?.();
      onClose();
    } catch (err) {
      toast.error(extractErrorMessage(err, "Failed to save template"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      open={!!agent}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Save as template</DialogTitle>
          <DialogDescription>
            Save this agent&apos;s workflow as a reusable template. The LLM
            provider, knowledge base and secret values are left out. Whoever
            uses the template picks their own.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="tmpl-title">Title</Label>
            <Input
              id="tmpl-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. Support Assistant"
              maxLength={120}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="tmpl-desc">Description</Label>
            <Textarea
              id="tmpl-desc"
              size="body"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="What does this template do?"
              maxLength={500}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="tmpl-cat">Category</Label>
            <CategoryPicker
              id="tmpl-cat"
              value={category}
              onChange={setCategory}
              categories={categories}
              maxLength={CATEGORY_MAX_LENGTH}
              renderCategory={showCategory}
            />
          </div>
        </div>

        <DialogFooter className="mt-6">
          <Button variant="outline" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button onClick={handleSave} disabled={saving || !title.trim()}>
            {saving ? "Saving…" : "Save template"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
