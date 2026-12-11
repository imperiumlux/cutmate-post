# cutmate-post
CutMate's posting timer. CutMate (on JP's Mac) drops one file per scheduled post in `posts/`;
a GitHub Action checks every 5 minutes and posts what's due to Instagram, Facebook, TikTok and YouTube.
Tokens live in this repo's Actions secrets (`IG_TOKEN`, `ZERNIO_KEY`), never in files.
