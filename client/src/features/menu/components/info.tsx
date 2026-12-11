import { useRef } from 'react';

import { openUrl } from '@/bridge/opener';
import { useDialog } from '@/features/menu/hooks/use-dialog';
import { useDialogNav } from '@/features/menu/hooks/use-dialog-nav';
import { t } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog';
import { Separator } from '@/shared/components/ui/separator';
import { Table, TableBody, TableCell, TableRow } from '@/shared/components/ui/table';
import { cn } from '@/shared/utils/cn';

import { version } from '../../../../package.json';

const DiscordIcon = (props: React.SVGProps<SVGSVGElement>) => (
  <svg viewBox="0 0 24 24" fill="currentColor" {...props}>
    <path d="M20.317 4.37a19.791 19.791 0 0 0-4.885-1.515.074.074 0 0 0-.079.037c-.21.375-.444.864-.608 1.25a18.27 18.27 0 0 0-5.487 0 12.64 12.64 0 0 0-.617-1.25.077.077 0 0 0-.079-.037A19.736 19.736 0 0 0 3.677 4.37a.07.07 0 0 0-.032.027C.533 9.046-.32 13.58.099 18.057a.082.082 0 0 0 .031.057 19.9 19.9 0 0 0 5.993 3.03.078.078 0 0 0 .084-.028 14.09 14.09 0 0 0 1.226-1.994.076.076 0 0 0-.041-.106 13.107 13.107 0 0 1-1.872-.892.077.077 0 0 1-.008-.128 10.2 10.2 0 0 0 .372-.292.074.074 0 0 1 .077-.01c3.928 1.793 8.18 1.793 12.062 0a.074.074 0 0 1 .078.01c.12.098.246.198.373.292a.077.077 0 0 1-.006.127 12.299 12.299 0 0 1-1.873.892.077.077 0 0 0-.041.107c.36.698.772 1.362 1.225 1.993a.076.076 0 0 0 .084.028 19.839 19.839 0 0 0 6.002-3.03.077.077 0 0 0 .032-.054c.5-5.177-.838-9.674-3.549-13.66a.061.061 0 0 0-.031-.03zM8.02 15.33c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.956-2.419 2.157-2.419 1.21 0 2.176 1.095 2.157 2.42 0 1.333-.956 2.418-2.157 2.418zm7.975 0c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.955-2.419 2.157-2.419 1.21 0 2.176 1.095 2.157 2.42 0 1.333-.946 2.418-2.157 2.418z" />
  </svg>
);

const attributions = [
  { name: 'menu.info.attributions.videoBackgrounds', value: 'Pixabay (pixabay.com)' },
  { name: 'menu.info.attributions.lyricsData', value: 'LRCLIB (lrclib.net)' },
  {
    name: 'menu.info.attributions.stemSeparation',
    value: 'UVR — MIT / Demucs by Meta Research — MIT',
  },
  {
    name: 'menu.info.attributions.speechRecognition',
    value: 'WhisperX / OpenAI Whisper, NVIDIA Parakeet',
  },
  {
    name: 'menu.info.attributions.forcedAlignment',
    value: 'WhisperX, torchaudio, Qwen3-ForcedAligner',
  },
  {
    name: 'menu.info.attributions.cjkRomanization',
    value: 'fugashi, pypinyin, hangul-romanize, ToJyutping',
  },
] as const;

export const InfoDialog = () => {
  const { mode, close } = useDialog();

  const containerRef = useRef<HTMLDivElement>(null);

  const open = mode === 'about';

  const { focusedIndex } = useDialogNav({
    open,
    itemCount: 2,
    onBack: close,
    containerRef,
  });

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="sm:max-w-lg">
        <div ref={containerRef} className="contents">
          <DialogHeader>
            <DialogTitle className="text-2xl">Nightingale</DialogTitle>
            <p className="text-sm text-muted-foreground">
              {t('menu.info.karaokeFromYourMusicLibrary')}
            </p>
            <div className="flex items-center gap-1">
              <Button
                variant="ghost"
                size="icon-sm"
                onClick={() => void openUrl('https://discord.gg/68Vgng9vYp')}
                className={cn(
                  'focus-visible:ring-0 focus-visible:border-transparent',
                  focusedIndex === 0 && 'ring-2 ring-primary',
                )}
              >
                <DiscordIcon className="size-4" />
              </Button>
            </div>
            <div className="text-sm text-muted-foreground">
              <p>{t('menu.info.versionValue1', { value1: version })}</p>
              <p>{t('menu.info.licenseGpl30OrLater')}</p>
            </div>
          </DialogHeader>
          <Separator />
          <div className="space-y-2">
            <h4 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
              {t('menu.info.attributions')}
            </h4>
            <Table>
              <TableBody>
                {attributions.map((attr) => (
                  <TableRow key={attr.name}>
                    <TableCell className="text-muted-foreground">{t(attr.name)}</TableCell>
                    <TableCell className="font-medium">{attr.value}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={close}
              className={cn(
                'focus-visible:ring-0 focus-visible:border-transparent',
                focusedIndex === 1 && 'ring-2 ring-primary',
              )}
            >
              {t('common.actions.close')}
            </Button>
          </DialogFooter>
        </div>
      </DialogContent>
    </Dialog>
  );
};
