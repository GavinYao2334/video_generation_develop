# Subtitle Studio · 字幕工作台

[English](#english) · [中文](#chinese)

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white) ![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white) ![FFmpeg](https://img.shields.io/badge/FFmpeg-007808?logo=ffmpeg&logoColor=white) ![Windows 10/11](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D6)

<a id="english"></a>

## English

**Subtitle Studio** is a local, browser-based post-production tool for Chinese talking-head videos and vlogs. It takes a raw recording all the way to a published video: subtitles, editing by text, re-recorded lines, a cover, titles, export and publishing. Recognition, editing, audio and rendering run on your own computer. Large models are used only where judgment helps, and every paid call shows an estimate first.

![Pipeline: a video (or vlog clips) is recognized on this PC, proofread and translated by a model, cut by text, re-recorded, given a style, cover and titles, exported with FFmpeg and published to Bilibili, Xiaohongshu and YouTube. A footage batch goes through shot understanding, an edit plan and rendering into the same cut-by-text step.](docs/pipeline-en.svg)

### Features

- **Subtitles**: one-click offline recognition, line breaking made for short videos, hot words and a corrections list. AI proofreading and English translation. Chinese, English or bilingual subtitles, exported as SRT or burned into an MP4.
- **Editing by text**: cut sentences from the transcript, cut any range on a zoomable, frame-accurate timeline, remove pauses, split and trim like CapCut. AI edit suggestions find filler words, retakes and off-topic lines, or keep just the best parts. A final-cut view plays the edit without rendering it.
- **Audio**: re-record a single line in place, matched to the original's tone, loudness and room sound, or add voice-over; mute or lower the original anywhere.
- **Vlog rough cut**: several clips from one outing, put in shooting order and joined into one video.
- **Cover maker**: a video frame plus text and pictures, with separate 16:9 and 4:3 layouts, text templates and subject cutout (one click, clicks and boxes, or a description in words).
- **Titles and publishing**: AI titles, descriptions and tags for Bilibili, YouTube (English and Chinese) and Xiaohongshu. It fills in the Bilibili and Xiaohongshu upload pages in your own browser and leaves the final click to you, and uploads to YouTube through the official API.
- **Footage to video**: a batch of clips is understood shot by shot, matched to a style template learned from a reference video, planned by the model and rendered as a vertical video.
- **Undo everywhere**: one history for the whole project, across all tabs. The interface is in English and Chinese.
- **AI agents can edit it (MCP)**: an MCP server lets Claude Code and other AI agents import a video, read the transcript, look at frames and cut the video. Their edits happen live in the open page and Ctrl+Z takes them back ([details](#let-an-ai-agent-edit-mcp)).

### How it's built

- **Local first.** Speech recognition (FunASR Paraformer), subject cutout (BiRefNet on ONNX Runtime, SAM 2.1 on transformers) and all FFmpeg work run on the CPU; videos never leave the computer. Models are called through any OpenAI-compatible API (Qwen on Alibaba Cloud Bailian by default).
- **Models judge, code computes.** Model replies are JSON checked against Pydantic schemas. Problems go back for another try, and whatever the program can work out itself (timings, durations, line numbers) is fixed in code instead of asked again.
- **Frame-accurate cuts.** Cut points snap to whole frames with the same rounding as the export, so the timeline, the final-cut view and the exported file agree.
- **One filter graph.** The export mixes the original sound, re-recorded lines, voice-over, mutes and ducking in a single FFmpeg filter graph, and uses Intel Quick Sync encoding when it's available.
- **Automation with a person in the loop.** Browser filling (Playwright) runs in the user's own Edge profile, and every click passes a guard that refuses publish and submit buttons. YouTube uploads use OAuth 2.0 with PKCE, and resumable uploads that pick up after a dropped connection.
- **No front-end build.** Plain JavaScript over a FastAPI JSON API: a canvas cover editor that draws at export resolution, Web Audio preview, and a snapshot-based undo history shared by every tab.
- **Bilingual throughout.** Every interface string and backend message is kept in Chinese and English.
- **An MCP server with no dependencies.** JSON-RPC 2.0 over stdio, written with the standard library. Reading goes straight to the API; edits are handed to the open page over a long-poll bridge and run through the same functions as its buttons, so the cut rules live in one place and every agent edit is visible and undoable.

| Layer | Technology |
|---|---|
| Backend | Python 3.11+, FastAPI, Uvicorn, background job threads |
| Front end | HTML, CSS, plain JavaScript, Canvas, Web Audio |
| Video and audio | FFmpeg / ffprobe, PySceneDetect, OpenCV, Pillow, NumPy |
| Speech | FunASR Paraformer (local, CPU) |
| Images | BiRefNet lite (ONNX Runtime), SAM 2.1 small (PyTorch, CPU) |
| Language and vision models | OpenAI-compatible API (Qwen on Bailian by default), Pydantic |
| Publishing | Playwright with Edge or Chrome, YouTube Data API v3 |
| AI agents | Model Context Protocol (JSON-RPC 2.0 over stdio) |

> Windows 10 / 11 only. Recognition targets Mandarin Chinese; occasional English words are fine.
>
> The home page has three entries: **Subtitle editing** for one recorded video, **Vlog** for several clips from one outing, and **Footage to video** for a batch of clips edited to a style template ([details](#footage-library-footage-to-video)).
>
> The interface is available in English and Chinese. It follows your browser language at first; switch it any time under **⚙ Settings** in the top-right corner.

### Installation

You only need to do this once.

#### 1. Install Python

Download and install Python 3.11 or newer from [python.org](https://www.python.org/downloads/windows/).

#### 2. Install FFmpeg (7.0 or newer)

Open PowerShell and run:

```powershell
winget install Gyan.FFmpeg
```

Then open a **new** PowerShell window and run `ffmpeg -version`. If it prints a version number, FFmpeg is installed.

#### 3. Get this repository

With git:

```powershell
git clone <this repository's URL>
```

Or click **Code → Download ZIP** on the repository page and unzip it anywhere.

#### 4. Install dependencies

In the repository folder, Shift + right-click an empty area, choose "Open PowerShell window here", and run these one after another:

```powershell
py -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

This downloads PyTorch (CPU build) and other dependencies, about 1 GB, and takes a few minutes.

Optional: **Cut out** in the cover maker needs two models (about 410 MB) in the `models` folder. The download links, file names and SHA-256 checksums are in [models/SOURCES.md](models/SOURCES.md). Without them everything else works.

### Starting

Double-click **`启动字幕工作台.bat`**. Your browser opens <http://127.0.0.1:8765>. Close the black console window to quit.

On first start the recognition model is downloaded automatically (about 2 GB, stored in `%USERPROFILE%\.cache\modelscope`). Once the top-right corner shows “Model: ready”, you can generate subtitles. After that, loading the model takes about 20 seconds per start.

### Usage

1. **Import**: on the home page choose **Subtitle editing**, then drag a video onto the page or click to pick a file.
2. **Generate subtitles**: on the **Subtitles** tab click **Generate subtitles**. It's fast: a one-minute video usually takes a few seconds.
3. **Proofread**: fix typos directly in the list on the right. Click a line to jump to it. The tools at the end of each line set start / end time, split, merge, insert and delete.
4. **Cut** (optional, for rough cuts). The tool bar above the seek bar holds the range tools, playback and the view switch; the **Cut** tab holds the transcript and four tools (AI suggestions, pause removal, the list of cut pieces, recording), one open at a time. Drag the line between the tools and the transcript to give either one more room; drag it to the top, or double-click it, to fold the tools so the transcript fills the panel. Hover over any button to see what it does; the small `?` icons explain each tool.
   - **By text**: on the **Cut** tab, click the sentences you don't want in the transcript (Shift for a range, Ctrl for several) and press `Delete`. Press it again to restore.
   - **By time**: press `I` where the cut should start and `O` where it should end, then `Delete` (or use the bracket and scissors buttons on the tool bar). You can also drag on the thin strip under the seek bar. The headphones button plays across the cut so you can hear whether it flows.
   - **Split into pieces**, as in CapCut: press `B` (or `Ctrl+B`, or the split button on the tool bar) to split at the frame on screen; a white mark appears on the seek bar. Click a piece on the thin strip to select it and press `Delete` to cut it. `Q` deletes from the previous split point (or the start) up to the frame on screen, `W` from there to the next split point (or the end). Right-click the seek bar for “Delete this piece” and “Delete everything to the left / right”; right-click on a mark, or press `B` on it again, to take it away. Split points are only marks: what's cut shows in red as usual, and restore-all keeps them.
   - **Remove pauses**: cut the silence between phrases in one click, with settings for how long a pause must be and how much breathing room to keep. Gaps longer than 3 seconds are treated as B-roll and kept by default.
   - Red marks under the seek bar show what's cut; playback skips them. Each piece in the cut list can be restored on its own, and the restore-all button next to the totals goes back to the original.
   - **Source / Final cut** (on the tool bar, or `P`): the final-cut view shows the video as it will be exported. The seek bar, ruler and clock use the exported length, cut parts are joined up, and you can keep cutting. The Subtitles tab follows too: cut lines are left out and the times are final-cut times (a time you type there is taken as final-cut time). To bring back a cut line, switch to Source and restore it.
   - **Re-record a line or add a voice-over** (optional): see below.
5. **Style**: on the **Style** tab, adjust font, size, color, outline, background box and position, with a live preview (drag a slider, or type a value into the box beside it). **Exact preview** (the picture button at the right end of the tool bar) shows the frame exactly as the export will render it. Save a style as a preset to reuse it.
   - **Subtitle language**: Chinese, English or bilingual. The English lines come from **Translate to English** on the Subtitles tab (AI, only the lines you kept), which switches to bilingual when it's done; for bilingual subtitles choose which line is **on top** and the size of the English one. The export and the SRT follow this setting.
   - **Save a frame** (the camera button next to Exact preview): downloads the frame on screen as a full-quality PNG from the original video, without subtitles, e.g. for a cover. For one with the subtitles drawn in, open Exact preview and click **Download this image**. Step with `,` `.` to pick the exact frame.
6. **Cover** (optional): on the **Cover** tab, make a cover for the video in 16:9 and 4:3. The cover button on the tool bar opens it with the frame on screen as the background.
   - **The picture**: while the tab is open, the seek bar under it still moves the playhead and a small picture in the panel shows that frame (step with `,` `.`). Click **Use this frame as the background**, or add the frame as a picture. Frames come from the original video at full quality. A vertical frame sits in the middle with a blurred copy (or a solid color) filling the sides; drag or resize it, or click **Fill** / **Show all**.
   - **Text**: **Add text**, type it (Enter for a new line), then font (the Chinese and English fonts on your computer, plus any `.ttf` / `.otf` you put into the `fonts` folder), size, bold, color, alignment, letter and line spacing, outline or box, shadow and its color: the same as subtitles, and **Use the subtitle style** copies them over. Sizes and percentages can be typed or dragged.
   - **Text templates**: once a text looks right, click **Save as template** and name it: font, size, colors, outline or box, shadow, spacing, alignment and position are saved, for every project. Pick a template and the selected text takes that look; **Add text** then uses it too, in the same place, so next time you only type the words.
   - **Pictures**: drag PNG / JPG files from your computer onto the cover (a transparent PNG stays transparent), or use **Add picture**; set the size and opacity.
   - **Cut out** (for collages): keep only the person or thing in a picture. Select a picture and click the **Cut out** button that appears under it on the cover (or double-click the picture, or click the cut-out icon in its row of the layer list). For the background, click **Cut out from the background** under its settings, or the icon in its row. **Cut out the subject** finds the main subject by itself (about 7 seconds). To keep just one of several: click on it (green dot); more clicks make it more exact; a right click (red dot) leaves a part out; or draw a box. The bright part is what's kept. You can also say it in words (for example: the man with glasses on the right): the vision model finds it and draws the box, which costs about ¥0.0015 each time; everything else runs on your computer and is free. **Finer edges** (on by default) cleans up hair and clothes for a click or box cut. **Use it** turns the picture into a transparent PNG of just that part, in exactly the same place; cut from the background, it becomes a new picture over it, so you can change the background behind it. One `Ctrl+Z` undoes it. Needs the cutout models (see the installation).
   - On the cover, drag to move and drag a corner to resize; things snap to the center lines. Double-click text to edit it, or a picture to cut it out. Arrow keys nudge (Shift: 10 pixels), `Delete` removes, `Ctrl+Z` / `Ctrl+Y` undo and redo. Layers can be reordered, duplicated and deleted. The cut keys do nothing on this tab, so nothing gets cut out of sight.
   - **16:9 / 4:3**: switch at the top. Each ratio has its own layout: the first time you switch, it starts as a copy of the one shown (positions moved to fit); after that the two are changed separately and don't affect each other. Export this ratio or both, as JPG or PNG: 1920×1080 and 1440×1080, exactly what you see. A copy stays in the project for publishing later. YouTube covers must be under 2 MB.
7. **Publish** (optional): on the **Publish** tab, write the title, description and tags, then publish.
   - **Bilibili / YouTube / Xiaohongshu**: switch at the top; each keeps its own version. The text model reads the subtitles left in the cut (each ask costs a little; the tab shows roughly how much).
   - **Write 5 titles** gives five from different angles; click one to use it, or edit it. **5 more** adds new ones on top, different from the earlier ones. YouTube titles come in English and Chinese: the English is written for viewers who don't read Chinese, not word for word. Xiaohongshu titles are 20 characters at most.
   - **Write the description** sums up the main content in the video's order, with tags (Bilibili) or topics (Xiaohongshu). YouTube's description is the Bilibili one translated: click **Use the Bilibili description and tags**, edit if you like, then **Translate into English (description and tags)**; English tags are added in front of the Chinese ones.
   - Titles and descriptions have an optional request box to steer them (for example: put a place name in the title, keep it light, under 150 words); left empty, the defaults apply.
   - Everything is saved in the project as you type; **Copy** puts it on the clipboard. For YouTube, copy each language, or both together, English first (the title as “English | 中文”). The counters show each platform's limits (Bilibili 80 / 2000 characters, YouTube 100 / 5000, Xiaohongshu 20 / 1000).
   - **Publishing**, in the lower part of the tab, for the platform chosen at the top: pick the exported video, the cover, an optional schedule time and the AI-content declaration. Each attempt is listed under it.
     - **Bilibili and Xiaohongshu**: **Sign in** once: a browser window opens the site, and you sign in there yourself (for example by scanning the QR code). Then **Open the upload page and fill it in**: an Edge (or Chrome) window uploads the video and fills in the title, description, tags or topics, cover, schedule and declaration. **It never clicks 发布 / 立即投稿**: check the page and click it yourself, or close the window. Anything it couldn't fill is listed, to do by hand in the same window (the sites change their pages now and then).
     - **YouTube**: uploads through YouTube's official API, no web page: the title, the description (English first; the Chinese title and description are also set as the video's Chinese version), tags, category, visibility or a scheduled time, the thumbnail and the altered-content flag. Needs a one-time setup, below.
     - **Covers** are the pictures exported from the Cover tab: Bilibili takes the 4:3 one as its home-feed cover and the 16:9 one for the channel page; YouTube takes the 16:9 one as the thumbnail. The tab shows exactly the pictures that will be uploaded. If the cover was changed after exporting, it's exported again from the Cover tab automatically.
8. **Export**, on the **Export** tab:
   - **Download SRT**: just the subtitle file. If you made cuts, it asks which version: **Final cut** (only the kept lines, timed to the cut video, to go with the exported video) or **Original** (every line, timed to the original video).
   - **Export video**: check “Burn subtitles into the video” for a finished video; uncheck it to export only the rough cut.
   - **Fast** mode uses Intel integrated-graphics hardware encoding and falls back to the CPU if there's none. **High quality** always encodes on the CPU: slower, but better quality.

All changes are saved automatically.

**Undo and redo, everywhere**: `Ctrl+Z` undoes the last change wherever it was made (subtitle text and times, cuts, pauses, split points, recordings, style, cover, title and description), even from another tab; `Ctrl+Y` (or `Ctrl+Shift+Z`) redoes. The arrow buttons at the top do the same and show what they would undo. **History** lists the changes since the project was opened, newest first, each with its tab and time; click one to go back to just after it (several steps at once), and click a greyed one to go forward again. Making a new change after going back drops the greyed ones. While typing in a box, `Ctrl+Z` undoes the typing first, as usual. The history starts fresh when you open a project; generating the subtitles again clears the subtitle, cut and recording steps.

#### Publishing to YouTube: one-time setup

YouTube uploads go through your own OAuth client in Google Cloud (free):

1. At [Google Cloud Console](https://console.cloud.google.com/), create a project and enable **YouTube Data API v3** (APIs & Services → Library).
2. On the OAuth consent screen choose **External** and fill in the app name and email. Then set the publishing status to **In production**; in "Testing", Google ends the sign-in after 7 days.
3. Under Credentials, create an **OAuth client ID** of type **Desktop app** and download its JSON file.
4. In the app: Publish tab → YouTube → **Choose the OAuth client file…**, then **Connect YouTube**. Google warns that the app isn't verified: click **Advanced** and continue (it's your own app).

A project can upload up to 100 videos a day through the API.

#### Publishing to Bilibili and Xiaohongshu

The browser filling needs Microsoft Edge or Google Chrome (Edge comes with Windows) and the `playwright` package from `requirements.txt`; no other browser is downloaded. Each site keeps its own sign-in in its own browser profile. The page steps follow two MIT-licensed projects: [social-auto-upload](https://github.com/dreammis/social-auto-upload) (Xiaohongshu) and [bilibili-upload-skill](https://github.com/grapeot/bilibili-upload-skill) (Bilibili).

#### Re-recording a line and voice-over

Under the seek bar there are sound lanes. **Original** shows the video's own sound as a waveform; the **Voice-over** lane appears once you've recorded one. Right-click a lane (or the seek bar) for the actions, or use the **Record** tool on the **Cut** tab. You need a microphone; headphones keep the speakers out of the recording.

- **Re-record a line**: select the line in the transcript (or a range on the seek bar) and press `R`. The 2 seconds before it play first; when the line comes, the original goes quiet and you say it again along with the picture. It stops by itself shortly after the line, or press Space. The new take replaces the line's sound and is matched to the original, all on your computer with no AI service or cost: the same tone (EQ measured against the original line), the same loudness, the original's room sound laid under it (taken from its pauses), and the speech placed where the original speech started. If it's a little longer than the line it borrows the following pause or is sped up a little at the same pitch. With **Update the subtitle** on, the take is recognized and its words go into the line. Lips can't follow the new words, so this works best when the face isn't in shot or the change is small.
- **Voice-over**: switch the Record tool to **Voice-over** and press `R` where it should start. After a 3-second countdown it records while the video plays; press Space to stop. A voice-over keeps your own voice (only noise reduction and a matching level), and the original under it can be **kept**, **lowered** (about −12 dB) or **muted**. It's laid on the final cut, so cutting around it doesn't chop it up.
- **Muting the original**: select a range on the seek bar, right-click, and choose to mute or lower the original there.
- Every recording is listed in the Record tool with its volume, a play button and delete. Click one on a lane to select it: `Delete` removes it, `R` records it again. Recordings are mixed in when you export, and `Ctrl+Z` undoes them like any cut.

**Finishing in CapCut?** Export with “Burn subtitles into the video” unchecked to get `name_cut.mp4` (`name_粗剪.mp4` when the interface is in Chinese), download the SRT, and import both into CapCut.

#### Keyboard shortcuts

| Key | Action |
|---|---|
| Space | Play / pause |
| ← / → | Back / forward 1 s (hold Shift for 0.1 s) |
| , / . | Previous / next frame |
| + / - / 0 | Zoom the timeline in / out / show all |
| I / O | Set the start / end of the cut range |
| B / Ctrl+B | Split at the frame on screen (on a split point: take it away) |
| Q / W | Delete left: from the previous split point to here / Delete right: from here to the next split point |
| Delete | Delete the selected recording; otherwise cut / restore the selected range (any tab), or the selected sentences (on the Cut tab) |
| P | Switch between the source and final-cut views |
| R | Start / stop recording (re-record a line or voice-over, whichever the Record tool is set to) |
| Esc | Clear selection; while recording, throw the take away |
| Ctrl+Z | Undo (any tab; see History at the top) |
| Ctrl+Y / Ctrl+Shift+Z | Redo |

### Footage library (Footage to video)

The first step of **Footage to video** turns a batch of raw footage into a wall of shots you can browse and sort.

1. On the home page choose **Footage to video**, then drag in all the videos and photos from one shoot (or click to pick several). This creates a footage batch.
2. The app analyzes each file in the background:
   - splits videos into shots (fragments under 0.5 s are merged, shots over 15 s are split);
   - grabs three keyframes per shot;
   - marks blurry, shaky, dark, overexposed and very short shots as **Excluded**;
   - recognizes speech (**Recognize speech**, on by default) and shows each shot's words under it.

   Shots appear while the analysis is still running.
3. Hover over a shot to play it. Click a shot to switch it between **Keep** and **Excluded**; the automatic marks are only suggestions. Hovering also shows why a shot was marked.
4. Filter by file, status or orientation. Drop more files onto the page (or click **Add footage**) to add them to the batch.

Photos count as one shot each; iPhone HEIC photos are supported.

#### Shot understanding (needs an API key, costs money)

**Understand shots** sends each kept shot's keyframes and speech to a vision model (Alibaba Cloud Bailian `qwen3-vl-plus` by default). It writes a short description and tags: scene, subjects, shot size, camera movement, mood, what the shot is good for (opening, selling point, atmosphere, transition, ending), an appeal score, and whether faces, license plates or text are visible.

1. Create an API key in the Bailian console and put it in `config.toml` under `[providers.bailian]` as `api_key` (or set the `DASHSCOPE_API_KEY` environment variable).
2. Optional: add the model's prices from the Bailian console to `[models.vision]` as `price_in` / `price_out` (yuan per million tokens), so the app can show costs. Without them it shows tokens only.
3. Click **Understand shots**. The app first shows how many shots it will send and roughly how many tokens (and yuan) that is; nothing is sent until you confirm. Progress shows the tokens used so far, and **Stop** ends the run.

- Only kept shots without tags are sent; excluded shots cost nothing.
- Results are cached: a shot that was already analyzed (even in another batch) is not sent again.
- Click ✎ on a shot to see its keyframes and edit the tags by hand. Hand edits are never overwritten by later runs; **Understand this shot again** asks the model again for just that shot.
- Use the search box (descriptions, tags, speech) and the **Any use** filter to find shots.

#### Style templates from reference videos (needs an API key, costs money)

A style template describes how a hit video is made, so new videos can follow the same recipe: its sections (hook, build-up, selling points, call to action...), rhythm, caption and on-screen text style, and voice-over.

1. Save a hit video you like with the Douyin or Xiaohongshu app's own save button, and drop it onto **Reference videos** on the "Footage to video" home page. Each video becomes its own reference; the app finds its shots and recognizes its speech (free, on this computer).
2. Open the reference and click **Make style template**. The vision model looks at each shot (what it shows, on-screen text and its style, techniques), then the text model (`[models.text]` in `config.toml`, `qwen-plus` by default) summarizes the whole video. The cost estimate is shown first; nothing is sent until you confirm.
3. The page shows the reference's shots on the left, grouped into the template's sections, and the template on the right. Every field can be edited; click **Save**.

- Durations, shot counts, the number of cuts in the first 3 seconds and the speech rate are measured by the app, not guessed by the model.
- Templates keep only the method, never the video's pictures, music or wording. If the summary copies a phrase from the video's speech or on-screen text, the model is asked to rewrite it.
- **Delete video file** removes the hit video itself but keeps its analysis. Deleting a reference keeps the templates made from it.
- **Remake template** replaces the template's content (keeping its name). Shots are not sent again, so remaking only costs the summary.

#### Edit plans: storyboards from your shots (needs an API key, costs money)

With understood shots and a style template, the app can plan the video: which shots, in which order, how long each, and the caption and on-screen text for every segment.

1. On a footage batch, click **Plan a video**. Pick a style template, the target length (defaults to the template's), the platform (Douyin / Xiaohongshu), what to highlight, the tone, and how many versions (1-3; the versions take different angles: safe, selling points, mood).
2. The cost estimate is shown first; nothing is sent until you confirm. The text model writes the versions at the same time.
3. The storyboard opens: one row per segment with its shot, in/out points, length, caption, on-screen text and sound (original or muted). Everything can be edited and is saved automatically.
   - **Change shot** lists similar shots first; **+ Add segment** adds one; ↑ ↓ ✕ reorder and delete.
   - **Rewrite** asks the model for just that segment (one small request).
   - **▶ Play through** plays the segments one after another straight from the footage, with the captions on top, no rendering needed. Click a thumbnail to start from that segment.
   - **Checks** on the right list problems: a shot used twice, a missing or excluded shot, segments too short, captions too long to read, words that advertising law forbids (最, 第一, 顶级...), the total length off target, a must-use shot left out.

- Click ★ on a shot card to make it **must-use**: every plan has to include it.
- Only kept shots that have been understood are used. Untagged shots are listed in the dialog so you can understand them first.
- What code can fix costs nothing: in/out points are kept inside the shots and lengths are scaled to the target. Only problems the model has to fix (wrong shots, forbidden words, total far off) are sent back to it, at most twice; after that the version is kept and its problems are shown in **Checks**.
- Plans are saved per batch; reopen them from the strip on the batch page. **Plan again** makes a new plan with the same brief.

#### Rendering the video

On the storyboard, click **Render video**. The version becomes a 1080×1920 vertical video (30 fps) and opens as a new project in subtitle editing, where you proofread the subtitles, change their style, cut further and export as usual.

- **Horizontal footage**: crop the centre to fill the frame, or show it whole over a blurred copy.
- **Photos** get a slow zoom in or out.
- **Sound**: segments set to *Original sound* keep it, the others are silent. Optionally add background music: upload your own music file in the dialog (only music you have the rights to). It loops to the length of the video, fades out at the end, and is lowered automatically while someone speaks. Loudness is levelled for the whole video.
- **On-screen text** is burned into the picture (big yellow text near the top). Edit it on the storyboard before rendering.
- **Subtitles**: each segment's caption becomes subtitles timed to that segment. Segments that use the shot's own speech get subtitles from speech recognition instead, so they match what is actually said.
- Rendering runs on this computer and costs nothing. **Open video** on the storyboard reopens the last render of that version.

### Improving recognition accuracy

Click **Hotwords / corrections** in the top-right corner:

- **Hotwords**: one proper noun per line (places, shop names, people, brands). Recognition will favor these words. Works best with a few dozen at most.
- **Corrections**: fixed mistakes that hotwords can't fix, written as `wrong => right`, replaced automatically after recognition.

Recording quality matters most: a lavalier mic beats a phone held close, and a phone held close beats one far away.

### Batch processing from the command line (optional)

To process many videos without the web page:

```powershell
.\.venv\Scripts\python.exe subtitle.py gen footage_folder\
```

| Command | What it does |
|---|---|
| `gen video-or-folder` | Recognize and write `.srt` / `.ass` / `.words.json` next to each video |
| `burn video` | Burn the matching `.srt` (you can edit it first) into `name_字幕.mp4` |
| `run video-or-folder` | Recognize and burn in one go |
| `resplit video` | Re-break lines with a different line length, without recognizing again |

Common options: `--max-chars 12` (characters per line, default 14), `--style 黄字` (style name, see `styles.json`), `--crf 20` (burn quality, lower is sharper, default 18), `--force` (recognize again even if an `.srt` exists). Full list: `subtitle.py -h`.

### Let an AI agent edit (MCP)

[mcp_server.py](mcp_server.py) turns Subtitle Studio into an [MCP](https://modelcontextprotocol.io) server, so an AI agent such as Claude Code can edit for you in plain words: "import D:\videos\today.mp4, cut the first take I fumbled and the 'wait a second' at the end, keep the intro, then remove the pauses".

- **What it can do**: import a video file from this computer, generate its subtitles, list projects, read the transcript as numbered lines with times, look at a frame, cut or restore lines, cut a time range, turn pause removal on or off, undo, move the player, export and follow the export.
- **You stay in control**: edits run in the open page with the same functions as its buttons. You watch each one happen, it is saved as usual, and it shows in **History** with an **AI** tag. Ctrl+Z takes it back. Nothing is ever deleted: cuts are ranges skipped on export.
- **Privacy**: the app still runs on this computer, but the agent's model sees what the tools return (transcript text, frames it asks for), so those go to the agent's provider.

**With Claude Code**: the repository has a [.mcp.json](.mcp.json), so Claude Code started in this folder offers the `subtitle-studio` server. Approve it, check it under `/mcp`, start the app and open it in the browser, then ask.

**Other MCP clients**: run `python mcp_server.py` as a stdio server from this folder. It uses only the Python standard library. Set `SUBTITLE_STUDIO_URL` if the app isn't at http://127.0.0.1:8765.

### Where your data lives

- Imported video copies, subtitles and exports are in `workspace\projects\`. Deleting a project on the home page deletes its folder; your original video is untouched. Cover pictures and cutouts are in the project's `cover` folder.
- The cutout models are in `models\` (see [models/SOURCES.md](models/SOURCES.md)); they're not in git.
- Publishing data is in `workspace\publish\`: the browser profiles that keep your Bilibili and Xiaohongshu sign-ins, and the YouTube client file and sign-in. They are credentials: they stay on this computer and are never committed. **Sign out** on the Publish tab removes a site's profile. Each project's publishing records are in its `publish_records.json`.
- Footage batches (file copies, keyframes, analysis results) are in `workspace\libraries\`. Deleting a batch deletes its folder; your original files are untouched.
- Personal settings are in `hotwords.txt`, `corrections.txt`, `styles.json` and `config.toml`. They are created from the matching `*.example.*` templates on first run and are listed in `.gitignore`, so they are never committed.
- `config.toml` holds the address, API key and model names for large language models (Alibaba Cloud Bailian, etc.). Only “Footage to video” uses it; you don't need it for subtitles. Instead of writing the key into the file, you can set the `DASHSCOPE_API_KEY` environment variable. The web page only shows whether a key is set, never the key itself.
- Reference videos are in `workspace\libraries\` too; style templates are in `workspace\templates\` (one JSON file each). Edit plans are in the `plans` folder of their batch. Rendered videos become ordinary subtitle projects in `workspace\projects\`; background music files are in `workspace\music\`.
- Shot-understanding results are cached in `workspace\cache\understand\`. Deleting that folder only means shots are sent to the model again next time.
- The app only listens on `127.0.0.1`, so other devices on your network can't reach it.

### FAQ

**Double-clicking the .bat says the environment isn't installed**
Step 4 of the installation isn't done yet.

**Import or export fails with “file not found” (WinError 2)**
FFmpeg is probably missing, or the window was opened before FFmpeg was installed. Run `ffmpeg -version` in a new PowerShell window to check.

**The console says port 8765 is in use**
The app is already running: just open <http://127.0.0.1:8765>. Or close the earlier console window and start again.

**After updating the code, Footage to video says a Python package is missing**
New features sometimes need new packages. In the program folder run `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` again, then restart.

**Some phone videos (HEVC / 10-bit) take a moment after import**
Browsers can't play that format, so the app makes a preview copy. Export still uses the original video, so quality isn't affected.

**Recording says there's no microphone permission**
Click the icon at the left of the address bar, allow the microphone for this page, and try again. Use Chrome or Edge.

### Files

```
app.py              FastAPI entry point: mounts the routers and serves the page
subtitle.py         Recognition, line breaking, SRT/ASS, burn-in (also a command-line tool)
mcp_server.py       MCP server for AI agents (standard library only); .mcp.json registers it with Claude Code
studio/             Backend
  api_*.py          HTTP routes, one file per area
  projects.py       Project storage (workspace/projects/<id>/)
  jobs.py           Background jobs with progress
  media.py          FFmpeg / ffprobe helpers, encoder choice
  llm.py            Model calls: OpenAI-compatible API, JSON checked with Pydantic, token cost
  asr.py            Speech recognition jobs
  cutting.py        Cuts and export
  audio.py          Re-recorded lines and voice-over
  proofread.py      AI proofreading and translation
  review.py         AI edit suggestions
  vlog.py           Vlog rough cut
  api_cover.py, fonts.py, cutout.py      Cover maker, fonts, subject cutout
  publish.py, autopub.py, youtube.py     Titles and descriptions, browser filling, YouTube upload
  library.py, understand.py, templates.py, director.py, render.py
                    Footage to video: shots, shot understanding, style templates, edit plans, rendering
  api_agent.py      Hands AI agents' edits to the open page (web/agent.js)
  config.py, i18n.py                     Settings, messages in two languages
web/                Front end (plain JavaScript): app.js is the core; timeline, audio, review, proofread,
                    cover, publish, autopub, history, agent and i18n each have their own file
models/             Cutout models (downloaded separately; SOURCES.md lists them)
启动字幕工作台.bat   Double-click to start
requirements.txt    Python dependencies
*.example.*         Templates for hot words, corrections, style presets and model config
```

### License

Copyright (C) 2026 GavinYao2334. All rights not granted by the license are reserved.

Subtitle Studio is free software under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0). You may use, study, change and share it. If you share a changed version, or let other people use a changed version over a network (for example as a website or an online service), you must make its complete source code available to them under the same license.

**Commercial license.** To use this code in closed-source software or in a service without the AGPL-3.0 obligations, a separate commercial license is available from the author. Contact me through [GitHub](https://github.com/GavinYao2334).

**Contributions.** By sending a pull request you agree that your contribution may be distributed both under the AGPL-3.0 and under the author's commercial licenses.

**Third-party parts** keep their own licenses. The Bilibili and Xiaohongshu upload steps follow [social-auto-upload](https://github.com/dreammis/social-auto-upload) and [bilibili-upload-skill](https://github.com/grapeot/bilibili-upload-skill) (both MIT). Models and other software are not part of this repository and keep their own terms: the speech model (downloaded by FunASR from ModelScope on first use), the cutout models ([models/SOURCES.md](models/SOURCES.md)), the Python packages, FFmpeg and any fonts you add.

---

<a id="chinese"></a>

## 中文

**字幕工作台** 是一个在浏览器里用的本地视频后期工具，面向中文口播和 vlog：从一段原始录像一路做到发布，包括字幕、按文字剪辑、重录、封面、标题、导出和发布。识别、剪辑、音频和渲染都在你自己的电脑上完成；只在需要判断的地方用大模型，每次付费调用前先显示估算的费用。

![流程：一段视频或 vlog 素材在本机识别字幕，经大模型校对、翻译，按文字剪辑，重录和旁白，做样式、封面和标题，用 FFmpeg 导出，发布到 B 站、小红书和 YouTube。一批素材经过镜头理解、编排分镜、生成成片，也进入按文字剪辑这一步。](docs/pipeline-zh.svg)

### 功能

- **字幕**：一键离线识别，按短视频习惯断句，支持热词和纠错表；AI 校对错字、翻译成英文；中文、英文或中英双语字幕，导出 SRT 或烧录进 MP4。
- **按文字剪辑**：在文稿里剪掉句子，在可放大、精确到帧的时间轴上剪任意一段，一键去停顿，像剪映一样分割和删除左右。AI 剪辑建议找出口头禅、重录、跑题的句子，或者只留精华。成片视图不用渲染就能直接播放剪好的效果。
- **音频**：原地重录一句，自动对齐原片的音色、音量和环境声；或者加旁白；任意一段原声可以静音或压低。
- **Vlog 精剪**：一次出门拍的多段素材，按拍摄时间排好，拼成一条。
- **封面制作**：视频帧 + 文字 + 图片，16:9 和 4:3 各一套布局，文字模板，抠图（一键抠主体、点选框选，或者用文字描述）。
- **标题和发布**：AI 为 B 站、YouTube（英文和中文）、小红书写标题、简介和标签。在你自己的浏览器里填好 B 站、小红书的投稿页，最后由你点发布；YouTube 通过官方接口上传。
- **素材成片**：一批素材逐个镜头理解，按参考视频提炼出的风格模板，由大模型编排分镜，生成竖屏成片。
- **全局撤销**：整个项目一条历史记录，在任何页面都能撤销。界面支持中文和英文。
- **AI 能直接剪（MCP）**：内置 MCP 服务器，Claude Code 等 AI agent 能导入视频、读字幕、看画面、剪视频；它的每一步都在打开的网页上实时显示，按 Ctrl+Z 就能撤回（[详细说明](#让-ai-来剪mcp)）。

### 技术实现

- **本地优先**：语音识别（FunASR Paraformer）、抠图（BiRefNet 用 ONNX Runtime，SAM 2.1 用 transformers）和所有 FFmpeg 处理都在 CPU 上运行，视频不离开电脑。大模型通过任意 OpenAI 兼容接口调用（默认是阿里云百炼的千问）。
- **模型做判断，程序做计算**：模型的回复是 JSON，用 Pydantic 校验；有问题就带着问题让它重写；程序自己能算的（时间、时长、行号）直接在代码里修正，不再问模型。
- **精确到帧**：剪辑点按整帧取整，取整方式和导出一致，所以时间轴、成片视图和导出的文件对得上。
- **一张滤镜图**：导出时原声、重录、旁白、静音和压低在同一张 FFmpeg 滤镜图里混好；有英特尔核显时用 Quick Sync 硬件编码。
- **自动化，但人做最后决定**：浏览器自动填写（Playwright）用的是你自己的 Edge 资料；每次点击都要经过检查，发布、提交按钮一律不点。YouTube 用 OAuth 2.0 + PKCE 授权，可续传上传，断线后从断点接着传。
- **前端不用构建**：原生 JavaScript + FastAPI 的 JSON 接口；封面编辑器用 Canvas 按导出分辨率绘制，Web Audio 实时预览，各个页面共用一条基于快照的撤销历史。
- **全程双语**：界面文字和后端提示都有中文、英文两份。
- **零依赖的 MCP 服务器**：标准库手写 JSON-RPC 2.0（stdio）。读取直接走后端接口；编辑通过长轮询交给打开的网页，和按钮走同一套函数，剪辑规则只有一份，AI 的每一步都看得见、能撤销。

| 层 | 技术 |
|---|---|
| 后端 | Python 3.11+、FastAPI、Uvicorn、后台任务线程 |
| 前端 | HTML、CSS、原生 JavaScript、Canvas、Web Audio |
| 视频和音频 | FFmpeg / ffprobe、PySceneDetect、OpenCV、Pillow、NumPy |
| 语音 | FunASR Paraformer（本机 CPU） |
| 图像 | BiRefNet lite（ONNX Runtime）、SAM 2.1 small（PyTorch CPU） |
| 语言和视觉模型 | OpenAI 兼容接口（默认百炼千问）、Pydantic |
| 发布 | Playwright + Edge / Chrome、YouTube Data API v3 |
| AI agent | Model Context Protocol（stdio 上的 JSON-RPC 2.0） |

> 目前只支持 **Windows 10 / 11**。识别以普通话为主，夹杂少量英文也能识别。
>
> 首页有三个入口：**字幕剪辑**（一条已经拍好的视频）、**Vlog 精剪**（一次出门拍的多段素材）、**素材成片**（一批素材按风格模板剪成短视频，[详细说明](#素材库素材成片)）。
>
> 界面支持中文和英文。第一次打开时跟随浏览器语言，之后可以在右上角 **⚙ 设置** 里随时切换。

### 安装

只需要做一次。

#### 1. 安装 Python

到 [python.org](https://www.python.org/downloads/windows/) 下载 Python 3.11 或更新的版本并安装。

#### 2. 安装 FFmpeg（7.0 或更新的版本）

打开 PowerShell，运行：

```powershell
winget install Gyan.FFmpeg
```

装完后**重新打开**一个 PowerShell 窗口，运行 `ffmpeg -version`，能看到版本号就说明装好了。

#### 3. 下载本仓库

用 git：

```powershell
git clone <本仓库地址>
```

或者在仓库页面点 **Code → Download ZIP**，解压到任意文件夹。

#### 4. 安装依赖

在仓库文件夹的空白处按住 Shift 点右键，选“在此处打开 PowerShell 窗口”，依次运行：

```powershell
py -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

这一步会下载 PyTorch（CPU 版）等依赖，大约 1 GB，需要几分钟。

可选：封面制作里的 **抠图** 需要两个模型（约 410 MB），放在 `models` 文件夹里。下载地址、文件名和 SHA-256 校验值见 [models/SOURCES.md](models/SOURCES.md)。不装也不影响其他功能。

### 启动

双击 **`启动字幕工作台.bat`**，浏览器会自动打开 <http://127.0.0.1:8765>。关闭那个黑色窗口就退出程序。

第一次启动时会自动下载识别模型（约 2 GB，保存在 `%USERPROFILE%\.cache\modelscope`），等右上角显示“模型：就绪”就可以生成字幕了。之后每次启动，加载模型大约需要 20 秒。

### 使用

1. **导入**：在首页选 **字幕剪辑**，把视频拖进页面，或者点击选择文件。
2. **生成字幕**：在“字幕”页点 **生成字幕**。识别很快，1 分钟的视频通常几秒钟就好。
3. **校对**：在右侧列表里直接改错字。点一行，画面会跳到对应位置。每行末尾的工具可以设置开始 / 结束时间、拆分、合并、插入、删除。
4. **剪辑**（可选，粗剪用）：进度条上方的工具栏放着选区工具、播放和视图切换；“剪辑”页放文稿和四个工具（AI 建议、去停顿、剪掉的片段、录音），一次只开一个。工具和文稿之间的分隔线可以上下拖，给哪边多留点地方都行；拖到最上面或双击它，工具区收起，文稿占满。鼠标停在按钮上会显示它的作用，小 `?` 图标里是每个工具的说明。
   - **按文字剪**：在“剪辑”页的文稿里点选没用的句子（Shift 连选、Ctrl 多选），按 `Delete` 剪掉，再按一次恢复。
   - **按时间剪**：播放到要剪的开头按 `I`，到结尾按 `O`，再按 `Delete`（也可以点工具栏上的括号和剪刀按钮）。也可以在进度条下方的细条上按住拖动选一段。耳机按钮可以先听剪完后接得顺不顺。
   - **分段剪**（和剪映一样）：按 `B`（或 `Ctrl+B`，或工具栏上的分割按钮）在当前这一帧分割，进度条上出现一条白线。点细条上的一段选中它，按 `Delete` 剪掉。`Q` 删除从上一个分割点（没有就从开头）到当前这一帧之前，`W` 删除从当前这一帧到下一个分割点（没有就到结尾）。右键进度条还有“删除这一段”“删除左边全部 / 右边全部”；在分割点上右键，或在它上面再按一次 `B`，就去掉它。分割点只是标记：剪掉的部分照样是红条，“全部恢复”也会保留分割点。
   - **去停顿**：一键剪掉说话之间的空白，可以设置多长的停顿才剪、保留多少留白。超过 3 秒的空白默认当作空镜保留。
   - 进度条下方的红条就是剪掉的部分，播放时会自动跳过。“剪掉的片段”列表里每段都能单独恢复，总时长旁边的“全部恢复”按钮一键回到原样。
   - **原片 / 成片**（工具栏上，或按 `P`）：成片视图显示导出后的样子，进度条、刻度和时间都是导出后的长度，剪掉的部分自动接上，还可以接着剪。“字幕”页也跟着变：不显示剪掉的字幕，时间按成片算（在这里改时间也按成片时间填）。想加回剪掉的句子，切回原片恢复它。
   - **重录一句、加旁白**（可选）：见下面。
5. **样式**：调整字体、字号、颜色、描边、底框和位置，画面上实时看到效果（拖滑块，或者在旁边的框里直接输入数字）。点 **精确预览**（工具栏最右边的图片按钮）可以看导出时真实渲染出来的画面。调好的样式可以存为预设。
   - **字幕语言**：中文、英文或中英双语。英文来自“字幕”页的 **翻译成英文**（AI，只翻没剪掉的句子），翻完会自动切到中英双语；双语时可以选 **上面一行** 是中文还是英文，以及英文的字号。导出的视频和 SRT 都按这里的设置来。
   - **保存这一帧**（精确预览旁边的相机按钮）：把当前这一帧存成原视频完整画质的 PNG，不带字幕，可以拿来做封面。要带字幕的，打开精确预览，点 **下载这张图**。用 `,` `.` 逐帧挑到想要的那一帧。
6. **封面**（可选）：在“封面”页给视频做 16:9 和 4:3 的封面。点工具栏上的封面按钮，会直接打开这一页，用当前这一帧当背景。
   - **画面**：这一页开着时，下面的进度条照样能拖，面板里的小图显示播放位置的那一帧（`,` `.` 逐帧挑）。点 **用这一帧作背景**，或者把这一帧加成一张图片。帧取自原视频，完整画质。竖屏的画面放在中间，两边用模糊的同一画面（或纯色）填满；画面可以拖动、缩放，也可以点 **铺满** / **完整显示**。
   - **文字**：点 **加文字**，输入文字（回车换行），再选字体（电脑里的中文、英文字体，再加上放进 `fonts` 文件夹的 `.ttf` / `.otf`）、字号、加粗、颜色、对齐、字间距、行距、描边或底框、阴影和阴影颜色：和字幕一样，点 **套用字幕的样式** 一键照搬。字号和百分比可以输入也可以拖。
   - **文字模板**：一段文字调好后，点 **存为模板** 起个名字：字体、字号、颜色、描边或底框、阴影、间距、对齐和位置都存下来，所有项目都能用。选一个模板，选中的文字就换成这个样子；之后点 **加文字** 也直接用它，位置也一样，下次只要输入文字。
   - **图片**：把电脑里的 PNG / JPG 直接拖到封面上（透明背景的 PNG 保持透明），或者点 **加图片**；可以调大小和不透明度。
   - **抠图**（拼图用）：只留下图里的人或东西。选中一张图片，封面上它下面会出现 **抠图** 按钮（也可以双击图片，或者点图层列表里它那一行的抠图图标）。要抠背景，点背景设置下面的 **抠背景里的人或东西**，或者背景那一行的图标。**一键抠主体** 自动找出主要的人或东西（大约 7 秒）。几个里只要一个：在它上面点一下（绿点），多点几下更准；右键点（红点）是不要的地方；也可以框一下。亮的部分就是留下的。也可以用文字说（比如：右边戴眼镜的男生），由视觉模型找出来框上，每次约 ¥0.0015；其他步骤都在本机做，不花钱。**精修边缘**（默认打开）会把点选、框选的头发和衣角修细。点 **用抠好的**，图片就换成只有这部分的透明 PNG，位置不变；从背景抠的会加成一张新图片盖在原处，换背景后人还在。`Ctrl+Z` 一下就能撤销。需要先装抠图模型（见安装）。
   - 在封面上拖动来移动，拖四个角放大缩小，靠近中线自动对齐；双击文字直接改字，双击图片打开抠图。方向键微调（按住 Shift 一次 10 像素），`Delete` 删除，`Ctrl+Z` / `Ctrl+Y` 撤销和重做。图层可以调上下、复制、删除。这一页里剪辑的快捷键不起作用，不会在看不见视频时误剪。
   - **16:9 / 4:3**：在最上面切换。两种比例各有一套布局：第一次切到另一种比例时，从当前这套复制一份（位置挪到画面里）；之后两边分开改，互不影响。可以导出当前比例或两种都导出，JPG 或 PNG：1920×1080 和 1440×1080，和看到的一模一样。项目里也会留一份，以后自动发布用。YouTube 的封面要小于 2 MB。
7. **发布**（可选）：在“发布”页写标题、简介和标签，然后发布。
   - **B 站 / YouTube / 小红书**：在最上面切换，各存一份。大模型读剪辑后保留的字幕来写（每次会产生少量费用，页面上写着大概多少）。
   - **生成 5 个标题**：给出 5 个不同角度的标题，点一个就用它，也可以直接改。**再来 5 个** 会在上面加 5 个新的，不和之前的重复。YouTube 的标题有英文、中文两份：英文是写给不懂中文的观众看的，不是逐字翻译。小红书的标题最多 20 个字。
   - **生成简介**：按视频的先后顺序概括主要内容，同时写好标签（B 站）或话题（小红书）。YouTube 的简介用 B 站的翻译：点 **用 B 站的简介和标签**，需要的话改一改，再点 **翻译成英文（简介和标签）**，英文标签会加在中文标签前面。
   - 标题和简介都有一个可以不填的“要求”框，用来框定内容（比如：标题里带上地名、语气轻松一点、简介 150 字以内）；不填就按默认的写。
   - 写好的会边改边自动保存在项目里；**复制** 可以直接粘贴到投稿页面。YouTube 可以分别复制英文、中文，也可以复制合并的，英文在前（标题是“English | 中文”）。字数按各平台的上限提示（B 站标题 80、简介 2000；YouTube 标题 100、简介 5000；小红书标题 20、正文 1000）。
   - **发布**（这一页下半部分，对应最上面选的平台）：选导出的视频、封面，可以定时发布，可以声明含 AI 生成内容。每次发布都会记在下面。
     - **B 站和小红书**：先 **登录** 一次：会打开一个浏览器窗口，你自己在里面登录（比如扫码）。然后点 **打开投稿页并填好**：Edge（或 Chrome）窗口会上传视频，填好标题、简介、标签或话题、封面、定时和声明。**它不会替你点“发布 / 立即投稿”**：你在窗口里检查一遍，自己点，或者直接关掉窗口。没填上的会列出来，可以在同一个窗口里手动补（网站时不时会改版）。
     - **YouTube**：通过 YouTube 官方接口直接上传，不用打开网页：标题、简介（英文在前；中文标题和简介另外设成视频的中文版）、标签、分类、公开范围或定时、封面、“含有合成内容”的声明一起设置。第一次用要先设置一下，见下面。
     - **封面** 用的是封面页导出的图：B 站用 4:3 的做首页推荐封面、16:9 的做个人空间封面；YouTube 用 16:9 的做缩略图。页面上会显示要上传的就是哪几张图。导出以后封面页又改过的，会自动按封面页现在的样子重新导出。
8. **导出**：
   - **下载 SRT**：只要字幕文件。有剪辑时会问你要哪个版本：**成片字幕**（只有留下的句子，时间对齐剪好的视频，和导出的视频配套）或**原片字幕**（全部句子，时间对齐原视频）。
   - **导出视频**：勾选“把字幕烧录进画面”得到带字幕的成片；不勾选就只导出粗剪后的视频。
   - **快速** 模式用英特尔核显硬件编码，速度很快；电脑没有英特尔核显时会自动改用 CPU 编码。**高画质** 模式始终用 CPU 编码，更慢，但画质更好。

所有修改都会自动保存。

**全局撤销和重做**：`Ctrl+Z` 撤销最近一次修改，不管是在哪一页改的（字幕文字和时间、剪辑、去停顿、分割点、录音、样式、封面、标题和简介），在别的页面也能撤销；`Ctrl+Y`（或 `Ctrl+Shift+Z`）重做。顶部的两个箭头按钮作用一样，鼠标放上去会显示要撤销的是什么。**历史记录** 按从新到旧列出打开项目以来的修改，带页面和时间；点一步就回到刚做完那一步的样子（一次退好几步），灰色的是撤销掉的，点它可以再前进回去。退回去以后再做新的修改，灰色的那些就没了。在输入框里打字时，`Ctrl+Z` 先撤销打的字，和平时一样。每次打开项目重新开始记录；重新识别字幕会清掉字幕、剪辑和录音的步骤。

#### 发布到 YouTube：第一次的设置

YouTube 上传要用你自己在 Google Cloud 建的 OAuth 客户端（免费）：

1. 在 [Google Cloud Console](https://console.cloud.google.com/) 新建项目，启用 **YouTube Data API v3**（API 和服务 → 库）。
2. “OAuth 权限请求页面”选 **外部**，填好应用名和邮箱，然后把发布状态改成 **正式版**；不改的话，Google 7 天后就让登录失效。
3. 在“凭据”里新建 **OAuth 客户端 ID**，类型选 **桌面应用**，下载 JSON 文件。
4. 回到本程序：发布页 → YouTube → **选择 OAuth 客户端文件…**，再点 **连接 YouTube**。Google 会提示“未经验证的应用”，点 **高级** 继续即可（这是你自己的应用）。

每个项目通过接口每天最多上传 100 个视频。

#### 发布到 B 站和小红书

自动填写需要电脑上有 Microsoft Edge 或 Google Chrome（Windows 自带 Edge），以及 `requirements.txt` 里的 `playwright`；不会另外下载浏览器。每个网站的登录状态单独保存在各自的浏览器资料文件夹里。填写网页的步骤参考了两个 MIT 许可的开源项目：[social-auto-upload](https://github.com/dreammis/social-auto-upload)（小红书）和 [bilibili-upload-skill](https://github.com/grapeot/bilibili-upload-skill)（B 站）。

#### 重录一句和旁白

进度条下面是音轨：**原声** 轨显示视频本来声音的波形；录过旁白后会多出一条 **旁白** 轨。在音轨（或进度条）上点右键能找到相关操作，也可以用“剪辑”页的 **录音** 工具。需要麦克风；建议戴耳机录，免得音箱的声音被录进去。

- **重录一句**：在文稿里选中那一句（或在进度条上选一段），按 `R`。先放这一句前面 2 秒的原声，到这一句时原声静音，你跟着画面重新说一遍；说完过一会儿会自动停，也可以按空格停。新录音会替换这一句的声音，并在本机自动调成和原片一样（不用 AI 服务，不花钱）：音色一样（和原片同一句比对着做均衡），音量一样，铺上原片的环境声（从原片的停顿里采），说话的开头对齐原句的开头。比原句稍长时会借用后面的停顿，或者稍微加快（音调不变）。勾选 **按新录音改字幕** 时，会识别新录音，把文字填进这一句字幕。嘴型没法跟着变，所以适合脸不在画面里、或者改动不大的句子。
- **旁白**：把录音工具切到 **旁白**，在要开始的位置按 `R`，倒数 3 秒后边放边录，按空格停止。旁白保持你自己的声音（只做降噪和音量统一），旁白下面的原声可以 **保留**、**压低**（约 -12 dB）或 **静音**。旁白放在成片的时间轴上，前后再剪也不会把它剪断。
- **原声静音**：在进度条上选一段，点右键，选择把这段原声静音或压低。
- 录音工具里列出所有录音，可以调音量、试听、删除。在音轨上点一段录音选中它：按 `Delete` 删除，按 `R` 重新录。导出时会把录音混进视频；`Ctrl+Z` 和剪辑一样可以撤销。

**想在剪映里精剪？** 导出时取消勾选“把字幕烧录进画面”，得到 `视频名_粗剪.mp4`（英文界面下是 `视频名_cut.mp4`）；再下载 SRT，把两个文件一起导入剪映。

#### 快捷键

| 按键 | 作用 |
|---|---|
| 空格 | 播放 / 暂停 |
| ← / → | 后退 / 前进 1 秒（按住 Shift 是 0.1 秒） |
| , / . | 上一帧 / 下一帧 |
| + / - / 0 | 放大 / 缩小时间轴 / 显示整条 |
| I / O | 设置剪辑选区的开头 / 结尾 |
| B / Ctrl+B | 在当前这一帧分割（在分割点上按：去掉它） |
| Q / W | 删除左边：从上一个分割点到这里 / 删除右边：从这里到下一个分割点 |
| Delete | 删除选中的录音；没选录音时剪掉 / 恢复选中的选区（任何页）或句子（在“剪辑”页） |
| P | 切换原片 / 成片视图 |
| R | 开始 / 停止录音（重录一句或旁白，看录音工具选的是哪个） |
| Esc | 取消选择；录音时放弃这次录音 |
| Ctrl+Z | 撤销（任何页面都行；顶部有历史记录） |
| Ctrl+Y / Ctrl+Shift+Z | 重做 |

### 素材库（素材成片）

**素材成片**的第一步：把一批原始素材整理成可以浏览、筛选的镜头墙。

1. 在首页选 **素材成片**，把一次拍摄的视频和照片全部拖进去（或者点击后多选），就新建了一个素材批次。
2. 程序在后台逐个分析：
   - 把视频切成镜头（短于 0.5 秒的碎片会合并，长于 15 秒的会切开）；
   - 每个镜头抽 3 张关键帧；
   - 把虚焦、抖动、过暗、过曝、太短的镜头标成 **排除**；
   - 识别口播（**识别口播**，默认打开），每个镜头说的话显示在它下面。

   分析过程中镜头就会陆续出现。
3. 鼠标停在镜头上会播放这个镜头。点一下在 **保留** 和 **排除** 之间切换，自动标记只是建议。鼠标悬停还能看到被标记的原因。
4. 可以按素材文件、状态、横竖屏筛选。往页面上继续拖文件（或点 **添加素材**）可以追加到这个批次。

照片每张算一个镜头，支持 iPhone 的 HEIC 格式。

#### 镜头理解（需要 API key，会产生费用）

**镜头理解** 把每个保留镜头的关键帧和口播发给看图模型（默认是阿里云百炼的 `qwen3-vl-plus`）。模型会写一句描述，并给出标签：场景、主体、景别、运镜、氛围、适合放在哪（开头、卖点、氛围、过渡、结尾）、吸引力打分，以及画面里有没有人脸、车牌、文字。

1. 在百炼控制台创建 API key，填进 `config.toml` 的 `[providers.bailian]` 下的 `api_key`（或者设置环境变量 `DASHSCOPE_API_KEY`）。
2. 可选：在 `[models.vision]` 里填上百炼控制台显示的价格 `price_in` / `price_out`（元 / 百万 tokens），程序就能显示花费；不填只显示 token 数。
3. 点 **镜头理解**。程序先告诉你要发送几个镜头、大约多少 tokens（和多少钱），确认后才开始。进度条上显示已经用了多少，点 **停止** 可以随时停下。

- 只发送保留的、还没有标签的镜头，排除掉的镜头不花钱。
- 结果会缓存：分析过的镜头（哪怕在另一个批次里）不会再发一次。
- 点镜头右上角的 ✎ 可以看关键帧、手动改标签。手动改过的标签不会被之后的批量理解覆盖；**重新理解这个镜头** 只对这一个镜头重新问模型。
- 用搜索框（描述、标签、口播）和 **全部用途** 筛选找镜头。

#### 从参考视频生成风格模板（需要 API key，会产生费用）

风格模板记录一条爆款视频是怎么做的，新视频可以照着这个套路来：分成哪几段（钩子、场景递进、卖点、行动号召……）、节奏、字幕和花字的样式、口播的特点。

1. 用抖音、小红书 App 自带的保存功能把喜欢的爆款视频存下来，拖到“素材成片”首页的 **参考视频** 区域。每条视频单独成为一个参考，程序会切镜头、识别口播（在本机完成，不花钱）。
2. 打开参考视频，点 **生成风格模板**。看图模型先看每个镜头（拍了什么、画面上的文字和样式、用了什么手法），再由文本模型（`config.toml` 里的 `[models.text]`，默认 `qwen-plus`）总结整条视频。开始前会先显示预计费用，确认后才发送。
3. 页面左边是参考视频的镜头，按模板的段落分组；右边是模板，每一项都能修改，改完点 **保存**。

- 时长、镜头数、前 3 秒切换次数、口播语速都是程序测出来的，不是模型猜的。
- 模板只保存方法，不保存原视频的画面、音乐和文案。如果总结里照抄了原视频的口播或画面文字，会让模型改写。
- **删除原视频** 只删视频文件本身，分析结果保留。删除参考视频时，由它生成的模板也会保留。
- **重新生成模板** 会覆盖模板内容（名字保留）。镜头不会再发一次，只花总结的钱。

#### 编排成片：生成分镜脚本（需要 API key，会产生费用）

镜头理解做完、有了风格模板以后，程序可以帮你编排：用哪些镜头、什么顺序、每段多长，以及每段的字幕和花字。

1. 在素材批次页点 **编排成片**。选风格模板、目标时长（默认和模板一样长）、平台（抖音 / 小红书）、要突出的内容、语气，以及出几版（1~3 版，分别是稳妥版、卖点版、氛围版）。
2. 开始前先显示预计费用，确认后才发送。几个版本由文本模型同时生成。
3. 生成后打开分镜脚本：每一段一行，有镜头、入点出点、时长、字幕、花字和声音（原声或静音）。每一项都能改，改动自动保存。
   - **换镜头** 会把相似的镜头排在前面；**+ 加一段** 添加一段；↑ ↓ ✕ 调整顺序和删除。
   - **重写这段** 只让模型重写这一段（一次小请求）。
   - **▶ 连播预览** 直接用素材按顺序连续播放，叠上字幕和花字，不用渲染。点某一段的缩略图从这一段开始播。
   - 右边的 **检查** 会列出问题：镜头重复、镜头不存在或已排除、某段太短、字幕太长读不完、广告法风险词（最、第一、顶级……）、总时长和目标差太多、必用镜头没用上。

- 点镜头卡片上的 ★ 设为 **必用镜头**，编排时一定会用上。
- 只会用保留的、做过镜头理解的镜头。还没理解的镜头数量会在对话框里提示，可以先去做镜头理解。
- 程序能改的不花钱：入点出点自动限制在镜头范围内，时长按目标自动缩放。只有必须让模型改的问题（镜头不对、有风险词、总时长差太多）才会发回给模型，最多两次；之后保留这一版，问题显示在 **检查** 里。
- 分镜脚本按批次保存，可以从批次页上方的列表重新打开。**重新编排** 用同样的要求再生成一份。

#### 生成成片

在分镜脚本页点 **生成成片**。这一版会被拼成 1080×1920 的竖屏视频（30 帧），然后作为新的项目在字幕剪辑里打开，可以像平常一样校对字幕、调样式、再剪、导出。

- **横屏素材**：可以选居中裁剪铺满画面，或者完整显示、上下用模糊画面填充。
- **照片**会做成缓慢推近或拉远的动态镜头。
- **声音**：设成“原声”的段落保留原声，其他段落静音。可以加背景音乐：在对话框里上传你自己的音乐文件（只用有授权的音乐），音乐会循环到视频结束、结尾淡出，有人说话时自动压低。整条视频的音量会自动统一。
- **花字**直接做进画面（黄色大字，画面上方）。要改花字，在生成前到分镜脚本里改。
- **字幕**：每段的字幕文案按这一段的时间变成字幕；用原声口播的段落改用语音识别的结果，和实际说的话对得上。
- 生成在本机完成，不花钱。分镜脚本页的 **打开成片** 可以重新打开这一版上次生成的成片。

### 提高识别准确率

点页面右上角的 **热词 / 纠错表**：

- **热词**：每行一个你常说的专有名词（地名、店名、人名、品牌），识别时会优先往这些词上靠。几十个以内效果最好。
- **纠错表**：热词也纠正不过来的固定错误，写成 `错误写法 => 正确写法`，识别后自动替换。

录音质量对识别效果影响最大：领夹麦好于手机近距离收音，手机近距离又好于远距离。

### 命令行批量处理（可选）

一次处理很多视频时，可以不打开网页，直接用命令行：

```powershell
.\.venv\Scripts\python.exe subtitle.py gen 素材文件夹\
```

| 命令 | 作用 |
|---|---|
| `gen 视频或文件夹` | 识别，在视频旁边生成同名的 `.srt` / `.ass` / `.words.json` |
| `burn 视频` | 用同名 `.srt`（可以先手动改过）烧录成 `视频名_字幕.mp4` |
| `run 视频或文件夹` | 识别 + 烧录一步完成 |
| `resplit 视频` | 换个每行字数重新断句，不用重新识别 |

常用参数：`--max-chars 12`（每行字数，默认 14）、`--style 黄字`（样式名，见 `styles.json`）、`--crf 20`（烧录画质，越小越清晰，默认 18）、`--force`（已有 `.srt` 也重新识别）。完整列表见 `subtitle.py -h`。

### 让 AI 来剪（MCP）

[mcp_server.py](mcp_server.py) 把字幕工作台变成一个 [MCP](https://modelcontextprotocol.io) 服务器，Claude Code 这类 AI agent 就能听你的话直接剪：“把 D:\素材\今天.mp4 导进来，第一次没说好的部分和最后的‘等一下’剪掉，开头留着，再去掉停顿”。

- **能做什么**：导入电脑上的视频文件、识别字幕、列出项目、读带行号和时间的字幕、看某一帧、剪掉或恢复句子、剪掉一段时间、开关去停顿、撤销、移动播放位置、导出并查看导出进度。
- **主动权在你手里**：编辑在打开的网页上执行，和按钮走同一套函数。每一步你都看得到，照常保存，在 **历史记录** 里带 **AI** 标记，按 Ctrl+Z 就撤回。什么都不会真的删掉：剪掉只是导出时跳过这些时间段。
- **隐私**：软件仍然在本机运行，但 AI 的模型会看到工具返回的内容（字幕文字、它要看的画面），这些会发给 AI 的服务商。

**用 Claude Code**：仓库里有 [.mcp.json](.mcp.json)，在这个文件夹里启动 Claude Code 就会提示启用 `subtitle-studio`。同意后用 `/mcp` 确认已连上，再启动字幕工作台、在浏览器里打开，然后直接提要求。

**其他 MCP 客户端**：在这个文件夹里把 `python mcp_server.py` 当作 stdio 服务器运行。它只用 Python 标准库。字幕工作台不在 http://127.0.0.1:8765 时，设置环境变量 `SUBTITLE_STUDIO_URL`。

### 数据保存在哪

- 导入的视频副本、字幕、导出文件都在 `workspace\projects\`。在首页删除项目会删掉对应的文件夹，你的原视频不受影响。封面用的图片和抠出来的图在项目的 `cover` 文件夹里。
- 抠图模型在 `models\`（见 [models/SOURCES.md](models/SOURCES.md)），不提交到仓库。
- 发布用的数据在 `workspace\publish\`：保存 B 站、小红书登录状态的浏览器资料，以及 YouTube 的客户端文件和登录信息。这些相当于账号凭据，只保存在这台电脑上，不会提交到仓库。在发布页点 **退出登录** 会删掉对应网站的浏览器资料。每个项目的发布记录在它的 `publish_records.json` 里。
- 素材批次（素材副本、关键帧、分析结果）在 `workspace\libraries\`。删除批次会删掉对应的文件夹，你的原文件不受影响。
- 个人配置在 `hotwords.txt`、`corrections.txt`、`styles.json`、`config.toml`。第一次运行时从同名的 `*.example.*` 模板自动生成，已经写进 `.gitignore`，不会被提交到仓库。
- `config.toml` 是大模型（阿里云百炼等）的地址、API key 和模型名，只有“素材成片”会用到，只用字幕功能不需要填。key 也可以不写进文件，改用环境变量 `DASHSCOPE_API_KEY`。网页上只显示 key 是否已配置，不会显示 key 本身。
- 参考视频也在 `workspace\libraries\`；风格模板在 `workspace\templates\`（每个模板一个 JSON 文件）。分镜脚本在各自批次文件夹的 `plans` 里。生成的成片是普通的字幕项目，在 `workspace\projects\`；背景音乐文件在 `workspace\music\`。
- 镜头理解的结果缓存在 `workspace\cache\understand\`。删掉这个文件夹只是下次要重新发给模型。
- 程序只监听本机地址 `127.0.0.1`，同一网络里的其他设备访问不到。

### 常见问题

**双击 bat 后提示“还没有安装运行环境”**
还没完成上面“安装”的第 4 步。

**导入或导出时报错，提示找不到文件（WinError 2）**
多半是 FFmpeg 没装好，或者装完后没有重新打开窗口。在新的 PowerShell 里运行 `ffmpeg -version` 检查。

**黑色窗口里提示端口 8765 被占用**
程序已经在运行了，直接在浏览器打开 <http://127.0.0.1:8765> 即可；或者先关掉之前的黑色窗口再启动。

**更新代码后，素材成片提示缺少 Python 包**
新功能有时需要新的包。在程序文件夹里再运行一次 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`，然后重新启动。

**有些手机拍的视频（HEVC / 10bit）导入后要等一会儿**
浏览器播放不了这种格式，程序会自动转一份预览用的副本。导出时仍然使用原视频，画质不受影响。

**录音时提示没有麦克风权限**
点地址栏左边的图标，允许这个网页使用麦克风，再试一次。请用 Chrome 或 Edge。

### 文件说明

```
app.py              网页后端入口（FastAPI）：组装各个接口，提供网页
subtitle.py         识别、断句、生成 SRT/ASS、烧录（也可以单独当命令行用）
mcp_server.py       给 AI agent 用的 MCP 服务器（只用标准库）；.mcp.json 把它注册给 Claude Code
studio/             后端
  api_*.py          网页接口，每块功能一个文件
  projects.py       项目存储（workspace/projects/<id>/）
  jobs.py           后台任务和进度
  media.py          FFmpeg / ffprobe 封装，选编码器
  llm.py            调用大模型：OpenAI 兼容接口，Pydantic 校验 JSON，统计 token 和费用
  asr.py            语音识别任务
  cutting.py        剪辑和导出
  audio.py          重录和旁白
  proofread.py      AI 校对和翻译
  review.py         AI 剪辑建议
  vlog.py           Vlog 精剪
  api_cover.py, fonts.py, cutout.py      封面制作、字体、抠图
  publish.py, autopub.py, youtube.py     标题和简介、浏览器自动填写、YouTube 上传
  library.py, understand.py, templates.py, director.py, render.py
                    素材成片：镜头、镜头理解、风格模板、编排分镜、生成成片
  api_agent.py      把 AI agent 的编辑交给打开的网页执行（web/agent.js）
  config.py, i18n.py                     配置、中英文提示
web/                网页前端（原生 JavaScript）：app.js 是核心；时间轴、音频、剪辑建议、校对、
                    封面、标题、发布、撤销历史、AI 编辑、多语言各一个文件
models/             抠图模型（单独下载，SOURCES.md 里有清单）
启动字幕工作台.bat   双击启动
requirements.txt    Python 依赖
*.example.*         热词、纠错表、样式预设、大模型配置的模板
```

### 许可证

Copyright (C) 2026 GavinYao2334。许可证没有授予的权利均保留。

字幕工作台以 [GNU Affero 通用公共许可证 v3.0](LICENSE)（AGPL-3.0）发布。你可以使用、研究、修改和分享它。如果你分享修改后的版本，或者让别人通过网络使用修改后的版本（比如做成网站或在线服务），就必须以同样的许可证向他们提供完整的源代码。

**商业授权**：想在闭源软件或服务里使用这些代码、不承担 AGPL-3.0 的义务，可以向作者另外取得商业授权，请通过 [GitHub](https://github.com/GavinYao2334) 联系我。

**贡献代码**：提交 Pull Request 即表示你同意你的贡献既可以按 AGPL-3.0 发布，也可以包含在作者的商业授权中。

**第三方部分**各自适用自己的许可证。B 站、小红书投稿页的填写步骤参考了 [social-auto-upload](https://github.com/dreammis/social-auto-upload) 和 [bilibili-upload-skill](https://github.com/grapeot/bilibili-upload-skill)（都是 MIT）。模型和其他软件不在本仓库里，适用各自的条款：语音识别模型（第一次使用时由 FunASR 从 ModelScope 下载）、抠图模型（[models/SOURCES.md](models/SOURCES.md)）、Python 依赖、FFmpeg，以及你自己放进来的字体。
