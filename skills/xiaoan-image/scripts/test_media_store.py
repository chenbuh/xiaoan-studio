import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_store import S3MediaStore

class FakeS3:
    def __init__(self): self.objects = {}
    def upload_file(self, path, bucket, key, ExtraArgs=None): self.objects[(bucket,key)] = (Path(path).read_bytes(), ExtraArgs or {})
    def download_file(self, bucket, key, path):
        if (bucket,key) not in self.objects:
            from botocore.exceptions import ClientError
            raise ClientError({"Error":{"Code":"NoSuchKey","Message":"not found"}}, "GetObject")
        data, _ = self.objects[(bucket,key)]
        Path(path).write_bytes(data)
    def delete_object(self, Bucket, Key): self.objects.pop((Bucket,Key), None)
    def copy_object(self, Bucket, Key, CopySource): self.objects[(Bucket,Key)] = self.objects[(CopySource["Bucket"],CopySource["Key"])]

class S3MediaStoreTests(unittest.TestCase):
    def configured(self, client):
        env={"XIAOAN_S3_ENDPOINT":"https://s3.example.test","XIAOAN_S3_BUCKET":"xiaoan-media","XIAOAN_S3_ACCESS_KEY":"test-access","XIAOAN_S3_SECRET_KEY":"not-a-real-secret"}
        with patch.dict(os.environ,env,clear=False): return S3MediaStore(client=client)
    def test_tenant_scoped_key_and_upload_restore_delete(self):
        fake=FakeS3(); store=self.configured(fake)
        with tempfile.TemporaryDirectory() as td:
            src=Path(td)/"img.png"; src.write_bytes(b"image-bytes")
            self.assertEqual(store.put_file("u_abc123","renders/a.png",src,"image/png"),"users/u_abc123/renders/a.png")
            dst=Path(td)/"cache"/"a.png"
            self.assertTrue(store.restore_file("u_abc123","renders/a.png",dst))
            self.assertEqual(dst.read_bytes(),b"image-bytes")
            store.delete("u_abc123","renders/a.png")
            self.assertNotIn(("xiaoan-media","users/u_abc123/renders/a.png"),fake.objects)
    def test_missing_remote_returns_false_and_path_traversal_fails(self):
        store=self.configured(FakeS3())
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(store.restore_file("u_abc123","none.png",Path(td)/"none.png"))
        with self.assertRaises(ValueError): S3MediaStore.key("u_abc123","../secret.png")
        with self.assertRaises(ValueError): S3MediaStore.key("../other-user","img.png")
    def test_partial_config_fails_closed(self):
        with patch.dict(os.environ,{"XIAOAN_S3_ENDPOINT":"https://s3.example.test","XIAOAN_S3_BUCKET":"xiaoan-media","XIAOAN_S3_ACCESS_KEY":"","XIAOAN_S3_SECRET_KEY":""},clear=False):
            with self.assertRaises(RuntimeError): S3MediaStore()

if __name__ == "__main__": unittest.main()
