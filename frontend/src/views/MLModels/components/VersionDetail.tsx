import React from "react";
import { useQuery } from "@tanstack/react-query";
import { Badge } from "@/components/badge";
import { Skeleton } from "@/components/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/tabs";
import { formatDateTime } from "@/helpers/utils";
import type { MLModelVersion } from "@/services/mlModels";
import { versionCreatorLabel } from "../helpers/createdBy";
import type { RecipeSection } from "../helpers/recipe";
import { usedByQuery, versionUsedBy } from "../helpers/usedBy";
import { SOURCE_LABEL, versionDetailTabs } from "../helpers/versionDetails";
import { UsedByList } from "./UsedBy";

export const StageBadge: React.FC<{ stage: MLModelVersion["stage"] }> = ({ stage }) => {
  if (stage === "active") return <Badge>Active</Badge>;
  if (stage === "retired") return <Badge variant="secondary">Retired</Badge>;
  return (
    <Badge variant="outline" title="Not used by workflows until it is promoted">
      Candidate
    </Badge>
  );
};

const Sections: React.FC<{ sections: RecipeSection[] }> = ({ sections }) => (
  <div className="space-y-4">
    {sections.map((section) => (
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
  </div>
);

/** One version: its stage, then its file and inputs, scores, recipe and where it is used, in tabs. */
export const VersionDetail: React.FC<{ version: MLModelVersion; versions: MLModelVersion[] }> = ({
  version,
  versions,
}) => {
  const usedByResult = useQuery(usedByQuery(version.model_id));
  const tabs = versionDetailTabs(version);
  return (
    <div className="space-y-4" data-testid="model-version-details">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <StageBadge stage={version.stage} />
        <span className="text-muted-foreground">
          {SOURCE_LABEL[version.source] ?? version.source} · {formatDateTime(version.created_at)} · by{" "}
          {versionCreatorLabel(version)}
          {version.based_on_version_number ? ` · settings edited on v${version.based_on_version_number}` : ""}
          {version.stage === "active" && version.promoted_at
            ? ` · Active since ${formatDateTime(version.promoted_at)}`
            : ""}
        </span>
      </div>
      <Tabs defaultValue={tabs[0].id}>
        <TabsList className="h-auto flex-wrap justify-start">
          {tabs.map((tab) => (
            <TabsTrigger key={tab.id} value={tab.id}>
              {tab.label}
            </TabsTrigger>
          ))}
          <TabsTrigger value="used-by">Used by</TabsTrigger>
        </TabsList>
        {tabs.map((tab) => (
          <TabsContent key={tab.id} value={tab.id} className="mt-4">
            {tab.sections.length > 0 ? (
              <Sections sections={tab.sections} />
            ) : (
              <p className="text-sm text-muted-foreground">{tab.empty}</p>
            )}
          </TabsContent>
        ))}
        <TabsContent value="used-by" className="mt-4">
          {usedByResult.data ? (
            <UsedByList
              usedBy={versionUsedBy(usedByResult.data, version)}
              versions={versions}
              empty="No workflow uses this version."
            />
          ) : usedByResult.isError ? (
            <p className="text-sm text-destructive">Couldn't load where this version is used.</p>
          ) : (
            <Skeleton className="h-10 w-full" />
          )}
        </TabsContent>
      </Tabs>
    </div>
  );
};
