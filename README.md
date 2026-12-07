# Wallpaper Manager

Note from the "developer":

Hi user. As of 07/12/2026 Im trying to get this thing signed so you can download it. In 2023 I wrote some code to change the wallpaper of my laptop based on the time of day or with a general slideshow of pictures of my choice. However I wanted to turn it into an app which my friends could use. It is only until now when vibe coding took off that I revisited this project of mine. So all i I did was tell my idea to GPT. ask GPT to give me a prompt which i could tell anti gravity, and then let anti gravity do the rest. Once it made the product, Im just following gemini to get this thing signed and then free for anyone to download. Thats it from me. Anti gravity + Gemini will tell you the rest!

** For the good people at SignPath: Here are the lines you are looking for! **

## Code signing policy

Free code signing provided by [SignPath.io](https://signpath.io), certificate by [SignPath Foundation](https://signpath.org/).

### Team roles
* **Authors & Reviewers:** [@EVM-4](https://github.com/EVM-4)
* **Approvers:** [@EVM-4](https://github.com/EVM-4)

### Privacy policy
This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.

Thank you for your consideration SignPath.

A simple, offline Windows desktop utility that automatically changes your desktop wallpaper using either **Time of Day Mode** or **Slideshow Mode**.

## Features
- **Live 24-Hour Clock:** Displays the current system time with seconds (`HH:MM:SS`) right at the top of the window.
- **Time of Day Mode:** Choose separate folders for Morning, Afternoon, and Night, customize 24-hour `HH:MM` transition times (defaults: `06:00`, `12:00`, `19:00`), and optionally set each period to either stay on one wallpaper (**Once per period**) or cycle through its folder every `1 minute` to `1 hour` (or **Custom** minutes). Handles midnight rollover and sleep/wake cleanly.
- **Slideshow Mode:** Choose a wallpaper folder and rotate images every `1 minute`, `5 minutes`, `15 minutes`, `30 minutes`, `1 hour`, or a **Custom** number of minutes (`1–1440`).
- **System Tray Background Operation:** Closing the window hides it to the Windows system tray (near the clock) with options to **Open Wallpaper Manager**, **Pause / Resume**, or **Exit**.
- **Saved Settings:** Preferences are saved automatically in `%APPDATA%\WallpaperManager\config.json` (so it works anywhere without admin privileges).
- **Safe Image Handling:** Supports `.jpg`, `.jpeg`, `.png`, and `.bmp`. Unreadable files are skipped safely, and unusual image formats are converted into a temporary cached copy without modifying your originals.

## Using the Standalone `.exe` (No Python Required)
1. Open `dist\WallpaperManager.exe`.
2. Choose **Time of Day** or **Slideshow**.
3. Click **Browse...** to select your wallpaper folder(s).
4. Click **Start / Apply**.
5. *(Optional)* Check **Start automatically with Windows (quietly in tray)** if you want Wallpaper Manager to launch silently in the background when you log in.
6. You can close the window (`X`) at any time—it will keep running in the Windows system tray. Right-click the tray icon and choose **Exit** to quit completely.

## How to Delete the App Completely
1. Open Wallpaper Manager and click **Uninstall / Remove App...** at the bottom-right, then click **Yes**.
   *(This automatically deletes your saved settings, logs, cache in `%APPDATA%\WallpaperManager`, and the Windows startup entry if you turned it on.)*
2. Click **OK**—the app will close and open the folder containing `WallpaperManager.exe`.
3. Press **Delete** on `WallpaperManager.exe`. That's it!

## Running from Source
Requires Python 3.10+ on Windows:
```bat
pip install -r requirements.txt
python app.py
```

## Running Automated Tests
```bat
python -m unittest discover -s tests -v
```

## Building the Executable Yourself
Run `build.bat` (or run PyInstaller directly):
```bat
build.bat
```
The compiled executable will be placed in `dist\WallpaperManager.exe`.
