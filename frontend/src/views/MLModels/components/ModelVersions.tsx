import React, { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "react-hot-toast";
import { Badge } from "@/components/badge";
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
import { Label } from "@/components/label";
import { Skeleton } from "@/components/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { extractErrorMessage } from "@/helpers/apiError";
import { formatDateTime } from "@/helpers/utils";
import { changeActiveMLModelVersion, MLModelVersion } from "@/services/mlModels";
import { modelVersionsQuery } from "../helpers/modelVersionsQuery";
import { baselineComparison, mainScore } from "../helpers/recipe";
import { compareVersionDetails, versionDetailSections } from "../helpers/versionDetails";
import { isForbidden, PROMOTE_REFUSED_MESSAGE, PromoteAccess } from "../helpers/pipelineRuns";
import {
  isInputsDiffer,
  VersionAction,
  versionAction,
  versionActionDone,
  versionActionLabel,
} from "../helpers/versionActions";
import { versionCreatorLabel } from "../helpers/createdBy";
import { usedByQuery, versionUsedBy } from "../helpers/usedBy";
import { ActiveChangeWarning, UsedByList } from "./UsedBy";

const SOURCE_LABEL: Record<MLModelVersion["source"], string> = {
  training: "Trained",
  upload: "Uploaded file",
  edit: "Edited",
  migration: "Existing model",
};

/** A Promote or Roll back waiting in its dialog; ``differences`` once the server asked to confirm. */
interface PendingChange {
  version: MLModelVersion;
  action: VersionAction;
  differences?: string;
}

/**
 * A model's versions, each with its file and inputs, its scores and
 * the recipe it was trained with; any two can be compared side by side. A candidate can be promoted
 * and a retired version rolled back to, with an optional reason (GEN-85).
 * Shown on the model page behind workflow.mlRedesign.
 */
export const ModelVersions: React.FC<{
  modelId: string;
  refreshKey?: string;
  // Whether this user may change the Active version (GEN-91); the server checks too.
  promoteAccess?: PromoteAccess;
  // After the Active version changed, so the page can reload the model.
  onActiveChanged?: () => void | Promise<unknown>;
}> = ({ modelId, refreshKey, promoteAccess, onActiveChanged }) => {
  const [open, setOpen] = useState<MLModelVersion | null>(null);
  const [pending, setPending] = useState<PendingChange | null>(null);
  const [reason, setReason] = useState("");
  const [changing, setChanging] = useState(false);
  const [picked, setPicked] = useState<string[]>([]);
  const [comparing, setComparing] = useState(false);
  const versionsQuery = useQuery(modelVersionsQuery(modelId));
  const { refetch } = versionsQuery;
  const usedByResult = useQuery({ ...usedByQuery(modelId), enabled: open !== null || pending !== null });
  const lastRefreshKey = useRef(refreshKey);
  useEffect(() => {
    if (lastRefreshKey.current === refreshKey) return;
    lastRefreshKey.current = refreshKey;
    void refetch();
  }, [refreshKey, refetch]);

  if (versionsQuery.isPending) return <Skeleton className="h-16 w-full" />;
  if (versionsQuery.isError) {
    return <p className="text-sm text-destructive">Couldn't load this model's versions.</p>;
  }
  const versions = versionsQuery.data ?? [];
  if (versions.length === 0) {
    return <p className="text-sm text-muted-foreground">This model has no versions yet.</p>;
  }

  const startChange = (version: MLModelVersion, action: VersionAction) => {
    setReason("");
    setPending({ version, action });
  };

  const submitChange = async () => {
    if (!pending) return;
    const { version, action } = pending;
    // A second press after the server listed the differences confirms them.
    const confirm = pending.differences !== undefined;
    setChanging(true);
    try {
      await changeActiveMLModelVersion(modelId, version.id, action, { reason, confirm });
      toast.success(versionActionDone(action, version.version_number));
      setPending(null);
      await Promise.all([refetch(), onActiveChanged?.()]);
    } catch (error) {
      if (!confirm && isInputsDiffer(error)) {
        setPending({
          version,
          action,
          differences: extractErrorMessage(error, "This version's inputs differ from the Active version's."),
        });
        return;
      }
      toast.error(
        isForbidden(error)
          ? PROMOTE_REFUSED_MESSAGE
          : extractErrorMessage(error, `Couldn't make v${version.version_number} Active.`)
      );
    } finally {
      setChanging(false);
    }
  };

  const togglePicked = (id: string) =>
    setPicked((prev) =>
      prev.includes(id) ? prev.filter((p) => p !== id) : [...prev, id].slice(-2)
    );
  // Older version on the left.
  const compared = versions
    .filter((v) => picked.includes(v.id))
    .sort((a, b) => a.version_number - b.version_number);

  return (
    <>
      {!versions.some((v) => v.stage === "active") && (
        <p className="mb-3 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm dark:bg-amber-500/10">
          No version is Active, so workflows can't use this model yet. Promote a version to put it live.
        </p>
      )}
      <div className="mb-2 flex items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">Tick two versions to compare their files, inputs, scores and recipes.</p>
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={compared.length !== 2}
          onClick={() => setComparing(true)}
        >
          Compare
        </Button>
      </div>
      <div className="divide-y rounded-md border">
        {versions.map((version) => {
          const recipe = version.recipe ?? null;
          const rows = (recipe?.data as { rows?: { training?: number } } | undefined)?.rows;
          const score = mainScore(version.training_metrics);
          const vsBaseline = baselineComparison(version.training_metrics);
          const action = versionAction(version);
          return (
            <div key={version.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
              <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
                <Checkbox
                  checked={picked.includes(version.id)}
                  onCheckedChange={() => togglePicked(version.id)}
                  aria-label={`Compare v${version.version_number}`}
                />
                <span className="font-medium">v{version.version_number}</span>
                {version.stage === "active" && <Badge>Active</Badge>}
                {version.stage === "candidate" && (
                  <Badge variant="outline" title="Not used by workflows until it is promoted">
                    Candidate
                  </Badge>
                )}
                {version.stage === "retired" && <Badge variant="secondary">Retired</Badge>}
                {score ? (
                  <span className="font-medium" title={version.score_note ?? undefined}>
                    {score}
                  </span>
                ) : (
                  <span className="text-muted-foreground" title={version.score_note ?? undefined}>
                    Not scored
                  </span>
                )}
                {vsBaseline && (
                  <span
                    className="text-muted-foreground"
                    title={`${vsBaseline.text} (${vsBaseline.baselineLabel}, same validation rows)`}
                    data-testid="version-vs-baseline"
                  >
                    {vsBaseline.grade}
                  </span>
                )}
                <span className="text-muted-foreground">
                  {SOURCE_LABEL[version.source] ?? version.source} · {formatDateTime(version.created_at)} · by{" "}
                  {versionCreatorLabel(version)}
                  {typeof rows?.training === "number" ? ` · ${rows.training} training rows` : ""}
                  {version.based_on_version_number
                    ? ` · settings edited on v${version.based_on_version_number}`
                    : ""}
                  {version.stage === "active" && version.promoted_at
                    ? ` · Active since ${formatDateTime(version.promoted_at)}`
                    : ""}
                </span>
              </div>
              <div className="flex items-center gap-2">
                {action && (
                  <Button
                    type="button"
                    size="sm"
                    variant={action === "promote" ? "default" : "outline"}
                    disabled={promoteAccess?.allowed === false}
                    title={promoteAccess?.allowed === false ? promoteAccess.reason : undefined}
                    onClick={() => startChange(version, action)}
                  >
                    {versionActionLabel(action)}
                  </Button>
                )}
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  aria-label={`Details of v${version.version_number}`}
                  onClick={() => setOpen(version)}
                >
                  Details
                </Button>
              </div>
            </div>
          );
        })}
      </div>

      <Dialog open={open !== null} onOpenChange={(isOpen) => !isOpen && setOpen(null)}>
        <DialogContent className="max-h-[85vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Details of v{open?.version_number}</DialogTitle>
          </DialogHeader>
          <div className="space-y-4" data-testid="model-version-details">
            {(open ? versionDetailSections(open) : []).map((section) => (
              <div key={section.title}>
                <h3 className="mb-1 text-sm font-semibold">{section.title}</h3>
                <dl className="grid grid-cols-[minmax(0,10rem)_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
                  {section.rows.map((row) => (
                    <React.Fragment key={row.label}>
                      <dt className="text-muted-foreground">{row.label}</dt>
                      <dd className="break-words font-mono text-xs leading-5" title={row.title}>
                        {row.value}
                      </dd>
                    </React.Fragment>
                  ))}
                </dl>
              </div>
            ))}
            {open && (
              <div>
                <h3 className="mb-1 text-sm font-semibold">Used by</h3>
                {usedByResult.data ? (
                  <UsedByList
                    usedBy={versionUsedBy(usedByResult.data, open)}
                    versions={versions}
                    empty="No workflow uses this version."
                  />
                ) : usedByResult.isError ? (
                  <p className="text-sm text-destructive">Couldn't load where this version is used.</p>
                ) : (
                  <Skeleton className="h-10 w-full" />
                )}
              </div>
            )}
            {open && !open.recipe && (
              <p className="text-xs text-muted-foreground">
                No recipe. Only versions made by Train Model since recipes were recorded have one.
              </p>
            )}
          </div>
        </DialogContent>
      </Dialog>

      <Dialog
        open={pending !== null}
        onOpenChange={(isOpen) => {
          if (!isOpen && !changing) setPending(null);
        }}
      >
        <DialogContent className="max-h-[85vh] max-w-lg overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              {pending?.action === "roll_back" ? "Roll back to" : "Promote"} v{pending?.version.version_number}
            </DialogTitle>
            <DialogDescription>
              {pending?.action === "roll_back"
                ? "This version becomes Active again exactly as it was. The current Active version is retired."
                : "This version becomes Active and workflows that call the model use it. The current Active version is retired."}
            </DialogDescription>
          </DialogHeader>
          <ActiveChangeWarning
            usedBy={usedByResult.data}
            failed={usedByResult.isError}
            activeVersion={versions.find((v) => v.stage === "active")}
            versions={versions}
          />
          {pending?.differences && (
            <p
              className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm dark:bg-amber-500/10"
              data-testid="model-version-inputs-differ"
            >
              {pending.differences} Workflows that call this model will need to send the new inputs.
            </p>
          )}
          <div className="space-y-1">
            <Label htmlFor="model-version-reason">Reason (optional)</Label>
            <Textarea
              id="model-version-reason"
              value={reason}
              maxLength={1000}
              onChange={(e) => setReason(e.target.value)}
              placeholder="Shown in the version history"
            />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" disabled={changing} onClick={() => setPending(null)}>
              Cancel
            </Button>
            <Button type="button" disabled={changing} onClick={() => void submitChange()}>
              {pending ? versionActionLabel(pending.action) : ""}
              {pending?.differences ? " anyway" : ""}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={comparing && compared.length === 2} onOpenChange={setComparing}>
        <DialogContent className="max-h-[85vh] max-w-4xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              v{compared[0]?.version_number} and v{compared[1]?.version_number}
            </DialogTitle>
          </DialogHeader>
          {compared.length === 2 && (
            <div className="space-y-4" data-testid="model-version-compare">
              <p className="text-xs text-muted-foreground">Rows that differ are highlighted.</p>
              {compareVersionDetails(compared[0], compared[1]).map((section) => (
                <div key={section.title}>
                  <h3 className="mb-1 text-sm font-semibold">{section.title}</h3>
                  <table className="w-full table-fixed text-sm">
                    <thead>
                      <tr className="text-left text-xs text-muted-foreground">
                        <th className="w-40 py-1 font-medium" />
                        <th className="py-1 font-medium">v{compared[0].version_number}</th>
                        <th className="py-1 font-medium">v{compared[1].version_number}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {section.rows.map((row) => (
                        <tr
                          key={row.label}
                          className={cn(row.differs && "bg-amber-50 dark:bg-amber-500/10")}
                        >
                          <td className="py-1 pr-2 align-top text-muted-foreground">{row.label}</td>
                          {row.values.map((value, i) => (
                            <td key={i} className="break-words py-1 pr-2 align-top font-mono text-xs leading-5">
                              {value}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ))}
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
};
