# Pipeline architecture and implementation status

```text
Official feeds and APIs -> deduplicate -> research and claims -> script
-> real demo upload -> FFmpeg render -> human approval -> platform adapters
-> comments and analytics
```

| Stage | Current implementation | Required before production |
| --- | --- | --- |
| Collection | Five configured official endpoints, scheduled sync, URL deduplication in SQLite | Better date parsing, scoring, more source adapters, job queue |
| Research | Editable claims with source URLs and review status | Fetch and preserve primary evidence; verify links and runnable demos |
| Script | Editable fields and optional AI draft from a headline | Ground drafts in retrieved evidence; review every claim |
| Video | User uploaded real demo plus FFmpeg title and ending cards | Automatic demo capture, narration, timed captions, visual QA |
| Approval | SHA-256 of rendered file and package; editing clears approval | Authentication, multi-user audit, immutable storage and publish-time hash check |
| Publishing | Disabled endpoint returns HTTP 501 | Official Meta Instagram/Facebook and YouTube OAuth, permission review, idempotent platform adapters |
| Comments and analytics | Not implemented | Official API readers, limited replies, insights, reporting |

The AI draft is based on a headline and URL only. It does **not** retrieve the article or establish that a claim is true. A reviewer must verify claims and watch the finished video. HN links can point to third-party sites; they are discovery leads, not primary sources.

The dashboard has no authentication. Run it on `127.0.0.1` only. Do not deploy or expose it over a tunnel until access control, CSRF protection, token storage, background jobs, and production storage are added. No API tokens should be entered in the browser.

The publishing boundary must check a fresh human approval against the exact video bytes and platform package immediately before calling any official platform API. Each platform needs its own status and retry key; one platform succeeding must not mark the others published.
