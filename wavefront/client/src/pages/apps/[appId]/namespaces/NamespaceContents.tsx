import { useGetNamespaceResources } from '@app/hooks';
import { extractErrorMessage } from '@app/lib/errors';
import { NamespaceResource } from '@app/types/namespace';
import { matchesSearch } from '@app/utils/search';
import { Button } from '@wavefront/ui/button';
import { Checkbox } from '@wavefront/ui/checkbox';
import { Input } from '@wavefront/ui/input';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@wavefront/ui/table';
import React, { useState } from 'react';
import { kindLabel } from './labels';
import MoveDialog from './MoveDialog';

const keyOf = ({ kind, id }: NamespaceResource) => `${kind}/${id}`;

interface ContentsProps {
  appId: string | undefined;
  name: string;
  onMove: (items: NamespaceResource[], copying: boolean) => void;
}

/** "Configuration and API service", for what a button does not apply to. */
const kindsOf = (resources: NamespaceResource[]) =>
  [...new Set(resources.map(({ kind }) => kindLabel(kind)))].join(' and ');

const Contents: React.FC<ContentsProps> = ({ appId, name, onMove }) => {
  const { data: resources = [], isLoading, error } = useGetNamespaceResources(appId, name);
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);

  // What has moved away is no longer in the list, and so no longer selected.
  const selected = resources.filter((resource) => selectedKeys.includes(keyOf(resource)));
  const notMovable = selected.filter(({ movable }) => !movable);
  const notCopyable = selected.filter(({ copyable }) => !copyable);
  const shown = resources.filter(({ kind, id, name }) => matchesSearch(searchQuery, name, id, kindLabel(kind)));

  if (error)
    return <p className="text-destructive text-sm">{extractErrorMessage(error) || 'Failed to load contents'}</p>;
  if (isLoading) return <p className="frost-text-muted text-sm">Loading contents...</p>;
  if (resources.length === 0) return <p className="frost-text-muted text-sm">This namespace is empty.</p>;

  const toggle = (key: string) =>
    setSelectedKeys((keys) => (keys.includes(key) ? keys.filter((other) => other !== key) : [...keys, key]));

  return (
    <div className="max-w-4xl">
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Input
          aria-label="Search contents"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          placeholder="Search contents"
          className="sm:max-w-xs"
        />
        {/* Has its room already, so that the list below does not move away under the mouse. */}
        <div
          role="status"
          className="frost-text-muted order-last min-h-8 basis-full text-xs sm:order-none sm:min-h-0 sm:grow sm:basis-0 sm:text-right"
        >
          {notCopyable.length ? <p>Cannot be copied: {kindsOf(notCopyable)}.</p> : null}
          {notMovable.length ? <p>Cannot be moved, only copied: {kindsOf(notMovable)}.</p> : null}
        </div>
        <Button
          type="button"
          variant="outline"
          disabled={selected.length === 0 || notCopyable.length > 0}
          onClick={() => onMove(selected, true)}
        >
          {selected.length ? `Copy ${selected.length} selected` : 'Copy'}
        </Button>
        <Button
          type="button"
          disabled={selected.length === 0 || notMovable.length > 0}
          onClick={() => onMove(selected, false)}
        >
          {selected.length ? `Move ${selected.length} selected` : 'Move'}
        </Button>
      </div>
      <Table className="min-w-0">
        <TableHeader>
          <TableRow>
            <TableHead className="w-10" />
            <TableHead>Kind</TableHead>
            <TableHead>Name</TableHead>
            <TableHead className="hidden sm:table-cell">ID</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {shown.map((resource) => (
            <TableRow key={keyOf(resource)}>
              <TableCell>
                <Checkbox
                  aria-label={`Select ${resource.name}`}
                  checked={selectedKeys.includes(keyOf(resource))}
                  disabled={!resource.movable && !resource.copyable}
                  title={resource.movable || resource.copyable ? undefined : 'This kind cannot be moved or copied'}
                  onCheckedChange={() => toggle(keyOf(resource))}
                />
              </TableCell>
              <TableCell className="frost-text-muted whitespace-nowrap">{kindLabel(resource.kind)}</TableCell>
              <TableCell className="break-all">{resource.name}</TableCell>
              <TableCell className="frost-text-muted hidden font-mono text-xs break-all sm:table-cell">
                {resource.id}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
};

/** Everything in a namespace, and moving or copying it to another one. */
const NamespaceContents: React.FC<{ appId: string | undefined; name: string }> = ({ appId, name }) => {
  const [moving, setMoving] = useState<{ items: NamespaceResource[]; copying: boolean } | null>(null);

  return (
    <>
      <Contents appId={appId} name={name} onMove={(items, copying) => setMoving({ items, copying })} />
      {/* Not inside the contents: a move may leave those empty before it is finished. */}
      {moving ? <MoveDialog appId={appId} source={name} {...moving} onClose={() => setMoving(null)} /> : null}
    </>
  );
};

export default NamespaceContents;
