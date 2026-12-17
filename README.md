# Video Looper

A small Windows app that repeats a video until it fills a length you choose, up to 6 hours. The clip is prepared once and then copied, so even a 6 hour video takes minutes. It can save as MP4, MOV, MKV, WebM, AVI, WMV, FLV or MPG.

## Requirements

- [Python 3](https://www.python.org/downloads/)
- FFmpeg: `winget install Gyan.FFmpeg`

## Use

1. Double-click `video_looper.pyw`.
2. Choose a video and set the final length.
3. Click **Save to…** to change where the finished video goes. The app remembers your choice; until you change it, videos go to your Videos folder.
4. Pick a **Format**, or leave it on **Same as original**.
5. Leave **Blend the end into the start** ticked for a smooth loop. Untick it to repeat the clip exactly as it is.
6. Click **Create looped video**. Existing files are never replaced.
7. To put it on YouTube, click **Upload to YouTube…**. Your browser opens the upload page and a folder opens with the finished video selected. Drag the video onto the page.

YouTube only accepts videos longer than 15 minutes from [verified channels](https://www.youtube.com/verify).

## Notes

- The video stops at the length you chose, even partway through a repeat.
- Blending dissolves the last second of the clip into its first second, in both picture and sound, so the video starts one second into the clip. It re-encodes the clip once at high quality, which can make the file larger than the original.
- With blending off, the picture is kept untouched when the format allows it, and you will see a jump unless the clip already loops.
- Most of the time goes on the sound, which is encoded as one continuous track so that it never cuts out where copies meet.
- For YouTube, MP4 is the safest choice.
