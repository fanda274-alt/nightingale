import { useRef } from 'react';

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
    itemCount: 1,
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
                focusedIndex === 0 && 'ring-2 ring-primary',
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
