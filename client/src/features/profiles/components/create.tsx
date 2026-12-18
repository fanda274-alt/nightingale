import { useRef, useState, type FormEvent } from 'react';

import { useDialog } from '@/features/menu/hooks/use-dialog';
import { useDialogNav } from '@/features/menu/hooks/use-dialog-nav';
import { useProfileMutations } from '@/features/profiles/mutations/use-profile-mutations';
import { t } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog';
import { Field, FieldGroup } from '@/shared/components/ui/field';
import { Input } from '@/shared/components/ui/input';
import { Label } from '@/shared/components/ui/label';
import { cn } from '@/shared/utils/cn';

const NAV_STOPS = [1, 2];

export const CreateProfileDialog = () => {
  const containerRef = useRef<HTMLFormElement>(null);

  const [name, setName] = useState<string | null>(null);

  const { mode, close } = useDialog();
  const { mutateAsync } = useProfileMutations();

  const open = mode === 'create-profile';

  const { focusedIndex, focusSegment } = useDialogNav({
    open,
    itemCount: 3,
    stops: NAV_STOPS,
    onBack: close,
    containerRef,
  });

  const createProfile = async (): Promise<void> => {
    if (typeof name !== 'string' || name === '') {
      close();
      return;
    }

    await mutateAsync({ name, type: 'create' });
    close();
  };

  const submit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    void createProfile();
  };

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="sm:max-w-sm">
        <form ref={containerRef} className="contents" onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>{t('profiles.create.createProfile')}</DialogTitle>
            <DialogDescription>
              {t('profiles.create.justEnterYourProfileNameDescription')}
            </DialogDescription>
          </DialogHeader>
          <FieldGroup>
            <Field>
              <Label htmlFor="profile-name">{t('profiles.create.name')}</Label>
              <Input
                id="profile-name"
                name="name"
                onChange={({ target: { value } }) => setName(value)}
                className={cn(
                  'focus-visible:ring-2 focus-visible:ring-primary focus-visible:border-transparent',
                )}
              />
            </Field>
          </FieldGroup>
          <DialogFooter>
            <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <DialogClose asChild>
                <Button
                  variant="outline"
                  onClick={close}
                  onFocus={() => focusSegment(1, 0)}
                  className={cn(
                    'focus-visible:ring-0 focus-visible:border-transparent',
                    focusedIndex === 1 && 'ring-2 ring-primary',
                  )}
                >
                  {t('common.actions.cancel')}
                </Button>
              </DialogClose>
              <Button
                disabled={typeof name !== 'string' || name === ''}
                type="submit"
                onFocus={() => focusSegment(1, 1)}
                className={cn(
                  'focus-visible:ring-0 focus-visible:border-transparent',
                  focusedIndex === 2 && 'ring-2 ring-primary',
                )}
              >
                {t('profiles.create.create')}
              </Button>
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
};
