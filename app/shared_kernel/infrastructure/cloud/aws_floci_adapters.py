from __future__ import annotations

import hashlib
import hmac
import json
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any

from app.shared_kernel.domain.constants import CloudProviderKind, QueueLane, StorageBucketKind
from app.shared_kernel.domain.ports import QueueMessage, StoredObject
from app.shared_kernel.infrastructure.config import Settings


def _sigv4_headers(
    method: str,
    url: str,
    service: str,
    region: str,
    access_key: str,
    secret_key: str,
    body: bytes = b"",
    extra_headers: dict[str, str] | None = None,
) -> dict[str, str]:
    parsed = urllib.parse.urlparse(url)
    now = datetime.now(UTC)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()

    headers: dict[str, str] = {
        "host": parsed.netloc,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
    }
    if extra_headers:
        for k, v in extra_headers.items():
            headers[k.lower()] = v

    sorted_keys = sorted(headers.keys())
    canonical_headers = "".join(f"{k}:{headers[k].strip()}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    query_pairs = sorted(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    canonical_qs = urllib.parse.urlencode(query_pairs, quote_via=urllib.parse.quote)
    canonical_uri = urllib.parse.quote(parsed.path or "/", safe="/~")

    canonical_req = "\n".join(
        [method, canonical_uri, canonical_qs, canonical_headers, signed_headers, payload_hash]
    )
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_req.encode("utf-8")).hexdigest(),
        ]
    )

    def _sign(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    k_date = _sign(f"AWS4{secret_key}".encode(), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    k_signing = _sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out = dict(headers)
    out["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out


class AwsFlociObjectStorageAdapter:
    provider_name = CloudProviderKind.AWS_FLOCI.value

    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def _bucket_name(self, bucket_kind: str) -> str:
        if bucket_kind == StorageBucketKind.UPLOADS.value:
            return self.s.aws_uploads_bucket
        return self.s.aws_exports_bucket

    def put_object(
        self, bucket_kind: str, key: str, data: bytes, content_type: str = "text/csv"
    ) -> StoredObject:
        bucket = self._bucket_name(bucket_kind)
        clean_key = key.lstrip("/")
        url = f"{self.s.aws_endpoint_url.rstrip('/')}/{bucket}/{clean_key}"
        headers = _sigv4_headers(
            "PUT",
            url,
            "s3",
            self.s.aws_region,
            self.s.aws_access_key_id,
            self.s.aws_secret_access_key,
            body=data,
            extra_headers={"content-type": content_type},
        )
        req = urllib.request.Request(url, data=data, headers=headers, method="PUT")
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status not in (200, 201):
                raise RuntimeError(f"Floci S3 PutObject failed: HTTP {resp.status}")
        return StoredObject(
            bucket=bucket,
            key=clean_key,
            content_type=content_type,
            size_bytes=len(data),
            provider=self.provider_name,
            location=f"s3://{bucket}/{clean_key}",
        )

    def get_object(self, bucket_kind: str, key: str) -> bytes:
        bucket = self._bucket_name(bucket_kind)
        clean_key = key.lstrip("/")
        url = f"{self.s.aws_endpoint_url.rstrip('/')}/{bucket}/{clean_key}"
        headers = _sigv4_headers(
            "GET",
            url,
            "s3",
            self.s.aws_region,
            self.s.aws_access_key_id,
            self.s.aws_secret_access_key,
        )
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data: bytes = resp.read()
            return data

    def health_info(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "endpoint": self.s.aws_endpoint_url,
            "uploads_bucket": self.s.aws_uploads_bucket,
            "exports_bucket": self.s.aws_exports_bucket,
        }


class AwsFlociQueueAdapter:
    provider_name = CloudProviderKind.AWS_FLOCI.value

    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def _queue_url(self, lane: str, dlq: bool = False) -> str:
        name = (
            self.s.aws_fast_queue_name
            if lane == QueueLane.FAST.value
            else self.s.aws_batch_queue_name
        )
        if dlq:
            name = f"{name}-dlq"
        return f"{self.s.aws_endpoint_url.rstrip('/')}/000000000000/{name}"

    def _sqs_query(self, queue_url: str, params: dict[str, str]) -> str:
        body = urllib.parse.urlencode(params).encode("utf-8")
        headers = _sigv4_headers(
            "POST",
            queue_url,
            "sqs",
            self.s.aws_region,
            self.s.aws_access_key_id,
            self.s.aws_secret_access_key,
            body=body,
            extra_headers={"content-type": "application/x-www-form-urlencoded"},
        )
        req = urllib.request.Request(queue_url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            text_body: str = resp.read().decode("utf-8")
            return text_body

    def enqueue(self, lane: str, payload: dict[str, Any]) -> str:
        q_url = self._queue_url(lane)
        raw = self._sqs_query(
            q_url,
            {"Action": "SendMessage", "MessageBody": json.dumps(payload), "Version": "2012-11-05"},
        )
        root = ET.fromstring(raw)
        for el in root.iter():
            if el.tag.endswith("MessageId") and el.text:
                return el.text
        return "sqs-sent"

    def receive(self, lane: str, max_messages: int = 5) -> list[QueueMessage]:
        q_url = self._queue_url(lane)
        raw = self._sqs_query(
            q_url,
            {
                "Action": "ReceiveMessage",
                "MaxNumberOfMessages": str(min(max_messages, 10)),
                "VisibilityTimeout": "30",
                "Version": "2012-11-05",
            },
        )
        root = ET.fromstring(raw)
        messages: list[QueueMessage] = []
        for msg_el in root.iter():
            if not msg_el.tag.endswith("Message"):
                continue
            msg_id = receipt = body_text = ""
            for child in msg_el:
                if child.tag.endswith("MessageId") and child.text:
                    msg_id = child.text
                elif child.tag.endswith("ReceiptHandle") and child.text:
                    receipt = child.text
                elif child.tag.endswith("Body") and child.text:
                    body_text = child.text
            if msg_id and body_text:
                messages.append(
                    QueueMessage(
                        message_id=msg_id,
                        queue_name=q_url.rsplit("/", 1)[-1],
                        payload=json.loads(body_text),
                        receipt_handle=receipt,
                    )
                )
        return messages

    def ack(self, lane: str, receipt_handle: str) -> None:
        q_url = self._queue_url(lane)
        self._sqs_query(
            q_url,
            {"Action": "DeleteMessage", "ReceiptHandle": receipt_handle, "Version": "2012-11-05"},
        )

    def send_to_dlq(self, lane: str, payload: dict[str, Any], reason: str) -> str:
        dlq_url = self._queue_url(lane, dlq=True)
        dlq_body = {
            "reason": reason,
            "payload": payload,
            "dead_lettered_at": datetime.now(UTC).isoformat(),
        }
        raw = self._sqs_query(
            dlq_url,
            {"Action": "SendMessage", "MessageBody": json.dumps(dlq_body), "Version": "2012-11-05"},
        )
        root = ET.fromstring(raw)
        for el in root.iter():
            if el.tag.endswith("MessageId") and el.text:
                return el.text
        return "sqs-dlq-sent"

    def list_dlq(self, lane: str) -> list[dict[str, Any]]:
        dlq_url = self._queue_url(lane, dlq=True)
        raw = self._sqs_query(
            dlq_url,
            {
                "Action": "ReceiveMessage",
                "MaxNumberOfMessages": "10",
                "VisibilityTimeout": "0",
                "Version": "2012-11-05",
            },
        )
        root = ET.fromstring(raw)
        items: list[dict[str, Any]] = []
        for msg_el in root.iter():
            if not msg_el.tag.endswith("Message"):
                continue
            msg_id = body_text = ""
            for child in msg_el:
                if child.tag.endswith("MessageId") and child.text:
                    msg_id = child.text
                elif child.tag.endswith("Body") and child.text:
                    body_text = child.text
            if body_text:
                parsed: dict[str, Any] = json.loads(body_text)
                parsed["message_id"] = msg_id
                items.append(parsed)
        return items


class AwsFlociSecretProviderAdapter:
    provider_name = CloudProviderKind.AWS_FLOCI.value

    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def describe_secret(self, logical_name: str) -> dict[str, Any]:
        secret_id = logical_name or self.s.aws_jwt_secret_name
        url = f"{self.s.aws_endpoint_url.rstrip('/')}/"
        body = json.dumps({"SecretId": secret_id}).encode("utf-8")
        headers = _sigv4_headers(
            "POST",
            url,
            "secretsmanager",
            self.s.aws_region,
            self.s.aws_access_key_id,
            self.s.aws_secret_access_key,
            body=body,
            extra_headers={
                "content-type": "application/x-amz-json-1.1",
                "x-amz-target": "secretsmanager.DescribeSecret",
            },
        )
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
        return {
            "provider": self.provider_name,
            "name": data.get("Name", secret_id),
            "arn": data.get("ARN", ""),
            "plaintext_in_state": False,
        }
