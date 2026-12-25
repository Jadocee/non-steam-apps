import os
import socket
import tempfile
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import _paths
from nonsteamapps import net


class Response:
    def __init__(self, headers):
        self.headers = headers


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_progress_hears_each_part_and_the_size(self):
        size = net.CHUNK * 2 + 10
        source = self.folder / "helium.tar.xz"
        source.write_bytes(os.urandom(size))
        target, heard = self.folder / "download", []
        net.download(source.as_uri(), target, lambda received, total: heard.append((received, total)))
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(heard, [(net.CHUNK, size), (2 * net.CHUNK, size), (size, size)])
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["download", "helium.tar.xz"])

    def test_without_progress_and_on_failure_no_part_is_left(self):
        source = self.folder / "kytyps5.zip"
        source.write_bytes(b"archive")
        net.download(source.as_uri(), self.folder / "download")
        self.assertEqual((self.folder / "download").read_bytes(), b"archive")
        with self.assertRaises(urllib.error.URLError):
            net.download((self.folder / "missing").as_uri(), self.folder / "other", lambda received, total: None)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["download", "kytyps5.zip"])

    def test_an_answer_that_breaks_off_is_an_error_and_leaves_no_file(self):
        whole = b"HTTP/1.0 200 OK\r\nContent-Length: 9\r\n\r\n123456789"
        chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n9\r\n1234"
        target = self.folder / "download"

        def serve():
            for answer in (whole, whole[:-5], chunked, b"garbage\r\n\r\n"):
                connection, _ = server.accept()
                with connection:
                    connection.recv(4096)
                    connection.sendall(answer)

        self.enterContext(mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1"}))
        with socket.create_server(("127.0.0.1", 0)) as server, ThreadPoolExecutor(1) as pool:
            server.settimeout(10)
            url = f"http://127.0.0.1:{server.getsockname()[1]}/file"
            for call in (lambda: net.fetch_bytes(url), lambda: net.fetch_bytes(url, most=50), lambda: net.download(url, target)):
                served = pool.submit(serve)
                call()
                for reason in ("closed (after 4 of 9 bytes|before the end)", "closed before the end", "cannot be read: BadStatusLine"):
                    with self.assertRaisesRegex(OSError, reason):
                        call()
                served.result(10)
            served = pool.submit(serve)
            self.assertEqual([net.fetch_bytes(url, most=3) for _ in range(3)], [b"123"] * 3)
            self.assertRaises(OSError, net.final_url, url)
            served.result(10)
        self.assertEqual([(path, path.read_bytes()) for path in self.folder.iterdir()], [(target, b"123456789")])

    def test_size_is_zero_when_the_server_does_not_give_one(self):
        self.assertEqual(net._size(Response({"Content-Length": "120"})), 120)
        for headers in ({}, {"Content-Length": "lots"}, {"Content-Length": "-4"}):
            self.assertEqual(net._size(Response(headers)), 0)
        self.assertEqual(net._size(object()), 0)
