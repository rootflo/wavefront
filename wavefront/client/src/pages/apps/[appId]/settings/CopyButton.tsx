import { Button } from '@app/components/ui/button';
import { useNotifyStore } from '@app/store';
import { copyToClipboard } from '@app/utils/clipboard';
import { Check, Copy } from 'lucide-react';
import React, { useEffect, useRef, useState } from 'react';

/** An icon button that copies `value`, ticks for a moment, and toasts the outcome. */
const CopyButton: React.FC<{ value: string; label: string }> = ({ value, label }) => {
  const { notifySuccess, notifyError } = useNotifyStore();
  const [copied, setCopied] = useState(false);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timeoutRef.current) clearTimeout(timeoutRef.current);
    },
    []
  );

  const handleCopy = async () => {
    if (!(await copyToClipboard(value))) {
      notifyError('Failed to copy to clipboard');
      return;
    }
    notifySuccess('Copied to clipboard');
    setCopied(true);
    if (timeoutRef.current) clearTimeout(timeoutRef.current);
    timeoutRef.current = setTimeout(() => setCopied(false), 2000);
  };

  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-sm"
      aria-label={label}
      title={label}
      onClick={() => void handleCopy()}
    >
      {copied ? <Check className="size-4 text-emerald-600" /> : <Copy className="frost-text-muted size-4" />}
    </Button>
  );
};

export default CopyButton;
