import React, { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Badge } from "@/components/badge";
import { Button } from "@/components/button";
import { Checkbox } from "@/components/checkbox";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/dialog";
import { Skeleton } from "@/components/skeleton";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/helpers/utils";
import { getMLModelVersions, MLModelVersion } from "@/services/mlModels";
import { compareVersions, mainScore, versionSections } from "../helpers/recipe";

const SOURCE_LABEL: Record<MLModelVersion["source"], string> = {
  training: "Trained",
  upload: "Uploaded file",
  edit: "Edited",
  migration: "Existing model",
};

/**
 * A model's versions, each with its scores and the recipe it was trained with
 * (GEN-87); any two can be compared side by side. Shown on the model page
 * behind workflow.mlRedesign.
 */
export const ModelVersions: React.FC<{ modelId: string; refreshKey?: string }> = ({
  modelId,
  refreshKey,
}) => {
  const [open, setOpen] = useState<MLModelVersion | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [comparing, setComparing] = useState(false);
  const versionsQuery = useQuery({
    queryKey: ["ml-model-versions", modelId],
    queryFn: () => getMLModelVersions(modelId),
  });
  const { refetch } = versionsQuery;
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
      <div className="mb-2 flex items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">Tick two versions to compare their scores and recipes.</p>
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
                {version.stage === "retired" && <Badge variant="secondary">Retired</Badge>}
                {score && <span className="font-medium">{score}</span>}
                <span className="text-muted-foreground">
                  {SOURCE_LABEL[version.source] ?? version.source} · {formatDateTime(version.created_at)}
                  {typeof rows?.training === "number" ? ` · ${rows.training} training rows` : ""}
                </span>
              </div>
              {recipe || score ? (
                <Button type="button" variant="outline" size="sm" onClick={() => setOpen(version)}>
                  {recipe ? "Recipe" : "Scores"}
                </Button>
              ) : (
                <span
                  className="text-xs text-muted-foreground"
                  title="Only versions made by Train Model since recipes were recorded have one."
                >
                  No recipe
                </span>
              )}
            </div>
          );
        })}
      </div>

      <Dialog open={open !== null} onOpenChange={(isOpen) => !isOpen && setOpen(null)}>
        <DialogContent className="max-h-[85vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              {open?.recipe ? "Recipe" : "Scores"} of v{open?.version_number}
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-4" data-testid="model-version-recipe">
            {versionSections(open?.training_metrics, open?.recipe).map((section) => (
              <div key={section.title}>
                <h3 className="mb-1 text-sm font-semibold">{section.title}</h3>
                <dl className="grid grid-cols-[minmax(0,10rem)_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
                  {section.rows.map((row) => (
                    <React.Fragment key={row.label}>
                      <dt className="text-muted-foreground">{row.label}</dt>
                      <dd className="break-words font-mono text-xs leading-5">{row.value}</dd>
                    </React.Fragment>
                  ))}
                </dl>
              </div>
            ))}
          </div>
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
              {compareVersions(
                { metrics: compared[0].training_metrics, recipe: compared[0].recipe },
                { metrics: compared[1].training_metrics, recipe: compared[1].recipe }
              ).map((section) => (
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
