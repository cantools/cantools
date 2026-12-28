import unittest

from cantools.logreader import Parser


class TestRemotePadding(unittest.TestCase):
    def test_padded_remote_records(self):
        for prefix in ('1) 1841 0001 8 ', '1) 6357.2 Rx 0401 8 ',
                       '1) 6357.213 1 Rx 0401 8 ', '1) 6357.213 1 Rx 0401 - 8 '):
            with self.subTest(prefix=prefix):
                parser = Parser()
                for suffix in (' ', '  ', '\t', ''):
                    frame = parser.parse(prefix + 'RTR' + suffix)
                    self.assertIsNotNone(frame)
                    self.assertTrue(frame.is_remote_frame)
                    self.assertEqual(frame.data, b'')
                self.assertIsNone(parser.parse(prefix + 'RTR junk'))
