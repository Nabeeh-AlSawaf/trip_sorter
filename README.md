# TripSorter

Sorts the photos and videos of a trip by who is in them. It runs entirely on your own Windows PC, in a page in your browser. Nothing is uploaded, and your originals are not changed.

## What it does

- **People and Environment albums.** Finds faces in photos and videos, and works out how much of each video has people on screen. A short pop-up by a stranger still counts as scenery.
- **Naming faces.** You name a few, it matches the rest, and it learns only from your own answers.
- **Search by description**, such as "sunset over the sea" or "Sam on a boat" (English only).
- **Best of and highlight videos.** Rates every shot, picks a varied set, and makes a video with music. It can also make one per friend.
- **Clean up duplicates.** Finds copies and burst shots and moves the extras to a review folder, with undo. It never deletes anything.
- **Export** with batch compression for photos and videos.
- **Send to phone** over your own Wi-Fi with a QR code.
- **Automatic backups** of names and answers, with an optional second copy on another drive.

## What you need

- Windows 10 or 11, 64-bit
- About 10 GB of free space
- An NVIDIA graphics card is recommended. It works without one, but much more slowly.

## Install

1. Press **Code > Download ZIP** and extract it somewhere permanent, outside your photo folder.
2. Double-click `1 - Install.bat`. It downloads about 3 GB: Python, the AI libraries, the models and FFmpeg. Everything goes inside this folder.
3. Start TripSorter from the desktop icon and choose your trip folder.

[README.txt](README.txt) explains every feature, updating and backups.

## Privacy

- The app only listens on your own PC (`127.0.0.1`).
- **Send to phone** is the exception. While it is on, it shares only the files you chose, on your home network, at a random address. It stops when you press Stop, or after 45 minutes without use.
- Your library, face data, previews and backups are in `data/`, and finished videos in `Highlights/`. Git ignores both. Never publish `data/`: it holds face data of the people in your photos.

## Models and licences

| Used for | Model | Licence |
|---|---|---|
| Faces | InsightFace `buffalo_l` | **Non-commercial use only** |
| People and objects | YOLOX-m | Apache 2.0 |
| Rating and search | OpenCLIP ViT-B/32 (LAION-400M), converted to ONNX | MIT |

The installer also downloads FFmpeg (GPL build by BtbN). The face and object models come from their makers. The rating and search model is on the [`models`](../../tree/models) branch of this repository, in pieces that the installer joins.
