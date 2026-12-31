import datetime
import io
import unittest

import pytest
from freezegun import freeze_time

import cantools


def utc_plus(offset: int) -> datetime.timezone:
    return datetime.timezone(datetime.timedelta(hours=offset))


def test_non_data_records_do_not_select_format() -> None:
    parser = cantools.logreader.Parser()
    for line in [';$FILEVERSION=1.0', '2) 1842 0008 4 ERROR 00 19 08 08',
                 '3) 1843 FFFFFFFF 4 00 00 00 04 -- -- -- -- BUSLIGHT',
                 '5) 1346.834 1 Warng FFFFFFFF - 4 00 00 00 04 BUSLIGHT',
                 '(000.000000) can0 20000080#0000000000000000']:
        assert isinstance(parser.parse_line(line), cantools.logreader.IgnoredRecord)
        assert parser.parse(line) is None
    assert parser.parse('can0 123 [1] AB') is not None


def test_lowercase_hex() -> None:
    # Hex digits are case-insensitive; the compact candump layout already
    # accepted lowercase payload bytes, but ids and the other layouts did not.
    rows = [
        'can0 14c [2] 82 9a',
        '(1700000000.000000) can0 14c#829a',
        ' 1) 1841 00a1 2 00 0f',
    ]
    for row in rows:
        frame = cantools.logreader.Parser(tz=datetime.UTC).parse(row)
        assert frame is not None, row
        assert frame.data in (b'\x82\x9a', b'\x00\x0f')


def test_pcan_comments_cannot_select_candump() -> None:
    parser = cantools.logreader.Parser()
    for line in [';$FILEVERSION=2.1', '  ; 123 [1] AB', '1 1000.000 DT 1 0343 Rx - 1 01',
                 '; 123 [1] AB', '2 2000.000 DT 1 0343 Rx - 1 02']:
        result = parser.parse_line(line)
        if line.lstrip().startswith(';'):
            assert isinstance(result, cantools.logreader.IgnoredRecord)
        else:
            assert isinstance(result, cantools.logreader.DataFrame)
            assert result.channel == 'pcan1'


def test_candump_layout_lock() -> None:
    rows = [
        '(1700000000.000000) can0 343 [1] 01',
        '(2023-11-14 22:13:21.000000) can0 343 [1] 02',
        'can0 343 [1] 03',
        '(1700000003.000000) can0 343#04',
        '(1700000004.000000) can0 343 [1] 05',
    ]
    stream = io.StringIO('\n'.join(rows))
    frames = list(cantools.logreader.Parser(stream, tz=datetime.UTC))
    assert [frame.data for frame in frames] == [b'\x01', b'\x05']
    assert [frame.timestamp for frame in frames] == [
        datetime.datetime.fromtimestamp(seconds, datetime.UTC) for seconds in (1700000000, 1700000004)]


@pytest.mark.parametrize('timestamp', ['0000000001.25', '691200.25', '700000000.25'])
def test_candump_numeric_time_matches_across_layouts(timestamp: str) -> None:
    long = cantools.logreader.Parser(tz=datetime.UTC).parse(f'({timestamp}) can0 123 [1] 01')
    compact = cantools.logreader.Parser(tz=datetime.UTC).parse(f'({timestamp}) can0 123#02')
    assert long is not None and compact is not None
    assert long.timestamp == compact.timestamp
    assert long.timestamp_format == compact.timestamp_format


def test_candump_colors_preserve_raw_input() -> None:
    rows = [
        ' (001.000000) \x1b[31mcan0\x1b[0m 123 [1] 01',
        ' (002.000000) \x1b[1;32mcan1 123 [1] 02\x1b[0m',
        ' \x1b[33m(003.000000) can2 123 [1] 03\x1b[0m',
    ]
    parser = cantools.logreader.Parser(io.StringIO('\n'.join(rows)))
    pattern = parser.detect_pattern(rows[-1])
    assert pattern is not None and pattern.match(rows[-1]) is not None
    parsed = list(parser.iterlines())
    assert [raw for raw, _ in parsed] == rows
    assert [(f.channel, f.data) for _, f in parsed] == [
        ('can0', b'\x01'), ('can1', b'\x02'), ('can2', b'\x03')]


def test_pcan_status_records() -> None:
    parser = cantools.logreader.Parser()
    assert parser.parse('1 1059.900 DT 1 0300 Rx - 1 00') is not None
    for line in ['6 1334.222 ER 1 - Rx - 5 04 00 02 00 00',
                 '7 1334.224 EV 1 User-defined event for bus 1',
                 '9 1334.231 ST 1 - Rx - 4 00 00 00 08',
                 '11 1334.643 EC 1 - Rx - 2 02 02']:
        assert isinstance(parser.parse_line(line), cantools.logreader.IgnoredRecord)
    assert parser.parse_line('12 1335.156 DT 1 0300 Rx - 2 00') is None
    assert parser.parse_line('2) 1842 0008 4 ERROR 00 19 08 08') is None
    assert parser.parse_line('5) 1346.834 1 Warng FFFFFFFF - 4 00 00 00 04 BUSLIGHT') is None


@pytest.mark.parametrize('prefix', ['', '(001.000000) ', '(2025-01-01 12:30:00) '])
def test_candump_suffixes(prefix: str) -> None:
    parser = cantools.logreader.Parser()
    row = f'{prefix}vcan0 123 [2] AA BB'
    for suffix in [' garbage', ' C', " 'unclosed", " '..' extra"]:
        assert parser.parse_line(row + suffix) is None
    for suffix in ['', " '..'", " '..' :: decoded", ' :: decoded']:
        frame = parser.parse(row + suffix)
        assert frame is not None and frame.data == b'\xaa\xbb'
    assert isinstance(parser.parse_line(row + ' ERRORFRAME'), cantools.logreader.IgnoredRecord)


@pytest.mark.parametrize('row', [
    '1) {time} 0343 1 AA',
    '1 {time}.000 DT 1 0343 Rx - 1 AA',
])
def test_pcan_timestamp_overflow(row: str) -> None:
    invalid = row.format(time='9' * 24)
    valid = row.format(time='1000')
    parser = cantools.logreader.Parser()
    for bad in (invalid, row.format(time='9' * 500)):
        assert parser.parse_line(bad) is None
        assert parser.pattern is None
    frames = list(cantools.logreader.Parser(io.StringIO(f'{invalid}\n{valid}\n{invalid}\n{valid}')))
    assert [frame.timestamp for frame in frames] == [datetime.timedelta(seconds=1)] * 2


@freeze_time(tz_offset=0)
class TestLogreaderFormats(unittest.TestCase):
    def test_invalid_candump_timestamps(self):
        for invalid, valid in [
            ('(2025-02-29 12:00:00.000000) can0 123 [1] AA',
             '(2024-02-29 12:00:00.000000) can0 123 [1] AA'),
            ('(1.2.3) can0 123#AA', '(001.200000) can0 123#AA'),
            ('(999999999999999999999.0) can0 123#AA', '(001.200000) can0 123#AA'),
        ]:
            with self.subTest(invalid=invalid):
                text = f'{invalid}\n{valid}\n{invalid}\n{valid}'
                rows = list(cantools.logreader.Parser(io.StringIO(text)).iterlines(keep_unknowns=True))
                self.assertEqual(len(rows), 4)
                self.assertEqual(rows[0], (invalid, None))
                self.assertEqual(rows[2], (invalid, None))
                self.assertEqual(rows[1][1].data, b'\xaa')
                self.assertEqual(rows[3][1].data, b'\xaa')
                self.assertEqual(len(list(cantools.logreader.Parser(io.StringIO(text)))), 2)

    def test_empty_line(self):
        parser = cantools.logreader.Parser()
        outp = parser.parse("")
        self.assertIsNone(outp)

    def test_candump_error_frame(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse(
            "  vcan0  20000004   [8]  00 00 00 00 00 00 00 00   ERRORFRAME")
        self.assertIsNone(outp)

    def test_candump_error_frame_timestamped(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse(
            " (000.000000)  vcan0  20000004   [8]  00 00 00 00 00 00 00 00   ERRORFRAME")
        self.assertIsNone(outp)

    def test_candump_error_frame_absolute(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse(
            " (2020-12-19 12:04:45.485261)  vcan0  20000004   [8]  "
            "00 00 00 00 00 00 00 00   ERRORFRAME")
        self.assertIsNone(outp)

    def test_candump_log_error_frame(self):
        # `candump -l` writes no ERRORFRAME marker, an error frame is
        # an eight digit id with CAN_ERR_FLAG (0x20000000) set
        parser = cantools.logreader.Parser()

        outp = parser.parse(
            "(1594172461.968006) vcan0 20000004#0000000000000000")
        self.assertIsNone(outp)

        outp = parser.parse(
            "(1594172461.968006) vcan0 20000080#0000000000000000 R")
        self.assertIsNone(outp)

        # the highest extended id is still a data frame
        outp = parser.parse("(1594172461.968006) vcan0 1FFFFFFF#F0 R")
        self.assertEqual(outp.frame_id, 0x1fffffff)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'\xF0')

    def test_candump(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("vcan0  0C8   [8]  F0 00 00 00 00 00 00 00")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0xc8)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xF0\x00\x00\x00\x00\x00\x00\x00')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.MISSING)

        outp = parser.parse("  vcan1  064   [10]  F0 01 FF FF FF FF FF FF FF FF")
        self.assertEqual(outp.channel, 'vcan1')
        self.assertEqual(outp.frame_id, 0x64)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xF0\x01\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.MISSING)

        outp = parser.parse("  vcan0  ERROR")
        self.assertIsNone(outp)

        outp = parser.parse("  vcan0  1F4   [4]  01 02 03 04")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x1f4)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x01\x02\x03\x04')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.MISSING)

        outp = parser.parse("  vcan0  1F3   [3]  01 02 03")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x1f3)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x01\x02\x03')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.MISSING)

        outp = parser.parse("  vcan0  00000123   [8]  12 34 56 78 90 AB CD EF")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'\x12\x34\x56\x78\x90\xab\xcd\xef')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.MISSING)

        outp = parser.parse("  vcan0  00000123   [0]  remote request")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.MISSING)

        outp = parser.parse("  vcan-0  123   [8]  00 01 02 03 04 05 06 07")
        self.assertEqual(outp.channel, 'vcan-0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.data, bytes(range(8)))

        outp = parser.parse("  vcan.0  123   [8]  00 01 02 03 04 05 06 07")
        self.assertEqual(outp.channel, 'vcan.0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.data, bytes(range(8)))

    def test_timestamped_candump(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("(000.000000)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0xc8)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xF0\x00\x00\x00\x00\x00\x00\x00')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 0.0)

        outp = parser.parse("(002.047817)  vcan0  064   [8]  F0 01 FF FF FF FF FF FF")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x64)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xF0\x01\xFF\xFF\xFF\xFF\xFF\xFF')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 2)
        self.assertEqual(outp.timestamp.microseconds, 47817)

        outp = parser.parse("(012.831664)  vcan0  1F4   [4]  01 02 03 04")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x1f4)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x01\x02\x03\x04')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 12)
        self.assertEqual(outp.timestamp.microseconds, 831664)

        outp = parser.parse("(015.679614)  vcan0  1F3   [3]  01 02 03")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x1f3)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x01\x02\x03')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp.seconds, 15)
        self.assertEqual(outp.timestamp.microseconds, 679614)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)

        outp = parser.parse("(1613749650.388103)  can1       0AD  [08]  A6 55 3B CF 3F 1A F5 2A")
        self.assertEqual(outp.channel, 'can1')
        self.assertEqual(outp.frame_id, 0xad)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xA6\x55\x3B\xCF\x3F\x1A\xF5\x2A')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(outp.timestamp.year, 2021)
        self.assertEqual(outp.timestamp.month, 2)
        self.assertEqual(outp.timestamp.day, 19)
        self.assertEqual(outp.timestamp.hour, 15)
        self.assertEqual(outp.timestamp.minute, 47)
        self.assertEqual(outp.timestamp.second, 30)
        self.assertEqual(outp.timestamp.microsecond, 388103)
        #self.assertEqual(outp.timestamp.tzinfo, utc_plus(0))  # bug in freezegun: tzlocal() != datetime.timezone.utc

        outp = cantools.logreader.Parser(tz=None).parse("(1613749650.388103)  can1       0AD  [08]  A6 55 3B CF 3F 1A F5 2A")
        self.assertEqual(outp.channel, 'can1')
        self.assertEqual(outp.frame_id, 0xad)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xA6\x55\x3B\xCF\x3F\x1A\xF5\x2A')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(outp.timestamp.year, 2021)
        self.assertEqual(outp.timestamp.month, 2)
        self.assertEqual(outp.timestamp.day, 19)
        self.assertEqual(outp.timestamp.hour, 15)
        self.assertEqual(outp.timestamp.minute, 47)
        self.assertEqual(outp.timestamp.second, 30)
        self.assertEqual(outp.timestamp.microsecond, 388103)
        self.assertEqual(outp.timestamp.tzinfo, None)

        outp = parser.parse(" (000.000000)  vcan0  00000123   [8]  12 34 56 78 90 AB CD EF")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'\x12\x34\x56\x78\x90\xab\xcd\xef')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp.seconds, 0)
        self.assertEqual(outp.timestamp.microseconds, 0)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)

        outp = parser.parse(" (015.052211)  vcan0  00000123   [0]  remote request")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp.seconds, 15)
        self.assertEqual(outp.timestamp.microseconds, 52211)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)

    def test_candump_extra_message_info(self):
        # candump -x prints the direction, BRS and ESI before the frame id
        for timestamp, timestamp_format in [
            ('', cantools.logreader.TimestampFormat.MISSING),
            ('(000.000000)  ', cantools.logreader.TimestampFormat.RELATIVE),
            ('(1613656104.501098)  ', cantools.logreader.TimestampFormat.ABSOLUTE),
            ('(2020-12-19 12:04:45.485261)  ', cantools.logreader.TimestampFormat.ABSOLUTE),
        ]:
            for info in ['RX - -', 'TX - -', 'RX B -', 'TX - E', 'RX B E']:
                with self.subTest(timestamp=timestamp, info=info):
                    outp = cantools.logreader.Parser().parse(f' {timestamp}vcan0  {info}  1F0   [2]  1B C1')
                    self.assertEqual(outp.channel, 'vcan0')
                    self.assertEqual(outp.frame_id, 0x1F0)
                    self.assertFalse(outp.is_extended_frame)
                    self.assertEqual(outp.data, b'\x1B\xC1')
                    self.assertEqual(outp.timestamp_format, timestamp_format)

        parser = cantools.logreader.Parser()
        outp = parser.parse(" vcan0  RX - -  0000ABCD   [4]  remote request")
        self.assertEqual(outp.frame_id, 0xABCD)
        self.assertTrue(outp.is_extended_frame)
        self.assertTrue(outp.is_remote_frame)
        self.assertIsNone(parser.parse(" vcan0  RX - -  20000004   [8]  00 00 00 00 00 00 00 00   ERRORFRAME"))

    def test_candump_log(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("(1579857014.345944) can2 486#82967A6B006B07F8")
        self.assertEqual(outp.channel, 'can2')
        self.assertEqual(outp.frame_id, 0x486)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x82\x96\x7A\x6B\x00\x6B\x07\xF8')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(outp.timestamp.year, 2020)
        self.assertEqual(outp.timestamp.month, 1)
        self.assertEqual(outp.timestamp.day, 24)
        self.assertEqual(outp.timestamp.hour, 9)
        self.assertEqual(outp.timestamp.minute, 10)
        self.assertEqual(outp.timestamp.second, 14)
        self.assertEqual(outp.timestamp.microsecond, 345944)
        #self.assertEqual(outp.timestamp.tzinfo, utc_plus(0))  # bug in freezegun: tzlocal() != datetime.timezone.utc

        outp = parser.parse(
            "(1613656104.501098) can3 14C##155B53476F7B82EEEB8E97236AC252B8BBB5B80A6A7734B2F675C6D2CEEC869D3")
        self.assertEqual(outp.channel, 'can3')
        self.assertEqual(outp.frame_id, 0x14c)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(
            outp.data, b'\x55\xB5\x34\x76\xF7\xB8\x2E\xEE\xB8\xE9\x72\x36\xAC\x25\x2B\x8B\xBB\x5B\x80\xA6\xA7\x73\x4B\x2F\x67\x5C\x6D\x2C\xEE\xC8\x69\xD3')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(outp.timestamp.year, 2021)
        self.assertEqual(outp.timestamp.month, 2)
        self.assertEqual(outp.timestamp.day, 18)
        self.assertEqual(outp.timestamp.hour, 13)
        self.assertEqual(outp.timestamp.minute, 48)
        self.assertEqual(outp.timestamp.second, 24)
        self.assertEqual(outp.timestamp.microsecond, 501098)
        #self.assertEqual(outp.timestamp.tzinfo, utc_plus(0))  # bug in freezegun: tzlocal() != datetime.timezone.utc

        outp = parser.parse("(1780715436.846782) vcan-0 123#0001020304050607")
        self.assertEqual(outp.channel, 'vcan-0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.data, bytes(range(8)))
        self.assertEqual(outp.timestamp.year, 2026)
        self.assertEqual(outp.timestamp.month, 6)
        self.assertEqual(outp.timestamp.day, 6)
        self.assertEqual(outp.timestamp.hour, 3)
        self.assertEqual(outp.timestamp.minute, 10)
        self.assertEqual(outp.timestamp.second, 36)
        self.assertEqual(outp.timestamp.microsecond, 846782)

        outp = parser.parse("(1780715439.417805) vcan.0 123#0001020304050607")
        self.assertEqual(outp.channel, 'vcan.0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.data, bytes(range(8)))
        self.assertEqual(outp.timestamp.year, 2026)
        self.assertEqual(outp.timestamp.month, 6)
        self.assertEqual(outp.timestamp.day, 6)
        self.assertEqual(outp.timestamp.hour, 3)
        self.assertEqual(outp.timestamp.minute, 10)
        self.assertEqual(outp.timestamp.second, 39)
        self.assertEqual(outp.timestamp.microsecond, 417805)

        with freeze_time(tz_offset=2):
            outp = parser.parse("(1752918539.271062) vcan0 00000123#1234567890ABCDEF")
            self.assertEqual(outp.channel, 'vcan0')
            self.assertEqual(outp.frame_id, 0x123)
            self.assertEqual(outp.is_extended_frame, True)
            self.assertEqual(outp.data, b'\x12\x34\x56\x78\x90\xab\xcd\xef')
            self.assertEqual(outp.is_remote_frame, False)
            self.assertEqual(outp.timestamp.year, 2025)
            self.assertEqual(outp.timestamp.month, 7)
            self.assertEqual(outp.timestamp.day, 19)
            self.assertEqual(outp.timestamp.hour, 11)
            self.assertEqual(outp.timestamp.minute, 48)
            self.assertEqual(outp.timestamp.second, 59)
            self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
            #self.assertEqual(outp.timestamp.tzinfo, utc_plus(2))  # bug in freezegun: tzlocal() != datetime.timezone(datetime.timedelta(seconds=7200))

            outp = cantools.logreader.Parser(tz=utc_plus(0)).parse(
                "(1613656104.501098) can3 14C##155B53476F7B82EEEB8E97236AC252B8BBB5B80A6A7734B2F675C6D2CEEC869D3")
            self.assertEqual(outp.channel, 'can3')
            self.assertEqual(outp.frame_id, 0x14c)
            self.assertEqual(outp.is_extended_frame, False)
            self.assertEqual(
                outp.data, b'\x55\xB5\x34\x76\xF7\xB8\x2E\xEE\xB8\xE9\x72\x36\xAC\x25\x2B\x8B\xBB\x5B\x80\xA6\xA7\x73\x4B\x2F\x67\x5C\x6D\x2C\xEE\xC8\x69\xD3')
            self.assertEqual(outp.is_remote_frame, False)
            self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
            self.assertEqual(outp.timestamp.year, 2021)
            self.assertEqual(outp.timestamp.month, 2)
            self.assertEqual(outp.timestamp.day, 18)
            self.assertEqual(outp.timestamp.hour, 13)
            self.assertEqual(outp.timestamp.minute, 48)
            self.assertEqual(outp.timestamp.second, 24)
            self.assertEqual(outp.timestamp.microsecond, 501098)
            self.assertEqual(outp.timestamp.tzinfo, utc_plus(0))

            outp = cantools.logreader.Parser(tz=None).parse("(1752923603.673608) vcan0 00000123#R")
            self.assertEqual(outp.channel, 'vcan0')
            self.assertEqual(outp.frame_id, 0x123)
            self.assertEqual(outp.is_extended_frame, True)
            self.assertEqual(outp.data, b'')
            self.assertEqual(outp.is_remote_frame, True)
            self.assertEqual(outp.timestamp.year, 2025)
            self.assertEqual(outp.timestamp.month, 7)
            self.assertEqual(outp.timestamp.day, 19)
            self.assertEqual(outp.timestamp.hour, 13)
            self.assertEqual(outp.timestamp.minute, 13)
            self.assertEqual(outp.timestamp.second, 23)
            self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
            self.assertEqual(outp.timestamp.tzinfo, None)

        outp = cantools.logreader.Parser(tz=utc_plus(2)).parse("(1752918539.271062) vcan0 00000123#1234567890ABCDEF")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'\x12\x34\x56\x78\x90\xab\xcd\xef')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp.year, 2025)
        self.assertEqual(outp.timestamp.month, 7)
        self.assertEqual(outp.timestamp.day, 19)
        self.assertEqual(outp.timestamp.hour, 11)
        self.assertEqual(outp.timestamp.minute, 48)
        self.assertEqual(outp.timestamp.second, 59)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(outp.timestamp.tzinfo, utc_plus(2))

        outp = cantools.logreader.Parser(tz=utc_plus(2)).parse("(1752923603.673608) vcan0 00000123#R")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp.year, 2025)
        self.assertEqual(outp.timestamp.month, 7)
        self.assertEqual(outp.timestamp.day, 19)
        self.assertEqual(outp.timestamp.hour, 13)
        self.assertEqual(outp.timestamp.minute, 13)
        self.assertEqual(outp.timestamp.second, 23)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(outp.timestamp.tzinfo, utc_plus(2))

        outp = cantools.logreader.Parser(tz=utc_plus(2)).parse("(1752923603.673608) vcan0 00000123#R8")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(outp.timestamp.tzinfo, utc_plus(2))

    def test_candump_compact_log_raw_dlc_suffix(self):
        # candump -L appends "_<hex>" to a Classical CAN frame whose raw
        # DLC is 9 to 15; the frame still carries eight data bytes, and
        # a remote frame may carry the suffix after its length digit.
        parser = cantools.logreader.Parser(tz=datetime.UTC)

        outp = parser.parse('(1752923603.673608) vcan0 123#1122334455667788_C')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.data, bytes.fromhex('1122334455667788'))
        self.assertEqual(outp.is_remote_frame, False)

        outp = parser.parse('(1752923603.673608) vcan0 123#1122334455667788_C R')
        self.assertEqual(outp.data, bytes.fromhex('1122334455667788'))
        self.assertEqual(outp.is_remote_frame, False)

        outp = parser.parse('(1752923603.673608) vcan0 123#R8_F')
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)

        # can-utils only emits the suffix for a raw DLC of 9 to 15, on an
        # eight-byte Classical CAN payload or an R8 remote request; every
        # other combination is rejected.
        for line in [
            '(1752923603.673608) vcan0 123#1122334455667788_8',
            '(1752923603.673608) vcan0 123#1122334455667788_0',
            '(1752923603.673608) vcan0 123#R_F',
            '(1752923603.673608) vcan0 123#R7_F',
            '(1752923603.673608) vcan0 123#1122_C',
            '(1752923603.673608) vcan0 123##11122334455667788_C',
        ]:
            self.assertIsNone(parser.parse(line), line)

    def test_candump_raw_dlc_brace_format(self):
        # candump -8 prints the raw DLC in braces instead of the payload
        # length in brackets, in the plain, timestamped and absolute-time
        # layouts. {0} to {8} is the byte count; {9} to {F} is a Classical
        # CAN frame that still carries eight data bytes.
        for prefix in ['', '(000.000000)  ',
                       '(2020-12-19 12:04:45.485261)  ']:
            parser = cantools.logreader.Parser()
            outp = parser.parse(
                f'{prefix}vcan0  321   {{B}}  11 22 33 44 55 66 77 88')
            self.assertEqual(outp.frame_id, 0x321)
            self.assertEqual(outp.data, bytes.fromhex('1122334455667788'))
            self.assertEqual(outp.is_remote_frame, False)

            outp = parser.parse(f'{prefix}vcan0  321   {{3}}  11 22 33')
            self.assertEqual(outp.data, bytes.fromhex('112233'))

            outp = parser.parse(f'{prefix}vcan0  321   {{0}}')
            self.assertEqual(outp.data, b'')

            outp = parser.parse(f'{prefix}vcan0  321   {{F}}  remote request')
            self.assertEqual(outp.data, b'')
            self.assertEqual(outp.is_remote_frame, True)

            # The -x extra message info combines with the brace form.
            outp = parser.parse(
                f'{prefix}vcan0  RX - -  321   {{B}}  11 22 33 44 55 66 77 88')
            self.assertEqual(outp.data, bytes.fromhex('1122334455667788'))

            # A payload that does not match the raw DLC is skipped, like a
            # bracketed length mismatch.
            for line in [f'{prefix}vcan0  321   {{B}}  11 22',
                         f'{prefix}vcan0  321   {{3}}  11 22 33 44',
                         f'{prefix}vcan0  321   {{9}}  11 22 33 44 55 66 77']:
                self.assertIsNone(
                    cantools.logreader.Parser().parse(line), line)

    def test_candump_compact_log_zero_based_timestamp(self):
        parser = cantools.logreader.Parser(tz=datetime.UTC)
        first = parser.parse('(000.000000) vcan0 123#01')
        later = parser.parse('(1234.567890) vcan0 123#02')
        self.assertEqual(first.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(first.timestamp, datetime.timedelta())
        self.assertEqual(later.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(later.timestamp, datetime.timedelta(seconds=1234, microseconds=567890))

    def test_candump_compact_log_zero_padded_epoch_timestamp(self):
        parser = cantools.logreader.Parser(tz=datetime.UTC)
        frame = parser.parse('(0000000001.000000) vcan0 123#01')
        self.assertEqual(frame.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(frame.timestamp, datetime.datetime(1970, 1, 1, 0, 0, 1,
                                                            tzinfo=datetime.UTC))

    def test_candump_timestamped_padded_epoch(self):
        parser = cantools.logreader.Parser(tz=datetime.UTC)
        frame = parser.parse('(0000000001.125000)  vcan0  123   [1]  01')
        self.assertEqual(frame.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(frame.timestamp, datetime.datetime(1970, 1, 1, 0, 0, 1, 125000,
                                                            tzinfo=datetime.UTC))

        relative = parser.parse('(001.125000)  vcan0  123   [1]  01')
        self.assertEqual(relative.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(relative.timestamp, datetime.timedelta(seconds=1.125))

    def test_candump_log_absolute_timestamp_with_nanoseconds(self):
        parser = cantools.logreader.Parser()
        frame = parser.parse('(2020-12-19 12:04:45.485261999)  vcan0  0C8  [1]  F0')
        self.assertEqual(frame.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(frame.timestamp, datetime.datetime(2020, 12, 19, 12, 4, 45, 485261))  # noqa: DTZ001
        self.assertEqual(frame.data, b'\xf0')

    def test_candump_log_absolute_timestamp(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("(2020-12-19 12:04:45.485261)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0xc8)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xF0\x00\x00\x00\x00\x00\x00\x00')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(outp.timestamp.year, 2020)
        self.assertEqual(outp.timestamp.month, 12)
        self.assertEqual(outp.timestamp.day, 19)
        self.assertEqual(outp.timestamp.hour, 12)
        self.assertEqual(outp.timestamp.minute, 4)
        self.assertEqual(outp.timestamp.second, 45)
        self.assertEqual(outp.timestamp.microsecond, 485261)
        self.assertEqual(outp.timestamp.tzinfo, None)

        outp = parser.parse(" (2025-07-19 11:48:59.271062)  vcan0  00000123   [8]  12 34 56 78 90 AB CD EF")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'\x12\x34\x56\x78\x90\xab\xcd\xef')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp.year, 2025)
        self.assertEqual(outp.timestamp.month, 7)
        self.assertEqual(outp.timestamp.day, 19)
        self.assertEqual(outp.timestamp.hour, 11)
        self.assertEqual(outp.timestamp.minute, 48)
        self.assertEqual(outp.timestamp.second, 59)
        self.assertEqual(outp.timestamp.tzinfo, None)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)

        outp = parser.parse(" (2025-07-19 13:13:23.673608)  vcan0  00000123   [0]  remote request")
        self.assertEqual(outp.channel, 'vcan0')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp.year, 2025)
        self.assertEqual(outp.timestamp.month, 7)
        self.assertEqual(outp.timestamp.day, 19)
        self.assertEqual(outp.timestamp.hour, 13)
        self.assertEqual(outp.timestamp.minute, 13)
        self.assertEqual(outp.timestamp.second, 23)
        self.assertEqual(outp.timestamp.tzinfo, None)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)

    def test_candump_log_ascii(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse(" can1  123   [8]  31 30 30 2E 35 20 46 4D   '100.5 FM'")
        self.assertEqual(outp.channel, 'can1')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x31\x30\x30\x2E\x35\x20\x46\x4D')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp, None)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.MISSING)

    def test_candump_log_ascii_timestamped(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("  (1621271100.919019)  can1  123   [8]  31 30 30 2E 35 20 46 4D   '100.5 FM'")
        self.assertEqual(outp.channel, 'can1')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x31\x30\x30\x2E\x35\x20\x46\x4D')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)

    def test_candump_log_ascii_absolute(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("(2020-12-19 12:04:45.485261)  can1  123   [8]  31 30 30 2E 35 20 46 4D   '100.5 FM'")
        self.assertEqual(outp.channel, 'can1')
        self.assertEqual(outp.frame_id, 0x123)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x31\x30\x30\x2E\x35\x20\x46\x4D')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.ABSOLUTE)
        self.assertEqual(outp.timestamp.year, 2020)
        self.assertEqual(outp.timestamp.month, 12)
        self.assertEqual(outp.timestamp.day, 19)
        self.assertEqual(outp.timestamp.hour, 12)
        self.assertEqual(outp.timestamp.minute, 4)
        self.assertEqual(outp.timestamp.second, 45)
        self.assertEqual(outp.timestamp.microsecond, 485261)
        self.assertEqual(outp.timestamp.tzinfo, None)

    def test_pcan_traceV10(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("1) 1841 0001 8 F0 00 00 00 00 00 00 00")
        self.assertEqual(outp.channel, 'pcanx')
        self.assertEqual(outp.frame_id, 0x0001)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xF0\x00\x00\x00\x00\x00\x00\x00')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 841000)

        outp = parser.parse("     4)      1844      0100  3  RTR")
        self.assertEqual(outp.channel, 'pcanx')
        self.assertEqual(outp.frame_id, 0x0100)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 844000)

        outp = parser.parse("     5)      1845      0200  0")
        self.assertEqual(outp.frame_id, 0x0200)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, False)

    def test_pcan_traceV11(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("1)      6357.2 Rx        0401  8    F0 00 00 00 00 00 00 00")
        self.assertEqual(outp.channel, 'pcanx')
        self.assertEqual(outp.frame_id, 0x0401)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xF0\x00\x00\x00\x00\x00\x00\x00')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 6)
        self.assertEqual(outp.timestamp.microseconds, 357200)

        outp = parser.parse("     7)      1352.7  Rx         0100  3  RTR")
        self.assertEqual(outp.channel, 'pcanx')
        self.assertEqual(outp.frame_id, 0x0100)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 352700)

        outp = parser.parse("     8)      1352.9  Rx         0200  0")
        self.assertEqual(outp.frame_id, 0x0200)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, False)

    def test_pcan_traceV12(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("1)      6357.213 1  Rx        0401  8    F0 00 00 00 00 00 00 00")
        self.assertEqual(outp.channel, 'pcan1')
        self.assertEqual(outp.frame_id, 0x0401)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xF0\x00\x00\x00\x00\x00\x00\x00')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 6)
        self.assertEqual(outp.timestamp.microseconds, 357213)

        outp = parser.parse("     7)      1352.743  1  Rx         0100  3  RTR")
        self.assertEqual(outp.channel, 'pcan1')
        self.assertEqual(outp.frame_id, 0x0100)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 352743)

        outp = parser.parse("     8)      1352.912  1  Rx         0200  0")
        self.assertEqual(outp.channel, 'pcan1')
        self.assertEqual(outp.frame_id, 0x0200)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, False)

    def test_pcan_traceV13(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse("1)      6357.213 1  Rx        0401 -  8    F0 00 00 00 00 00 00 00")
        self.assertEqual(outp.channel, 'pcan1')
        self.assertEqual(outp.frame_id, 0x0401)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\xF0\x00\x00\x00\x00\x00\x00\x00')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 6)
        self.assertEqual(outp.timestamp.microseconds, 357213)

        outp = parser.parse("     7)      1352.743 1  Rx        0100 -  3    RTR")
        self.assertEqual(outp.channel, 'pcan1')
        self.assertEqual(outp.frame_id, 0x0100)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 352743)

        outp = parser.parse("     8)      1352.912 1  Rx        0200 -  0")
        self.assertEqual(outp.channel, 'pcan1')
        self.assertEqual(outp.frame_id, 0x0200)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, False)

    def test_pcan_traceV20(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse(" 1      1059.900 DT 0300 Rx 7 00 00 00 00 04 00 00")
        self.assertEqual(outp.channel, 'pcanx')
        self.assertEqual(outp.frame_id, 0x0300)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x00\x00\x00\x00\x04\x00\x00')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 59900)

        outp = parser.parse("   10      1336.543 RR     0100 Rx 3 ")
        self.assertEqual(outp.channel, 'pcanx')
        self.assertEqual(outp.frame_id, 0x0100)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 336543)

        outp = parser.parse("   11      1337.012 DT     0200 Rx 0")
        self.assertEqual(outp.frame_id, 0x0200)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, False)

    def test_pcan_traceV21(self):
        parser = cantools.logreader.Parser()

        outp = parser.parse(" 1      1059.900 DT 1 0300 Rx - 7 00 00 00 00 04 00 00")
        self.assertEqual(outp.channel, 'pcan1')
        self.assertEqual(outp.frame_id, 0x0300)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'\x00\x00\x00\x00\x04\x00\x00')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 59900)

        outp = parser.parse("12 1335.156 DT 1 18EFC034 Tx - 8 01 02 03 04 05 06 07 08")
        self.assertEqual(outp.channel, 'pcan1')
        self.assertEqual(outp.frame_id, 0x18EFC034)
        self.assertEqual(outp.is_extended_frame, True)
        self.assertEqual(outp.data, b'\x01\x02\x03\x04\x05\x06\x07\x08')
        self.assertEqual(outp.is_remote_frame, False)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 335156)

        outp = parser.parse("     13      1336.543 RR 1      0100 Rx -  3 ")
        self.assertEqual(outp.channel, 'pcan1')
        self.assertEqual(outp.frame_id, 0x0100)
        self.assertEqual(outp.is_extended_frame, False)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, True)
        self.assertEqual(outp.timestamp_format, cantools.logreader.TimestampFormat.RELATIVE)
        self.assertEqual(outp.timestamp.seconds, 1)
        self.assertEqual(outp.timestamp.microseconds, 336543)

        outp = parser.parse("     14      1337.012 DT 1      0200 Rx -  0")
        self.assertEqual(outp.frame_id, 0x0200)
        self.assertEqual(outp.data, b'')
        self.assertEqual(outp.is_remote_frame, False)

class TestLogreaderStreams(unittest.TestCase):
    def test_candump_error_frame_in_stream(self):
        parser = cantools.logreader.Parser(io.StringIO("""\
  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
  vcan0  20000004   [8]  00 00 00 00 00 00 00 00   ERRORFRAME
  vcan0  064   [2]  F0 01
"""))
        frames = list(parser)
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0].frame_id, 0xc8)
        self.assertEqual(frames[1].frame_id, 0x64)

    def test_candump_log_error_frame_in_stream(self):
        parser = cantools.logreader.Parser(io.StringIO("""\
(1594172461.968006) vcan0 0C8#F000000000000000
(1594172462.126542) vcan0 20000004#0000000000000000
(1594172462.127684) vcan0 064#F001
"""))
        frames = list(parser)
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0].frame_id, 0xc8)
        self.assertEqual(frames[1].frame_id, 0x64)

    def test_candump(self):
        testvec = io.StringIO("""\
  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
  vcan0  064   [10]  F0 01 FF FF FF FF FF FF FF FF
  vcan0  ERROR

  vcan0  1F4   [4]  01 02 03 04
  vcan0  1F3   [3]  01 02 03
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0xc8)
        f2 = next(frame_iter)
        self.assertEqual(f2.frame_id, 0x64)
        f3 = next(frame_iter)
        self.assertEqual(f3.frame_id, 0x1f4)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x1f3)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_candump_absolute_timestamp(self):
        testvec = io.StringIO("""\
 (2020-12-19 12:04:45.485261)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
 (2020-12-19 12:04:48.597222)  vcan0  064   [8]  F0 01 FF FF FF FF FF FF
 (2020-12-19 12:04:56.805087)  vcan0  1F4   [4]  01 02 03 04
 (2020-12-19 12:04:59.085517)  vcan0  1F3   [3]  01 02 03
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0xc8)
        f2 = next(frame_iter)
        self.assertEqual(f2.frame_id, 0x64)
        f3 = next(frame_iter)
        self.assertEqual(f3.frame_id, 0x1f4)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x1f3)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_candump_time_since_start(self):
        testvec = io.StringIO("""\
 (000.000000)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
 (002.047817)  vcan0  064   [8]  F0 01 FF FF FF FF FF FF
 (012.831664)  vcan0  1F4   [4]  01 02 03 04
 (015.679614)  vcan0  1F3   [3]  01 02 03
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0xc8)
        f2 = next(frame_iter)
        self.assertEqual(f2.frame_id, 0x64)
        f3 = next(frame_iter)
        self.assertEqual(f3.frame_id, 0x1f4)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x1f3)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_candump_log_fd_absolute_time(self):
        testvec = io.StringIO("""\
  (1613656104.493702) can2 102##1150B7F0102010010000064A0020000100000000000E41F000000000090D1FF000020A600000000210100000000000000
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0x102)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_candump_log(self):
        testvec = io.StringIO("""\
(1594172461.968006) vcan0 0C8#F000000000000000
(1594172462.126542) vcan0 064#F001FFFFFFFFFFFFFFFF
(1594172462.127684) vcan0 ERROR

(1594172462.356874) vcan0 1F4#01020304
(1594172462.688432) vcan0 1F3#010203
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0xc8)
        f2 = next(frame_iter)
        self.assertEqual(f2.frame_id, 0x64)
        f3 = next(frame_iter)
        self.assertEqual(f3.frame_id, 0x1f4)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x1f3)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_pcan_traceV10(self):
        testvec = io.StringIO("""\
;##########################################################################
; C:\\TraceFile.trc
;
; CAN activities recorded by PCAN Explorer
; Start time: 11.09.2002 16:00:20.682
; PCAN-Net: PCI1
;
; Columns description:
; ~~~~~~~~~~~~~~~~~~~~~
; +-current number in actual sample
; | +time offset of message (ms)
; | | +ID of message (hex)
; | | | +data length code
; | | | | +data bytes (hex) ...
; | | | | |
;----+- ---+--- ----+--- + -+ -- -- ...
1) 1841 0001 8 00 00 00 00 00 00 00 00
2) 1842 0008 4 ERROR 00 19 08 08
3) 1843 FFFFFFFF 4 00 00 00 04 -- -- -- -- BUSLIGHT
4) 1844 0100 3 RTR
5) 1845 0300 8 00 00 00 00 00 00 00 00
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0x001)
        #f2 = next(frame_iter)  # This is an error, not a valid CAN frame, and is therefore ignored
        #self.assertEqual(f2.frame_id, 0x0008)
        #f3 = next(frame_iter)  # This is a warning, not a valid CAN frame, and is therefore ignored
        #self.assertEqual(f3.frame_id, 0xFFFFFFFF)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x100)
        f5 = next(frame_iter)
        self.assertEqual(f5.frame_id, 0x300)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_pcan_traceV11(self):
        testvec = io.StringIO("""\
;$FILEVERSION=1.1
;$STARTTIME=37704.5364870833
;
; C:\\TraceFile.trc
;
; Start time: 24.03.2003 12:52:32.484
; PCAN-Net: TestNet
;
; Columns description:
; ~~~~~~~~~~~~~~~~~~~~~
; +-Message Number
; | +Time Offset (ms)
; | | +Type
; | | | +ID (hex)
; | | | | +Data Length Code
; | | | | | +Data Bytes (hex) ...
; | | | | | |
;---+-- ----+---- --+-- ----+--- + -+ -- -- -- -- -- -- --
1) 1059.9 Rx 0300 7 00 00 00 00 04 00 00
2) 1283.2 Rx 0300 7 00 00 00 00 04 00 00
3) 1298.9 Tx 0400 2 00 00
4) 1323.0 Rx 0300 7 00 00 00 00 06 00 00
5) 1346.8 Warng FFFFFFFF 4 00 00 00 04 BUSLIGHT
6) 1349.2 Error 0008 4 00 19 08 08
7) 1352.7 Rx 0100 3 RTR
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0x300)
        f2 = next(frame_iter)
        self.assertEqual(f2.frame_id, 0x300)
        f3 = next(frame_iter)
        self.assertEqual(f3.frame_id, 0x400)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x300)
        #f5 = next(frame_iter)  # This is a warning, not a valid CAN frame, and is therefore ignored
        #self.assertEqual(f5.frame_id, 0xFFFFFFFF)
        #f6 = next(frame_iter)  # This is an error, not a valid CAN frame, and is therefore ignored
        #self.assertEqual(f6.frame_id, 0x0008)
        f7 = next(frame_iter)
        self.assertEqual(f7.frame_id, 0x100)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_pcan_traceV12(self):
        testvec = io.StringIO("""\
;$FILEVERSION=1.2
;$STARTTIME=39878.6772258947;
; C:\\TraceFile.trc
;
; Start time: 06.03.2009 16:15:12.317.3
; Connection: TestNet
;
; Columns description:
; ~~~~~~~~~~~~~~~~~~~~~
; +-Message Number
; | +Time Offset (ms)
; | | +Bus
; | | | +Type
; | | | | +ID (hex)
; | | | | | +Data Length Code
; | | | | | | +Data Bytes (hex) ...
; | | | | | | |
;---+-- ----+------ + --+-- ----+--- + -+ -- -- -- -- -- -- --
1) 1059.900 1 Rx 0300 7 00 00 00 00 04 00 00
2) 1283.231 1 Rx 0300 7 00 00 00 00 04 00 00
3) 1298.945 1 Tx 0400 2 00 00
4) 1323.201 1 Rx 0300 7 00 00 00 00 06 00 00
5) 1346.834 1 Warng FFFFFFFF 4 00 00 00 04 BUSLIGHT
6) 1349.222 1 Error 0008 4 00 19 08 08
7) 1352.743 1 Rx 0100 3 RTR
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0x300)
        f2 = next(frame_iter)
        self.assertEqual(f2.frame_id, 0x300)
        f3 = next(frame_iter)
        self.assertEqual(f3.frame_id, 0x400)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x300)
        # FFFFFFFF is a warning, not a valid CAN frame, and is therefore ignored.
        # 0008 is an error, not a valid CAN frame, and is therefore be ignored.
        f6 = next(frame_iter)
        self.assertEqual(f6.frame_id, 0x100)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_pcan_traceV13(self):
        testvec = io.StringIO("""\
;$FILEVERSION=1.3
;$STARTTIME=44656.4982577909614
;
;   Start time: 05/04/2022 11:57:29.473.1
;   Generated by PCAN-Explorer v6.5.2.2576
;-------------------------------------------------------------------------------
;   Bus  Connection   Net Connection             Protocol  Bit rate
;   1    Connection1  PCANLight_USB_16@pcan_usb  CAN       250 kbit/s
;-------------------------------------------------------------------------------
;   Message   Time    Bus  Type   ID    Reserved
;   Number    Offset  |    |      [hex] |   Data Length Code
;   |         [ms]    |    |      |     |   |    Data [hex] ...
;   |         |       |    |      |     |   |    |
;---+-- ------+------ +- --+-- ---+---- +- -+-- -+ -- -- -- -- -- -- --
     1)      6357.213 1  Rx        0401 -  8    00 00 00 00 00 00 00 00
     2)      6357.682 1  Rx        04A1 -  8    00 00 00 00 00 00 00 00
     3)      1346.834 1  Warng FFFFFFFF -  4    00 00 00 04 BUSLIGHT
     4)      6377.180 1  Rx        0400 -  8    00 00 00 00 00 00 00 00
     5)      6377.692 1  Rx        04A0 -  8    00 00 00 00 00 00 00 00
     6)      1349.222 1  Error     0008 -  4    00 19 08 08
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0x401)
        f2 = next(frame_iter)
        self.assertEqual(f2.frame_id, 0x4A1)
        # FFFFFFFF is a warning, not a valid CAN frame, and is therefore ignored.
        f3 = next(frame_iter)
        self.assertEqual(f3.frame_id, 0x400)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x4A0)
        # 008 is an error, not a valid CAN frame, and is therefore ignored.
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_pcan_traceV20(self):
        testvec = io.StringIO("""\
;$FILEVERSION=2.0
;$STARTTIME=42209.4075997106
;$COLUMNS=N,O,T,I,d,l,D
;
; C:\\TraceFile.trc
; Start time: 24.07.2015 09:46:56.615.0
; Generated by PCAN-View v4.0.29.426
;-------------------------------------------------------------------------------
; Connection Bit rate
; PCANLight_USB_16@pcan_usb Nominal 1 MBit/s, Data 2 Mbit/s
;-------------------------------------------------------------------------------
; Message Time Type ID Rx/Tx
; Number Offset | [hex] | Data Length
; | [ms] | | | | Data [hex] ...
; | | | | | | |
;---+-- ------+------ +- --+----- +- +- +- -- -- -- -- -- -- --
1 1059.900 DT 0300 Rx 7 00 00 00 00 04 00 00
2 1283.231 DT 0300 Rx 7 00 00 00 00 04 00 00
3 1298.945 DT 0400 Tx 2 00 00
4 1323.201 DT 0300 Rx 7 00 00 00 00 06 00 00
5 1334.416 FD 0500 Tx 12 01 02 03 04 05 06 07 08 09 0A 0B 0C
6 1334.522 ER Rx 04 00 02 00 00
7 1334.531 ST Rx 00 00 00 08
8 1334.643 EC Rx 02 02
9 1335.156 DT 18EFC034 Tx 8 01 02 03 04 05 06 07 08
10 1336.543 RR 0100 Rx 3
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0x300)
        f2 = next(frame_iter)
        self.assertEqual(f2.frame_id, 0x300)
        f3 = next(frame_iter)
        self.assertEqual(f3.frame_id, 0x400)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x300)
        f5 = next(frame_iter)
        self.assertEqual(f5.frame_id, 0x500)
        # ER is an error frame and ignored.
        # ST is a hardware status change and ignored.
        # EC is an error counter change and ignored.
        f6 = next(frame_iter)
        self.assertEqual(f6.frame_id, 0x18EFC034)
        f7 = next(frame_iter)
        self.assertEqual(f7.frame_id, 0x100)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_pcan_traceV21(self):
        testvec = io.StringIO("""\
;$FILEVERSION=2.1
;$STARTTIME=41766.4648963872
;$COLUMNS=N,O,T,B,I,d,R,L,D
;
; C:\\TraceFile.trc
; Start time: 07.05.2015 11:09:27.047.8
; Generated by PCAN-Explorer v6.0.0
;-------------------------------------------------------------------------------
; Bus Name Connection Protocol
; 1 Connection1 TestNet@pcan_usb CAN
;-------------------------------------------------------------------------------
; Message Time Type ID Rx/Tx
; Number Offset | Bus [hex] | Reserved
; | [ms] | | | | | Data Length Code
; | | | | | | | | Data [hex] ...
; | | | | | | | | |
;---+-- ------+------ +- +- --+----- +- +- +--- +- -- -- -- -- -- -- --
1 1059.900 DT 1 0300 Rx - 7 00 00 00 00 04 00 00
2 1283.231 DT 1 0300 Rx - 7 00 00 00 00 04 00 00
3 1298.945 DT 1 0400 Tx - 2 00 00
4 1323.201 DT 1 0300 Rx - 7 00 00 00 00 06 00 00
5 1334.416 FD 1 0500 Tx - 12 01 02 03 04 05 06 07 08 09 0A 0B 0C
6 1334.222 ER 1 - Rx - 5 04 00 02 00 00
7 1334.224 EV 1 User-defined event for bus 1
8 1334.225 EV - User-defined event for all busses
9 1334.231 ST 1 - Rx - 4 00 00 00 08
10 1334.268 ER 1 - Rx - 5 04 00 02 08 00
11 1334.643 EC 1 - Rx - 2 02 02
12 1335.156 DT 1 18EFC034 Tx - 8 01 02 03 04 05 06 07 08
13 1336.543 RR 1 0100 Rx - 3
""")
        parser = cantools.logreader.Parser(testvec)
        frame_iter = iter(parser)
        f1 = next(frame_iter)
        self.assertEqual(f1.frame_id, 0x300)
        f2 = next(frame_iter)
        self.assertEqual(f2.frame_id, 0x300)
        f3 = next(frame_iter)
        self.assertEqual(f3.frame_id, 0x400)
        f4 = next(frame_iter)
        self.assertEqual(f4.frame_id, 0x300)
        f5 = next(frame_iter)
        self.assertEqual(f5.frame_id, 0x500)
        # ER is an error frame and ignored.
        # EV is a user defined event and ignored.
        # EV is a user defined event and ignored.
        # ST is a hardware status change and ignored.
        # ER is an error frame and ignored.
        # EC is an error counter change and ignored.
        f6 = next(frame_iter)
        self.assertEqual(f6.frame_id, 0x18EFC034)
        f7 = next(frame_iter)
        self.assertEqual(f7.frame_id, 0x100)
        with pytest.raises(StopIteration):
            next(frame_iter)

    def test_none(self):
        parser = cantools.logreader.Parser()
        frame_iter = iter(parser)
        with pytest.raises(StopIteration):
            next(frame_iter)


@pytest.mark.parametrize('row', [
    '1) 6357.213 {bus} Rx 0401 2 12 34',
    '1) 6357.213 {bus} Rx 0401 - 2 12 34',
    '1 6357.213 DT {bus} 0401 Rx - 2 12 34',
])
def test_pcan_multidigit_bus(row: str) -> None:
    log = '\n'.join(row.format(bus=bus) for bus in (10, 1, 16))
    frames = list(cantools.logreader.Parser(io.StringIO(log)))
    assert [frame.channel for frame in frames] == ['pcan10', 'pcan1', 'pcan16']


@pytest.mark.parametrize('row', [
    '{index}) 6357.213 1 Rx 0401 - 1 {payload}',
    '{index} 6357.213 DT 1 0401 Rx - 1 {payload}',
])
def test_pcan_invalid_payload_does_not_end_stream(row: str) -> None:
    rows = [
        row.format(index=1, payload='12'),
        row.format(index=2, payload='A'),
        row.format(index=3, payload='34'),
    ]
    log = '\n'.join(rows)
    frames = list(cantools.logreader.Parser(io.StringIO(log)))
    assert [frame.data for frame in frames] == [b'\x12', b'\x34']

    parser = cantools.logreader.Parser(io.StringIO(log))
    parsed = list(parser.iterlines(keep_unknowns=True))
    assert [raw for raw, _ in parsed] == rows
    assert parsed[1] == (rows[1], None)
    assert [frame.data for _, frame in parsed if frame is not None] == [b'\x12', b'\x34']


@pytest.mark.parametrize('row,remote_row', [
    ('{index} {timestamp} DT 0401 Rx {length}{payload}', '6 6357.216 RR 0300 Rx 3'),
    ('{index} {timestamp} DT 1 0401 Rx - {length}{payload}', '6 6357.216 RR 1 0300 Rx - 3'),
])
def test_pcan_truncated_rows_preserve_empty_and_remote_frames(
    row: str, remote_row: str
) -> None:
    rows = [
        row.format(index=1, timestamp='6357.213', length=2, payload=' 12 34'),
        row.format(index=2, timestamp='6357.213', length=2, payload=' 12'),
        row.format(index=3, timestamp='6357.213', length=2, payload=''),
        row.format(index=4, timestamp='6357a213', length=2, payload=' 12 34'),
        row.format(index=5, timestamp='6357.215', length=0, payload=''),
        remote_row,
    ]
    log = '\n'.join(rows)
    parsed = list(cantools.logreader.Parser(io.StringIO(log)).iterlines(keep_unknowns=True))
    assert [raw for raw, _ in parsed] == rows
    assert parsed[1:4] == [(raw, None) for raw in rows[1:4]]
    frames = list(cantools.logreader.Parser(io.StringIO(log)))
    assert [frame.data for frame in frames] == [b'\x12\x34', b'', b'']
    assert [frame.is_remote_frame for frame in frames] == [False, False, True]


@pytest.mark.parametrize('first_row', [
    '1) 6357.213 1 Rx 0401 - 2 A',
    '1) 6357.213 1 Rx 0401 - 2 12',
])
def test_pcan_malformed_first_row_does_not_set_format(first_row: str) -> None:
    second_row = '2 6357.214 DT 1 0401 Rx - 2 12 34'
    log = f'{first_row}\n{second_row}'
    parsed = list(cantools.logreader.Parser(io.StringIO(log)).iterlines(keep_unknowns=True))
    assert parsed[0] == (first_row, None)
    assert parsed[1][0] == second_row
    assert parsed[1][1] is not None
    assert parsed[1][1].data == b'\x12\x34'


def test_data_frame_repr() -> None:
        parser = cantools.logreader.Parser()
        outp = parser.parse("vcan0  0C8   [8]  F0 00 00 00 00 00 00 00")
        assert repr(outp) == r"DataFrame(channel = 'vcan0', frame_id = 200, is_extended_frame = False, data = b'\xf0\x00\x00\x00\x00\x00\x00\x00', is_remote_frame = False, timestamp = None, timestamp_format = <TimestampFormat.MISSING: 3>)"


@pytest.mark.parametrize('prefix', [
    '',
    '(000.000000)  ',
    '(2020-12-19 12:04:45.485261)  ',
])
def test_candump_rows_with_mismatched_length_are_skipped(prefix: str) -> None:
    rows = [
        f'{prefix}vcan0  0C8   [2]  F0 01',
        # Truncated: fewer bytes than the declared payload length.
        f'{prefix}vcan0  0C8   [8]  F0 00 00',
        # Corrupt: more bytes than the declared payload length.
        f'{prefix}vcan0  064   [2]  F0 01 FF FF',
        # An absurd declared length must be skipped, not crash int().
        f'{prefix}vcan0  064   [{"9" * 5000}]  F0 01',
        # A remote frame carries no data; its length is the
        # requested byte count, so it must not be skipped.
        f'{prefix}vcan0  123   [8]  remote request',
        f'{prefix}vcan0  0C8   [0]',
        f'{prefix}vcan0  0C8   [8]  F0 00 00 00 00 00 00 00',
        # candump pads CAN FD lengths to two digits.
        f'{prefix}vcan0  0C8   [08]  F0 00 00 00 00 00 00 00',
        f'{prefix}vcan0  0C8   [00]',
        # A mismatched length is skipped even with `candump -a`
        # ASCII output after the data.
        f"{prefix}vcan0  0C8   [8]  F0 00 00   '...'",
    ]
    log = '\n'.join(rows)
    parsed = list(cantools.logreader.Parser(io.StringIO(log)).iterlines(keep_unknowns=True))
    assert [raw for raw, _ in parsed] == rows
    assert parsed[1:4] == [(raw, None) for raw in rows[1:4]]
    assert parsed[-1] == (rows[-1], None)
    frames = list(cantools.logreader.Parser(io.StringIO(log)))
    assert [frame.data for frame in frames] == [
        b'\xf0\x01',
        b'',
        b'',
        b'\xf0\x00\x00\x00\x00\x00\x00\x00',
        b'\xf0\x00\x00\x00\x00\x00\x00\x00',
        b'',
    ]
    assert [frame.is_remote_frame for frame in frames] == [
        False, True, False, False, False, False,
    ]


def test_candump_malformed_first_row_does_not_set_format() -> None:
    rows = [
        # Truncated first row: must not lock in the pattern, and
        # must not be yielded as a short frame.
        'vcan0  0C8   [8]  F0 00 00',
        'vcan0  0C8   [2]  F0 01',
    ]
    log = '\n'.join(rows)
    parsed = list(cantools.logreader.Parser(io.StringIO(log)).iterlines(keep_unknowns=True))
    assert parsed[0] == (rows[0], None)
    assert parsed[1][0] == rows[1]
    assert parsed[1][1] is not None
    assert parsed[1][1].data == b'\xf0\x01'


@pytest.mark.parametrize('row', [
    '1 1059.900 DT 0300 Rx {dlc} 00',
    '1 1059.900 DT 1 0300 Rx - {dlc} 00',
])
def test_pcan_absurd_dlc_is_skipped_not_a_crash(row: str) -> None:
    # An absurd declared length must be skipped, not crash int()
    # on Python's integer string conversion limit.
    line = row.format(dlc='9' * 5000)
    assert cantools.logreader.Parser().parse(line) is None
