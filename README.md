# cutmate-post

Posting timer + phone page for CutMate.

- `index.html` — phone page (GitHub Pages). Keys are pasted once and kept only on that phone.
- `post.py` + `.github/workflows/post.yml` — every 5 min, posts what's due in `posts/` (IG/FB via Meta, TikTok/YouTube via Zernio).
- `posts/<id>.json` — one file per post, written by CutMate on the Mac or by the phone page.
