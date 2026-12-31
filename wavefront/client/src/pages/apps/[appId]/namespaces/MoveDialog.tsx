import { useGetNamespaces, useMoveResources } from '@app/hooks';
import { useNotifyStore } from '@app/store';
import { MoveFinding, MoveItem, MoveResult, NamespaceResource } from '@app/types/namespace';
import { Button } from '@wavefront/ui/button';
import { Checkbox } from '@wavefront/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@wavefront/ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@wavefront/ui/select';
import React, { useState } from 'react';
import { kindLabel } from './labels';

const Findings = ({ title, findings }: { title: string; findings: MoveFinding[] }) =>
  findings.length === 0 ? null : (
    <section>
      <h3 className="frost-text mb-1 text-sm font-semibold">{title}</h3>
      <ul className="frost-text list-disc space-y-2 pl-5 text-sm">
        {findings.map((finding, index) => (
          <li key={index}>
            {finding.message}
            {finding.locations?.map(({ document, path }) => (
              <span key={`${document}/${path}`} className="frost-text-muted block font-mono text-xs break-all">
                {path ? `${document}: ${path}` : document}
              </span>
            ))}
            {finding.copies?.map((copy) => (
              <span key={copy} className="frost-text-muted block text-xs break-all">
                {copy}
              </span>
            ))}
            {finding.sources?.map(({ source, reason }) => (
              <span key={`${source}/${reason}`} className="frost-text-muted block text-xs break-all">
                {source}: {reason}
              </span>
            ))}
          </li>
        ))}
      </ul>
    </section>
  );

// What a move or copy could not finish. Moving the same things there again does.
const UNFINISHED = ['cache_not_cleared', 'call_processing_not_told'];
/** The one kind that can be copied but not moved. */
const ONLY_COPIED = 'configuration';

interface MoveDialogProps {
  appId: string | undefined;
  source: string;
  items: NamespaceResource[];
  /** Whether to copy them instead. */
  copying?: boolean;
  onClose: () => void;
}

/** Moves or copies things to another namespace, once a check has said what that does. */
const MoveDialog: React.FC<MoveDialogProps> = ({ appId, source, items, copying = false, onClose }) => {
  const [verb, noun, done] = copying ? ['Copy', 'copy', 'Copied'] : ['Move', 'move', 'Moved'];
  const { data: namespaces } = useGetNamespaces(appId);
  const { notifySuccess } = useNotifyStore();
  const move = useMoveResources(appId);
  const [target, setTarget] = useState('');
  const [withUses, setWithUses] = useState(true);
  /** What the last check or refused move of these items to `target` said. */
  const [result, setResult] = useState<MoveResult | null>(null);
  /** One that was made but has more to say: what is left to do and what to move there again for that, and what
   * the check did not know. */
  const [made, setMade] = useState<{
    left: MoveFinding[];
    again: MoveItem[];
    news: MoveFinding[];
    count: number;
  } | null>(null);
  const isSelected = (thing: { kind: string; id: string }) =>
    items.some(({ kind, id }) => kind === thing.kind && id === thing.id);
  const along = result?.copied?.filter((thing) => !isSelected(thing)) ?? [];

  const send = async (dryRun: boolean) => {
    try {
      const selected = items.map(({ kind, id }) => ({ kind, id, namespace: source }));
      const answer = await move.mutateAsync({
        target,
        dryRun,
        ...(made ? { items: made.again } : { items: selected, copy: copying ? { withUses } : undefined }),
      });
      if (dryRun || answer.blockers.length) {
        setResult(answer);
        return;
      }
      const count = made?.count ?? answer.copied?.length ?? items.length;
      const left = answer.warnings.filter(({ problem }) => UNFINISHED.includes(problem));
      const told = result?.warnings.map(({ message }) => message) ?? [];
      const news =
        made?.news ?? answer.warnings.filter((finding) => !left.includes(finding) && !told.includes(finding.message));
      if (left.length || (!made && news.length)) {
        // The copies are in the target by now.
        const copies = answer.copied
          ?.filter(({ kind }) => kind !== ONLY_COPIED)
          .map(({ kind, id }) => ({ kind, id, namespace: target }));
        setMade({ left, news, count, again: made?.again ?? copies ?? selected });
        return;
      }
      notifySuccess(`${done} ${count} to ${target}`);
      onClose();
    } catch {
      // Already reported by the mutation hook. It may have changed something, so check again.
      if (!made) setResult(null);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !move.isPending && onClose()}>
      <DialogContent className="flex max-h-[90dvh] flex-col sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{verb} to another namespace</DialogTitle>
          <DialogDescription>
            {items.length} selected in {source}. Check first to see what the {noun} changes.
          </DialogDescription>
        </DialogHeader>

        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto">
          <ul className="frost-text-muted text-sm">
            {items.map(({ kind, id, name }) => (
              <li key={`${kind}/${id}`} className="break-all">
                {kindLabel(kind)}: {name}
              </li>
            ))}
          </ul>
          <Select
            value={target}
            disabled={move.isPending || !!made}
            onValueChange={(name) => {
              setTarget(name);
              setResult(null);
            }}
          >
            <SelectTrigger aria-label="Target namespace">
              <SelectValue placeholder={`Select the namespace to ${noun} to`} />
            </SelectTrigger>
            <SelectContent>
              {namespaces
                ?.filter(({ name }) => name !== source)
                .map(({ name }) => (
                  <SelectItem key={name} value={name}>
                    {name}
                  </SelectItem>
                ))}
            </SelectContent>
          </Select>
          {copying ? (
            <div className="flex items-center gap-2">
              <Checkbox
                id="copy-with-uses"
                checked={withUses}
                disabled={move.isPending || !!made}
                onCheckedChange={(checked) => {
                  setWithUses(checked === true);
                  setResult(null);
                }}
              />
              <label htmlFor="copy-with-uses" className="frost-text text-sm">
                Also copy what they use
              </label>
            </div>
          ) : null}

          {made ? (
            <div role="alert" className="space-y-4">
              <Findings title={`${done} to ${target}, but not finished`} findings={made.left} />
              <Findings title="It could not be finished" findings={result?.blockers ?? []} />
              <Findings title={`${done} ${made.count} to ${target}. Good to know`} findings={made.news} />
            </div>
          ) : result ? (
            <div aria-label="Result of the check" role="region" className="space-y-4">
              {result.blockers.length === 0 ? (
                <p className="frost-text text-sm">Nothing stands in the way of this {noun}.</p>
              ) : null}
              <Findings
                title={`Nothing can be ${done.toLowerCase()} until this is solved`}
                findings={result.blockers}
              />
              {along.length ? (
                <section>
                  <h3 className="frost-text mb-1 text-sm font-semibold">Copied along, because they are used</h3>
                  <ul className="frost-text list-disc space-y-1 pl-5 text-sm">
                    {along.map(({ kind, id, name, namespace }) => (
                      <li key={`${kind}/${id}`} className="break-all">
                        {kindLabel(kind)} {name}
                        {namespace && namespace !== source ? ` (from ${namespace})` : null}
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}
              <Findings title="Good to know" findings={result.warnings} />
              {result.rewritten.length ? (
                <section>
                  <h3 className="frost-text mb-1 text-sm font-semibold">
                    {copying ? 'The copies of these' : 'These'} get the new names in their YAML
                  </h3>
                  <ul className="frost-text list-disc space-y-1 pl-5 text-sm">
                    {result.rewritten.map(({ kind, id, name, versions }) => (
                      <li key={`${kind}/${id}`}>
                        {kindLabel(kind)} {name}
                        {versions.length ? ` (${versions.map((version) => `v${version}`).join(', ')})` : null}
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}
            </div>
          ) : null}
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose} disabled={move.isPending}>
            {made ? 'Close' : 'Cancel'}
          </Button>
          <Button
            type="button"
            variant="outline"
            onClick={() => void send(true)}
            disabled={!target || !!made || move.isPending}
            loading={move.isPending && move.variables?.dryRun}
          >
            Check
          </Button>
          {!made || made.left.length ? (
            <Button
              type="button"
              onClick={() => void send(false)}
              disabled={move.isPending || (made ? !made.again.length : !result || result.blockers.length > 0)}
              loading={move.isPending && !move.variables?.dryRun}
            >
              {made ? 'Try again' : verb}
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default MoveDialog;
