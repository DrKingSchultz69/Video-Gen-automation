from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import threading
import textwrap
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
MEDIA = DATA / "media"
DB = DATA / "pipeline.db"
DATA.mkdir(exist_ok=True)
MEDIA.mkdir(exist_ok=True)

@asynccontextmanager
async def lifespan(_app):
    stop = threading.Event()
    interval = max(0, int(os.getenv("SYNC_INTERVAL_MINUTES", "60")))

    def scheduled_sync():
        while not stop.is_set():
            sync_sources()
            if stop.wait(interval * 60):
                break

    worker = None
    if interval:
        worker = threading.Thread(target=scheduled_sync, daemon=True, name="source-sync")
        worker.start()
    yield
    stop.set()
    if worker:
        worker.join(timeout=1)


app = FastAPI(title="Shorts Pipeline", lifespan=lifespan)

SOURCES = [
    {"id": "openai", "name": "OpenAI News", "kind": "rss", "url": "https://openai.com/news/rss.xml"},
    {"id": "huggingface", "name": "Hugging Face Blog", "kind": "rss", "url": "https://huggingface.co/blog/feed.xml"},
    {"id": "github", "name": "GitHub Blog", "kind": "rss", "url": "https://github.blog/feed/"},
    {"id": "ollama", "name": "Ollama Releases", "kind": "github", "url": "https://api.github.com/repos/ollama/ollama/releases"},
    {"id": "hn", "name": "Hacker News", "kind": "hn", "url": "https://hacker-news.firebaseio.com/v0/topstories.json"},
]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


with db() as con:
    con.executescript("""
    CREATE TABLE IF NOT EXISTS stories (
      id TEXT PRIMARY KEY, title TEXT NOT NULL, source TEXT NOT NULL,
      source_url TEXT NOT NULL UNIQUE, published_at TEXT, status TEXT NOT NULL,
      score INTEGER NOT NULL DEFAULT 0, script TEXT NOT NULL DEFAULT '{}',
      claims TEXT NOT NULL DEFAULT '[]', packages TEXT NOT NULL DEFAULT '{}',
      demo_path TEXT, video_path TEXT, video_hash TEXT, approval_hash TEXT,
      approved_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS source_runs (
      id TEXT PRIMARY KEY, ran_at TEXT, count INTEGER, error TEXT
    );
    CREATE TABLE IF NOT EXISTS audit (
      id INTEGER PRIMARY KEY AUTOINCREMENT, story_id TEXT, action TEXT,
      detail TEXT, created_at TEXT NOT NULL
    );
    """)


def log(con, story_id, action, detail=""):
    con.execute("INSERT INTO audit(story_id,action,detail,created_at) VALUES(?,?,?,?)", (story_id, action, detail, now()))


def story_dict(row):
    value = dict(row)
    for field in ("script", "claims", "packages"):
        value[field] = json.loads(value[field])
    value["demo_url"] = f"/api/stories/{value['id']}/demo" if value["demo_path"] else None
    value["video_url"] = f"/api/stories/{value['id']}/video" if value["video_path"] else None
    return value


def get_story(con, story_id):
    row = con.execute("SELECT * FROM stories WHERE id=?", (story_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Story not found")
    return row


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "ShortsPipeline/0.1 (local research tool)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=12) as response:
        return json.load(response)


def fetch_items(source):
    if source["kind"] == "github":
        return [{"title": r.get("name") or r["tag_name"], "url": r["html_url"], "date": r.get("published_at")}
                for r in fetch_json(source["url"] + "?per_page=10") if not r.get("draft")]
    if source["kind"] == "hn":
        ids = fetch_json(source["url"])[:15]
        items = []
        for item_id in ids:
            item = fetch_json(f"https://hacker-news.firebaseio.com/v0/item/{item_id}.json")
            if item and item.get("url"):
                items.append({"title": item["title"], "url": item["url"], "date": datetime.fromtimestamp(item["time"], timezone.utc).isoformat()})
        return items
    req = urllib.request.Request(source["url"], headers={"User-Agent": "ShortsPipeline/0.1"})
    with urllib.request.urlopen(req, timeout=12) as response:
        tree = ET.fromstring(response.read(2_000_000))
    items = []
    for item in list(tree.findall(".//item"))[:15]:
        title = item.findtext("title")
        url = item.findtext("link")
        if title and url:
            items.append({"title": title, "url": url, "date": item.findtext("pubDate")})
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for item in list(tree.findall(".//a:entry", ns))[:15]:
        link = item.find("a:link", ns)
        title = item.findtext("a:title", namespaces=ns)
        if title and link is not None and link.get("href"):
            items.append({"title": title, "url": link.get("href"), "date": item.findtext("a:updated", namespaces=ns)})
    return items


def normalize_url(url):
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Enter an http or https URL")
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query = [(k, v) for k, v in query if not k.lower().startswith("utm_")]
    return urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), urllib.parse.urlencode(query), ""))


def add_story(con, title, url, source, published_at=None):
    url = normalize_url(url)
    story_id = uuid.uuid4().hex[:12]
    script = {"hook": "", "context": "", "steps": "", "limitation": "", "cta": ""}
    packages = {"instagram": "", "youtube_title": "", "youtube_description": "", "facebook": ""}
    cursor = con.execute("INSERT OR IGNORE INTO stories(id,title,source,source_url,published_at,status,script,claims,packages,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (story_id, title[:300], source, url, published_at, "inbox", json.dumps(script), "[]", json.dumps(packages), now(), now()))
    if cursor.rowcount:
        log(con, story_id, "discovered", source)
    return cursor.rowcount


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/status")
def status():
    with db() as con:
        counts = {r["status"]: r["n"] for r in con.execute("SELECT status,COUNT(*) n FROM stories GROUP BY status")}
        runs = [dict(r) for r in con.execute("SELECT * FROM source_runs ORDER BY id")]
    return {"counts": counts, "sources": SOURCES, "runs": runs,
            "ai_configured": bool(os.getenv("OPENAI_API_KEY")), "publishing_configured": False,
            "approval_required": True}


@app.get("/api/stories")
def stories():
    with db() as con:
        return [story_dict(r) for r in con.execute("SELECT * FROM stories ORDER BY created_at DESC")]


@app.post("/api/sync")
def sync_sources():
    added = 0
    results = []
    for source in SOURCES:
        try:
            items = fetch_items(source)
            with db() as con:
                count = sum(add_story(con, i["title"], i["url"], source["name"], i["date"]) for i in items)
                con.execute("INSERT OR REPLACE INTO source_runs VALUES(?,?,?,?)", (source["id"], now(), len(items), None))
            added += count
            results.append({"source": source["name"], "read": len(items), "added": count})
        except Exception as exc:
            with db() as con:
                con.execute("INSERT OR REPLACE INTO source_runs VALUES(?,?,?,?)", (source["id"], now(), 0, str(exc)[:300]))
            results.append({"source": source["name"], "error": str(exc)[:150]})
    return {"added": added, "results": results}


class NewStory(BaseModel):
    title: str
    url: str


@app.post("/api/stories")
def create_story(payload: NewStory):
    try:
        with db() as con:
            added = add_story(con, payload.title.strip(), payload.url, "Manual")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not added:
        raise HTTPException(409, "This URL is already in the queue")
    return {"added": True}


class StoryUpdate(BaseModel):
    script: dict
    claims: list[dict]
    packages: dict
    status: str


@app.put("/api/stories/{story_id}")
def update_story(story_id: str, payload: StoryUpdate):
    if payload.status not in ("inbox", "research", "scripted", "dismissed"):
        raise HTTPException(422, "Invalid editable status")
    for claim in payload.claims:
        if claim.get("status") not in ("unverified", "confirmed", "company claim"):
            raise HTTPException(422, "Invalid claim status")
        if claim.get("status") == "confirmed" and not claim.get("source_url"):
            raise HTTPException(422, "Confirmed claims need a source URL")
    with db() as con:
        previous = get_story(con, story_id)
        script_changed = json.loads(previous["script"]) != payload.script
        con.execute("UPDATE stories SET script=?,claims=?,packages=?,status=?,video_path=?,video_hash=?,approval_hash=NULL,approved_at=NULL,updated_at=? WHERE id=?",
                    (json.dumps(payload.script), json.dumps(payload.claims), json.dumps(payload.packages), payload.status,
                     None if script_changed else previous["video_path"], None if script_changed else previous["video_hash"], now(), story_id))
        log(con, story_id, "edited", "Approval cleared")
        return story_dict(get_story(con, story_id))


@app.post("/api/stories/{story_id}/draft")
def draft_story(story_id: str):
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise HTTPException(409, "Set OPENAI_API_KEY to enable AI drafting")
    with db() as con:
        row = get_story(con, story_id)
        title, url = row["title"], row["source_url"]
    endpoint = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    prompt = ("Create a concise 45-60 second English short-video demo plan for this headline. "
              "Return ONLY JSON with keys hook, context, steps, limitation, cta, instagram, youtube_title, youtube_description, facebook. "
              "Do not invent product capabilities, commands, results or statistics. Mark steps as needing a real test. "
              f"Headline: {title}\nPrimary URL to verify: {url}")
    req = urllib.request.Request(endpoint, data=json.dumps({"model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
        "messages": [{"role": "user", "content": prompt}], "response_format": {"type": "json_object"}}).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            result = json.loads(json.load(response)["choices"][0]["message"]["content"])
    except Exception as exc:
        raise HTTPException(502, f"AI draft failed: {exc}") from exc
    script = {k: str(result.get(k, "")) for k in ("hook", "context", "steps", "limitation", "cta")}
    packages = {"instagram": result.get("instagram", ""), "youtube_title": result.get("youtube_title", ""),
                "youtube_description": result.get("youtube_description", ""), "facebook": result.get("facebook", "")}
    with db() as con:
        con.execute("UPDATE stories SET script=?,packages=?,status='scripted',approval_hash=NULL,approved_at=NULL,updated_at=? WHERE id=?",
                    (json.dumps(script), json.dumps(packages), now(), story_id))
        log(con, story_id, "ai_draft", "Draft is unverified")
        return story_dict(get_story(con, story_id))


@app.post("/api/stories/{story_id}/demo")
async def upload_demo(story_id: str, file: UploadFile = File(...)):
    if file.content_type not in ("video/mp4", "video/quicktime", "application/octet-stream"):
        raise HTTPException(422, "Upload an MP4 or MOV video")
    with db() as con:
        get_story(con, story_id)
    target = MEDIA / f"{story_id}-demo.mp4"
    total = 0
    with target.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            total += len(chunk)
            if total > 200 * 1024 * 1024:
                target.unlink(missing_ok=True)
                raise HTTPException(413, "Demo must be under 200 MB")
            out.write(chunk)
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
                            "-of", "default=noprint_wrappers=1", str(target)], capture_output=True, text=True)
    if probe.returncode or not probe.stdout.strip():
        target.unlink(missing_ok=True)
        raise HTTPException(422, "The file has no readable video stream")
    duration_probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                     "-of", "default=noprint_wrappers=1:nokey=1", str(target)], capture_output=True, text=True)
    try:
        duration = float(duration_probe.stdout.strip())
    except ValueError:
        duration = 0
    if not 0 < duration <= 52:
        target.unlink(missing_ok=True)
        raise HTTPException(422, "Demo must be between 0 and 52 seconds so the final video stays under one minute")
    with db() as con:
        con.execute("UPDATE stories SET demo_path=?,video_path=NULL,video_hash=NULL,approval_hash=NULL,approved_at=NULL,updated_at=? WHERE id=?",
                    (str(target), now(), story_id))
        log(con, story_id, "demo_uploaded", f"{total} bytes")
    return {"uploaded": True}


def font(size):
    path = Path("C:/Windows/Fonts/arialbd.ttf")
    return ImageFont.truetype(str(path), size) if path.exists() else ImageFont.load_default()


def make_card(path, label, text):
    image = Image.new("RGB", (1080, 1920), "#101718")
    draw = ImageDraw.Draw(image)
    draw.rectangle((52, 54, 1028, 66), fill="#b9e873")
    draw.text((65, 130), "SHORTS / LAB", fill="#b9e873", font=font(38))
    draw.text((65, 355), label.upper(), fill="#b9e873", font=font(44))
    lines = textwrap.wrap(text or "Add the missing script text", width=24)
    y = 470
    for line in lines[:11]:
        draw.text((65, y), line, fill="#f1f4ed", font=font(68))
        y += 93
    draw.text((65, 1770), "PRIMARY SOURCE  /  REAL DEMO", fill="#83918a", font=font(30))
    image.save(path)


@app.post("/api/stories/{story_id}/render")
def render_story(story_id: str):
    with db() as con:
        row = get_story(con, story_id)
        story = story_dict(row)
    if not row["demo_path"] or not Path(row["demo_path"]).exists():
        raise HTTPException(409, "Upload a real demo recording first")
    if any(not story["script"].get(k, "").strip() for k in ("hook", "context", "steps", "limitation", "cta")):
        raise HTTPException(409, "Complete all five script sections first")
    intro = MEDIA / f"{story_id}-intro.png"
    outro = MEDIA / f"{story_id}-outro.png"
    video = MEDIA / f"{story_id}-master.mp4"
    make_card(intro, "THE RESULT", story["script"]["hook"])
    make_card(outro, "LIMIT + NEXT STEP", story["script"]["limitation"] + "  " + story["script"]["cta"])
    audio_probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type",
                                  "-of", "default=noprint_wrappers=1", row["demo_path"]], capture_output=True, text=True)
    has_audio = "audio" in audio_probe.stdout
    # The real recording occupies the middle. Letterbox instead of cropping away evidence.
    filter_complex = ("[0:v]scale=1080:1920,setsar=1,format=yuv420p,trim=duration=3,setpts=PTS-STARTPTS[a];"
                      "[1:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
                      "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=0x101718,setsar=1,fps=30,format=yuv420p[b];"
                      "[2:v]scale=1080:1920,setsar=1,format=yuv420p,trim=duration=5,setpts=PTS-STARTPTS[c];"
                      "[a][b][c]concat=n=3:v=1:a=0[v]")
    if has_audio:
        filter_complex += ";[1:a]adelay=3000:all=1,apad=pad_dur=5[aud]"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-t", "3", "-i", str(intro),
           "-i", row["demo_path"], "-loop", "1", "-t", "5", "-i", str(outro),
           "-filter_complex", filter_complex, "-map", "[v]"]
    if has_audio:
        cmd.extend(["-map", "[aud]"])
    cmd.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart", str(video)])
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(500, f"FFmpeg unavailable or timed out: {exc}") from exc
    if result.returncode:
        raise HTTPException(500, "Render failed: " + result.stderr[-500:])
    digest = hashlib.sha256(video.read_bytes()).hexdigest()
    with db() as con:
        con.execute("UPDATE stories SET video_path=?,video_hash=?,approval_hash=NULL,approved_at=NULL,status='rendered',updated_at=? WHERE id=?",
                    (str(video), digest, now(), story_id))
        log(con, story_id, "rendered", digest)
        return story_dict(get_story(con, story_id))


@app.post("/api/stories/{story_id}/approve")
def approve_story(story_id: str):
    with db() as con:
        row = get_story(con, story_id)
        story = story_dict(row)
        if not row["video_path"] or not Path(row["video_path"]).exists():
            raise HTTPException(409, "Render and review a video first")
        if not story["claims"] or any(c.get("status") == "unverified" for c in story["claims"]):
            raise HTTPException(409, "Every claim needs a reviewed status")
        if any(not story["packages"].get(k, "").strip() for k in ("instagram", "youtube_title", "youtube_description", "facebook")):
            raise HTTPException(409, "Complete all platform packages")
        payload = json.dumps({"video_hash": row["video_hash"], "script": story["script"], "claims": story["claims"],
                              "packages": story["packages"], "source_url": story["source_url"]}, sort_keys=True)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        con.execute("UPDATE stories SET approval_hash=?,approved_at=?,status='approved',updated_at=? WHERE id=?",
                    (digest, now(), now(), story_id))
        log(con, story_id, "approved", digest)
        return story_dict(get_story(con, story_id))


@app.post("/api/stories/{story_id}/publish")
def publish_story(story_id: str):
    with db() as con:
        row = get_story(con, story_id)
    if not row["approval_hash"]:
        raise HTTPException(409, "This story has no valid approval")
    raise HTTPException(501, "Official platform connectors are not configured. Nothing was published.")


@app.get("/api/stories/{story_id}/{kind}")
def media_file(story_id: str, kind: str):
    if kind not in ("demo", "video"):
        raise HTTPException(404)
    with db() as con:
        row = get_story(con, story_id)
    path = row["demo_path" if kind == "demo" else "video_path"]
    if not path or not Path(path).exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp4")


@app.get("/api/audit")
def audit():
    with db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 100")]
