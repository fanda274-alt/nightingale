import { CheckIcon, CopyIcon } from 'lucide-react';
import { useEffect, useState } from 'react';
import { toast } from 'sonner';

import { t, useLocale } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import { PopoverHeader, PopoverTitle } from '@/shared/components/ui/popover';
import { Separator } from '@/shared/components/ui/separator';
import { failureSummary } from '@/shared/utils/failure-summary';

const COPY_FEEDBACK_MS = 1500;

export function FailureLog({ message }: { message: string }) {
  const [copied, setCopied] = useState(false);
  // The analyzer's readable reason comes first; the traceback below it stays
  // whole for copying into a bug report.
  const summary = failureSummary(message, useLocale() === 'ko');

  useEffect(() => {
    if (!copied) {
      return undefined;
    }

    const id = setTimeout(() => setCopied(false), COPY_FEEDBACK_MS);
    return () => clearTimeout(id);
  }, [copied]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(message);
      setCopied(true);
    } catch {
      toast.error(t('library.songStatus.copyFailureLogFailed'));
    }
  };

  return (
    <>
      <PopoverHeader className="flex-row items-center justify-between gap-2">
        <PopoverTitle>{t('library.songStatus.failureTitle')}</PopoverTitle>
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={() => void copy()}
          aria-label={t('library.songStatus.copyFailureLog')}
          title={t('library.songStatus.copyFailureLog')}
        >
          {copied ? <CheckIcon /> : <CopyIcon />}
        </Button>
      </PopoverHeader>
      <Separator />
      {summary !== undefined && <p className="text-sm">{summary}</p>}
      <pre className="max-h-48 overflow-auto rounded-md bg-muted/60 p-2 font-mono text-[0.65rem] leading-relaxed whitespace-pre-wrap break-words select-text">
        {message}
      </pre>
    </>
  );
}
