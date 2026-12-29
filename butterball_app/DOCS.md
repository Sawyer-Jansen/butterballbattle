# Butterball Battle

This app reads the tracker position from Traccar, keeps the game log, encrypts it, and puts it on your
GitHub Pages website. It runs all the time on Home Assistant. No other computer is needed.

The **Log** tab shows the player link, each change of holder, and any problem.

Private files are in this app's own configuration folder: `passcode.txt`, `test/` and `season/`.
Each game folder has `game.json` (the log) and `photos/`.
To add a photo, put the file in `photos/` and add `"photo": "name.jpg"` to that hold in `game.json`.

To change the passcode, delete `passcode.txt` and restart the app. The log shows the new link.
