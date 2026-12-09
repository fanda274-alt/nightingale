import { SearchIcon } from 'lucide-react';
import { useCallback, useEffect } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { useMenuFocus } from '@/features/menu/providers/menu-focus-context';
import { t } from '@/i18n';
import {
  SidebarGroup,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from '@/shared/components/ui/sidebar';
import { useIsMobile } from '@/shared/hooks/use-is-mobile';
import { cn } from '@/shared/utils/cn';

const SONG_FINDER_PATH = '/song-finder';

type SongFinderLinkProps = {
  focusedSidebarIndex: number;
  registerCallback: (callback: (() => void) | null) => void;
};

export const SongFinderLink = ({ focusedSidebarIndex, registerCallback }: SongFinderLinkProps) => {
  const navigate = useNavigate();
  const location = useLocation();
  const { setOpen } = useSidebar();
  const isMobile = useIsMobile();
  const { focus } = useMenuFocus();

  const openSongFinder = useCallback(() => {
    if (isMobile) {
      setOpen(false);
    }
    void navigate(SONG_FINDER_PATH);
  }, [isMobile, navigate, setOpen]);

  useEffect(() => {
    registerCallback(openSongFinder);
    return () => registerCallback(null);
  }, [openSongFinder, registerCallback]);

  const isFocused =
    focus.active && focus.panel === 'sidebar' && focus.sidebarIndex === focusedSidebarIndex;

  return (
    <SidebarGroup className="pb-0">
      <SidebarMenu>
        <SidebarMenuItem>
          <SidebarMenuButton
            data-sidebar-nav-index={focusedSidebarIndex}
            isActive={location.pathname === SONG_FINDER_PATH}
            className={cn(
              'hover:ring-primary',
              isFocused && 'ring-2 ring-primary bg-sidebar-accent',
            )}
            onClick={openSongFinder}
          >
            <SearchIcon className="size-4 shrink-0" />
            {t('songFinder.menuItem')}
          </SidebarMenuButton>
        </SidebarMenuItem>
      </SidebarMenu>
    </SidebarGroup>
  );
};
