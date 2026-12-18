import io
import subprocess
import unittest
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from app import app, db, MEDIA


class PipelineTest(unittest.TestCase):
    def test_approval_requires_video_and_publish_is_disabled(self):
        client = TestClient(app)
        url = f"https://example.com/demo-{uuid.uuid4().hex}"
        self.assertEqual(client.post("/api/stories", json={"title": "Test tool", "url": url}).status_code, 200)
        story = next(s for s in client.get("/api/stories").json() if s["source_url"] == url)
        story_id = story["id"]
        try:
            self.assertEqual(client.post(f"/api/stories/{story_id}/approve").status_code, 409)
            script = {"hook": "See the result", "context": "A new test tool", "steps": "Open the tool and run a test", "limitation": "Check the output", "cta": "Read the project"}
            claims = [{"text": "This is a test claim", "source_url": url, "status": "confirmed"}]
            packages = {"instagram": "Demo", "youtube_title": "Demo", "youtube_description": "Demo", "facebook": "Demo"}
            payload = {"script": script, "claims": claims, "packages": packages, "status": "scripted"}
            self.assertEqual(client.put(f"/api/stories/{story_id}", json=payload).status_code, 200)
            demo = MEDIA / f"{story_id}-input.mp4"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x568:d=2", "-c:v", "libx264", str(demo)], check=True)
            with demo.open("rb") as stream:
                self.assertEqual(client.post(f"/api/stories/{story_id}/demo", files={"file": ("demo.mp4", stream, "video/mp4")}).status_code, 200)
            response = client.post(f"/api/stories/{story_id}/render")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["video_hash"])
            approved = client.post(f"/api/stories/{story_id}/approve")
            self.assertEqual(approved.status_code, 200, approved.text)
            self.assertTrue(approved.json()["approval_hash"])
            self.assertEqual(client.post(f"/api/stories/{story_id}/publish").status_code, 501)
            edited = client.put(f"/api/stories/{story_id}", json={**payload, "script": {**script, "hook": "Changed"}})
            self.assertIsNone(edited.json()["approval_hash"])
            self.assertIsNone(edited.json()["video_hash"])
            self.assertEqual(client.post(f"/api/stories/{story_id}/publish").status_code, 409)
        finally:
            with db() as con:
                con.execute("DELETE FROM audit WHERE story_id=?", (story_id,))
                con.execute("DELETE FROM stories WHERE id=?", (story_id,))
            for path in MEDIA.glob(f"{story_id}-*"):
                path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
