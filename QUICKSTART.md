# QUICKSTART: Story (the branching story tool)

This guide only gets Story installed and running. How Story works comes in a later guide.

You do this once per computer: **download → unzip → install → start**. After that, you only need step 4.

## Which file is mine?

Every step has two files with the same name. Pick the one for your computer:

| Your computer | Use files ending in | What you'll see |
| --- | --- | --- |
| **Mac** | `.command` | A black Terminal window opens and shows the progress. |
| **Windows** | `.bat` | A black Command Prompt window opens and shows the progress. |

Ignore the other one. On a Mac the `.bat` files have a small Windows logo on their icon. Windows may hide the ending, so `install.bat` can show up as just `install`, with the type "Windows Batch File".

---

## 1. Download the zip

Go to the project's GitHub page:

**https://github.com/Texas-Immersive-Institute/26_AIstorytellingtool_v02**

Click the green **Code** button, then **Download ZIP**.

![The green Code button open on GitHub, with Download ZIP at the bottom of the menu](docs/quickstart/1-download-zip.webp)

## 2. Unzip it

Put the zip where you want the tool to live, such as your Desktop or Documents, then unzip it.

- **Mac:** double-click the zip, or right-click it and choose **Open With → Archive Utility**. A folder named `26_AIstorytellingtool_v02-main` appears next to the zip.
- **Windows:** right-click the zip and choose **Extract All…**, then **Extract**. Don't run anything from inside the zip without extracting it first, because that won't work.

![Right-clicking the zip on a Mac and choosing Open With, Archive Utility](docs/quickstart/2-unzip-mac.webp)

## 3. Install (one time only)

Open the unzipped folder and double-click the installer:

- **Mac:** `install.command`
- **Windows:** `install.bat`

![The unzipped folder, with install.bat and install.command marked](docs/quickstart/3-install-files.png)

### If your computer blocks the file

The files came from the internet, so your computer may warn you the first time you open one.

- **Mac**, "Apple could not verify…" or "unidentified developer": click **Done**, then open **System Settings → Privacy & Security**. Scroll down, click **Open Anyway** next to the file's name, and confirm. On older macOS versions you can also right-click the file, choose **Open**, then click **Open**.
- **Windows**, "Windows protected your PC": click **More info**, then **Run anyway**.

You only need to do this once for each file.

The installer works through 5 steps. It gets the tools the apps need (uv, Node.js and ffmpeg) and then builds the apps. Expect it to take a few minutes. It installs Takes as well, which is normal.

- **Mac:** if Homebrew isn't on your Mac, the installer asks whether to install it. Type `y` and press Return. Homebrew asks for your Mac password, and nothing shows on screen while you type it.
- **Windows:** the installer uses winget, which may ask you to accept its terms. Type `Y` and press Enter.

You're done when the window says **Done**. Press Return (Mac) or any key (Windows) to close it.

The installer may print a note that ffmpeg is missing or that Takes needs ComfyUI. You can ignore both, because Story doesn't need either one.

The installer is safe to run again if something went wrong. It skips anything that's already installed.

## 4. Start Story

Double-click one of the two **start-story** files for your computer:

| | Mac | Windows |
| --- | --- | --- |
| **Just you** (this computer only) | `start-story.command` | `start-story.bat` |
| **With an audience** (phones and laptops on the same Wi-Fi can join the chat) | `start-story-lan.command` | `start-story-lan.bat` |

![The unzipped folder, with the start-story and start-story-lan files marked](docs/quickstart/4-start-story-files.png)

Leave the `start-takes` files alone. They start the other tool.

Story opens in your web browser at **http://127.0.0.1:8777**. If the browser doesn't open on its own, type that address into it.

**Keep the black window open while you use Story.** Closing that window stops Story.

The first time you use the **-lan** version, your computer may ask whether to allow incoming connections:

- **Mac:** click **Allow**.
- **Windows:** allow it on **Private networks** only.

### AI lines

Story writes its AI lines with Ollama, the Claude CLI or the Codex CLI. That program must already be on your computer. To pick one, open **Settings** in Story.
