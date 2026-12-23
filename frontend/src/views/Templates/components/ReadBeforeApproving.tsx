import { useEffect, useRef } from "react";
import { Skeleton } from "@/components/skeleton";
import { cn } from "@/helpers/utils";
import nodeRegistry from "@/views/AIAgents/Workflows/registry/nodeRegistry";
import { renderIcon } from "@/views/AIAgents/Workflows/utils/iconUtils";
import { getNodeIconColor } from "@/views/AIAgents/Workflows/utils/nodeColors";
import { ReviewBlock, ReviewItems, ReviewText, textCount, textCountLabel } from "../templateReview";

interface ReadBeforeApprovingProps {
  // Null until the block forms load.
  items: ReviewItems | null;
  // Without the forms, picked values are listed too and nothing to set up is known.
  formsMissing: boolean;
  selectedId: string | null;
  onShow: (nodeId: string) => void;
}

function Texts({ texts }: { texts: ReviewText[] }) {
  return (
    <dl className="space-y-2.5">
      {texts.map((text, index) => (
        <div key={`${text.label}-${index}`}>
          <dt className="break-words text-xs font-medium text-muted-foreground">{text.label}</dt>
          <dd className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/60 px-2.5 py-2 font-mono text-xs leading-relaxed text-foreground">
            {text.value}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Setup({ fields }: { fields: string[] }) {
  return (
    <div>
      <p className="text-xs font-medium text-muted-foreground">Asked for after use</p>
      <ul className="mt-1 flex flex-wrap gap-1.5">
        {fields.map((field) => (
          <li key={field} className="inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-xs text-foreground">
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500" aria-hidden="true" />
            {field}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Group({ title, texts }: { title: string; texts: ReviewText[] }) {
  return (
    <li className="rounded-lg border bg-card">
      <h3 className="px-3 pb-2 pt-2.5 text-sm font-medium text-foreground">{title}</h3>
      <div className="border-t px-3 py-2.5">
        <Texts texts={texts} />
      </div>
    </li>
  );
}

function BlockGroup({ block, selected, onShow }: { block: ReviewBlock; selected: boolean; onShow: () => void }) {
  const definition = nodeRegistry.getNodeType(block.type);
  const hasBody = block.texts.length > 0 || block.setup.length > 0;
  return (
    <li data-node-id={block.nodeId} className={cn("rounded-lg border bg-card", selected && "border-brand-600")}>
      <button
        type="button"
        onClick={onShow}
        aria-current={selected ? "true" : undefined}
        title="Show on the canvas"
        className={cn(
          "flex w-full items-start gap-2.5 px-3 pb-2 pt-2.5 text-left transition-colors hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
          hasBody ? "rounded-t-lg" : "rounded-lg"
        )}
      >
        {renderIcon(
          definition?.icon ?? "",
          cn("mt-0.5 h-4 w-4 shrink-0", getNodeIconColor(definition?.category ?? ""))
        )}
        <span className="min-w-0">
          <span className="block break-words text-sm font-medium text-foreground">{block.block}</span>
          {block.block !== block.typeLabel && (
            <span className="block break-words text-xs text-muted-foreground">{block.typeLabel}</span>
          )}
        </span>
      </button>
      {hasBody && (
        <div className="space-y-2.5 border-t px-3 py-2.5">
          {block.texts.length > 0 && <Texts texts={block.texts} />}
          {block.setup.length > 0 && <Setup fields={block.setup} />}
        </div>
      )}
    </li>
  );
}

// What the template carries as written, for the reviewer to read. A block's header shows it on the canvas.
export function ReadBeforeApproving({ items, formsMissing, selectedId, onShow }: ReadBeforeApprovingProps) {
  const listRef = useRef<HTMLUListElement>(null);

  // A block picked on the canvas scrolls its section to the top of the list, never the page.
  useEffect(() => {
    const list = listRef.current;
    const section = Array.from(list?.children ?? []).find(
      (item) => (item as HTMLElement).dataset.nodeId === selectedId
    ) as HTMLElement | undefined;
    if (!list || !section || list.scrollHeight <= list.clientHeight) return;
    list.scrollTo({ top: section.offsetTop - 12, behavior: "smooth" });
  }, [selectedId]);

  const count = items ? textCount(items) : 0;
  const empty =
    !!items &&
    items.agent.length === 0 &&
    items.sample.length === 0 &&
    items.groups.length === 0 &&
    items.blocks.length === 0;

  return (
    <section
      aria-labelledby="read-before-approving"
      className="flex h-full min-h-0 flex-col overflow-hidden rounded-xl border bg-card"
    >
      <div className="border-b px-4 py-3">
        <div className="flex items-center justify-between gap-3">
          <h2 id="read-before-approving" className="text-sm font-semibold text-foreground">
            Read before approving
          </h2>
          {items ? <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{textCountLabel(count)}</span> : null}
        </div>
        <p className="mt-1 text-xs text-muted-foreground">
          Every tenant that uses this template gets this text as written. Check it for keys, personal details
          and anything else that shouldn&apos;t be shared.
        </p>
        {formsMissing ? (
          <p className="mt-1 text-xs text-amber-700 dark:text-amber-400">
            Couldn&apos;t load the block forms, so every value is listed.
          </p>
        ) : null}
      </div>
      {!items ? (
        <div className="space-y-3 p-3">
          <Skeleton className="h-28 w-full rounded-lg" />
          <Skeleton className="h-40 w-full rounded-lg" />
        </div>
      ) : empty ? (
        <p className="p-4 text-sm text-muted-foreground">Nothing to read. This template has no text of its own.</p>
      ) : (
        <ul ref={listRef} className="relative min-h-0 flex-1 space-y-3 overflow-y-auto bg-muted/30 p-3">
          {items.agent.length > 0 && <Group title="Agent" texts={items.agent} />}
          {items.sample.length > 0 && <Group title="Sample input" texts={items.sample} />}
          {items.groups.length > 0 && <Group title="Groups" texts={items.groups} />}
          {items.blocks.map((block) => (
            <BlockGroup
              key={block.nodeId}
              block={block}
              selected={selectedId === block.nodeId}
              onShow={() => onShow(block.nodeId)}
            />
          ))}
        </ul>
      )}
    </section>
  );
}
