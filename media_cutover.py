"""One-process rehearsal service for a creator delivery hostname."""
import os
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


class InfraiError(Exception):
    def __init__(self, error, status):
        self.error = error
        self.status = status


class DnsControl:
    def __init__(self):
        self.http = httpx.Client(base_url="https://api.infrai.cc")

    def request(self, method, path, fields):
        for attempt in range(4):
            response = self.http.request(
                method=method, url=path,
                headers={"Authorization": f"Bearer {os.environ['INFRAI_API_KEY']}"},
                **({"params": fields} if method == "GET" else {"json": fields}),
            )
            envelope = response.json()
            if response.status_code == 429 and attempt < 3:
                delay = 2 ** attempt
                retry = response.headers.get("Retry-After")
                if retry:
                    try:
                        delay = max(delay, float(retry))
                    except ValueError:
                        until = parsedate_to_datetime(retry).astimezone(timezone.utc)
                        delay = max(delay, until.timestamp() - time.time())
                time.sleep(delay)
                continue
            if not envelope.get("ok"):
                raise InfraiError(envelope.get("error"), response.status_code)
            response.raise_for_status()
            return envelope["data"]

    def original(self, domain, name):
        zone = self.request("GET", "/v1/dns/domain/get", {"domain": domain})
        zone_id = zone["zone_id"]
        records = self.request("GET", "/v1/dns/record/list", {"zone_id": zone_id})
        matches = [r for r in records["records"] if r["name"] == name and r["record_type"] == "CNAME"]
        if len(matches) != 1:
            raise HTTPException(409, "Choose a hostname with exactly one CNAME")
        return zone_id, matches[0]

    def point(self, plan, content, ttl):
        # Repeating an upsert writes the same desired DNS state.
        self.request("PUT", "/v1/dns/record/upsert", {
            "zone_id": plan["zone_id"], "record_type": "CNAME",
            "name": plan["name"], "content": content, "ttl": ttl,
            "proxied": plan["original"].get("proxied", False),
        })


class Ingestion(BaseModel):
    asset_id: str = Field(min_length=1)
    creator_id: str = Field(min_length=1)
    source_uri: str = Field(min_length=1)


class ProcessingJob(BaseModel):
    status: Literal["processing", "ready"]


class Cutover(BaseModel):
    migration_id: str = Field(min_length=1)
    domain: str
    name: str
    target: str
    asset_ids: list[str] = Field(min_length=1)
    short_ttl: int = Field(default=60, ge=30, le=300)


class Transition(BaseModel):
    operation_id: str = Field(min_length=1)
    action: Literal["cutover", "rollback"]


def create_service(dns=None, now=time.time):
    app = FastAPI(title="Creator delivery cutover")
    control = dns or DnsControl()
    assets, plans, receipts = {}, {}, {}

    @app.exception_handler(InfraiError)
    async def rejected(request, exc):
        from fastapi.responses import JSONResponse
        status = exc.status if 400 <= exc.status < 500 else 502
        return JSONResponse(status_code=status, content={"error": exc.error})

    @app.post("/assets")
    def ingest(body: Ingestion):
        value = body.model_dump()
        if body.asset_id in assets:
            existing = assets[body.asset_id]
            if any(existing[k] != v for k, v in value.items()):
                raise HTTPException(409, "Asset ID already belongs to another ingestion")
            return existing
        assets[body.asset_id] = {**value, "status": "processing"}
        return assets[body.asset_id]

    @app.put("/assets/{asset_id}/job")
    def job(asset_id: str, body: ProcessingJob):
        if asset_id not in assets:
            raise HTTPException(404, "Asset not found")
        assets[asset_id]["status"] = body.status
        return assets[asset_id]

    @app.post("/cutovers")
    def prepare(body: Cutover):
        spec = body.model_dump()
        if body.migration_id in plans:
            if plans[body.migration_id]["spec"] != spec:
                raise HTTPException(409, "Migration ID already used")
            return plans[body.migration_id]
        zone_id, original = control.original(body.domain, body.name)
        plan = {"spec": spec, "zone_id": zone_id, "name": body.name,
                "original": original, "phase": "prepared",
                "eligible_at": now() + original["ttl"]}
        control.point(plan, original["content"], body.short_ttl)
        plans[body.migration_id] = plan
        return plan

    @app.post("/cutovers/{migration_id}/transition")
    def transition(migration_id: str, body: Transition):
        if migration_id not in plans:
            raise HTTPException(404, "Migration not found")
        key = (migration_id, body.operation_id)
        if key in receipts:
            action, result = receipts[key]
            if action != body.action:
                raise HTTPException(409, "Operation ID already used")
            return result
        plan = plans[migration_id]
        spec = plan["spec"]
        if body.action == "cutover":
            if plan["phase"] != "prepared":
                raise HTTPException(409, "Prepare a new migration first")
            if now() < plan["eligible_at"]:
                raise HTTPException(409, "Previous TTL window is still open")
            if any(assets.get(a, {}).get("status") != "ready" for a in spec["asset_ids"]):
                raise HTTPException(409, "Every selected processing job must be ready")
            control.point(plan, spec["target"], spec["short_ttl"])
            plan["phase"] = "delivering"
        else:
            control.point(plan, plan["original"]["content"], plan["original"]["ttl"])
            plan["phase"] = "rolled_back"
        result = {"migration_id": migration_id, "phase": plan["phase"],
                  "hostname": spec["name"] + "." + spec["domain"],
                  "content": spec["target"] if body.action == "cutover" else plan["original"]["content"]}
        receipts[key] = (body.action, result)
        return result

    return app


app = create_service()
