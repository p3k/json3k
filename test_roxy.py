import gzip
import unittest
import zlib
from unittest.mock import patch

import roxy


class Response:

    def __init__(self, content, encoding):
        self.content = content
        self.status = 200
        self.headers = {
            'Content-Encoding': encoding,
            'Content-Type': 'application/json',
        }

    def geturl(self):
        return 'https://example.com/data'

    def read(self, limit):
        return self.content


class ContentEncodingTest(unittest.TestCase):

    def get_content(self, content, encoding):
        with patch.object(roxy.opener, 'open', return_value=Response(content, encoding)):
            result = roxy.get_url('https://example.com/data', {})

        self.assertEqual(result['status'], 200)
        return result['content']

    def test_deflate_response_is_decompressed(self):
        content = b'{"status":"ok"}'
        self.assertEqual(self.get_content(zlib.compress(content), 'deflate'), content.decode())

    def test_gzip_response_is_still_decompressed(self):
        content = b'{"status":"ok"}'
        self.assertEqual(self.get_content(gzip.compress(content), 'gzip'), content.decode())


if __name__ == '__main__':
    unittest.main()
