import { atom, useAtom } from 'jotai';
import { useEffect } from 'react';

import { isAppReady } from '@/bridge/setup';

const shouldRunSetupAtom = atom(false);
const alreadySetUpAtom = atom(false);

export const useShouldRunSetup = () => {
  const [shouldRunSetup, setShouldRunSetup] = useAtom(shouldRunSetupAtom);
  const [alreadySetUp, setAlreadySetUp] = useAtom(alreadySetUpAtom);

  useEffect(() => {
    // Check, if setup is required
    const checkIsAppReady = async () => {
      return await isAppReady();
    };

    void checkIsAppReady().then((ready) => {
      setAlreadySetUp(ready);
      return setShouldRunSetup(!ready);
    });
  }, [setAlreadySetUp, setShouldRunSetup]);

  return { shouldRunSetup, setShouldRunSetup, alreadySetUp, setAlreadySetUp };
};
