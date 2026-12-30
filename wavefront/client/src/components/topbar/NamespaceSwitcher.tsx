import { useGetNamespaces } from '@app/hooks';
import { getNamespacesKey } from '@app/hooks/data/query-keys';
import { sectionListPath } from '@app/lib/namespace';
import { useNamespaceStore } from '@app/store';
import { useQueryClient } from '@tanstack/react-query';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '@wavefront/ui/dropdown-menu';
import { ChevronsUpDown, Layers } from 'lucide-react';
import React, { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';

// Not the name of a namespace.
const ALL = '';
const ALL_LABEL = 'All namespaces';

/** Picks the namespace the app's pages show. Only there where namespaces are enforced. */
const NamespaceSwitcher: React.FC<{ appId: string | undefined }> = ({ appId = '' }) => {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const queryClient = useQueryClient();
  const { data: namespaces = [] } = useGetNamespaces(appId);
  const current = useNamespaceStore((state) => state.apps[appId]);
  const pick = useNamespaceStore((state) => state.pick);
  const asking = useNamespaceStore((state) => state.asking);
  const setAsking = useNamespaceStore((state) => state.setAsking);
  const [open, setOpen] = useState(false);
  // Picked, but not in use yet.
  const [next, setNext] = useState<{ appId: string; name: string | null } | null>(null);
  const listPath = sectionListPath(pathname);

  // Only once an open item's page is gone: it would ask for the item in the new namespace.
  useEffect(() => {
    if (!next || pathname !== listPath) return;
    setNext(null);
    if (next.appId !== appId) return;
    const [namespacesKey] = getNamespacesKey(appId);
    queryClient.removeQueries({ predicate: ({ queryKey: [key, app] }) => app === appId && key !== namespacesKey });
    pick(appId, next.name);
  }, [next, pathname, listPath, appId, queryClient, pick]);

  if (!current?.enforced) return null;

  const handleSelect = (value: string) => {
    const name = value === ALL ? null : value;
    if (name === current.picked) return;
    setNext({ appId, name });
    if (pathname !== listPath) navigate(listPath);
  };

  return (
    <DropdownMenu
      open={open || asking}
      onOpenChange={(value) => {
        setOpen(value);
        if (!value) setAsking(false);
      }}
    >
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label="Select namespace"
          className="bg-frost-glass-strong frost-text dark:border-frost-border flex h-[38px] max-w-[130px] min-w-0 cursor-pointer items-center gap-2 rounded-xl border border-slate-900/10 px-2.5 shadow-[var(--frost-inset-shadow),0_1px_2px_rgb(15_23_42/0.06)] backdrop-blur-[16px] transition-colors outline-none hover:opacity-90 sm:max-w-[220px]"
        >
          <Layers className="frost-text-muted size-4 shrink-0" />
          <span className="min-w-0 flex-1 truncate text-left text-[13.5px] font-semibold">
            {current.picked ?? ALL_LABEL}
          </span>
          <ChevronsUpDown className="frost-text-muted size-3.5 shrink-0" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        sideOffset={8}
        className="frost-dialog border-frost-border ring-frost-border max-h-[min(420px,70dvh)] w-[260px] overflow-y-auto rounded-xl p-1.5 ring-1"
      >
        <DropdownMenuLabel className="frost-text-muted px-2.5 py-2 text-xs font-normal">
          {asking ? 'Pick the namespace to create this in, then try again' : 'Show the things of'}
        </DropdownMenuLabel>
        <DropdownMenuRadioGroup value={current.picked ?? ALL} onValueChange={handleSelect}>
          {[{ name: ALL }, ...namespaces].map(({ name }) => (
            <DropdownMenuRadioItem key={name} value={name} className="frost-text cursor-pointer rounded-md text-[13px]">
              <span className="truncate">{name === ALL ? ALL_LABEL : name}</span>
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
};

export default NamespaceSwitcher;
