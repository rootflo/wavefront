import { Alert, AlertDescription, AlertTitle } from '@app/components/ui/alert';
import { Button } from '@app/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@app/components/ui/dialog';
import { CreatedHmacKey } from '@app/types/payload-encryption';
import { AlertTriangle } from 'lucide-react';
import React from 'react';
import CopyButton from './CopyButton';

interface CreatedKeyDialogProps {
  /** The key just created, with its secret; null when closed. */
  created: CreatedHmacKey | null;
  onClose: () => void;
}

const Field: React.FC<{ label: string; value: string }> = ({ label, value }) => (
  <div>
    <p className="frost-text mb-1 text-sm font-medium">{label}</p>
    <div className="frost-control ring-frost-border flex items-center gap-2 rounded-md py-1 pr-1 pl-3 ring-1">
      <code className="frost-text min-w-0 flex-1 font-mono text-[13px] break-all">{value}</code>
      <CopyButton value={value} label={`Copy ${label.toLowerCase()}`} />
    </div>
  </div>
);

/** Shows a new key's secret, the one time the API returns it. */
const CreatedKeyDialog: React.FC<CreatedKeyDialogProps> = ({ created, onClose }) => (
  <Dialog open={created !== null} onOpenChange={(open) => !open && onClose()}>
    {/* A stray click outside must not throw the secret away: closing takes the button, the X or Esc. */}
    <DialogContent className="sm:max-w-xl" onInteractOutside={(event) => event.preventDefault()}>
      <DialogHeader>
        <DialogTitle>API key created</DialogTitle>
        <DialogDescription>
          Give both values to the client that signs or encrypts requests. Store the secret somewhere safe.
        </DialogDescription>
      </DialogHeader>

      <Alert variant="destructive">
        <AlertTriangle className="h-4 w-4" />
        <AlertTitle>Copy the secret now</AlertTitle>
        <AlertDescription>
          This is the only time the client secret is shown. It can't be retrieved later; if it's lost, create a new key.
        </AlertDescription>
      </Alert>

      {created && (
        <div className="space-y-4">
          <Field label="Client key" value={created.client_key} />
          <Field label="Client secret" value={created.client_secret} />
        </div>
      )}

      <DialogFooter>
        <Button type="button" onClick={onClose}>
          I've saved the secret
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
);

export default CreatedKeyDialog;
