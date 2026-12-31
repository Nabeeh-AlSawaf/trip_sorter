TRIPSORTER

Install (once)
1. Unzip this folder somewhere permanent on a fast drive with about 10 GB free, for example D:\TripSorter.
   Do not put it inside your trip folder.
2. Double-click "1 - Install". It downloads about 3 GB. If Windows warns about an unknown publisher,
   choose More info, then Run anyway.
3. The last lines list what your PC can do. All should say OK.
   If the download stops, run "1 - Install" again. It skips the steps it already finished.

Update an existing copy
1. Close TripSorter: Quit TripSorter at the bottom left, or close the black window.
2. Copy the contents of this folder over the old one and replace the files.
   Your names and scan results are in the "data" folder, which this package does not contain or touch.
3. Start TripSorter. You do not need to install again.
4. If your desktop icon still opens a black window, start TripSorter once with "2 - Start TripSorter", open
   Folders and settings and press "Create desktop icon".

Use
1. Open TripSorter from the desktop icon. Closing its window does not stop a scan or export. Quit TripSorter does.
   If the icon does not work, use "2 - Start TripSorter" and keep the black window open.
2. Choose your trip folder. The scan starts by itself. The first minute is slow while the AI warms up.
3. Open Name faces. Click the faces that belong to one person, then choose the name in the bar below.
   Hold Shift for a range. Double-click a face to see where it is from.
4. Answer "Is this them?", then press "Match again with my answers". Repeat as often as you like.
5. Browse the People and Environment albums, adjust the cameo limit, then export.

Search and favourites
1. Open Search and describe a moment in English, for example: sunset over the sea. Add a name to find a person:
   "Sam on a boat". It works after "Rate my shots".
2. Press the star on any photo or video. Favourites collects them, and highlight videos prefer them.

Highlight videos
1. Open Highlight videos and press "Rate my shots". This is needed once, and again for new files.
2. Choose scenery, people or a mix, who appears, the days, length, shape and music. Press "Pick the best shots".
3. Swap, remove, rotate, pin or drag shots. "Quick preview" is a fast rough version. "Make the video" is the real one.
4. Finished videos are in the "Highlights" folder. They contain no location data.
The "Best of" album shows the top photos and videos, and can be exported like any other album.

Send to your phone
1. Select files, or open a finished highlight video, and press "Send to phone".
2. Scan the QR code with the phone's camera. The phone must be on the same Wi-Fi or router.
3. Windows asks once whether Python may use the network. Allow it for private networks.
   Only the chosen files are shared, and it stops by itself after 45 minutes without use.

Clean up duplicates
1. Open Clean up duplicates and press "Look for duplicates". Rate your shots first for the best results.
2. Click a picture to keep it or set it aside. Compare shows two shots side by side.
3. "Move files to the review folder" moves the rest into a folder next to your trip folder, named
   "... - set aside by TripSorter". The Set aside list can put them back.
4. TripSorter never deletes anything. Delete that folder yourself when you are sure.

Good to know
- Refresh hides files you moved or deleted and scans new ones.
- Folders and settings > Power: Smart leaves part of the PC free for you. Full blast uses everything.
- Your originals are only read, never changed. The one exception is Clean up duplicates, which moves the files
  you agree to. Everything stays on this PC.
- Stopping a scan or export is safe. Start it again and it continues with what is left.
- Your names and answers are backed up by themselves into data\backups. To go back to an earlier day, open
  Folders and settings > Backup. Choose a second folder on another drive there, in case this drive fails.
- Two people under one name? Open Edit next to the name and press "Split into groups".
- models\clip_b32.onnx and models\clip_text.onnx are only needed for Best of, highlight videos and search.
  Everything else works without them. "1 - Install" downloads them if they are missing.
- Something slow or broken? Close TripSorter and run "3 - Diagnose". It writes diagnose.txt.
  What went wrong while running is in data\tripsorter.log.
- To remove TripSorter, delete this folder and the desktop shortcut.
- The face models (InsightFace buffalo_l) are licensed for non-commercial use. Object model: YOLOX, Apache 2.0.
  Rating model: OpenCLIP ViT-B/32 (LAION-400M), MIT.
