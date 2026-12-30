import { useCreateNamespace, useUpdateNamespace } from '@app/hooks';
import { DEFAULT_NAMESPACE } from '@app/lib/namespace';
import { NamespaceItem } from '@app/types/namespace';
import { Button } from '@wavefront/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@wavefront/ui/dialog';
import { Input } from '@wavefront/ui/input';
import React, { useEffect, useState } from 'react';
import { useParams } from 'react-router';

const NAME_PATTERN = /^[a-zA-Z0-9][a-zA-Z0-9_-]*$/;

interface NamespaceFormDialogProps {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  /** The namespace to edit; null to create one. */
  namespace: NamespaceItem | null;
}

const NamespaceFormDialog: React.FC<NamespaceFormDialogProps> = ({ isOpen, onOpenChange, namespace }) => {
  const { app } = useParams<{ app: string }>();
  const createNamespace = useCreateNamespace(app);
  const updateNamespace = useUpdateNamespace(app);

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');

  useEffect(() => {
    if (!isOpen) return;
    setName(namespace?.name ?? '');
    setDescription(namespace?.description ?? '');
  }, [isOpen, namespace]);

  const isRenamable = namespace?.name !== DEFAULT_NAMESPACE;
  const isNewName = name !== namespace?.name;
  const nameError =
    isNewName && name && !NAME_PATTERN.test(name)
      ? 'Use letters, digits, hyphens and underscores, starting with a letter or digit'
      : '';

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!name || nameError || createNamespace.isPending || updateNamespace.isPending) return;
    const callbacks = { onSuccess: () => onOpenChange(false) };
    const changes = { description: description.trim() || null };
    if (namespace) {
      const data = isNewName ? { name, ...changes } : changes;
      updateNamespace.mutate({ name: namespace.name, data }, callbacks);
    } else createNamespace.mutate({ name, ...changes }, callbacks);
  };

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>{namespace ? 'Edit Namespace' : 'Create Namespace'}</DialogTitle>
          <DialogDescription>
            {!isRenamable
              ? 'The name of this one cannot be changed.'
              : namespace
                ? 'After a rename, workflows, addresses and requests with the old name keep working.'
                : 'The name can be changed later.'}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="space-y-5">
          <div>
            <label htmlFor="namespace-name" className="frost-text mb-1 block text-sm font-medium">
              Name{isRenamable && <span className="text-red-500">*</span>}
            </label>
            <Input
              id="namespace-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="acme"
              disabled={!isRenamable}
              autoComplete="off"
            />
            {nameError && <p className="mt-1 text-xs text-red-500">{nameError}</p>}
          </div>

          <div>
            <label htmlFor="namespace-description" className="frost-text mb-1 block text-sm font-medium">
              Description
            </label>
            <Input
              id="namespace-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Optional description"
            />
          </div>

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button
              type="submit"
              loading={createNamespace.isPending || updateNamespace.isPending}
              disabled={!name || !!nameError}
            >
              {namespace ? 'Save Changes' : 'Create Namespace'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
};

export default NamespaceFormDialog;
