"""Posts CutMate's scheduled videos when they're due (run by .github/workflows/post.yml every 5 min).
Each post is posts/<id>.json, written by CutMate on JP's Mac:
  {id, name, video_url, caption, title, platforms: {ig, fb, yt, tt}, trial, when (unix time), status, results}
status: scheduled -> posting -> posted | failed.  A failed platform is retried only when CutMate re-arms the post
(Post now / Edit), and platforms that already went out are never posted twice."""
import glob, json, os, subprocess, time, urllib.error, urllib.parse, urllib.request

GRAPH = "https://graph.facebook.com/v21.0"
IG_ID = "17841400781504968"      # @juanpablogomez.g
PAGE_ID = "148286005033235"      # Juan Pablo Gomez (Facebook Page)
ZERNIO = "https://zernio.com/api/v1"
IG_TOKEN = os.environ.get("IG_TOKEN", "").strip()
ZERNIO_KEY = os.environ.get("ZERNIO_KEY", "").strip()
NAMES = {"ig": "Instagram", "fb": "Facebook", "yt": "YouTube", "tt": "TikTok"}


def git(*a):
    return subprocess.run(["git", "-c", "user.name=CutMate", "-c", "user.email=noreply@anthropic.com", *a],
                          capture_output=True, text=True)


def save(path, p, msg):
    """Write the post file and push it right away (so a crash never re-posts something already out)."""
    for attempt in range(5):
        json.dump(p, open(path, "w"), indent=1, ensure_ascii=False)
        git("add", path); git("commit", "-qm", msg)
        if git("push", "-q").returncode == 0:
            return
        # CutMate changed the repo meanwhile: replay our commit on top (our version of this file wins)
        if git("pull", "-q", "--rebase", "-X", "theirs").returncode == 0 and git("push", "-q").returncode == 0:
            return
        git("rebase", "--abort"); git("fetch", "-q"); git("reset", "-q", "--hard", "origin/main")
        time.sleep(3 + attempt * 3)
    print("could not push", path)


# ---------------- Meta ----------------
def graph(method, path, params):
    params = dict(params, access_token=IG_TOKEN)
    if method == "GET":
        req = urllib.request.Request(f"{GRAPH}/{path}?" + urllib.parse.urlencode(params))
    else:
        req = urllib.request.Request(f"{GRAPH}/{path}", data=urllib.parse.urlencode(params).encode(), method="POST")
    for attempt in range(4):
        try:
            return json.load(urllib.request.urlopen(req, timeout=120))
        except urllib.error.HTTPError as e:
            body = e.read().decode()[:500]
            if e.code >= 500 and attempt < 3:
                time.sleep(15 * (attempt + 1)); continue
            try:
                body = json.loads(body).get("error", {}).get("message", body)
            except Exception:
                pass
            raise RuntimeError(body)
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            if attempt < 3:
                time.sleep(15 * (attempt + 1)); continue
            raise RuntimeError(f"network error: {e}")


def post_ig(p):
    params = {"media_type": "REELS", "video_url": p["video_url"], "caption": p.get("caption") or ""}
    if p.get("trial"):
        params["trial_params"] = json.dumps({"graduation_strategy": "MANUAL"})
    cid = graph("POST", f"{IG_ID}/media", params)["id"]
    for _ in range(90):   # Instagram fetches + processes the video first (usually 1-3 min)
        s = graph("GET", cid, {"fields": "status_code,status"})
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram couldn't process the video: {s.get('status')}")
        time.sleep(10)
    else:
        raise RuntimeError("Instagram took over 15 min to process the video")
    mid = graph("POST", f"{IG_ID}/media_publish", {"creation_id": cid})["id"]
    link = graph("GET", mid, {"fields": "permalink"}).get("permalink")
    return {"ok": True, "id": mid, "url": link, "trial": bool(p.get("trial"))}


def post_fb(p):
    vid = graph("POST", f"{PAGE_ID}/video_reels", {"upload_phase": "start"})["video_id"]
    url = f"https://rupload.facebook.com/video-upload/v21.0/{vid}"
    try:
        req = urllib.request.Request(url, method="POST", headers={"Authorization": f"OAuth {IG_TOKEN}", "file_url": p["video_url"]})
        up = json.load(urllib.request.urlopen(req, timeout=300))
    except urllib.error.HTTPError:   # Facebook won't fetch some hosts: download here and upload the bytes
        data = urllib.request.urlopen(p["video_url"], timeout=600).read()
        req = urllib.request.Request(url, method="POST", data=data, headers={
            "Authorization": f"OAuth {IG_TOKEN}", "offset": "0", "file_size": str(len(data))})
        up = json.load(urllib.request.urlopen(req, timeout=900))
    if not up.get("success"):
        raise RuntimeError(f"upload failed: {up}")
    graph("POST", f"{PAGE_ID}/video_reels", {"upload_phase": "finish", "video_id": vid,
                                             "video_state": "PUBLISHED", "description": p.get("caption") or ""})
    r = {"ok": True, "id": vid, "url": f"https://www.facebook.com/reel/{vid}"}
    for _ in range(36):   # Facebook processes after "finish": wait up to ~6 min to see it really went live
        time.sleep(10)
        v = fb_check(r)
        if v != "wait":
            return r
    r["verify"] = True   # still processing: the next runs keep checking it
    return r


def fb_check(r):
    """Ask Facebook how the reel is doing (docs: GET video-id?fields=status). Updates r; returns done|wait|error."""
    try:
        st = graph("GET", r["id"], {"fields": "status"}).get("status") or {}
    except Exception as e:
        r["check_error"] = str(e)[:200]
        return "wait"
    r["fb_status"] = {k: (st.get(k) or {}).get("status") if isinstance(st.get(k), dict) else st.get(k)
                      for k in ("video_status", "uploading_phase", "processing_phase", "publishing_phase")}
    errs = []
    for k in ("uploading_phase", "processing_phase", "publishing_phase"):
        ph = st.get(k) if isinstance(st.get(k), dict) else {}
        if ph.get("status") == "error" or ph.get("errors"):
            errs += [e.get("message") if isinstance(e, dict) else str(e) for e in (ph.get("errors") or [])] or [f"{k} failed"]
    if st.get("video_status") == "error" or errs:
        r.update(ok=False, error="Facebook couldn't publish the video: " + "; ".join(x for x in errs if x)[:300] if errs else "Facebook couldn't publish the video")
        r.pop("verify", None)
        return "error"
    pub = st.get("publishing_phase") if isinstance(st.get("publishing_phase"), dict) else {}
    if pub.get("status") == "complete" or st.get("video_status") == "ready" and pub.get("publish_status") == "published":
        r.pop("verify", None); r["checked"] = True
        return "done"
    return "wait"


def verify_fb():
    """Re-check Facebook reels that were sent but not yet confirmed live (posts from the last 2 days)."""
    for f in sorted(glob.glob("posts/*.json")):
        try:
            p = json.load(open(f))
        except Exception:
            continue
        r = (p.get("results") or {}).get("fb")
        if not r or not r.get("ok") or r.get("checked") or not r.get("id") or time.time() - (r.get("at") or 0) > 2 * 86400:
            continue
        before = json.dumps(r, sort_keys=True)
        v = fb_check(r)
        if v == "error":
            p["status"] = "failed"
        if json.dumps(r, sort_keys=True) != before:
            p["results"]["fb"] = r
            save(f, p, f"Facebook check ({v}): {p.get('name')}")
            print("fb check", p.get("name"), v, json.dumps(r)[:400])


# ---------------- Zernio (TikTok + YouTube) ----------------
def zernio(method, path, body=None):
    req = urllib.request.Request(ZERNIO + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {ZERNIO_KEY}", "Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=120))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Zernio {e.code}: {e.read().decode()[:400]}")


def post_zernio(p, keys):
    want = {"yt": "youtube", "tt": "tiktok"}
    d = zernio("GET", "/accounts")
    rows = d.get("accounts", d) if isinstance(d, dict) else d
    ids = {a.get("platform"): (a.get("_id") or a.get("id")) for a in rows}
    out, plats = {}, []
    for k in keys:
        if ids.get(want[k]):
            plats.append({"platform": want[k], "accountId": ids[want[k]]})
        else:
            out[k] = {"ok": False, "error": f"No {NAMES[k]} account is connected in Zernio"}
    if not plats:
        return out
    title = (p.get("title") or p.get("name") or "").strip()
    title = (title[:90] + " #Shorts").strip() if title else "#Shorts"
    vis = p.get("yt_vis") if p.get("yt_vis") in ("public", "unlisted", "private") else "public"
    for x in plats:   # YouTube options live inside its own platforms[] entry (docs.zernio.com/platforms/youtube/posts)
        if x["platform"] == "youtube":
            x["platformSpecificData"] = {"title": title, "visibility": vis, "madeForKids": bool(p.get("yt_kids"))}
    body = {"content": p.get("caption") or "", "mediaItems": [{"type": "video", "url": p["video_url"]}],
            "platforms": plats, "publishNow": True,
            "tiktokSettings": {"privacy_level": "PUBLIC_TO_EVERYONE", "allow_comment": True, "allow_duet": True,
                               "allow_stitch": True, "commercial_content_type": "none",
                               "content_preview_confirmed": True, "express_consent_given": True,
                               "media_type": "video", "video_made_with_ai": False}}
    po = zernio("POST", "/posts", body)
    po = po.get("post", po)
    pid = po.get("_id") or po.get("id")
    res = {}
    for _ in range(40):   # up to ~7 min for both to finish
        time.sleep(10)
        try:
            cur = zernio("GET", f"/posts/{pid}")
        except Exception:
            continue
        cur = cur.get("post", cur)
        res = {x.get("platform"): x for x in cur.get("platforms", [])}
        if res and all(x.get("status") in ("published", "failed") for x in res.values()):
            break
    for k in keys:
        if k in out:
            continue
        x = res.get(want[k]) or {}
        if x.get("status") == "published":
            out[k] = {"ok": True, "url": x.get("platformPostUrl") or x.get("url"), "zernio": pid}
        elif x.get("status") == "failed":
            out[k] = {"ok": False, "error": x.get("errorMessage") or x.get("error") or "failed", "zernio": pid}
        else:   # still going in Zernio: it will finish there; report it as sent
            out[k] = {"ok": True, "pending": True, "zernio": pid, "note": "Sent to Zernio, still publishing"}
    return out


_FF = []
def ffmpeg_bin():
    """GitHub's runner has no ffmpeg: fetch a static one once per run (pip imageio-ffmpeg, a few seconds)."""
    if not _FF:
        import shutil
        b = shutil.which("ffmpeg")
        if not b:
            for extra in (["--break-system-packages"], []):   # Ubuntu's Python refuses plain pip installs
                if subprocess.run(["python3", "-m", "pip", "install", "-q", *extra, "imageio-ffmpeg"], capture_output=True, timeout=180).returncode == 0:
                    break
            try:
                import importlib, imageio_ffmpeg
                importlib.invalidate_caches()
                b = imageio_ffmpeg.get_ffmpeg_exe()
            except Exception as e:
                print("no ffmpeg:", e)
        _FF.append(b)
    return _FF[0]


def make_thumb(p):
    """Small JPEG preview (data URL) from the uploaded video, so the phone page and calendar always show it."""
    if p.get("thumb") or not p.get("video_url"):
        return False
    try:
        ff = ffmpeg_bin()
        if not ff:
            return False
        out = subprocess.run([ff, "-loglevel", "error", "-ss", "0.5", "-i", p["video_url"], "-frames:v", "1",
                              "-vf", "scale=135:-2", "-q:v", "6", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
                             capture_output=True, timeout=120).stdout
        if len(out) > 500:
            import base64
            p["thumb"] = "data:image/jpeg;base64," + base64.b64encode(out).decode()
            return True
    except Exception as e:
        print("thumb failed:", e)
    return False


def thumbs_backfill():
    for f in sorted(glob.glob("posts/*.json")):
        try:
            p = json.load(open(f))
        except Exception:
            continue
        if p.get("status") != "posting" and not p.get("thumb") and not p.get("thumb_tried") and p.get("video_url"):
            ok = make_thumb(p)
            git("pull", "-q", "--rebase")   # re-read the newest version so an edit made meanwhile is kept
            try:
                cur = json.load(open(f))
            except Exception:
                continue
            if cur.get("thumb"):
                continue
            if ok:
                cur["thumb"] = p["thumb"]
            else:
                cur["thumb_tried"] = True   # video gone (Zernio deletes used uploads): don't retry every 5 min
            save(f, cur, f"Preview: {cur.get('name')}")


def run(path):
    p = json.load(open(path))
    make_thumb(p)
    res = dict(p.get("results") or {})
    todo = [k for k in ("ig", "fb", "tt", "yt") if (p.get("platforms") or {}).get(k) and not (res.get(k) or {}).get("ok")]
    p["status"] = "posting"; p["started"] = time.time()
    save(path, p, f"Posting {p.get('name')}")
    for k in [k for k in todo if k in ("ig", "fb")]:
        try:
            r = (post_ig if k == "ig" else post_fb)(p)
        except Exception as e:
            r = {"ok": False, "error": str(e)[:400]}
        r["at"] = time.time(); res[k] = r
        p["results"] = res; save(path, p, f"{NAMES[k]}: {p.get('name')}")
    z = [k for k in todo if k in ("tt", "yt")]
    if z:
        try:
            for k, r in post_zernio(p, z).items():
                r["at"] = time.time(); res[k] = r
        except Exception as e:
            for k in z:
                res[k] = {"ok": False, "error": str(e)[:400], "at": time.time()}
    p["results"] = res
    p["status"] = "posted" if all((res.get(k) or {}).get("ok") for k in todo) else "failed"
    p["finished"] = time.time()
    save(path, p, f"{p['status'].capitalize()}: {p.get('name')}")
    print(p.get("name"), p["status"], json.dumps(res)[:500])


if __name__ == "__main__":
    now = time.time()
    due = []
    for f in sorted(glob.glob("posts/*.json")):
        try:
            p = json.load(open(f))
        except Exception:
            continue
        if p.get("status") == "scheduled" and (p.get("when") or 0) <= now + 60:
            due.append((p.get("when") or 0, f))
    if due and not IG_TOKEN:
        print("IG_TOKEN secret is missing")
    for _, f in sorted(due):
        run(f)
    if IG_TOKEN:
        verify_fb()
    thumbs_backfill()
    print(f"{len(due)} post(s) due")
