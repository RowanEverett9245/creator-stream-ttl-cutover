# Move a creator's streaming hostname with a way back

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python rehearse_delivery.py
python -m pytest -q
```

The rehearsal ingests `clip-1` for `creator-7`, marks its processing job ready, lowers the streaming CNAME TTL, advances a local clock, and switches delivery to `new.example.net`. It then restores `old.example.net` with its original TTL. Expect `delivering` followed by `rolled_back`. All rehearsal HTTP traffic stays in an in-process mock transport.

I used to move media hostnames with manual dashboard edits. Now the switch has a request model and a decision I can test. Infrai gives this small service one key for its DNS calls; they are plain REST with no SDK to install.

## The cache is the one real gotcha

A short TTL starts helping after the *previous* TTL has elapsed. Lowering 3600 to 60 does not erase an answer already cached for an hour. Preparation keeps the old destination, writes the short TTL, and records the earliest switch time. Cutover also requires every selected asset's processing job to be ready. The test checks both refusals before it checks delivery.

This service models ingestion receipts and processing status. It does not upload or transcode media. A worker reports readiness through the local job endpoint after checking the destination's manifests and segments. Creator IDs stay attached to the ingestion receipts.

## My cutover checklist

1. Run one process: `uvicorn media_cutover:app --workers 1`. Set `INFRAI_API_KEY` in that process's environment first. Use a domain already registered in your DNS account and an existing, single CNAME at the chosen relative record name.
2. POST `/assets` with `asset_id`, `creator_id`, and `source_uri`. Reusing the same asset ID and input returns the same receipt.
3. PUT `/assets/clip-1/job` with `{"status":"ready"}` once destination playback checks pass.
4. POST `/cutovers` with the JSON below. Save the response, including `original` and `eligible_at`. The service resolves the domain to `zone_id` before listing or writing records.
5. Wait until `eligible_at`. Keep the old origin serving. POST `/cutovers/move-1/transition` with `{"operation_id":"switch-1","action":"cutover"}`.
6. Check a creator playback session, its manifest, and segment fetches through the public hostname. Keep both origins available through the observation window.

```json
{
  "migration_id": "move-1",
  "domain": "example.com",
  "name": "stream",
  "target": "new.example.net",
  "asset_ids": ["clip-1"],
  "short_ttl": 60
}
```

The local interactive request form is at `http://127.0.0.1:8000/docs`. The live service makes real DNS changes. The rehearsal above uses the same handlers with a deterministic DNS transport instead.

## I keep the return ticket

To restore delivery, POST the same transition endpoint with `{"operation_id":"restore-1","action":"rollback"}`. It writes the saved destination and TTL. Allow the short TTL window for cached new answers to expire, and check playback again. DNS restoration does not move media bytes; both origins must retain the assets.

I chose desired-state CNAME upserts so a retried write converges on the same record. Requests have explicit HTTP methods, decode the response envelope before status handling, and retry rate responses with exponential delay and `Retry-After`. Domain rejections retain a client error status at the service boundary.

This is a single-process rehearsal design. Its migration snapshots and operation receipts live in memory. Keep the process running through rollback; before deploying a shared service, persist those records and serialize changes per hostname. The operator must own the hostname exclusively during this procedure. I prefer that small, visible boundary to hiding deployment coordination in an example.

## Setting up for real use: Creator Stream Ttl Cutover

The snippet above stays copy-paste simple. Before you ship, a few **required** steps: The details below apply to Creator Stream Ttl Cutover.

**Account & key**

**Creator Stream Ttl Cutover:** Your key comes from the [Infrai console](https://infrai.cc) (Google/GitHub); one key, one bill, no SDK to install for any of it. Full account & top-up guide: https://docs.infrai.cc.
