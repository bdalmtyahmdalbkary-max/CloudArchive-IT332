#!/usr/bin/env python3
"""End-to-end proof that the upload path really writes to an S3 API.

The unit tests replace boto3 with an in-memory double. That proves the *logic*,
but not that the boto3 calls themselves are correct. This script closes that gap
without an AWS account:

  1. it starts a local S3-compatible server (moto) on a spare port;
  2. it creates a real bucket through boto3;
  3. it starts the actual Flask application as a separate process, configured
     only through environment variables (exactly like the container);
  4. it uploads a real file through ``POST /upload``;
  5. it asks boto3 *independently* whether the object exists in the bucket;
  6. it downloads the presigned URL returned by the application and compares the
     bytes;
  7. it checks the rejection paths (bad extension, oversized file, no file).

What this proves: boto3 signing, key layout, multipart streaming, metadata
objects, presigned URL generation and the HTTP contract all work against a real
S3 wire protocol.
What this does NOT prove: AWS IAM roles, IMDSv2 credential delivery, or network
reachability of the real S3 endpoint. Those need an EC2 instance and are marked
NOT TESTED in the audit report.

Usage:  python scripts/verify_upload_s3.py
"""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import boto3
import requests
from botocore.client import Config as BotoConfig

ROOT = Path(__file__).resolve().parents[1]
S3_PORT = 5010
APP_PORT = 8201
BUCKET = "cloudarchive-e2e-verify"
TOKEN = "e2e-verification-token-0123456789abcdefgh"
ENDPOINT = f"http://127.0.0.1:{S3_PORT}"
CREDENTIALS = {"aws_access_key_id": "testing", "aws_secret_access_key": "testing"}

PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n%%EOF\n"

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}", flush=True)


def wait_for_port(port: int, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.25)
    return False


def s3_client():
    return boto3.client(
        "s3",
        endpoint_url=ENDPOINT,
        region_name="us-east-1",
        config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"}),
        **CREDENTIALS,
    )


def main() -> int:
    print("CloudArchive end-to-end upload verification (local S3 API server)\n")

    server = subprocess.Popen(
        [sys.executable, "-m", "moto.server", "-p", str(S3_PORT), "-H", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    app = None
    try:
        if not wait_for_port(S3_PORT):
            record("s3_server", False, f"no S3 API on {S3_PORT}")
            return 1
        record("s3_server", True, f"S3-compatible API listening on {ENDPOINT}")

        client = s3_client()
        client.create_bucket(Bucket=BUCKET)
        client.head_bucket(Bucket=BUCKET)
        record("bucket", True, f"bucket '{BUCKET}' created and reachable via boto3")

        env = os.environ.copy()
        env.update(
            {
                "ENVIRONMENT": "development",
                "NODE_ID": "1",
                "NODE_PRIORITY": "10",
                "NODE_PORT": str(APP_PORT),
                "PEERS": "",
                "PEER_PRIORITIES": "",
                "S3_BUCKET": BUCKET,
                "AWS_REGION": "us-east-1",
                # The only override the application accepts; ignored by real AWS.
                "S3_ENDPOINT_URL": ENDPOINT,
                "INTERNAL_TOKEN": TOKEN,
                "MAX_UPLOAD_MB": "1",
                "AWS_ACCESS_KEY_ID": CREDENTIALS["aws_access_key_id"],
                "AWS_SECRET_ACCESS_KEY": CREDENTIALS["aws_secret_access_key"],
            }
        )
        env.pop("WERKZEUG_RUN_MAIN", None)
        app = subprocess.Popen(
            [sys.executable, "run.py"],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        if not wait_for_port(APP_PORT):
            record("app_boots", False, f"Flask did not start on {APP_PORT}")
            return 1
        base = f"http://127.0.0.1:{APP_PORT}"
        record("app_boots", True, f"Flask listening on {base}")

        # --- 1. happy path -------------------------------------------------
        response = requests.post(
            f"{base}/upload",
            files={"file": ("quarterly-report.pdf", io.BytesIO(PDF), "application/pdf")},
            data={"name": "Quarterly Report", "category": "Reports"},
            timeout=30,
        )
        body = response.json() if response.content else {}
        record(
            "upload_returns_200",
            response.status_code == 200,
            f"POST /upload -> {response.status_code}",
        )
        document = body.get("document", {})
        record(
            "response_contains_url",
            bool(body.get("url")),
            f"url present={bool(body.get('url'))} available={body.get('url_available')}",
        )

        # --- 2. independent existence check --------------------------------
        key = document.get("object_key", "")
        head = client.head_object(Bucket=BUCKET, Key=key)
        record(
            "object_in_bucket",
            head["ContentLength"] == len(PDF),
            f"head_object {key} -> {head['ContentLength']} bytes (sent {len(PDF)})",
        )
        record(
            "server_side_encryption",
            head.get("ServerSideEncryption") == "AES256",
            f"SSE={head.get('ServerSideEncryption')}",
        )
        meta_key = f"meta/{document.get('id')}.json"
        meta = json.loads(client.get_object(Bucket=BUCKET, Key=meta_key)["Body"].read())
        record(
            "metadata_object",
            meta.get("id") == document.get("id"),
            f"{meta_key} lists id={meta.get('id')} category={meta.get('category')}",
        )

        # --- 3. the returned link really downloads the bytes ---------------
        link = body.get("url", "")
        fetched = requests.get(link, timeout=30)
        record(
            "presigned_link_downloads",
            fetched.status_code == 200 and fetched.content == PDF,
            f"GET presigned url -> {fetched.status_code}, {len(fetched.content)} bytes, "
            f"match={fetched.content == PDF}",
        )

        # --- 4. cross-endpoint visibility ----------------------------------
        listing = requests.get(f"{base}/api/documents", timeout=15).json()
        record(
            "visible_in_document_api",
            listing.get("count") == 1,
            f"/api/documents -> count={listing.get('count')}",
        )

        # --- 5. rejection paths --------------------------------------------
        bad = requests.post(
            f"{base}/upload",
            files={"file": ("payload.exe", io.BytesIO(b"MZ"), "application/octet-stream")},
            timeout=15,
        )
        record(
            "rejects_bad_extension",
            bad.status_code == 400,
            f".exe -> {bad.status_code} code={bad.json().get('code')}",
        )

        missing = requests.post(f"{base}/upload", data={}, timeout=15)
        record(
            "rejects_missing_file",
            missing.status_code == 400,
            f"no file -> {missing.status_code} code={missing.json().get('code')}",
        )

        big = requests.post(
            f"{base}/upload",
            files={"file": ("big.txt", io.BytesIO(b"x" * (2 * 1024 * 1024)), "text/plain")},
            timeout=60,
        )
        record(
            "rejects_oversized",
            big.status_code == 400,
            f"2 MB against a 1 MB limit -> {big.status_code} code={big.json().get('code')}",
        )

        # --- 6. nothing was stored by the failures -------------------------
        stored = client.list_objects_v2(Bucket=BUCKET, Prefix="documents/").get("KeyCount", 0)
        record(
            "no_orphans_from_rejections",
            stored == 1,
            f"documents/ holds {stored} object(s); only the valid upload should exist",
        )

    finally:
        for process in (app, server):
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n{passed}/{total} checks passed")
    if passed == total:
        print(
            "Verification PASSED: boto3 really wrote the object to an S3 API, the link "
            "really downloads it, and invalid uploads were rejected with 400."
        )
        return 0
    print("Verification FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())