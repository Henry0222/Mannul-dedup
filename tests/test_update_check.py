import unittest
from unittest.mock import patch
from wos_filter.update_check import newest, check

class UpdateTests(unittest.TestCase):
    def test_only_stable_1x(self):
        items = [{"tag_name": t} for t in ("v1.26.10","1.26.8","2.0.0","1.26.15-rc","1.26.12/other")]
        items += [{"tag_name":"1.27.0","draft":True},{"tag_name":"1.28.0","prerelease":True}]
        self.assertEqual(newest(items,"1.26.9"),("1.26.10","https://github.com/Henry0222/Mannul-dedup/releases/tag/v1.26.10"))
        self.assertIsNone(newest(items,"1.26.10"))

    @patch("wos_filter.update_check.urlopen")
    def test_response(self, request):
        request.return_value.__enter__.return_value.read.return_value = b'[{"tag_name":"1.27.1"}]'
        self.assertEqual(check("1.26.11")[0], "1.27.1")
        self.assertEqual(request.call_args.kwargs["timeout"], 8)
