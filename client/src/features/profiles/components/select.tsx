import { useRef, useState } from 'react';

import { useDialog } from '@/features/menu/hooks/use-dialog';
import { useDialogNav } from '@/features/menu/hooks/use-dialog-nav';
import { useCurrentProfile } from '@/features/profiles/hooks/use-current-profile';
import { useProfileMutations } from '@/features/profiles/mutations/use-profile-mutations';
import { useProfiles } from '@/features/profiles/queries/use-profiles';
import { t } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog';
import { Field, FieldGroup } from '@/shared/components/ui/field';
import { Label } from '@/shared/components/ui/label';
import { Popover, PopoverContent, PopoverTrigger } from '@/shared/components/ui/popover';
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@/shared/components/ui/select';
import { cn } from '@/shared/utils/cn';

const focusRing = (highlighted: number | null, index: number): string =>
  cn(
    'focus-visible:ring-0 focus-visible:border-transparent',
    highlighted === index && 'ring-2 ring-primary',
  );

export const SelectProfileDialog = () => {
  const { mode, close } = useDialog();
  const open = mode === 'select-profile';

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="sm:max-w-sm">
        <SelectProfile open={open} />
      </DialogContent>
    </Dialog>
  );
};

/**
 * Mounted anew each time the dialog opens: a profile picked in it earlier must
 * not come back, or Delete removed that one instead of the profile shown.
 */
const SelectProfile = ({ open }: { open: boolean }) => {
  const { data } = useProfiles();
  const currentProfile = useCurrentProfile();
  const { close, setMode } = useDialog();
  const { mutateAsync } = useProfileMutations();

  const [pickedProfile, setPickedProfile] = useState<string | null>(null);
  const newProfile = pickedProfile ?? currentProfile;
  const [deleteConfirmationOpen, setDeleteConfirmationOpen] = useState(false);

  const profiles = data?.profiles ?? [];

  const containerRef = useRef<HTMLDivElement>(null);
  const { focusedIndex } = useDialogNav({
    open: open && !deleteConfirmationOpen,
    itemCount: 5,
    onBack: close,
    containerRef,
    resetOnOpen: false,
  });

  const deleteProfile = async (): Promise<void> => {
    if (typeof newProfile !== 'string' || newProfile === '') {
      setDeleteConfirmationOpen(false);
      return;
    }

    await mutateAsync({ name: newProfile, type: 'delete' });
    setDeleteConfirmationOpen(false);
    close();
  };

  // The question opens outside `containerRef`, out of the arrows' reach.
  const { focusedIndex: confirmIndex } = useDialogNav({
    open: open && deleteConfirmationOpen,
    itemCount: 2,
    onConfirm: (index) => (index === 0 ? setDeleteConfirmationOpen(false) : void deleteProfile()),
    onBack: () => setDeleteConfirmationOpen(false),
  });

  const switchProfile = async (): Promise<void> => {
    if (typeof newProfile !== 'string' || newProfile === '') {
      close();
      return;
    }

    await mutateAsync({ name: newProfile, type: 'switch' });
    close();
  };

  const highlighted = deleteConfirmationOpen ? null : focusedIndex;

  return (
    <div ref={containerRef} className="contents">
      <DialogHeader>
        <DialogTitle>{t('profiles.select.selectProfile')}</DialogTitle>
      </DialogHeader>
      <FieldGroup>
        <Field>
          <Label htmlFor="profile-select">{t('profiles.select.profile')}</Label>
          <Select onValueChange={(profile) => setPickedProfile(profile)} value={newProfile}>
            <SelectTrigger id="profile-select" className={focusRing(highlighted, 0)}>
              <SelectValue placeholder={t('profiles.select.selectAProfile')} />
            </SelectTrigger>
            <SelectContent>
              <SelectGroup>
                <SelectLabel>{t('profiles.select.profile')}</SelectLabel>
                {profiles.map((profile) => (
                  <SelectItem key={profile} value={profile}>
                    {profile}
                  </SelectItem>
                ))}
              </SelectGroup>
            </SelectContent>
          </Select>
        </Field>
      </FieldGroup>
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline" onClick={close} className={focusRing(highlighted, 1)}>
            {t('common.actions.cancel')}
          </Button>
        </DialogClose>
        <Button
          variant="outline"
          onClick={() => setMode('create-profile')}
          className={focusRing(highlighted, 2)}
        >
          {t('profiles.select.createNew')}
        </Button>
        <Popover open={deleteConfirmationOpen} onOpenChange={setDeleteConfirmationOpen}>
          <PopoverTrigger asChild>
            <Button
              variant="destructive"
              onClick={() => setDeleteConfirmationOpen(!deleteConfirmationOpen)}
              className={focusRing(highlighted, 3)}
            >
              {t('common.actions.delete')}
            </Button>
          </PopoverTrigger>

          <PopoverContent side="bottom" align="start" className="w-48">
            <p className="text-sm">{t('profiles.select.areYouSure')}</p>

            <div className="flex gap-2 justify-end">
              <Button
                size="sm"
                variant="outline"
                onClick={() => setDeleteConfirmationOpen(false)}
                className={focusRing(confirmIndex, 0)}
              >
                {t('profiles.select.no')}
              </Button>
              <Button
                size="sm"
                variant="destructive"
                onClick={() => void deleteProfile()}
                className={focusRing(confirmIndex, 1)}
              >
                {t('profiles.select.yes')}
              </Button>
            </div>
          </PopoverContent>
        </Popover>
        <Button
          disabled={newProfile === currentProfile}
          onClick={() => void switchProfile()}
          className={focusRing(highlighted, 4)}
        >
          {t('profiles.select.select')}
        </Button>
      </DialogFooter>
    </div>
  );
};
