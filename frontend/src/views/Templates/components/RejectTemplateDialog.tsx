import { useEffect, useState } from "react";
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
import { Label } from "@/components/label";
import { Textarea } from "@/components/ui/textarea";
import { extractErrorMessage } from "@/helpers/apiError";
import { TemplateListItem } from "@/interfaces/template.interface";
import { rejectTemplate } from "@/services/templates";

interface RejectTemplateDialogProps {
  // Open while set.
  template: Pick<TemplateListItem, "id" | "title"> | null;
  onClose: () => void;
  onRejected: () => void;
}

export function RejectTemplateDialog({ template, onClose, onRejected }: RejectTemplateDialogProps) {
  const [reason, setReason] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const templateId = template?.id;

  useEffect(() => {
    setReason("");
    setRejecting(false);
  }, [templateId]);

  const reject = async () => {
    if (!templateId || rejecting) return;
    setRejecting(true);
    try {
      await rejectTemplate(templateId, reason.trim() || undefined);
      toast.success("Template rejected");
      onRejected();
    } catch (err) {
      toast.error(extractErrorMessage(err, "Failed to reject"));
    } finally {
      setRejecting(false);
    }
  };

  return (
    <Dialog
      open={!!template}
      onOpenChange={(open) => {
        if (!open && !rejecting) onClose();
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Reject template</DialogTitle>
          <DialogDescription>
            Optionally tell the author why “{template?.title}” wasn&apos;t approved.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-1">
          <Label htmlFor="reject-reason">Reason (optional)</Label>
          <Textarea
            id="reject-reason"
            size="description"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="e.g. Duplicates an existing template."
            maxLength={500}
          />
        </div>
        <DialogFooter className="mt-6">
          <Button variant="outline" onClick={onClose} disabled={rejecting}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={reject} loading={rejecting}>
            Reject
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
