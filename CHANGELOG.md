# Changelog

All notable changes to Nightingale are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The release pipeline (`.github/workflows/release.yml`) extracts the section
matching the pushed tag (e.g. `v0.6.0` -> `## [0.6.0]`) and uses it as the
GitHub Release body. If a section is missing the release is still created
with a fallback body, but ideally every tagged version has its own entry
below.

## [Unreleased]

### Features

- Settings has a new AI tab that lists the AI models that split, transcribe and time your songs. When a newer version that was tried on songs becomes available, the tab is marked and one press downloads it, without a new installer: the download can be stopped and carries on where it was, every file is checked before the new version is used, and you can go back to the previous one at any time. The first one offered is Qwen3 ForcedAligner Ultra for the "Qwen" lyric timing option, which started Korean lines closer to the singing on the test songs.
- Lyric colouring follows the singing more closely. Each word now finishes colouring when the singer stops (read from the vocal track) instead of racing ahead on held notes or crawling through the pause after a line, and Korean words colour syllable by syllable, so a held last syllable no longer slows down the ones before it. A word before an instrumental break no longer goes on filling through it. Songs need their lyrics timed again (re-analysis) to pick this up.
- Lyrics are now looked up by song title first and only timed against the singing, instead of being recognized from the audio. Music video titles such as "Good Day(좋은 날)" by "IU(아이유)" are searched under each of their names, the result must be the same song at about the same length, and when its line timings fit the file they guide the timing. Korean or Japanese lyrics pick the matching timing model even when a song opens in English. Speech recognition is used only when no lyrics are found.
- The Update and Donate items were removed from the profile menu, and the app no longer checks for or installs updates on its own.
- Added support for multiple song sources: combine a local folder with Plex, Jellyfin, and Navidrome, with per-source status and filtering while duplicate tracks stay separate.
- Added French as an interface language.
- Added Korean as an interface language.
- Added Find Songs, a new menu for building your karaoke library from YouTube. Type a song, say it out loud, or paste a whole list, and Nightingale downloads the best match into your music folder and gets it ready to sing. Songs come with their official music video by default, so it plays behind the lyrics; when a song has no music video it is saved as audio and sings over your usual background. Songs you already have are skipped, and if the wrong video was picked you can swap it for another result. Songs still waiting when you close Nightingale carry on the next time it starts, and if a song's analysis fails you can open its failure log right from the list. You can also pick TJ karaoke videos: they are ready to sing right away without analysis, with the lyrics shown in the video and no score, and a song whose analysis failed offers its TJ version with one click. The page works with a keyboard or gamepad too.
- Singing is now scored for rhythm as well as pitch. Coming in on time at the start of each phrase and resting where the song rests earn a rhythm score, and the total blends pitch (70%) and rhythm (30%). The live score and the results screen show both. Songs without separated vocals are scored on pitch alone, and scores saved before this change were pitch-only.
- Added an experimental "Wav2Vec2-BERT Two-Pass Alignment" lyric timing option for English songs. It splits each song at natural pauses and re-times each chunk with a second model, falling back to the usual WhisperX timing wherever that model isn't confident or a song has no safe pause structure.
- Playback now has matching sliders for overall volume and guide vocals, plus pickers for microphone, background theme and video flavor, a monitor toggle, and a play/pause button, shown compactly with a single click to reveal the full controls and another to hide them for an uncluttered screen, with Nightingale remembering which of the three you left them in, with keyboard shortcuts shown as key caps beside each control. On touch screens these replace the old block of large on-screen buttons. Your choices carry over to future songs, and overall volume also controls the final score sound.
- Songs in `.aiff` and `.aif` files are now picked up from your library like any other audio format.
- Songs now carry a genre, read from file tags or the source library (Jellyfin/Navidrome/Plex) when available. The library sidebar gets a new Genres section, and genre is a filter alongside artist and album.
- A failed analysis status badge now opens the failure log so you can read and copy the details. The log shows the analyzer's own error output, including FFmpeg's message and a CUDA out-of-memory traceback, instead of a generic “CUDA out of memory”.
- Settings has a new Log tab that shows the application log live, so you can watch what Nightingale is doing while a song is analyzed or an error happens. Self-hosted servers now also write `nightingale.log` to their data folder instead of logging to the container output only.
- Move songs to another computer in one file. Pick songs in the library and export them as a single song pack, then import it on the other computer: songs arrive already analyzed, with their lyrics, separated vocals, and videos, and are ready to sing without analyzing again. Songs the other computer already has are skipped, songs it has but never analyzed get the analysis from the pack, and a brand-new install can import straight from its empty library.
- Settings › Analysis can now pick the beam and batch size for you. Nightingale checks the processor, memory and graphics card and shows what suits this PC; turn it off to choose them yourself. New installs start with it on, and values you already chose stay as they are until you turn it on.
- A song whose title and artist show the wrong way round can be put right with “Swap title and artist” in its details. The names stay that way after a metadata refresh, when the file is moved, and when the song goes to another PC in a song pack.

### Improvements

- Lyrics are easier to read: sung words fill in with color from left to right like a karaoke machine, words still to sing stay bright white with a shadow, the next line is clearer, lyrics can grow larger, and the pitch graph is taller.
- A small blue hint now appears on the profile picture and next to “Re-run Setup” for existing installs that should re-run setup to pick up the new analysis optimizations. It disappears for good once setup is run again.
- On computers without a dedicated graphics card, Nightingale now starts with lighter analysis settings, so songs are analyzed faster and are less likely to fail on modest PCs. Settings you already changed are kept.
- Playback now requests a screen wake lock while a song is actively playing, so mobile and desktop browsers stop dimming or locking the screen mid-song. The lock releases on pause, on song end, and when the tab is backgrounded, and is re-requested automatically once the tab is visible again while still playing. No effect where the browser doesn't support the Wake Lock API. Check [caniuse](https://caniuse.com/wake-lock) for capabilities.
- Korean, Japanese and Chinese songs downloaded from YouTube with decorated titles, such as "… / Lyrics / 가사" or "… | K-pop", find their lyrics more often. When no lyrics were found before analysis, Nightingale searches LRCLIB and NetEase again with more spellings of the title and singer, and uses a result only when its words match what is sung. The search is light on mobile data, is skipped for songs sung in other languages, gives up quickly when offline, never replaces lyrics you saved yourself, and is skipped by "Transcribe only". Lyrics it found are still used when a PC low on memory retries the song with lighter settings, and word-timed results are used too instead of being dropped.

### Fixes

- Re-running setup now installs the Wav2Vec2-BERT two-pass alignment modules, so selecting that lyric timing option no longer fails with `ModuleNotFoundError`.
- Setup now downloads FFmpeg from GitHub mirrors for Linux and Windows, so the bundled tools arrive much faster than the old slow static-build host. macOS keeps its signed Evermeet build, updated to FFmpeg 9.1.
- Lyric lines now scale with viewport width and balance wrapped lines, so medium-length sentences no longer strand their last word on a new line.
- The desktop window bar stays visible and usable while the setup wizard or the small-screen sidebar menu is open, and it no longer takes up space over the playback screen.
- The phone queue link now keeps the same address across launches, so a QR code scanned earlier keeps working. A phone that scans a new code is also no longer turned away as "remote link is not valid" because of a cookie left from an earlier code.
- The Python analyzer now stops itself after a few idle minutes instead of staying in memory until Nightingale closes. It also exits with Nightingale, even when a song is still being analyzed or the app closes unexpectedly, so no analyzer process is left behind. A stalled analysis is reported as a failure instead of waiting forever, but a PC that went to sleep in the middle of an analysis or a song download carries on after it wakes up. On Windows this no longer risks stalling a running analysis.
- Songs that play over their original mix, such as ones with lyrics you provided or TJ karaoke videos, now retry key detection the next time Nightingale starts if it was interrupted, so their key and tempo controls no longer stay locked.
- Apple Silicon Macs now release analyzer memory after each song instead of holding it until Nightingale closes.
- Transcription on machines without an NVIDIA GPU now loads Whisper in 8-bit instead of 32-bit, using about a quarter of the memory and analyzing several times faster.
- The Whisper model and voice-activity detector are now released from the GPU as soon as transcription finishes, so forced alignment no longer runs out of memory and falls back to a slow CPU pass on mid-size GPUs.
- Stem separation now actually uses the NVIDIA GPU on machines with an NVIDIA card, instead of silently falling back to CPU because two ONNX Runtime installs were clobbering each other.
- `.nge` exports of songs that play over a music video or TJ karaoke video now include the video, so they play with it again after import.
- The first-run setup can be driven with the arrow keys and Enter: the arrows move between the buttons on every step, and Enter on the welcome screen continues instead of quitting Nightingale.
- Settings, singer profiles and scores are no longer reset when their file is briefly locked by a virus scanner or backup tool while Nightingale reads it; the file is read again, and if it still can't be read nothing is saved over it. A data or cache folder you chose is no longer swapped for the default at that moment, and Find Songs also no longer swaps your music folder for `Music/노래방`, removing your songs from the library, while the settings file can't be read.
- Opening Nightingale again while it is still starting, or after moving its data folder in setup, no longer runs a second copy that analyzes and downloads the same songs twice.
- A TJ karaoke video found for a song with mostly English lyrics is no longer thrown away as unreadable, so its timing can still be used once the song's language is known.
- Separated vocal and instrumental tracks are written to disk before they get their final name, so a power cut right after can no longer leave a broken track that later analyses keep reusing.
- Lyrics are found on NetEase again: its old search address had started answering with an encrypted reply, so every Korean song lost that source. One odd entry among its results no longer hides the others.
- Another singer's song of the same name (e.g. "감기" by BEVY MACO for 이기찬's "감기") is no longer picked on its own when the singer is named in Latin letters that cannot spell the tagged Korean name; it is only listed.
- A Korean title written with spaces is also searched with them removed, so "눈물 샤워" finds lyrics listed as "눈물샤워".
- Correct line timings from LRCLIB are no longer thrown away as "another version of the song" when a repeated chorus also fits a few seconds off; the whole-song alignment that followed left lines squeezed or missing (often around the first chorus) and up to tens of seconds off.
- Line timings from LRCLIB are now also used for a music video that starts later than the album version, moved to where the singer sings. For slow songs with long notes they used to be thrown away, which could leave the first and last lines up to 8 seconds off.
- Line timings from LRCLIB are no longer thrown away for songs whose singing hardly ever pauses (held notes, long reverb). When the pauses can't confirm them, they are compared with where the words were heard, and used if most lines agree, also when an interlude is longer than on the album. Without them a few lines around an interlude could end up 10 to 30 seconds from where they are sung.
- A line whose words were bunched up at its end now starts at its LRCLIB line timing. It could light up 1 to 6 seconds late and rush by where the singing goes on without a pause, most often on PCs too small for Qwen lyric timing. The same goes for a short line sung twice in a row whose first time was lit up at the second.
- Lyrics no longer start up to 14 seconds late when the first lines are sung quietly or very short and the LRCLIB line timings don't fit the song: the opening lines used to be squeezed in with the first loud one.
- The sentence data word alignment needs (NLTK punkt_tab) is downloaded during setup and checked before alignment, so a song analysed while offline no longer fails at the very end with a bare "LookupError". A copy a power cut left cut short or empty is downloaded again instead of failing every song.
- Songs waiting to be analyzed are no longer dropped from the queue when the power goes off just as Nightingale starts. Lyrics you saved, or a realign you asked for, that were still waiting behind another song are now timed after the next start instead of being forgotten.
- A full disk or a briefly locked file at startup can no longer leave a broken analyzer file behind that makes every analysis fail.
- A song downloaded or imported while the library folder is being scanned is no longer removed by that scan, and no longer keeps the other new songs of that scan out of the library.
- The Find Songs download list is no longer wiped when a virus scanner or backup tool briefly locks its file at startup.
- Nightingale no longer downloads a TJ karaoke video it can't use, such as for lyrics that are mostly English or romanized, saving mobile data.
- Lyrics timed from a TJ karaoke video no longer drop a word at the very start or end of a line, like an opening "Yeah" or a closing ad-lib, and no longer stretch one over an instrumental break.
- On PCs with limited memory, songs longer than 12 minutes now get a clear "too long" message right away instead of slowing the PC to a crawl for hours.
- Singing with the pitch graph or pitch-guide background no longer redraws them on every score change, so playback stays smoother on low-power PCs.
- The light analysis settings prompt now describes the vocal separator correctly, and remote and gamepad focus moves through it from top to bottom.
- Settings, library sources, backgrounds, profiles and scores that can't be saved now show an error instead of looking saved and disappearing after a restart, and the Settings page and playback controls go back to the saved value. A background whose removal can't be saved keeps its picture, and one that can't be added leaves no copy behind.
- Choosing a new data folder in setup no longer deletes the old one when the new location can't be saved.
- Pressing Export twice no longer starts two exports of the same song.
- With a remote or gamepad you can now type a new profile's name, press Enter to create it, and move between the name and the buttons with the arrow keys. The custom background form's fields work the same way.
- Find Songs now works with the arrow keys: they move between every button, tab and field, including Retry when you're offline. After a dialog closes, or a button you pressed goes away, the highlight comes back to where you were instead of jumping to the top, and Escape no longer leaves the page at that moment.
- In Settings › General, Enter on a remote or gamepad now acts on the highlighted button: it no longer resets every setting from the microphone test's Play button, and Restore defaults and Close do what they say.
- Full reanalysis, Analyze with AI and Delete cache now ask before they delete a song's analysis, for one song or for the whole list, so one stray press of Enter no longer leaves songs unplayable or throws away lyrics you added.
- In the lyrics editor, Escape on a remote or gamepad now leaves the text box instead of closing the editor and throwing away your changes, so the arrows can reach Save.
- The playback queue can now be reordered with a remote or the arrow keys: Enter on a song's handle picks it up, Up and Down move it, Enter puts it down and Escape puts it back. Trying this no longer removes a song from the queue.
- When the connection drops while a model this analysis needs is downloading, the song now says to connect to the internet once and analyze it again, instead of showing a raw download error.
- Analyzing without internet, or on a hotspot that is connected but passes nothing on, no longer waits over a minute at 80 % for every song, or for ever: models that are already on this PC are used right away.
- “Rescan library” now says so when the library folder can't be found, such as on a USB drive that isn't plugged in, instead of doing nothing.
- Lyrics pasted or loaded from a Mac no longer show every Korean syllable twice.
- Cancelling a song while it is still looking up its lyrics or TJ video no longer makes the next song restart the analyzer and run with its lightest settings, and pressing Analyze again right after the cancel now queues the song instead of doing nothing. A cancel pressed just as a song finishes no longer swallows the next analysis of that song.
- Analysis on PCs without an NVIDIA graphics card no longer crashes with large batch sizes. They are no faster there, so Nightingale uses a smaller one that suits the processor.
- With Qwen lyric timing, lines now come much closer to when they are sung. In one go over a whole song, Qwen put lines up to 45 seconds off and made others flash by unseen, mostly from a repeated chorus on. WhisperX now finds the lines first, and Qwen times them in parts of up to half a minute, which takes a little longer. PCs with little memory use WhisperX alone, because Qwen needs more than they have. Korean words still colour syllable by syllable where the two agree on when a word is sung. Songs already analyzed need “Realign” once.
- Timing the lyrics of a whole song on a PC without an NVIDIA graphics card now needs less than half the memory. It could take up to 19 GB, leaving a Windows PC with 32 GB almost none. The timing stays the same.
- With Qwen lyric timing and lyrics that come with line times, lines no longer start up to a second early, or a few seconds late when they open with long held notes. Korean words now colour syllable by syllable there too. Timing such a song takes a little longer, and songs already analyzed need “Realign” once.
- The last lines of a song are no longer left out when the analyzer times them after the end of the song.
- The first and last words of a song are no longer cut off or squeezed together when the singer takes a breath between them and the rest.
- For songs without lyrics, a phrase the speech recognition got stuck on is written only as often as it can be sung there and no longer moves the lines after it. A word no longer keeps colouring through a long pause, and a short line next to an instrumental break no longer comes up with the line on the other side of it.
- Lyrics the analyzer finds online for a song by itself now keep the lines marked with who sings them, like “남: …” and “여: …”.
- The analyzer no longer sends anonymous usage data to the makers of its voice detection.
- Escape on a remote, gamepad or keyboard now closes the open song details or queue first instead of asking to quit Nightingale, and in Find Songs it leaves the text field with the text kept instead of doing nothing.
- “Previous line” and “next line” no longer get stuck on lyric lines that start at the same moment, with the buttons, the remote and the phone.
- New Find Songs downloads get cleaner names: words such as “Lyrics / 가사”, “{가사}” or “| K-pop” are left out, and a video called “'title' - singer” no longer swaps the two. For a song saved with the two swapped, its lyrics and TJ karaoke video are now found as well.
- With a remote or the arrow keys, Enter after an analysis ends now starts the song instead of slowing it down, and the highlight in Settings no longer jumps to another button, such as Restore defaults, when options appear or disappear.
- When the analyzer crashes on a song, the failure log now says so in your language, with the exit code and its last output. “Analyze automatically” no longer tries that song again at every start; choose Analyze on the song to try it again.
- The log of the previous run is kept as `nightingale.previous.log` next to `nightingale.log`, so a crash can still be looked into after a restart.
- “Re-run Setup” can be left again: Escape or Cancel closes it when Nightingale is already set up, and it opens on Cancel, so a double press on a remote no longer starts a new setup. A repeated setup that failed, such as without internet in the car, can be left as well, so songs prepared before can still be sung.
- Find Songs also recognises a song you already have when only one of the two titles names a featured singer, and a second song of the same title is listed as “봄날” instead of “봄날 (2)”.
- On Windows, cancelling a song now stops the analyzer at once. It used to work on for up to two minutes, so the next song and “Re-run Setup” had to wait, and a song whose lyrics were being timed again looked unanalyzed until then.
- At every start the library is now written into its main file, `songs.db`. Before, small libraries lived only in the file next to it: a backup of `songs.db` alone was empty, and one damaged spot could lose every song.
- A power cut right after a song was downloaded or analyzed no longer takes that change back, which left the song file in the folder but the song missing from the library.
- Importing a song pack with a song this PC is just analyzing, or failed to analyze, now always brings the words and timing from the pack. Before, the PC’s own result or the lyrics it had found could win. Importing again after a power cut no longer names a song “(2)” or leaves half of its file in the music folder.
- Moving the data folder in setup no longer disconnects paired phones, and a printed QR code keeps working.
- A song keeps its key, tempo and swapped names when its music folder is moved or copied elsewhere and chosen again.
- Two files with the same content keep their own titles; analyzing or refreshing one no longer renames the other.
- Picking another result for a downloaded song no longer deletes the song first. The old one stays, ready to sing, until the new video has been downloaded and added to the library; if the download fails or is cancelled, nothing is lost. The old one no longer comes back when its file was still in use, its open details close, and a playback queue that still holds it goes on to the next song instead of getting stuck.
- Fetching lyrics again no longer loses the ones a song already has. When the lyrics sites can’t be reached, or have nothing for the song, it keeps its lyrics and timing and says so. Only lyrics that are not in the language you chose with “Change language” still give way to a new transcription.
- A song queued more than once, or played from the library after the queue changed its key or tempo, now plays in the key and tempo you chose.
- When a song can’t be played in the separate playback window, the window shows why and closes, instead of turning into a second library where later songs no longer started.
- Find Songs: with “Download the ★ result right away” on, the song is now also downloaded when you leave the page or switch the tab while the search is still running. Pressing “Retry” twice no longer shows an error.
- The desktop and playback windows always open at a usable size, completely on the screen. Closing Nightingale while it is minimized or in full screen no longer saves that size as the window size (a minimized one opened as a tiny strip from then on), and a size larger than the screen, also the first one on a screen set to 150 %, is made to fit.
- After using the seek bar or a volume slider in the player with the mouse, Escape, Enter and the arrow keys work again at once instead of staying with the slider.
- Turning the guide vocals off and on with G brings back the volume you had set instead of 30 %.
- Very fast lyric lines stay whole when they fit on the screen, instead of flashing by in halves too short to read.
- The phone page also searches for a single Hangul syllable, so songs with a one-syllable title can be found.
- The phone page notices when the PC was gone from the hotspot for a while and shows the current queue again without a reload. Its buttons now say when the PC can’t be reached instead of doing nothing.
- Setup that was cut off while installing, by a power cut, a full disk or closing the app, repairs itself when it is run again. Until now packages left half written or damaged counted as installed, or came back from the download cache, so analysis or Find Songs kept failing.
- Downloads of the large analysis models continue where they stopped after the app is closed or the connection drops, instead of starting over.
- Korean, Japanese and Chinese songs with an English chorus are no longer transcribed as English, which lost most of their verses.
- A romanization under each Korean line of pasted lyrics is left out, as it already was for lyrics found online, so every line is no longer timed twice. In both, English lines sung between the Korean ones now stay.
- “Delete” in the profile picker deletes the profile shown. It could delete one picked there earlier, along with its scores, or do nothing right after the start. Its “Yes” and “No” can be reached with a remote or gamepad.
- In the lyrics editor, clicking beside the window no longer throws away your changes, and Escape goes to Cancel first.
- “Change language” starts from the song’s own language instead of the one picked for the song before.
- A song you start yourself while the next queued one is still being prepared is no longer cut off by it; the queued song stays in the queue.
- A microphone unplugged during a song no longer keeps scoring its last note, and works again once it is plugged back in.
- The phone remote's QR code shows again in the installed app, where its picture was blocked.
- Searching the library finds titles with an apostrophe however it is typed, such as "It's Me" for "It’s Me".
- Songs without an artist or album tag no longer show an English "Unknown Artist" or "Unknown Album" in other languages.
- A download cut off by a power cut carries on from the last good part; it could fail every time afterwards, or start over once it was complete.
- “Stop” ends an AI update at once when the connection has gone silent, a full drive is reported as one instead of as an internet problem, and pressing “Update” twice no longer shows an error.
- The AI tab no longer marks a Qwen update as useful on a PC with too little memory to use Qwen.
- In fast songs, one misplaced line no longer pushes all lines after it later until the next pause.
- A song without a singer (instrumental) keeps the times of its synced lyrics; they raced through in the first seconds.
- The lyrics search takes the entry that goes on to the end of the song when the best match stops halfway and has the same lines.
- “Run alignment” on synced lyrics keeps repeated choruses that are written once with several timestamps.
- The AI tab follows a changed or restored analysis setting at once, and shows the built-in models again after the model cache was cleared.
- Clearing the model cache ends a running AI update; it went on for nothing and then blamed the internet connection.
- The lyrics editor counts lyric lines only, as the online lyrics tab does; tags and empty timestamped rows were counted too.
- A song whose words were written down from the singing shows the online lyrics tab when there is a single match.
- A song whose separated music and voice files are gone says what to do; unknown genres and the background video names follow the interface language.
- On a computer without a microphone, an error that was partly in English came up for every song and again after every pause. Nightingale now says once, in the interface language, that songs play without a score, and it says so plainly when the microphone you chose is not connected.
- A reserved song that nobody sang no longer leaves a score of 0 in the song list and the leaderboard.
- A phone that scanned the QR code stays connected after its browser was closed.
- One damaged song file no longer keeps the songs after it out of the library.
- A Navidrome album that fails to load during a scan no longer takes its songs out of the library, and a Navidrome, Jellyfin or Plex download that goes silent no longer holds up the analysis of the other songs.
- A reserved song whose key or tempo can't be changed plays unchanged and says so. It stopped the queue, with every song behind it waiting.
- A song with several singers no longer freezes the screen for some seconds before it starts.
- The few points a microphone picks up from the speakers while nobody sings, less than half a star, are no longer saved as a score.
- A stereo microphone that hears the voice about equally on both sides no longer switches between them all the time, which cost most of the points.
- Hearing your own voice no longer stays late for the whole song when the speakers were slow to open or got stuck for a moment.
- Importing a song pack again after a power cut no longer puts songs into the library twice.
- Stopping an AI update works at once on a network that is there but answers nothing, such as a hotspot without internet. It took up to a minute.
- Several lyric lines in a row that were heard too early no longer rush by within a second; they share the time up to the next line.

## [1.4.1] - 2026-11-09

### Fixes

- Song titles and other Latin text no longer show a wide gap around typographic quotes and dashes.
- Song covers are visible again in installed desktop builds, where they had been blocked from loading.

## [1.4.0] - 2026-11-06

### Features

- Added an interface language selector with English, German, and Simplified Chinese, plus contributor-friendly translation catalogs for the whole app. The choice is saved with your Nightingale settings, so it follows you to the playback window and self-hosted sessions. Switching language updates every surface, including the separate playback window and later system changes, and counted text follows each language's own plural rules.
- Quickly analyze, play, or queue songs from the song list and card menus.
- Added a full-screen pitch graph with scrolling target notes, stable live pitch tracking, octave guidance, audio-reactive visuals, and color-coded multiplayer trails.
- Added playback scrubbing and controls to jump by one second or one lyric line.
- Added `.nge` song bundles that play directly without unpacking, with clear read-only actions.
- Added `.nge` export for analyzed songs from local folders, Jellyfin, Navidrome, and Plex on desktop and self-hosted web.
- Playback now shows your score as five stars that fill in as you sing, with the score as a plain number beneath them.
- Added a phone queue link: scan the QR code in the sidebar header and control the queue, playback, and playback settings from a phone on the same network.
- The results screen now offers **Auto-continue**, which starts the next queued song after a five-second countdown. Your choice is remembered, so a queue keeps running hands-free.

### Fixes

- The phone now hides the playback transport, seek bar, and settings once the playback window or browser tab closes, instead of leaving controls for a playback that is gone.
- The phone no longer offers **Skip Outro** while the results screen is already showing on the host.
- The analysis status badge now names the lyrics source on its own instead of appending it in parentheses, so long labels no longer spill over the actions column in the song list.
- Session mode now opens browser playback directly so audio can start, and desktop playback windows show cover art while loading.
- Playback now waits for the background, lyrics, and HUD to finish loading before the music starts, with a smooth loading backdrop that stays responsive while playback prepares.
- Multiplayer guest names now number only guest singers, while a single guest is simply labeled **Guest**.
- Singer trails now follow the song's octave from the first note, and singers sharing a room no longer appear in separate octaves.
- The playback score divider now matches the score width instead of the settings block beneath it.
- Seeking backward during playback now rewinds the pitch graph and removes score earned after the new position.
- Microphone monitoring now pauses with playback and toggles without restarting the microphone stream, preventing buffer underrun warning floods.
- Desktop cover thumbnails now load through the authenticated local media server instead of a custom URL scheme that some webviews block as cross-origin.

## [1.3.0] - 2026-10-15

### Features

- Desktop and Playback windows now remember their size and whether they were maximized between launches.
- Added independent **Combine multi-channel** controls for solo and multiplayer scoring, shown when a multi-channel desktop input is available.
- Added custom playback backgrounds from uploaded files or HTTPS links, automatically recognizing supported static image, Nightingale GLSL shader, and silent looping video extensions.
- Added a master volume control to Playback settings.
- Added local multiplayer playback for two to four singers, with per-player microphone and profile selection, editable queue lineups, keyboard and gamepad navigation, live scores, and ranked results.
- Multiplayer setup now lets each player choose a color used in the playback HUD, pitch graph, and results.
- Multiplayer setup now remembers player profile and microphone assignments in app settings and closes after starting playback.
- **Rescan library** now also picks up analyses that another machine left in a shared cache folder: songs already in the library whose stems and transcript exist in the cache are marked ready without re-running analysis, and a toast summarizes how many were updated.
- The lyrics editor pre-fills from a `.lrc` / `.elrc` file next to a local song's audio when the song has no lyrics yet, and offers a **Use local .lrc** action otherwise; nothing is written until Save.
- Added the ability to toggle the display of romanized lyrics for CJK languages in Settings.
- Added a **Folders** section to the sidebar for local folder libraries: it keeps the library's subfolder hierarchy, subfolders open and close with their chevron (or by selecting the folder again), and selecting a folder shows its songs and those of its subfolders.
- Lyrics can carry a note above any word with `{word|note}` in the lyrics editor, in every language: it replaces the automatic reading (romaji, pinyin, Jyutping, romanization) of the characters it covers or adds one (e.g. `{君|kimi}`, `{行|háng}`, `{colour|color}`). For Japanese, a kana note (`{彷徨|さまよ}って`) also guides alignment.
- Line-timed LRC can now guide alignment: the lyrics editor's new **Align words** timing keeps each line's LRC timing and has the AI time only the words inside it, so one misheard passage can no longer shift the rest of the song. Each word stays lit until the next one starts and a line stays on screen until its LRC end, unless the singing stops for a long pause.

### Improvements

- Albums now appear beneath expandable artists in the sidebar, while both artist and album rows remain selectable.
- Desktop IPC and self-hosted HTTP commands now use one shared backend dispatcher, keeping command behavior and validation consistent across both runtimes.
- Migrated library persistence from handwritten runtime SQL to Diesel's typed SQLite query builder without changing existing databases or library behavior.
- Playback queue songs can now be reordered by dragging or with Alt+Arrow keys.
- The playback screen now shows the song's cover art, title, and artist on a loading screen while audio is still downloading/decoding, instead of a blank/shader background.
- The lyrics editor shows the LRC timing syntax (`[mm:ss.xx]` per line, `<mm:ss.xx>` per word) under the text box.

### Fixes

- Desktop drag-resizing no longer performs macOS window queries or renderer IPC; dimensions are captured from native resize events and persisted when the window closes.
- Audio-reactive backgrounds in multiplayer now respond to the merged microphone waveform from every player instead of only Player 1.
- Self-hosted web mode now requests microphone permission before enumerating inputs, so browsers expose the available devices.
- Closing the main desktop window now exits after its native webview is destroyed, preventing a lingering event loop and WebView2 window-class cleanup errors.
- Fixed the Docker image's frontend build by matching the Node 22 and pnpm 11 versions that `client/package.json` requires.
- Whisper now falls back to CPU when CTranslate2 has no CUDA support (for example the CPU-only aarch64 wheels), instead of failing analysis.
- Multiplayer setup now retains a remembered microphone assignment when that device is disconnected, so it can be restored when it returns.
- Multiplayer channels on the same audio interface now share one hardware input stream, preventing duplicate device opens and buffer underruns while reporting stream startup failures instead of silently reusing a stopped worker.
- Playback windows now restore their saved size and maximized state without delaying their appearance.
- Updated desktop microphone capture to CPAL 0.18.2, which fixes Windows ASIO device enumeration and stream creation from worker threads.
- Song details now open without re-rendering every loaded song or initializing multiplayer devices.
- Song selections now remain active while searching and after clearing the search field.
- Song search is now case- and accent-insensitive for Unicode metadata and paths.
- Stems, source videos, and background videos now play when the songs or videos cache has been moved to a separate folder (for example a network share): the desktop and self-hosted media servers only allowed files under the data folder and library folder, so a relocated cache failed with "Failed to fetch instrumental: 404".
- Analysis status sorting now orders ready songs by the transcript source shown in their status badge.
- Japanese romaji now reads kanji in sentence context (彷徨って → samayotte, 君 → kimi instead of hōkō / kun), romanizes the particles は / へ as wa / e, handles small っ across word boundaries, treats half-width spaces as word breaks (街 家 → machi ie, not machi ka), and fixes fixed words the dictionary splits or lacks (三日月, 駆く). Readings for display and alignment come from the same contextual kana.
- Lyrics now follow the song at a changed tempo after the lyrics were edited or re-aligned: the tempo-scaled lyric timings are rebuilt when missing instead of falling back to the original-speed timings.
- Qwen lyrics alignment no longer shifts words onto the wrong lines after a token that spans two lyric lines (金の塔 / 北の丘 aligned as "塔北").
- Lyrics alignment no longer keeps a word highlighted through instrumental breaks or long pauses: words stretched over a vocal silence are trimmed to their sung part.

## [1.2.0] - 2026-09-02

### Features

- Added a playback queue to the song browser with a queue count, compact next-up sidebar, per-song removal, confirmed queue clearing, and keyboard and gamepad navigation.
- Added Session playback mode, which opens playback in a dedicated desktop window or browser tab while the menu remains available for live queue management.
- Playback settings now have a dedicated tab with a proportional live preview, lyric placement controls, and 50–250% lyric and pitch-graph scaling (100% by default).
- Added bulk song actions and a Refresh Metadata action for reloading metadata from the library source.
- Queued or in-progress song analysis can now be cancelled per song or in bulk across filtered songs.
- Added compact sortable song-table headers with persisted multi-level priorities, immediate list reordering, displayed-duration tie-breaking, and stable duplicate-file rendering.

### Improvements

- Source setup now warns that changing the data source clears the current library and its analysis state, with confirmation before choosing a replacement folder.
- Leaderboard entries now show when each score was achieved beneath the profile name.
- Long gaps between lyric lines now show a compact countdown beneath the song details, while the circular three-second countdown bubble stays beside the lyric line as the next line approaches. The next lyric block is no longer previewed across an instrumental break.
- Changed "AI generated" to "AI transcribed" in the song list.
- Added Windows ASIO microphone support and a microphone recording/playback test in Settings.
- Analyzer setup now installs the released `transformers` 5.13+ package instead of cloning a pinned Git commit.

### Fixes

- Analyzer setup now keeps WhisperX on a release compatible with `transformers` 5, preventing Windows lyrics analysis failures in pyannote.
- Video files now use audio-stream title metadata, preventing subtitle titles from replacing song names.
- The lyrics editor now allows re-aligning analyzed songs without requiring a lyrics change.
- Empty transcription results now finish without attempting forced alignment.

### Documentation

- Updated the website and user guide for the v1.2.0 queue, Session mode, playback customization, bulk library actions, and multi-level sorting.

## [1.1.0] - 2026-08-14

### Features

- Leaderboards — open a global top-10 ranking across every profile and song from the profile menu, or open a song-specific leaderboard to compare each profile's personal best. Scored songs expose the per-song board directly from their details panel.
- Personal-best ratings — song cards, table rows, and song details now show the active profile's best score as a five-star rating, with the exact score available on hover.

### Improvements

- Instant key and tempo controls — stepper changes are now staged immediately, then prepared together when playback starts. The Play button shows preparation progress and enters playback only after the adjusted audio is ready.
- Prebuilt Docker distribution — release tooling can publish multi-architecture CPU images and CUDA images to Docker Hub and GHCR. The Docker quick start now uses the published image, a persistent named data volume, and host port `64448`, while local builds remain supported.
- Theme-aware scrollbars — scrollable app surfaces now use compact scrollbar colors that follow the active light or dark theme.

### Fixes

- Setup errors now wrap and scroll within the modal instead of overflowing the dialog.
- UVR stem separation now converts source audio to WAV before loading it, preventing failures on input formats the separator cannot read directly.

## [1.0.0] - 2026-07-25

🎉 **Nightingale 1.0 is here!** Reaching this milestone means a great deal to me. I'm incredibly proud of the app Nightingale has become and grateful to everyone who has tried it, shared feedback, reported issues, contributed, or simply cheered the project on. Thank you for being part of the journey — I hope you enjoy this release as much as I've enjoyed building it.

### Features

- Provide your own lyrics — paste timed **LRC / Enhanced LRC** to skip transcription (optionally skipping stem separation to play over the original mix), or plain lyrics to run alignment. Available on un-analyzed songs via a new **Provide LRC** action and in the existing lyrics editor; LRCLIB matches now include plain-text results. No-stems songs still detect key for key/tempo shifts, hide the guide control, and score pitch against the original mix (flagged as less accurate).
- Plex Media Server provider — authorize through Plex's hosted PIN flow with account server discovery, or connect a LAN-only PMS directly with its URL and token. Choose one or more music libraries; Nightingale syncs their tracks and associated playable clips, metadata, covers, and read-only audio playlists. Playback and analysis lazily cache original media, video uses the authenticated range proxy, and every normal provider request goes directly to the selected PMS rather than app.plex.tv. Tokens are encrypted at rest and never placed in frontend media URLs.
- Playlist browsing — open existing Plex, Jellyfin, Navidrome, `.m3u`, `.m3u8`, and `.pls` playlists from the sidebar.

### Improvements

- Redesigned song browser — switch between a compact table and an artwork-first grid, scan clearer status and metadata at a glance, and select a song to open a dedicated details sidebar before playback. The sidebar brings the cover, analysis state, key/tempo controls, lyrics and language tools, analysis actions, and Play button into one focused view.
- Jellyfin library selection — choose which Jellyfin music libraries Nightingale syncs instead of importing every library.
- Analysis queue navigation — Quick Filters now includes a **Queued** view that shows the active track first followed by pending tracks in queue order. Sidebar counts use one compact segmented badge for total, queued, analysing, and analysed tracks, with matching status colors on song cards.
- Song list filtering — the responsive top toolbar can filter songs by analysis status and transcript type (**Generated**, **AI Aligned**, or **LRC**). Filters combine with search and sidebar selections, and **Analyze all** now respects the complete filtered view.

## [0.9.0] - 2026-07-06

### Features

- Docker support for self-hosted web mode — a multi-stage [`docker/Dockerfile`](docker/Dockerfile) and [`docker/compose.yaml`](docker/compose.yaml) build the `server` binary (with the React bundle embedded) into a container that runs without the systemd/Caddy/Avahi installer. The same Dockerfile produces both a CPU image (`debian:bookworm-slim`) and a CUDA/GPU image (via `--build-arg RUNTIME_BASE=nvidia/cuda:...` plus the NVIDIA Container Toolkit). The ML toolchain still bootstraps on first launch into the mounted `/data` volume, so the image stays small and dependencies persist across recreates. The data folder is fixed to `/data` (the setup wizard skips the data-folder step) and the music library follows a `/songs` convention via a new `NIGHTINGALE_LIBRARY_PATH` env var (defaulted in the image) — mount your music at `/songs` and Nightingale pins a folder source there on startup and hides the in-app source pickers, so nothing needs typing in the browser. Mic scoring still needs a TLS reverse proxy for a secure context. See [docs/docker](https://nightingale.cafe/docs/docker.html).
- Cantonese (`yue`) lyric support — Cantonese now joins Japanese, Mandarin, and Korean as a first-class CJK language. It rides the same per-character forced-alignment path as Mandarin (reusing the Chinese wav2vec2 model and jieba tokenization, since Cantonese is written in the same Han characters), works with the Qwen alignment backend, and shows [Jyutping](https://github.com/CanCLID/ToJyutping) romanized readings above each token. The per-song language override now lists **Mandarin** and **Cantonese** separately (the former "Chinese" label). Existing installs should re-run setup so the new Cantonese romanization dependency is installed.
- Experimental CTC forced-alignment backend — **Settings → Analysis → Forced alignment** can now use torchaudio's `forced_align` C++/CUDA kernel instead of WhisperX's pure-Python Viterbi. It computes each word's start/end points with a different algorithm, and is much faster on CUDA GPUs and Apple Silicon (where WhisperX alignment runs on the CPU). It also speeds up LRCLIB lyrics alignment and automatically falls back to WhisperX on error. Defaults to WhisperX, so existing behavior is unchanged unless you opt in.
- Experimental Qwen forced-alignment backend — **Settings → Analysis → Forced alignment** can also use [Qwen3-ForcedAligner-0.6B](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B-hf), a non-autoregressive model that timestamps every token in one forward pass from audio + transcript (no wav2vec2, no phonetic step). It's fast and covers 11 languages, runs on CUDA and Apple Silicon MPS (as well as CPU), and falls back to WhisperX for unsupported languages, over-length audio, or any error. Timing quality varies song to song, but it can do better on CJK. Defaults to WhisperX, so existing behavior is unchanged unless you opt in. Existing installs should re-run setup so the new Qwen dependencies are installed.
- Adjustable vocal-detection sensitivity — **Settings → Analysis → Vocal detection sensitivity** exposes the RMS threshold that decides where a song's vocals start and end. Lower it when quiet intros, outros, or soft singing get trimmed; raise it to cut more silence. Defaults to 15%, matching previous behavior.

### Improvements

- Clearer analysis settings — the vocal separator, transcription model, and alignment model options now have plain-language descriptions explaining what each choice actually changes.
- Smoother lyrics display across short pauses — a finished line now stays on screen with its already-sung word colors until the next line's lead-in begins, instead of vanishing the moment it ends. Longer gaps still show the countdown as before.

### Fixes

- Fixed Settings page focus rings: tabs, buttons, and the beam/batch number pickers no longer show clipped borders or a brief shrink flicker on hover. The page now uses the same focus-ring style as the rest of the app (removing the `ring-offset` that got clipped by the scroll containers) and the number pickers have room for the ring.

## [0.8.0] - 2026-06-08

### Highlights

- Flexible cache folders — cache, video, model, and vendor directories can be separated from the main data folder, with guarded migration of existing contents.
- Auto-analysis — when enabled, scans queue newly discovered unanalyzed songs automatically.
- Playback polish — touch devices get on-screen playback controls, lyrics can be placed top/center/bottom and left/center/right, and the menu/playback UI adapts better to small screens.

### Improvements

- Settings moved from a modal into a dedicated page, keeping the existing controls easier to browse and navigate.

## [0.7.2] - 2026-05-28

### Highlights

- Donations — Nightingale is open-source, free, and built by one person. You can now support development with recurring monthly backing on [Patreon](https://www.patreon.com/cw/nightingalekaraoke) or a one-off tip on [Ko-fi](https://ko-fi.com/nightingalekaraoke). A new **Donate** entry under the sidebar avatar (heart icon) opens a dialog with both options. Until it's opened once, the avatar shows a pink badge — the existing green update dot still takes priority. The marketing site also gained a matching `Support Nightingale` section and `Donate` nav link.

## [0.7.1] - 2026-05-27

### Fixes

- Folder libraries now detect `.opus` audio files and serve them with an Ogg audio MIME type for browser playback.
- Changing a song's language can now realign existing lyrics without forcing a fresh transcription, and the selected language is preserved for the alignment pass.
- Edited lyrics keep the song's previous language hint when re-running alignment, avoiding accidental language resets.
- The self-hosted update/install command no longer pipes the installer through `sudo`, matching the script's own privilege handling.

### Improvements

- Polished the language-selection dialog with explicit force-transcribe vs realign choices and controlled selection state.
- Tightened the library sidebar scroll/layout behavior around the main navigation list.

## [0.7.0] - 2026-05-20

### Highlights

- Self-hosted web mode (v1) — Nightingale now ships a second binary, `server`, that runs the same app over HTTP on a Linux box on the LAN. The React bundle is embedded into the binary via `rust-embed`, browsers on phones/laptops/tablets/TVs all open the app at `http://<hostname>.local`. A one-shot `scripts/install.sh` drops a systemd unit, a Caddy front-door (HTTP on `:80`, opt-in HTTPS via Caddy's local CA on `:443` for mic capture), and an avahi advertisement onto the host so it's reachable without DNS. See [docs/self-hosted](https://nightingale.cafe/docs/self-hosted.html).
- Jellyfin media provider — connect the library to a Jellyfin server from the sidebar. Items are scanned via paginated `GET /Items` with `SortName` for stable enumeration; bytes are downloaded lazily on first analysis into `cache/sources/<file_hash>.<container>` and rekeyed to a true Blake3 hash, so the rest of the karaoke pipeline (stems, transcription, shifts) behaves identically to a folder library.
- Navidrome / Subsonic media provider — same shape as Jellyfin, but talking the [Subsonic API](http://www.subsonic.org/pages/api.jsp). Audio-only (Navidrome doesn't serve video). Auth uses per-call `MD5(password + salt)` tokens; the password is encrypted at rest in `config.json`.
- Lyrics editor with LRCLIB browser — every song now has an "Edit lyrics" entry that opens an editor seeded with the current transcript. When LRCLIB returns multiple candidate matches, a second tab lets you carousel through them and apply one with a single click. Saving re-runs alignment with your edits, so timing stays accurate.
- Sidebar restructure — Library actions (folder picker, Jellyfin/Navidrome connect, rescan), cache actions (clear all / videos / models), and the theme toggle moved out of the avatar dropdown into dedicated clusters. The Library row exposes its source buttons inline with live status badges (green/grey/amber) and tooltips showing the reachable hostname or the connection error. The avatar dropdown is now Profile / Settings / Update / About / Exit / Re-run Setup.

### Improvements

- Persistent scroll — sidebar and song-list scroll positions are preserved when navigating away and back, via a new `usePersistentScroll` hook keyed by panel id.
- Higher-contrast sidebar surfaces — various sidebar/menu surfaces had their contrast bumped after the cluster restructure, mostly for the badges and the focused/hovered ring states.
- `app-core` crate extraction — all cross-runtime logic (config, scanner, library DB, vendor bootstrap, sources, secrets, media server) was lifted out of `client/src-tauri` into a new `app-core` crate consumed by both the Tauri desktop client and the new self-hosted `server`. Drops a chunk of duplicated code and removes the few client/server divergences that had crept in.
- `library_db` modularization — the single 1k-line `library_db.rs` was split into `connection`, `migrations`, `queries`, `songs`, `analysis_queue`, `remote`, and `rebase`. Remote-source helpers live in `library_db::remote` so Jellyfin/Navidrome share the prune/upsert plumbing.
- Single-focus refactor — `use-menu-nav.ts` was split into `menu-nav/{use-menu-nav-input, use-menu-nav-refs, use-mouse-menu-focus, use-nav-lock, use-scroll-to-song, use-tab-panel-switch}`. Resolves a pile of edge cases where focus could land in two panels at once or get stuck after dialog dismissal.
- `mic_mirroring` → `mic_monitoring` — the setting and its config keys are renamed (`mic_monitoring`, `mic_monitor_gain`, `mic_active`). Older configs with `mic_mirroring` / `mic_mirror_gain` are read transparently via serde aliases and rewritten under the new names on next save. Existing UI hotkeys (`R` to toggle, etc.) are unchanged.

### Documentation

- New [Self-Hosted Web Mode](https://nightingale.cafe/docs/self-hosted.html) page with the full install / HTTPS / firewall / co-existing-with-your-own-Caddy story.
- New [Library Sources](https://nightingale.cafe/docs/library-sources.html) page covering the Folder / Jellyfin / Navidrome options and the at-rest credential envelope.
- Updated [Lyrics & Transcription](https://nightingale.cafe/docs/lyrics.html) page with a section on the in-app lyrics editor and the LRCLIB candidate browser.
- Updated [Configuration](https://nightingale.cafe/docs/configuration.html) page with the new `library_source` key and the `mic_monitor_gain` rename.

## [0.6.0] - 2026-05-10

### Highlights

- CJK lyric support — Japanese, Chinese, and Korean songs now go through a per-character forced-alignment path with romanized readings (Hepburn / pinyin / Revised Romanization) shown above each token. Japanese uses a hiragana-vocab wav2vec2 model fed through fugashi, which sidesteps the dense kanji vocabulary and matches natural speech far better than the default checkpoint.
- Parakeet v3 ASR (experimental) — alternative to Whisper for ~25 European languages. NeMo on CUDA, ONNX Runtime on CPU and Apple Silicon. Switchable from Settings → Analysis. Falls back to Whisper automatically if Parakeet returns no usable words.
- UltraStar Deluxe songs (experimental) — drop USDX bundles (.txt or .usdx plus sibling audio/vocals/instrumental/video) into your library and play them with their built-in pitch and lyric data. No analyzer pass needed; stem separation is skipped entirely when #VOCALS and #INSTRUMENTAL are provided. See [docs/usdx](https://nightingale.cafe/docs/usdx.html).
- Audio-reactive shader backgrounds — the 5-shader lineup is now 10 (Plasma, Waves, Nebula, Starfield, Sonar, Voronoi, Vortex, Metaballs, Spectrum, Oscilloscope) and they all react to your microphone input in real time when the mic is enabled.
- Persistent analyzer server — the Python analyzer is now a long-lived process talking to the app over a token-authenticated loopback TCP socket using NDJSON.
- In-app updater (macOS and Windows) — Nightingale now checks for new releases and can download and install updates from inside the app. A new **Update** entry lives in the sidebar actions menu, with progress reporting and a one-click relaunch when the install finishes. Linux still ships the menu entry but opens the GitHub Releases page since the updater plugin isn't compiled in for Linux builds.

### Improvements

- Mic monitor gain slider — the live mic-mirror volume is now a 0–200% slider in Settings, replacing the previous fixed level.
- Cleaner client architecture — playback state lives in dedicated React contexts (transport, transcript, mic, theme) instead of being prop-drilled through playback-inner. The shader visualizer was also extracted from the old monolithic video-background component.
- Pitch and reactive analysis moved to the client — both run in TypeScript over raw PCM samples streamed from Tauri, dropping a chunk of native code and making them easier to tune.
- Single GPU model at a time — Whisper, Parakeet, the alignment model, and the stem separator are now loaded one at a time and freed between stages, lowering peak VRAM and reducing OOMs on smaller GPUs.
- Alignment robustness — several edge cases in the WhisperX alignment path were fixed, including better handling of silence-bounded segments and tokens that fall outside the model vocab.

### Fixes

- Various typo and copy fixes in playback UI strings.

### Documentation

- New [UltraStar Deluxe](https://nightingale.cafe/docs/usdx.html) docs page covering detection, supported tags, the BPM/GAP timing model, and limitations.
- Expanded [Lyrics & Transcription](https://nightingale.cafe/docs/lyrics.html) docs with ASR engine selection and a CJK languages section.
- Updated [Backgrounds](https://nightingale.cafe/docs/backgrounds.html), [Configuration](https://nightingale.cafe/docs/configuration.html), and [How It Works](https://nightingale.cafe/docs/how-it-works.html) pages.

## [0.5.0] - 2026-04-06

Initial public release tracked in this changelog. See the
[v0.5.0 release notes](https://github.com/rzru/nightingale/releases/tag/v0.5.0)
on GitHub for the full artifact list.
