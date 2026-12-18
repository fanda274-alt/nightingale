import type { PitchSeriesSource } from '@/features/playback/lib/pitch/series-store';
import type { PlayerColor } from '@/shared/player-colors';

/**
 * What the pitch graph and the pitch-guide background need of one player.
 * Scores are left out: they change several times a second while someone sings,
 * and the canvases read each live series through its own subscription.
 */
export type PitchPlayer = {
  id: string;
  color: PlayerColor;
  micReady: boolean;
  pitchSeries: PitchSeriesSource;
};

export function pitchPlayers(players: readonly PitchPlayer[]): PitchPlayer[] {
  return players.map(({ id, color, micReady, pitchSeries }) => ({
    id,
    color,
    micReady,
    pitchSeries,
  }));
}

export function samePitchPlayers(a: readonly PitchPlayer[], b: readonly PitchPlayer[]): boolean {
  return (
    a.length === b.length &&
    a.every(
      (player, index) =>
        player.id === b[index].id &&
        player.color === b[index].color &&
        player.micReady === b[index].micReady &&
        player.pitchSeries === b[index].pitchSeries,
    )
  );
}
