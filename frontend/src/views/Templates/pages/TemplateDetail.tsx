import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { toast } from "react-hot-toast";
import { ArrowRight, ChevronLeft, LayoutTemplate } from "lucide-react";

import { PageLayout } from "@/components/PageLayout";
import { Button } from "@/components/button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ListEmptyState } from "@/components/ListEmptyState";
import { ListErrorState } from "@/components/ListErrorState";
import { Skeleton } from "@/components/skeleton";
import { usePermissions } from "@/context/PermissionContext";
import { extractErrorMessage } from "@/helpers/apiError";
import { cn, formatDate } from "@/helpers/utils";
import { currentTenantIsMaster, userHasPermission } from "@/services/auth";
import { approveTemplate, getReviewTemplate, getTemplate } from "@/services/templates";
import { getAllNodeSchemas } from "@/services/workflows";
import { ReadBeforeApproving } from "../components/ReadBeforeApproving";
import { RejectTemplateDialog } from "../components/RejectTemplateDialog";
import { SetupCards } from "../components/SetupCards";
import { FocusRequest, TemplateCanvas } from "../components/TemplateCanvas";
import { TemplateOriginBadge } from "../components/TemplateOriginBadge";
import { TemplateTags } from "../components/TemplateTags";
import { UseTemplateDialog } from "../components/UseTemplateDialog";
import { templateActionAccess } from "../templateAccess";
import {
  connectionsToMake,
  designGraph,
  designNodeStyle,
  installsLabel,
  isNotFound,
  isTemplate,
  isTemplateId,
  ORIGIN_COPY,
  templateOrigin,
} from "../templateDetail";
import { categoryColor, iconFor } from "../templateMeta";
import { readBeforeApproving, REVIEW_QUEUE_PATH } from "../templateReview";

interface TemplateDetailPageProps {
  // Opened from the review queue: a submission waiting for review, with Approve and Reject.
  review?: boolean;
}

export default function TemplateDetailPage({ review = false }: TemplateDetailPageProps) {
  const { templateId } = useParams();
  const navigate = useNavigate();
  const permissions = usePermissions();
  const canUse = !review && templateActionAccess(permissions).use;
  const canReview = currentTenantIsMaster() && userHasPermission(permissions, "approve:template");
  const validId = isTemplateId(templateId);
  const backPath = review ? REVIEW_QUEUE_PATH : "/templates";

  const templateQuery = useQuery({
    queryKey: [review ? "templateReview" : "template", templateId],
    queryFn: () => (review ? getReviewTemplate(templateId as string) : getTemplate(templateId as string)),
    enabled: validId && (!review || canReview),
    retry: false,
  });
  const schemasQuery = useQuery({ queryKey: ["nodeSchemas"], queryFn: getAllNodeSchemas });

  const template = isTemplate(templateQuery.data) ? templateQuery.data : null;
  const design = useMemo(() => designGraph(template?.graph), [template]);
  const needs = useMemo(
    () => (schemasQuery.data ? connectionsToMake(design.nodes, schemasQuery.data) : []),
    [design.nodes, schemasQuery.data]
  );
  const toRead = useMemo(
    () =>
      review && template && (schemasQuery.data || schemasQuery.isError)
        ? readBeforeApproving(template, design.nodes, design.edges, schemasQuery.data)
        : null,
    [review, template, design, schemasQuery.data, schemasQuery.isError]
  );

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [focus, setFocus] = useState<FocusRequest | null>(null);
  const [useOpen, setUseOpen] = useState(false);
  const [approveOpen, setApproveOpen] = useState(false);
  const [approving, setApproving] = useState(false);
  const [rejectOpen, setRejectOpen] = useState(false);

  const showBlock = (nodeId: string) => {
    setSelectedId(nodeId);
    setFocus({ nodeId, at: Date.now() });
  };

  const approve = async () => {
    if (!template) return;
    setApproving(true);
    try {
      await approveTemplate(template.id);
      toast.success(`"${template.title}" published to all tenants`);
      navigate(REVIEW_QUEUE_PATH, { replace: true });
    } catch (err) {
      toast.error(extractErrorMessage(err, "Failed to approve"));
      setApproving(false);
    }
  };

  const notFound =
    !validId ||
    (review && !canReview) ||
    (templateQuery.isSuccess && !template) ||
    (templateQuery.isError && isNotFound(templateQuery.error));

  if (notFound) {
    return (
      <PageLayout>
        <div className="overflow-hidden rounded-md border bg-card shadow-sm dark:bg-zinc-900">
          <ListEmptyState
            icon={<LayoutTemplate className="h-12 w-12 text-muted-foreground" />}
            title={review ? "Not waiting for review" : "Template not found"}
            description={
              review
                ? "It may have been approved, rejected or withdrawn, or you may not have access to it."
                : "It may have been removed, or you may not have access to it."
            }
            action={
              <Button asChild variant="outline" className="rounded-full">
                <Link to={backPath}>{review ? "Back to Review" : "Back to Templates"}</Link>
              </Button>
            }
          />
        </div>
      </PageLayout>
    );
  }

  if (templateQuery.isError) {
    return (
      <PageLayout>
        <div className="overflow-hidden rounded-md border bg-card shadow-sm dark:bg-zinc-900">
          <ListErrorState
            title="Couldn't load this template"
            message={extractErrorMessage(templateQuery.error, "Something went wrong. Try again.")}
            onRetry={() => templateQuery.refetch()}
          />
        </div>
      </PageLayout>
    );
  }

  if (!template) {
    return (
      <PageLayout>
        <div className="flex items-start gap-3">
          <Skeleton className="h-10 w-10 rounded-full" />
          <div className="flex-1 space-y-3">
            <Skeleton className="h-8 w-72" />
            <Skeleton className="h-4 w-full max-w-xl" />
            <Skeleton className="h-4 w-48" />
          </div>
        </div>
        <Skeleton className="h-[480px] w-full rounded-xl lg:h-[600px]" />
      </PageLayout>
    );
  }

  const Icon = iconFor(template.icon, template.category);
  const color = categoryColor(template.category);
  const origin = templateOrigin(template);
  const schemas = schemasQuery.data;

  const canvas = (
    <section
      aria-label="Template design"
      className="h-[480px] overflow-hidden rounded-xl border bg-muted lg:h-[600px]"
    >
      <TemplateCanvas
        nodes={design.nodes}
        edges={design.edges}
        nodeStyle={designNodeStyle(template?.graph)}
        selectedId={selectedId}
        focus={focus}
        onSelect={setSelectedId}
      />
    </section>
  );

  return (
    <PageLayout>
      <div className="flex flex-wrap items-start gap-3" style={{ ["--cat" as string]: color }}>
        <Button
          variant="ghost"
          size="icon"
          onClick={() => navigate(backPath)}
          aria-label={review ? "Back to Review" : "Back to Templates"}
          className="shrink-0"
        >
          <ChevronLeft className="h-5 w-5" />
        </Button>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-3">
            <span
              className="grid h-11 w-11 flex-none place-items-center rounded-xl border"
              style={{
                background: "color-mix(in srgb, var(--cat) 12%, hsl(var(--card)))",
                borderColor: "color-mix(in srgb, var(--cat) 30%, hsl(var(--border)))",
              }}
            >
              <Icon className="h-5 w-5" style={{ color: "var(--cat)" }} aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <h1
                className={cn(
                  "text-2xl font-bold tracking-tight animate-fade-down md:text-3xl",
                  // The reviewer reads the whole title, since every tenant gets it.
                  review ? "break-words" : "truncate"
                )}
              >
                {template.title}
              </h1>
              {template.category ? (
                <p
                  className="break-words text-[11px] font-bold uppercase tracking-wide"
                  style={{ color: "var(--cat)" }}
                >
                  {template.category}
                </p>
              ) : null}
            </div>
          </div>
          <p
            className={cn(
              "mt-3 max-w-3xl break-words text-sm animate-fade-up",
              template.description ? "text-muted-foreground" : "italic text-muted-foreground/60"
            )}
          >
            {template.description || "No description yet."}
          </p>
          <TemplateTags tags={template.tags ?? []} className="mt-3" />
          <div className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1.5 text-[13px] text-muted-foreground">
            {review ? (
              <>
                <span className="inline-flex items-center rounded-full bg-orange-50 px-2 py-0.5 text-[11px] font-semibold text-orange-700">
                  Pending review
                </span>
                {template.source_tenant ? (
                  <span>
                    from <b className="font-semibold text-foreground">{template.source_tenant}</b>
                  </span>
                ) : null}
                {template.created_at ? (
                  <>
                    <span aria-hidden="true">·</span>
                    <span>Submitted {formatDate(template.created_at)}</span>
                  </>
                ) : null}
              </>
            ) : (
              <>
                <TemplateOriginBadge origin={origin} />
                <span>{ORIGIN_COPY[origin].note}</span>
                <span aria-hidden="true">·</span>
                <span className="tabular-nums">{installsLabel(template.install_count)}</span>
              </>
            )}
          </div>
        </div>
        {review ? (
          <div className="flex w-full gap-2 sm:w-auto">
            <Button
              variant="outline"
              className="flex-1 rounded-full sm:flex-none"
              onClick={() => setRejectOpen(true)}
              disabled={approving}
            >
              Reject
            </Button>
            <Button className="flex-1 rounded-full sm:flex-none" onClick={() => setApproveOpen(true)} loading={approving}>
              Approve
            </Button>
          </div>
        ) : canUse ? (
          <Button className="w-full rounded-full sm:w-auto" onClick={() => setUseOpen(true)}>
            Use template
            <ArrowRight className="h-4 w-4" />
          </Button>
        ) : null}
      </div>

      {review ? (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,420px)]">
          {canvas}
          <div className="min-w-0 lg:h-[600px]">
            <ReadBeforeApproving
              items={toRead}
              formsMissing={schemasQuery.isError}
              selectedId={selectedId}
              onShow={showBlock}
            />
          </div>
        </div>
      ) : (
        <>
          <section aria-labelledby="template-setup">
            <h2 id="template-setup" className="text-sm font-semibold text-foreground">
              You will need to set up
            </h2>
            {schemasQuery.isError ? (
              <p className="mt-1 text-sm text-muted-foreground">Couldn&apos;t check what this template needs.</p>
            ) : !schemas ? (
              <div className="mt-2 flex gap-3 overflow-hidden">
                <Skeleton className="h-[112px] w-60 shrink-0 rounded-lg" />
                <Skeleton className="h-[112px] w-60 shrink-0 rounded-lg" />
              </div>
            ) : needs.length === 0 ? (
              <p className="mt-1 text-sm text-muted-foreground">Nothing to set up.</p>
            ) : (
              <>
                <p className="text-xs text-muted-foreground">
                  You&apos;ll be asked for these after you use the template.
                </p>
                <div className="mt-2">
                  <SetupCards needs={needs} selectedId={selectedId} onShow={showBlock} />
                </div>
              </>
            )}
          </section>
          {canvas}
        </>
      )}

      {review ? (
        <>
          <ConfirmDialog
            isOpen={approveOpen}
            onOpenChange={setApproveOpen}
            onConfirm={approve}
            isInProgress={approving}
            primaryButtonText="Approve"
            title="Approve this template?"
            description={`"${template.title}" goes into the library, and every tenant can use it.`}
            itemName={template.title}
          />
          <RejectTemplateDialog
            template={rejectOpen ? template : null}
            onClose={() => setRejectOpen(false)}
            onRejected={() => navigate(REVIEW_QUEUE_PATH, { replace: true })}
          />
        </>
      ) : (
        <UseTemplateDialog template={useOpen ? template : null} onClose={() => setUseOpen(false)} />
      )}
    </PageLayout>
  );
}
