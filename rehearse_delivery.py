"""Run the complete deterministic migration without network access."""
import os

from test_media_cutover import rehearsal

os.environ.setdefault("INFRAI_API_KEY", "local-rehearsal-credential")
client, clock, writes = rehearsal()
client.post("/assets", json={"asset_id": "clip-1", "creator_id": "creator-7", "source_uri": "local:clip.mov"}).raise_for_status()
client.put("/assets/clip-1/job", json={"status": "ready"}).raise_for_status()
prepared = client.post("/cutovers", json={"migration_id": "move-1", "domain": "example.com",
    "name": "stream", "target": "new.example.net", "asset_ids": ["clip-1"]})
prepared.raise_for_status()
clock[0] = prepared.json()["eligible_at"]
for operation, action in [("switch-1", "cutover"), ("restore-1", "rollback")]:
    response = client.post("/cutovers/move-1/transition", json={"operation_id": operation, "action": action})
    response.raise_for_status()
    print(response.json())
