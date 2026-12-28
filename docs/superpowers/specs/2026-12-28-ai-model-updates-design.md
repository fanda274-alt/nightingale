# AI model updates inside the app

## Why

The analyzer's models are fixed in the program and downloaded once, so a better
model only arrived with a new installer, and an untested one can shift every
lyric. The user wants to be told about a newer AI in the program and to get it
there, and wants it to be known to work on songs.

## What the user sees

Settings has an "AI" tab: one row per model with what it does, the
version in use, whether this PC's settings use it, and

- an "Update" button with the size when a newer one is offered;
- progress and a "Stop" button while it downloads (it carries on from there);
- a "Go back to …" button after an update.

The tab name carries a mark when an update is offered for a model this PC uses.
Nothing downloads by itself: the car PC is on a phone hotspot.

## How

- `app-core/ai-models.json` lists the versions offered. It is built into the
  program and read from the repository when there is internet; the list with the
  higher `serial` counts. **A model is added only after it has been tried on
  songs with known line times.** Adding one needs no new installer.
- A model is a folder `models/ai/<role>/<id>/`. Every file has its size and
  SHA-256 in the list. `models/ai/installed.json` names the version in use and
  the one before it, and changes only once every file is there and checked, so
  a power cut keeps the old model.
- Each song's request tells the analyzer which folders to use. A model that does
  not load is logged and the built-in one is used.
- A list entry with a `format` this program does not know is not offered.

## Approaches

1. **A tested list in the repository (chosen).** Someone has to add each model.
2. Asking Hugging Face for the newest version: untested models, other file
   formats, and license terms nobody read.
3. Running setup again with newer packages: gigabytes, and can break analysis.

## Not included

Looking for new models automatically, updating the Python packages, changing the
timing of songs that are already analyzed (the user aligns those again).
