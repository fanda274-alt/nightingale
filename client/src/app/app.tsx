import './app.css';

import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { lazy, Suspense, useEffect, type ReactNode } from 'react';
import { BrowserRouter, Routes, Route } from 'react-router';

import { loadInterfaceLanguage } from '@/bridge/remote-control';
import { onEventsReconnected } from '@/bridge/runtime';
import { MenuFocusProvider } from '@/features/menu/providers/menu-focus-context';
import { syncLanguagePreference, useTranslation } from '@/i18n';
import { Toaster } from '@/shared/components/ui/sonner';
import { TooltipProvider } from '@/shared/components/ui/tooltip';
import { TauriAppShell } from '@/shared/components/window/title-bar';
import { useConfig } from '@/shared/config/use-config';
import { REMOTE_LANGUAGE } from '@/shared/query-keys';

import { NavInputProvider } from './providers/nav-input-context';
import { ThemeProvider } from './providers/theme-context';

const queryClient = new QueryClient();

// Events sent while the phone's socket was down (weak Wi-Fi, locked screen)
// are lost: read the queue, progress and options again once it is back.
onEventsReconnected(() => {
  void queryClient.invalidateQueries();
});

// Screens load on first visit. The playback window then never parses the
// library, settings or song finder, and the main window never parses the
// playback screen with three.js and the pitch scoring until a song starts.
const MenuLayout = lazy(async () => ({
  default: (await import('@/features/menu/menu')).MenuLayout,
}));
const LibraryPage = lazy(async () => ({
  default: (await import('@/features/library/library-page')).LibraryPage,
}));
const Playback = lazy(async () => ({
  default: (await import('@/features/playback/playback')).Playback,
}));
const RemoteQueuePage = lazy(async () => ({
  default: (await import('@/features/remote/remote-queue')).RemoteQueuePage,
}));
const SettingsPage = lazy(async () => ({
  default: (await import('@/features/settings/settings')).SettingsPage,
}));
const SongFinderPage = lazy(async () => ({
  default: (await import('@/features/song-finder/song-finder-page')).SongFinderPage,
}));

/** Each lazy screen suspends on its own, so the menu around a screen stays drawn. */
const Screen = ({ children }: { children: ReactNode }) => (
  <Suspense fallback={null}>{children}</Suspense>
);

/**
 * The phone page skips the desktop shell: it has no host config, no window
 * chrome, and no business loading library or playback state.
 */
const isRemoteQueue = (): boolean => window.location.pathname.replace(/\/+$/, '') === '/q';

const InnerWrapper = () => (
  <>
    <MenuFocusProvider>
      <BrowserRouter>
        <TauriAppShell>
          <Routes>
            <Route
              path="/"
              element={
                <Screen>
                  <MenuLayout />
                </Screen>
              }
            >
              <Route
                index
                element={
                  <Screen>
                    <LibraryPage />
                  </Screen>
                }
              />
              <Route
                path="settings"
                element={
                  <Screen>
                    <SettingsPage />
                  </Screen>
                }
              />
              <Route
                path="song-finder"
                element={
                  <Screen>
                    <SongFinderPage />
                  </Screen>
                }
              />
            </Route>
            <Route
              path="/playback"
              element={
                <Screen>
                  <Playback />
                </Screen>
              }
            />
          </Routes>
        </TauriAppShell>
      </BrowserRouter>
    </MenuFocusProvider>
    <Toaster />
  </>
);

/**
 * The phone is served by the LAN router, so it never receives the host's
 * bootstrap payload. Ask for the interface language so the remote reads the
 * same language the host selected.
 */
const RemoteLanguageSync = () => {
  const { data } = useQuery({
    queryKey: REMOTE_LANGUAGE,
    queryFn: loadInterfaceLanguage,
    retry: false,
  });

  useEffect(() => {
    if (data !== undefined) {
      syncLanguagePreference(data);
    }
  }, [data]);

  return null;
};

const RemoteShell = () => (
  <ThemeProvider defaultTheme="dark">
    <RemoteLanguageSync />
    <TooltipProvider>
      <BrowserRouter>
        <Routes>
          <Route
            path="/q"
            element={
              <Screen>
                <RemoteQueuePage />
              </Screen>
            }
          />
        </Routes>
      </BrowserRouter>
      <Toaster />
    </TooltipProvider>
  </ThemeProvider>
);

const ThemeWrapper = () => {
  const { data: config } = useConfig();

  useEffect(() => {
    if (config !== undefined) {
      syncLanguagePreference(config.language);
    }
  }, [config]);

  return (
    <ThemeProvider defaultTheme={config?.dark_mode === false ? 'light' : 'dark'}>
      <TooltipProvider>
        <InnerWrapper />
      </TooltipProvider>
    </ThemeProvider>
  );
};

export const App = () => {
  useTranslation();

  return (
    <NavInputProvider>
      <QueryClientProvider client={queryClient}>
        {isRemoteQueue() ? <RemoteShell /> : <ThemeWrapper />}
      </QueryClientProvider>
    </NavInputProvider>
  );
};
