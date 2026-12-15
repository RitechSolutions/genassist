import { FormEvent, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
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
import { Label } from "@/components/label";
import { extractErrorMessage } from "@/helpers/apiError";
import { TemplateListItem } from "@/interfaces/template.interface";
import { installTemplate } from "@/services/templates";
import {
  AGENT_NAME_MAX,
  agentNameError,
  defaultAgentName,
  installedMessage,
  setupPath,
} from "../templateDetail";

interface UseTemplateDialogProps {
  // Open while set.
  template: Pick<TemplateListItem, "id" | "title"> | null;
  onClose: () => void;
}

export function UseTemplateDialog({ template, onClose }: UseTemplateDialogProps) {
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [edited, setEdited] = useState(false);
  const [installing, setInstalling] = useState(false);

  const templateId = template?.id;
  const templateTitle = template?.title ?? "";

  useEffect(() => {
    if (!templateId) return;
    setName(defaultAgentName(templateTitle));
    setEdited(false);
    setInstalling(false);
  }, [templateId, templateTitle]);

  const error = agentNameError(name);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setEdited(true);
    if (!templateId || error || installing) return;
    const agentName = name.trim();
    setInstalling(true);
    try {
      const result = await installTemplate(templateId, agentName);
      toast.success(installedMessage(agentName));
      navigate(setupPath(result.agent_id));
    } catch (err) {
      toast.error(extractErrorMessage(err, "Failed to create from template"));
      setInstalling(false);
    }
  };

  return (
    <Dialog
      open={!!template}
      onOpenChange={(next) => {
        if (!next && !installing) onClose();
      }}
    >
      <DialogContent>
        <form onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>Use this template</DialogTitle>
            <DialogDescription>
              This creates an inactive agent with its own copy of the workflow, then opens it so
              you can set up what it needs.
            </DialogDescription>
          </DialogHeader>

          <div className="mt-4 space-y-1">
            <Label htmlFor="template-agent-name">Agent name</Label>
            <Input
              id="template-agent-name"
              value={name}
              onChange={(event) => {
                setName(event.target.value);
                setEdited(true);
              }}
              maxLength={AGENT_NAME_MAX}
              autoFocus
              aria-invalid={edited && !!error}
              aria-describedby={edited && error ? "template-agent-name-error" : undefined}
            />
            {edited && error ? (
              <p id="template-agent-name-error" className="text-xs text-destructive">
                {error}
              </p>
            ) : null}
          </div>

          <DialogFooter className="mt-6">
            <Button type="button" variant="outline" onClick={onClose} disabled={installing}>
              Cancel
            </Button>
            <Button type="submit" loading={installing} disabled={!!error}>
              Use template
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
