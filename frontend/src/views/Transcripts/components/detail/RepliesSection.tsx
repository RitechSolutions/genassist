import { useMemo, type ReactNode } from 'react';
import {
  AlertTriangle,
  BookOpen,
  Gauge,
  ListOrdered,
  MessageSquare,
  MessagesSquare,
  Timer,
  User,
  Wrench,
} from 'lucide-react';

import { Skeleton } from '@/components/skeleton';
import { cn } from '@/helpers/utils';
import type { TranscriptEntry } from '@/interfaces/transcript.interface';

import { formatMessageTime } from '../../helpers/formatting';
import {
  buildReplyRows,
  formatSeconds,
  isFailedReply,
  isTakeoverMarker,
  replyTotals,
  type ReplySummaries,
} from '../../helpers/replies';
import type { RepliesStatus } from '../../hooks/useTranscriptDetail';
import { MetricCard } from '../MetricCard';

const pill = 'inline-flex items-center gap-1 rounded-full px-2 py-1 text-xs font-bold whitespace-nowrap';
const chip =
  'inline-flex max-w-full items-center gap-1 rounded-full bg-background px-2 py-0.5 text-xs [overflow-wrap:anywhere]';
const redChip = cn(chip, 'text-red-600 dark:text-red-400');
const tile =
  'flex w-full bg-muted rounded-xl p-4 text-left transition-colors hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring';

const counted = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`;

type RepliesSectionProps = {
  messages: TranscriptEntry[];
  summaries: ReplySummaries;
  status: RepliesStatus;
  onRetry: () => void;
  onSelect: (messageId: string) => void;
  supervisorName?: string;
};

function NoticeTile({ icon, title, children }: { icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <div className="flex bg-muted rounded-xl p-4">
      {icon}
      <div className="flex flex-col items-start ml-3">
        <span className="text-sm font-semibold leading-tight">{title}</span>
        {children}
      </div>
    </div>
  );
}

function ReplyTile({
  icon,
  title,
  time,
  text,
  onClick,
  children,
}: {
  icon: ReactNode;
  title: string;
  time: string;
  text?: string;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <li>
      <button type="button" className={tile} onClick={onClick}>
        {icon}
        <span className="ml-3 min-w-0 flex-1">
          <span className="flex items-baseline justify-between gap-2">
            <span className="min-w-0 text-sm font-semibold leading-tight [overflow-wrap:anywhere]">{title}</span>
            <span className="text-xs tabular-nums text-muted-foreground">{time}</span>
          </span>
          {text && <span className="mt-0.5 line-clamp-1 text-xs text-muted-foreground">{text}</span>}
          {children}
        </span>
      </button>
    </li>
  );
}

export function RepliesSection({ messages, summaries, status, onRetry, onSelect, supervisorName }: RepliesSectionProps) {
  const rows = useMemo(() => buildReplyRows(messages, summaries), [messages, summaries]);
  const totals = replyTotals(rows);
  const tookOver = messages.some(isTakeoverMarker);
  const hasSummary = rows.some((row) => row.kind === 'reply' && row.summary);

  const header = (
    <div className="flex items-center gap-2 px-2 justify-between">
      <div className="flex flex-row items-center gap-2">
        <MessagesSquare className="w-4 h-4 text-blue-500" />
        <span className="text-sm font-medium">Replies</span>
      </div>
      <div className="flex flex-wrap justify-end gap-2">
        {totals.failed > 0 && (
          <span className={cn(pill, 'bg-red-100 text-red-600 dark:bg-red-500/20 dark:text-red-400')}>
            {totals.failed} failed
          </span>
        )}
        {tookOver && (
          <span className={cn(pill, 'bg-blue-100 text-blue-800 dark:bg-blue-500/20 dark:text-blue-400')}>
            supervisor took over
          </span>
        )}
      </div>
    </div>
  );

  if (status === 'loading') {
    return (
      <section className="space-y-4">
        {header}
        <div className="space-y-4" aria-busy="true">
          <div className="grid grid-cols-3 gap-4">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-[76px] rounded-lg" />
            ))}
          </div>
          {[0, 1].map((i) => (
            <Skeleton key={i} className="h-[92px] rounded-xl" />
          ))}
        </div>
      </section>
    );
  }

  if (status === 'error') {
    return (
      <section className="space-y-4">
        {header}
        <NoticeTile
          icon={<AlertTriangle className="w-5 h-5 mt-1 shrink-0 text-red-600 dark:text-red-400" />}
          title="Couldn't load reply details"
        >
          <button type="button" onClick={onRetry} className="mt-1 text-xs font-medium text-primary hover:underline">
            Try again
          </button>
        </NoticeTile>
      </section>
    );
  }

  if (!hasSummary) {
    return (
      <section className="space-y-4">
        {header}
        <NoticeTile icon={<MessagesSquare className="w-5 h-5 mt-1 shrink-0 text-muted-foreground" />} title="No reply details">
          <span className="text-xs text-muted-foreground">
            Replies saved before this feature, or from phone calls, have no run record.
          </span>
        </NoticeTile>
      </section>
    );
  }

  return (
    <section className="space-y-4">
      {header}
      <div className="grid grid-cols-3 gap-4">
        <MetricCard icon={MessageSquare} label="Replies" value={totals.replies} />
        <MetricCard
          icon={Timer}
          label="Typical wait"
          value={totals.typicalWaitMs != null ? formatSeconds(totals.typicalWaitMs) : 'N/A'}
        />
        <MetricCard
          icon={Gauge}
          label="Slowest"
          value={totals.slowestMs != null ? formatSeconds(totals.slowestMs) : 'N/A'}
        />
      </div>
      <ol className="space-y-4">
        {rows.map((row) => {
          const id = row.entry.message_id as string;
          const time = formatMessageTime(row.entry.create_time);
          const select = () => onSelect(id);

          if (row.kind === 'person') {
            return (
              <ReplyTile
                key={id}
                icon={<User className="w-5 h-5 mt-1 shrink-0 text-muted-foreground" />}
                title={supervisorName ? `Supervisor ${supervisorName}` : 'Supervisor'}
                time={time}
                onClick={select}
              >
                <span className="mt-0.5 line-clamp-1 text-xs text-muted-foreground">
                  Sent by a person, so there is no run record.
                </span>
              </ReplyTile>
            );
          }

          const summary = row.summary;
          if (!summary) {
            return (
              <ReplyTile
                key={id}
                icon={<MessageSquare className="w-5 h-5 mt-1 shrink-0 text-muted-foreground" />}
                title={`Reply ${row.number}`}
                time={time}
                text={row.entry.text}
                onClick={select}
              >
                <span className="mt-2 block text-xs text-muted-foreground">No run record for this reply.</span>
              </ReplyTile>
            );
          }

          const failed = isFailedReply(summary);
          const failedSteps = summary.failed_steps ?? [];
          const Icon = failed ? AlertTriangle : MessageSquare;
          return (
            <ReplyTile
              key={id}
              icon={
                <Icon
                  className={cn('w-5 h-5 mt-1 shrink-0', failed ? 'text-red-600 dark:text-red-400' : 'text-primary')}
                />
              }
              title={`Reply ${row.number}`}
              time={time}
              text={row.entry.text}
              onClick={select}
            >
              <span className="mt-2 flex flex-wrap items-center gap-1.5 text-xs tabular-nums">
                {summary.response_time_ms != null && (
                  <span className="mr-1.5 inline-flex items-center gap-1" title="Time the customer waited for this reply">
                    <Timer className="h-3.5 w-3.5 text-primary" />
                    {formatSeconds(summary.response_time_ms)}
                  </span>
                )}
                {summary.step_count != null && (
                  <span
                    className="mr-1.5 inline-flex items-center gap-1"
                    title={
                      summary.slowest_step
                        ? `Slowest step: ${summary.slowest_step.name}, ${formatSeconds(summary.slowest_step.ms)}`
                        : undefined
                    }
                  >
                    <ListOrdered className="h-3.5 w-3.5 text-primary" />
                    {counted(summary.step_count, 'step')}
                  </span>
                )}
                {failed && (
                  <span className={cn(redChip, 'font-medium')}>
                    {failedSteps.length ? `Failed at ${failedSteps.join(', ')}` : 'Failed'}
                  </span>
                )}
                {(summary.tool_calls ?? []).map((tool, index) => (
                  <span key={`${tool.name}-${index}`} className={tool.status === 'failed' ? redChip : chip}>
                    <Wrench className="h-3 w-3" />
                    {tool.name}
                  </span>
                ))}
                {(summary.knowledge_articles ?? 0) > 0 && (
                  <span className={chip}>
                    <BookOpen className="h-3 w-3" />
                    {counted(summary.knowledge_articles ?? 0, 'article')}
                  </span>
                )}
              </span>
            </ReplyTile>
          );
        })}
      </ol>
    </section>
  );
}
