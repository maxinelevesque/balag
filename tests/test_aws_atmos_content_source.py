"""Conditional S3 content publication/recovery with fake clients; no API calls."""

import base64
import hashlib
from pathlib import Path
import tempfile
import unittest

from scripts.aws_atmos_content import put_content

BUCKET = "balag-atmos-000000000000-us-east-2"


class Error(Exception):
    def __init__(self, status):
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}}


class Client:
    def __init__(self):
        self.saved = None
        self.calls = []
        self.race = False

    def head_object(self, **kwargs):
        self.calls.append(("head", kwargs))
        if self.saved is None:
            raise Error(404)
        return self.saved

    def put_object(self, **kwargs):
        self.calls.append(("put", {k: v for k, v in kwargs.items() if k != "Body"}))
        raw = kwargs["Body"].read()
        assert kwargs["IfNoneMatch"] == "*" and kwargs["ExpectedBucketOwner"] == "000000000000"
        checksum = base64.b64encode(hashlib.sha256(raw).digest()).decode()
        assert kwargs["ContentLength"] == len(raw) and kwargs["ChecksumSHA256"] == checksum
        self.saved = {"ContentLength": len(raw), "ChecksumSHA256": checksum,
                      "Metadata": kwargs["Metadata"], "ServerSideEncryption": "AES256"}
        if self.race:
            raise Error(412)
        return {"ChecksumSHA256": checksum}


class ContentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "source.wav"
        self.path.write_bytes(b"owned byte transport fixture")
        self.fact = {"bytes": self.path.stat().st_size,
                     "sha256": hashlib.sha256(self.path.read_bytes()).hexdigest()}
        self.client = Client()

    def put(self, path=None):
        return put_content(self.path if path is None else path, self.fact,
                           self.client, bucket=BUCKET, format="cbi16-pcm24-v1")

    def test_publish_and_warm_reuse_need_only_uri_hash_not_the_local_payload(self):
        first = self.put()
        self.assertFalse(first["cache_hit"])
        self.assertIn(self.fact["sha256"], first["uri"])
        self.path.unlink()
        second = self.put()
        self.assertTrue(second["cache_hit"])
        self.assertEqual(second["uri"], first["uri"])
        self.assertEqual([name for name, _ in self.client.calls], ["head", "put", "head", "head"])

    def test_conflicting_object_and_changed_local_bytes_are_never_overwritten(self):
        self.path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "prepared byte witness"):
            self.put()
        self.assertFalse(any(name == "put" for name, _ in self.client.calls))
        self.client.saved = {"ContentLength": self.fact["bytes"], "ChecksumSHA256": "wrong"}
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.put()

    def test_concurrent_identical_publication_recovers_without_a_second_put(self):
        self.client.race = True
        self.assertTrue(self.put()["cache_hit"])
        self.assertEqual([name for name, _ in self.client.calls], ["head", "put", "head"])

    def test_forbidden_and_unknown_never_authorize_upload(self):
        for status in (403, 500, 503):
            def refused(**kwargs):
                raise Error(status)
            self.client.head_object = refused
            with self.assertRaises(Error):
                self.put()
        self.assertFalse(any(name == "put" for name, _ in self.client.calls))

    def test_unowned_bucket_and_oversized_content_refuse_before_api_calls(self):
        for bucket, fact in (("another-bucket", self.fact),
                             (BUCKET, {**self.fact, "bytes": 1024**3 + 1})):
            with self.assertRaises(ValueError):
                put_content(self.path, fact, self.client, bucket=bucket, format="cbi16-pcm24-v1")
        self.assertEqual(self.client.calls, [])

    def test_uncertain_put_response_recovers_its_exact_object_without_upload_again(self):
        original = self.client.put_object

        def uncertain(**kwargs):
            original(**kwargs)
            raise TimeoutError("response lost after publication")

        self.client.put_object = uncertain
        with self.assertRaises(TimeoutError):
            self.put()
        self.path.unlink()
        self.assertTrue(self.put()["cache_hit"])
        self.assertEqual([name for name, _ in self.client.calls], ["head", "put", "head"])
