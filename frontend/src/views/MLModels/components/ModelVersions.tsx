import React, { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Badge } from "@/components/badge";
import { Button } from "@/components/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/dialog";
import { Skeleton } from "@/components/skeleton";
import { formatDateTime } from "@/helpers/utils";
import { getMLModelVersions, MLModelVersion } from "@/services/mlModels";
import { recipeSections } from "../helpers/recipe";

const SOURCE_LABEL: Record<MLModelVersion["source"], string> = {
  training: "Trained",
  upload: "Uploaded file",
  edit: "Edited",
  migration: "Existing model",
};

/**
 * A model's versions, each with the recipe it was trained with (GEN-87).
 * Shown on the model page behind workflow.mlRedesign.
 */
export const ModelVersions: React.FC<{ modelId: string; refreshKey?: string }> = ({
  modelId,
  refreshKey,
}) => {
  const [open, setOpen] = useState<MLModelVersion | null>(null);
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

  return (
    <>
      <div className="divide-y rounded-md border">
        {versions.map((version) => {
          const recipe = version.recipe ?? null;
          const rows = (recipe?.data as { rows?: { training?: number } } | undefined)?.rows;
          return (
            <div key={version.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
              <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
                <span className="font-medium">v{version.version_number}</span>
                {version.stage === "active" && <Badge>Active</Badge>}
                {version.stage === "retired" && <Badge variant="secondary">Retired</Badge>}
                <span className="text-muted-foreground">
                  {SOURCE_LABEL[version.source] ?? version.source} · {formatDateTime(version.created_at)}
                  {typeof rows?.training === "number" ? ` · ${rows.training} training rows` : ""}
                </span>
              </div>
              {recipe ? (
                <Button type="button" variant="outline" size="sm" onClick={() => setOpen(version)}>
                  Recipe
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
            <DialogTitle>Recipe of v{open?.version_number}</DialogTitle>
          </DialogHeader>
          <div className="space-y-4" data-testid="model-version-recipe">
            {recipeSections(open?.recipe).map((section) => (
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
    </>
  );
};
