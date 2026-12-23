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
import { TagsFieldInput } from "@/components/TagsFieldInput";
import { createTemplateFromAgent, getTemplates } from "@/services/templates";
import { extractErrorMessage } from "@/helpers/apiError";
import { CategoryLabel } from "@/views/Templates/components/CategoryLabel";
import { IconPicker } from "@/views/Templates/components/IconPicker";
import { categoryChoices, categoryColor, defaultIconName } from "@/views/Templates/templateMeta";
import {
  addTags,
  CATEGORY_MAX_LENGTH,
  iconAfterCategoryPick,
  listingPayload,
  TAG_LIMIT,
  TAG_MAX_LENGTH,
} from "@/views/Templates/templateListing";
import { CategoryPicker } from "@/views/TestSuites/components/CategoryPicker";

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
  // null shows the category's icon, and picking another category goes back to it.
  const [icon, setIcon] = useState<string | null>(null);
  const [tags, setTags] = useState<string[]>([]);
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
      setIcon(null);
      setTags([]);
    }
  }, [agent]);

  const pickCategory = (next: string) => {
    setIcon((picked) => iconAfterCategoryPick(picked, category, next));
    setCategory(next);
  };

  const handleSave = async () => {
    if (!agent || !title.trim()) return;
    setSaving(true);
    try {
      await createTemplateFromAgent({
        agent_id: agent.id,
        ...listingPayload({ title, description, category, icon, tags }),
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
              onChange={pickCategory}
              categories={categories}
              maxLength={CATEGORY_MAX_LENGTH}
              renderCategory={showCategory}
            />
          </div>
          <div className="space-y-1">
            <Label id="tmpl-icon">Icon</Label>
            <IconPicker
              labelledBy="tmpl-icon"
              value={icon ?? defaultIconName(category)}
              color={categoryColor(category)}
              onChange={setIcon}
            />
          </div>
          <div className="space-y-1">
            <div className="flex items-center justify-between">
              <Label htmlFor="tmpl-tags">Tags</Label>
              <span className="text-xs tabular-nums text-muted-foreground">
                {tags.length}/{TAG_LIMIT}
              </span>
            </div>
            <TagsFieldInput
              id="tmpl-tags"
              value={tags}
              onChange={setTags}
              addTags={addTags}
              maxTags={TAG_LIMIT}
              maxLength={TAG_MAX_LENGTH}
              placeholder="Type a tag and press Enter"
            />
            <p className="text-xs text-muted-foreground">
              Comma-separated. Up to {TAG_LIMIT} tags, {TAG_MAX_LENGTH} characters each.
              Duplicates are discarded.
            </p>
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
