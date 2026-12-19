"""Blog editor video upload/serve tests against a throwaway SQLite DB.

Run: python3 tests/test_blog_video.py   (exit 0 = all passed)
Never touches the real scriptorium.db or any production service.
"""

import io
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="snyder_video_tests_")
os.environ.pop("DATABASE_URL", None)
os.environ.pop("RENDER", None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import database

database.DATABASE = os.path.join(TMP, "scriptorium.db")
from database import init_db

init_db()

from app import ADMIN_AUTH_VERSION, app

app.config.update(TESTING=True, SECRET_KEY="test-secret")
from store import store_bp, ensure_store_tables, MAX_VIDEO_BYTES

if "store" not in app.blueprints:
    app.register_blueprint(store_bp)
ensure_store_tables()

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ((" " + str(extra)) if extra else ""))
    if not cond:
        FAILURES.append(name)


def mp4_bytes(n=2000):
    # Minimal ISO-BMFF header: size + 'ftyp' + 'isom' brand, then payload.
    head = (24).to_bytes(4, "big") + b"ftypisom" + b"\x00\x00\x02\x00isomiso2"
    return head + b"\xAB" * max(0, n - len(head))


def webm_bytes(n=1500):
    return b"\x1a\x45\xdf\xa3" + b"\xCD" * (n - 4)


client = app.test_client()

# 1. Unauthenticated upload is refused.
r = client.post("/api/blog/upload-video",
                data={"video": (io.BytesIO(mp4_bytes()), "clip.mp4")},
                content_type="multipart/form-data")
check("unauth upload -> 401", r.status_code == 401, r.status_code)

with client.session_transaction() as sess:
    sess["admin_logged_in"] = True
    sess["admin_auth_version"] = ADMIN_AUTH_VERSION


def upload(data, name):
    return client.post("/api/blog/upload-video",
                       data={"video": (io.BytesIO(data), name)},
                       content_type="multipart/form-data")


# 2. Valid MP4 uploads and returns a /blog/video/<id> URL.
r = upload(mp4_bytes(), "clip.mp4")
check("mp4 upload -> 201", r.status_code == 201, r.get_json())
url = (r.get_json() or {}).get("url", "")
check("mp4 url shape", url.startswith("/blog/video/"), url)

# 3. Full serve: correct MIME, Accept-Ranges, exact bytes.
r = client.get(url)
check("serve 200 + mime", r.status_code == 200 and r.mimetype == "video/mp4",
      (r.status_code, r.mimetype))
check("serve accept-ranges", r.headers.get("Accept-Ranges") == "bytes")
check("serve exact bytes", r.data == mp4_bytes())

# 4. Range requests: closed, open-ended, suffix, unsatisfiable.
r = client.get(url, headers={"Range": "bytes=0-99"})
check("range 0-99 -> 206/100B", r.status_code == 206 and len(r.data) == 100
      and r.headers.get("Content-Range") == "bytes 0-99/2000",
      (r.status_code, r.headers.get("Content-Range")))
r = client.get(url, headers={"Range": "bytes=1990-"})
check("range open -> 206/10B", r.status_code == 206 and len(r.data) == 10)
r = client.get(url, headers={"Range": "bytes=-50"})
check("range suffix -> 206/50B", r.status_code == 206 and len(r.data) == 50
      and r.headers.get("Content-Range") == "bytes 1950-1999/2000")
r = client.get(url, headers={"Range": "bytes=5000-6000"})
check("range past end -> 416", r.status_code == 416
      and r.headers.get("Content-Range") == "bytes */2000")

# 5. WebM accepted with webm MIME; MOV (qt brand) accepted as quicktime.
r = upload(webm_bytes(), "clip.webm")
check("webm upload -> 201", r.status_code == 201, r.get_json())
r2 = client.get((r.get_json() or {})["url"])
check("webm mime", r2.mimetype == "video/webm", r2.mimetype)
mov = (24).to_bytes(4, "big") + b"ftypqt  " + b"\x00" * 100
r = upload(mov, "clip.mov")
check("mov upload -> 201", r.status_code == 201, r.get_json())
r2 = client.get((r.get_json() or {})["url"])
check("mov mime quicktime", r2.mimetype == "video/quicktime", r2.mimetype)

# 6. Validation rejects: fake mp4, wrong extension, ext/container mismatch,
#    empty file, missing file.
r = upload(b"not a video at all", "clip.mp4")
check("fake mp4 -> 400", r.status_code == 400, r.get_json())
r = upload(mp4_bytes(), "clip.avi")
check("avi ext -> 400", r.status_code == 400, r.get_json())
r = upload(webm_bytes(), "clip.mp4")
check("webm-in-mp4 -> 400", r.status_code == 400, r.get_json())
r = upload(b"", "clip.mp4")
check("empty -> 400", r.status_code == 400, r.get_json())
r = client.post("/api/blog/upload-video", data={},
                content_type="multipart/form-data")
check("no file -> 400", r.status_code == 400, r.get_json())

# 7. Oversize rejected (cap is 50 MB; stream cap+1 bytes).
big = mp4_bytes(MAX_VIDEO_BYTES + 1)
r = upload(big, "big.mp4")
check("oversize -> 400 mentions 50 MB", r.status_code == 400
      and "50 MB" in (r.get_json() or {}).get("error", ""), r.get_json())
del big

# 8. Unknown id -> 404.
r = client.get("/blog/video/999999")
check("unknown video -> 404", r.status_code == 404)

# 9. Published HTML retains the <video> element verbatim.
content = ('<p>Before</p><video src="%s" controls="" playsinline="" '
           'preload="metadata" style="max-width:100%%;height:auto;'
           'display:block;margin:8px auto;"></video><p>After</p>') % url
r = client.post("/api/published", json={
    "title": "Video test", "category": "curations", "content": content})
check("publish -> 201", r.status_code == 201, r.get_json())
post_id = (r.get_json() or {}).get("id")
r = client.get("/api/published/%d" % post_id)
saved = (r.get_json() or {}).get("content", "")
check("saved content keeps <video>", "<video" in saved and url in saved
      and "controls" in saved, saved[:120])

print("\n%d failure(s)" % len(FAILURES))
sys.exit(1 if FAILURES else 0)
