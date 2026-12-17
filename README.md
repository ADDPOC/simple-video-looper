# Video Looper

A small Windows app that repeats a video until it fills a length you choose, up to 6 hours. The video is copied, not re-encoded, so it is fast and loses no quality. It can also save in another format: MP4, MOV, MKV, WebM, AVI, WMV, FLV or MPG.

## Requirements

- [Python 3](https://www.python.org/downloads/)
- FFmpeg: `winget install Gyan.FFmpeg`

## Use

1. Double-click `video_looper.pyw`.
2. Choose a video and set the final length.
3. Click **Save to…** to change where the finished video goes. The app remembers your choice; until you change it, videos go to your Videos folder.
4. Pick a **Format**, or leave it on **Same as original**.
5. Click **Create looped video**. Existing files are never replaced.
6. To put it on YouTube, click **Upload to YouTube…**. Your browser opens the upload page and a folder opens with the finished video selected. Drag the video onto the page.

YouTube only accepts videos longer than 15 minutes from [verified channels](https://www.youtube.com/verify).

## Notes

- The video stops at the length you chose, even partway through a repeat.
- The end is not blended into the start, so use a clip that already loops smoothly if you want no visible jump.
- Changing the format may mean converting the clip, which takes longer and can slightly change quality and file size. The clip is converted only once, however long the final video is.
- For YouTube, MP4 is the safest choice.
