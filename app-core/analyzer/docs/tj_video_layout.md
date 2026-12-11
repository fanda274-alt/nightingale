# What TJ karaoke videos look like (for `tj_timing.py`)

`tj_timing.py` was built without ever seeing a real TJ Media video (YouTube is
unreachable from the development machine). This note collects what could be
found out about the real layout, marked **confirmed** (a written source says
so), **likely** (consistent with several sources or with how the TJ machine
screen works, but not stated for the YouTube uploads) or **guess**. Each item
says which synthetic style in `tests/tj_synth.py` covers it.

Sources: the Korean wiki articles on TJ Media (namu.wiki "TJ미디어" and its
"질러 시리즈" sub-article, read December 2026). They describe the karaoke
*machines*; the YouTube channels (TJ노래방 / TJ KARAOKE, @tjmedia00) appear to
upload the machine's own screen output, but no source says so outright.

## Frame

| Item | Status | Notes / synthetic coverage |
|---|---|---|
| 16:9, HD (720p or 1080p) | likely | Older SD machines (질러 series) were 4:3 SD; recent machines and uploads are HD. Reader scales everything to 640 px wide. `Style(width=1280, height=720)`. |
| Background: video, not a still | confirmed (machine) | Categories: auto, star live, music video, 3D dance, nature, motion graphics, kids, external video. Music-video backgrounds cut between scenes. `background="pan" / "busy" / "cuts"`. |
| TJ logo | likely in a corner | Logo redesigned April 2025 (new typeface "노래하는즐거움체"). Position on the uploads unknown. `logo="corner"`, `logo="pulse"`. |
| Score bar / score screen | confirmed only after the song on machines | Score is shown when the song ends (or on stop after the first interlude). Not expected during lyrics. `ending_card=True`. |

## Lyrics

| Item | Status | Notes / synthetic coverage |
|---|---|---|
| Two lyric rows in the lower part, top row left-aligned, bottom row right-aligned, alternating | likely | Standard Korean/Japanese karaoke layout; not written down for TJ. Default synth layout. Reader only looks below 35 % of the height. |
| Unsung text white with a dark outline | likely | Late SD machines switched to "outlined font" subtitles; HD fonts keep an outline. If the outline is not dark (max channel < 100) the reader finds nothing and falls back. `outline=4.0, shadow=True`. |
| Font: bold sans Hangul | guess | Gothic/rounded bold. Widths are what the matcher uses; proportional Latin handled. |
| Sung colour by singer: male blue, female red/pink, both purple | partly confirmed | A note symbol (8분음표) holding 남 / 여 / 남여 (later 혼성) marks duet parts; from the 60 series "남여" lyrics are **purple** (confirmed). Blue/red for male/female is the common convention (likely). Blue, purple and pink are only ~60 deg of hue apart. `duet=PINK, trio=PURPLE`, `marker=True`. |
| Backing parts (추임새) in yellow | confirmed (35/40 series on) | Lyric parts in parentheses are drawn yellow, without the parentheses. Whether they are wiped and to what colour is a guess (we wipe them to the line's colour). `chorus_yellow=True`. |
| Solid vs gradient fill, hard vs soft wipe edge | unknown | Modern HD fonts often shade the fill. `gradient=True`, `soft_edge=6.0`. |
| Long held syllables shown with "~" | confirmed | Most machines draw a tilde after a held syllable (some use "-"); lyrics sites do not have it. `tilde=True`. |
| Punctuation (! ? brackets) removed | confirmed | Lyrics sites keep it; the matcher counts punctuation as narrow. |
| Countdown before singing | confirmed (count), shape guessed | Since 2019 (60 series) the machine counts 4-3-2-1 then starts (before: 4-3-2-1-0). Whether it is dots or digits, and where, is not known. `countdown=True` (dots above the line), `countdown_inline=True` (dots in the row filling left to right, the worst case). |
| Interlude screen ("간주중") | guess | Old machines showed text messages during interludes. `interlude=True`. |
| Title card: title, artist, 작사/작곡 credits | likely | Credits may be romanised for Japanese originals. Some cards may use the lyric rows. `title_in_rows=True`. |
| Foreign songs: reading under the line | confirmed | Japanese / mixed songs show a pronunciation line (Korean, romanised since late 2026) under the main text; Japanese text was a bitmap font on SD. `ruby=True`. |
| Line flashes back to white / is re-shown | guess | `flash_back=True`; repeated identical lines in the same row are tested too. |

## What still cannot be known without a real video

* Exact colours (RGB) of the sung fills, and whether male/female/both stay
  60 deg apart after YouTube's compression.
* Whether the outline is dark enough for the reader's "between dark outline"
  test (max channel < 100), and how thick it is at 1080p.
* Where the countdown, duet marker and logo sit relative to the lyric rows.
* Whether the wipe is a hard edge per pixel column (assumed) or moves
  syllable by syllable in steps.
* How the pronunciation line is wiped (with its syllable, assumed) and how
  wide it is relative to the main line.
* Whether the YouTube uploads crop, letterbox or overlay anything
  (channel watermark, subscribe animations) that the machine screen lacks.
