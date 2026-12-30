import abc
import datetime
import enum
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal, TextIO, overload

TimestampType = datetime.datetime | datetime.timedelta | None
TimezoneType = datetime.tzinfo | Literal['local'] | None

TZ_LOCAL: Literal['local'] = 'local'

# SocketCAN marks an error frame by this bit of the CAN id (linux/can.h)
CAN_ERR_FLAG = 0x20000000


def _parse_candump_date(timestamp: str) -> datetime.datetime:
    # candump -N may include nanoseconds, while datetime stores
    # microseconds. fromisoformat() truncates any extra fractional digits.
    return datetime.datetime.fromisoformat(timestamp)


class TimestampFormat(enum.Enum):
    """Describes a type of timestamp. ABSOLUTE is referring to UNIX time
    (seconds since epoch). RELATIVE is seconds since start of log, or time
    since last frame depending of the contents of the log file. MISSING means
    that no timestamps is present in the log."""
    ABSOLUTE = 1
    RELATIVE = 2
    MISSING = 3


class DataFrame:
    """Container for a parsed log entry (ie. a CAN frame)."""

    def __init__(self, channel: str,
                 frame_id: int,
                 is_extended_frame: bool,
                 data: bytes,
                 is_remote_frame: bool,
                 timestamp: TimestampType,
                 timestamp_format: TimestampFormat) -> None:
        """Constructor for DataFrame

        :param channel: A string representation of the channel, eg. 'can0'
        :param frame_id: The numeric CAN frame ID :param data: The actual data
        :param timestamp: A timestamp, datetime.datetime if absolute, or
            datetime.timedelta if relative, None if missing
        :param timestamp_format: The format of the timestamp
        : """
        self.channel = channel
        self.frame_id = frame_id
        self.is_extended_frame = is_extended_frame
        self.data = bytes(data)
        self.is_remote_frame = is_remote_frame
        self.timestamp = timestamp
        self.timestamp_format = timestamp_format

    def __repr__(self) -> str:
        attrs = ', '.join(f'{a} = {getattr(self, a)!r}' for a in self.__dict__)
        return f'{type(self).__name__}({attrs})'


@dataclass(frozen=True)
class IgnoredRecord:
    """A recognized non-data log record (comment, status row, or error frame).

    Distinguished from ``None`` (malformed input) so callers such as ``plot``
    can skip valid non-data lines without reporting syntax errors, while
    optionally keeping a timestamp as a time-range reference.
    """

    timestamp: TimestampType = None


ParseResult = DataFrame | IgnoredRecord | None
_IGNORED = IgnoredRecord()


class BasePattern:

    pattern: re.Pattern[str]

    def match(self, line: str) -> DataFrame | None:
        """Parse ``line`` and return a ``DataFrame``, or ``None`` for non-data
        or unparseable lines.
        """
        result = self.parse_line(line)
        return result if isinstance(result, DataFrame) else None

    def parse_line(self, line: str) -> ParseResult:
        """Parse ``line`` into a ``DataFrame``, an ``IgnoredRecord`` for
        recognized non-data records, or ``None`` if it does not match.
        """
        mo = self.pattern.match(line)
        if mo:
            return self.unpack(mo)

        return None

    @abc.abstractmethod
    def unpack(self, match_object: re.Match[str]) -> ParseResult:
        raise NotImplementedError()


class CandumpBasePattern(BasePattern):

    def unpack(self, match_object: re.Match[str]) -> ParseResult:
        group_index = match_object.re.groupindex
        frame_id_str = match_object.group('can_id')
        frame_id = int(frame_id_str, 16)
        channel = match_object.group('channel')
        is_extended_frame = len(frame_id_str) > 3
        data = match_object.group('can_data')
        if data == 'remote request' or data.startswith('R'):
            is_remote_frame = True
            data = b''
        else:
            is_remote_frame = False
            data = bytes.fromhex(data)

        declared_length = (match_object.group('length')
                           if 'length' in group_index else None)
        if declared_length is None and 'brace_dlc' in group_index:
            # `candump -8` prints the raw DLC in braces instead of the
            # payload length in brackets: {0} to {8} is the byte count,
            # {9} to {F} is a Classical CAN frame with eight data bytes.
            raw_dlc = match_object.group('brace_dlc')
            if raw_dlc is not None:
                declared_length = str(min(int(raw_dlc, 16), 8))
        # `candump -l` omits the ERRORFRAME marker and only sets the flag.
        is_error = bool(frame_id & CAN_ERR_FLAG or
                        ('error_frame' in group_index and match_object.group('error_frame')))
        if (not is_remote_frame and not is_error and declared_length is not None
                and len(data) != int(declared_length)):
            # The bracketed number is the payload byte count. A row
            # whose data does not match it is truncated or corrupt;
            # skip it instead of yielding a short frame, mirroring
            # how truncated PCAN rows are skipped. Remote frames are
            # exempt: their length is the requested byte count and
            # they carry no data.
            return None

        try:
            timestamp, timestamp_format = self.parse_timestamp(match_object)
        except (ValueError, OverflowError, OSError):
            # Invalid calendar dates and out-of-range epoch values are
            # unparseable rows, just like a truncated payload.
            return None

        if is_error:
            # Error frames carry no signal payload; keep the validated timestamp
            # so callers can still use leading error frames as a date reference.
            return IgnoredRecord(timestamp)

        return DataFrame(channel=channel, frame_id=frame_id, is_extended_frame=is_extended_frame,
                         data=data, is_remote_frame=is_remote_frame, timestamp=timestamp,
                         timestamp_format=timestamp_format)

    @abc.abstractmethod
    def parse_timestamp(self, match_object: re.Match[str]) -> tuple[TimestampType, TimestampFormat]:
        raise NotImplementedError()


class CandumpDefaultPattern(CandumpBasePattern):
    #candump vcan0
    # vcan0  1F0   [8]  00 00 00 00 00 00 1B C1
    #candump vcan0 -8 (raw DLC in braces, {9} to {F} still carry eight bytes)
    # vcan0  321   {B}  11 22 33 44 55 66 77 88
    #candump vcan0 -a
    # vcan0  1F0   [8]  00 00 00 00 00 00 1B C1   '.......Á'
    #candump vcan0 -x (direction, bit rate switch and error state indicator)
    # vcan0  RX - -  1F0   [8]  00 00 00 00 00 00 1B C1
    #candump vcan0 (with error frames enabled)
    # vcan0  20000004   [8]  00 00 00 00 00 00 00 00   ERRORFRAME
    #(Ignore anything after the end of the data to work with candump's ASCII decoding)
    pattern = re.compile(
        r'^\s*?(?P<channel>\S+)\s+(?:[RT]X [B-] [E-]\s+)?(?P<can_id>[0-9A-F]+)\s+(?:\[(?P<length>\d{1,4})\]|\{(?P<brace_dlc>[0-9A-F])\})\s*(?P<can_data>remote request|(?:[0-9A-F]{2} *)*)\s*(?P<error_frame>ERRORFRAME)?.*?$')

    def parse_timestamp(self, match_object: re.Match[str]) -> tuple[TimestampType, TimestampFormat]:
        timestamp = None
        timestamp_format = TimestampFormat.MISSING
        return timestamp, timestamp_format


class CandumpTimestampedPattern(CandumpBasePattern):
    #candump vcan0 -tz
    # (000.000000)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
    #candump vcan0 -tz -a
    # (000.000000)  vcan0  0C8   [8]  31 30 30 2E 35 20 46 4D   '100.5 FM'
    #candump vcan0 -tz (with error frames enabled)
    # (000.000000)  vcan0  20000004   [8]  00 00 00 00 00 00 00 00   ERRORFRAME
    #(Ignore anything after the end of the data to work with candump's ASCII decoding)
    pattern = re.compile(
        r'^\s*?\((?P<timestamp>[\d.]+)\)\s+(?P<channel>\S+)\s+(?:[RT]X [B-] [E-]\s+)?(?P<can_id>[0-9A-F]+)\s+(?:\[(?P<length>\d{1,4})\]|\{(?P<brace_dlc>[0-9A-F])\})\s*(?P<can_data>remote request|(?:[0-9A-F]{2} *)*)\s*(?P<error_frame>ERRORFRAME)?.*?$')

    def __init__(self, tz: TimezoneType) -> None:
        if tz == TZ_LOCAL:
            tz = None
            self.convert_to_timezone_aware_object = True
        else:
            self.convert_to_timezone_aware_object = False
        self.tz = tz

    def parse_timestamp(self, match_object: re.Match[str]) -> tuple[TimestampType, TimestampFormat]:
        timestamp_text = match_object.group('timestamp')
        seconds = float(timestamp_text)
        timestamp: datetime.timedelta | datetime.datetime
        # candump -ta pads epoch seconds to ten digits even on a device
        # with an unset clock. Keep the 1991 cutoff for shorter fields.
        if seconds < 662688000 and len(timestamp_text.partition('.')[0]) < 10:
            timestamp = datetime.timedelta(seconds=seconds)
            timestamp_format = TimestampFormat.RELATIVE
        else:
            timestamp = datetime.datetime.fromtimestamp(seconds, self.tz)
            if self.convert_to_timezone_aware_object:
                timestamp = timestamp.astimezone()
            timestamp_format = TimestampFormat.ABSOLUTE

        return timestamp, timestamp_format


class CandumpDefaultLogPattern(CandumpBasePattern):
    # (1579857014.345944) can2 486#82967A6B006B07F8
    # (1613656104.501098) can2 14C##16A0FFE00606E022400000000000000A0FFFF00FFFF25000600000000000000FE
    # (1579857014.346087) can2 486#R8
    # (1579857014.346087) can2 486#82967A6B006B07F8_C (raw DLC 12, eight bytes)
    # (1579857014.346087) can2 486#R8_F (remote request, raw DLC 15)
    pattern = re.compile(
        r'^\s*?\((?P<timestamp>[\d.]+?)\)\s+?(?P<channel>\S+)\s+?(?P<can_id>[0-9A-F]+?)#(?P<fd_flags>#[0-9A-F])?(?P<can_data>R[0-8]?|([0-9A-Fa-f]{2})*)(?P<raw_dlc>_[9A-Fa-f])?(\s+[RT])?$')

    def unpack(self, match_object: re.Match[str]) -> ParseResult:
        if match_object.group('raw_dlc'):
            # candump -L marks a Classical CAN raw DLC of 9 to 15 with a
            # "_<hex>" suffix; the payload is still eight bytes (or an
            # R8 remote request). DataFrame has no raw DLC field, so the
            # suffix is dropped. It never appears on CAN FD frames.
            data = match_object.group('can_data')
            if match_object.group('fd_flags'):
                return None
            if not (data == 'R8' or len(data) == 16):
                return None

        return super().unpack(match_object)

    def __init__(self, tz: TimezoneType) -> None:
        if tz == TZ_LOCAL:
            tz = None
            self.convert_to_timezone_aware_object = True
        else:
            self.convert_to_timezone_aware_object = False
        self.tz = tz

    def parse_timestamp(self, match_object: re.Match[str]) -> tuple[TimestampType, TimestampFormat]:
        timestamp_text = match_object.group('timestamp')
        seconds = float(timestamp_text)
        # candump pads epoch seconds to ten digits. With -tz it pads
        # elapsed seconds to three digits, growing the field as needed.
        if len(timestamp_text.partition('.')[0]) < 10:
            return datetime.timedelta(seconds=seconds), TimestampFormat.RELATIVE

        timestamp = datetime.datetime.fromtimestamp(seconds, self.tz)
        if self.convert_to_timezone_aware_object:
            timestamp = timestamp.astimezone()
        timestamp_format = TimestampFormat.ABSOLUTE
        return timestamp, timestamp_format


class CandumpAbsoluteLogPattern(CandumpBasePattern):
    #candump vcan0 -tA
    # (2020-12-19 12:04:45.485261)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
    #candump vcan0 -tA -a
    # (2020-12-19 12:04:45.485261)  vcan0  0C8   [8]  31 30 30 2E 35 20 46 4D   '100.5 FM'
    #candump vcan0 -tA (with error frames enabled)
    # (2020-12-19 12:04:45.485261)  vcan0  20000004   [8]  00 00 00 00 00 00 00 00   ERRORFRAME
    #(Ignore anything after the end of the data to work with candump's ASCII decoding)
    pattern = re.compile(
        r'^\s*?\((?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)\)\s+(?P<channel>\S+)\s+(?:[RT]X [B-] [E-]\s+)?(?P<can_id>[0-9A-F]+)\s+(?:\[(?P<length>\d{1,4})\]|\{(?P<brace_dlc>[0-9A-F])\})\s*(?P<can_data>remote request|(?:[0-9A-F]{2} *)*)\s*(?P<error_frame>ERRORFRAME)?.*?$')

    def parse_timestamp(self, match_object: re.Match[str]) -> tuple[TimestampType, TimestampFormat]:
        timestamp = _parse_candump_date(match_object.group('timestamp'))
        timestamp_format = TimestampFormat.ABSOLUTE
        return timestamp, timestamp_format


class PCANTracePatternV10(BasePattern):
    """
    Reference for PCAN trace patterns: https://www.peak-system.com/produktcd/Pdf/English/PEAK_CAN_TRC_File_Format.pdf
    1) 1841 0001 8 00 00 00 00 00 00 00 00

    >>> PCANTracePatternV10().match(" 1) 1841 0001 8 00 00 00 00 00 00 00 00") #doctest: +ELLIPSIS
    <logreader.DataFrame object at ...>
    """
    pattern = re.compile(
        r'^\s*?\d+\)\s*?(?P<timestamp>\d+)\s+(?P<can_id>[0-9A-F]+)\s+(?P<dlc>[0-9])(\s+(?P<can_data>RTR|(?:[0-9A-F]{2} *)*))?$')

    # Non-data records have different columns from frames, including free text.
    _non_data = re.compile(
        r'^\s*\d+\)\s*\d+\s+(?:FFFFFFFF\b|[0-9A-F]+\s+\d+\s+ERROR\b)')

    def parse_line(self, line: str) -> ParseResult:
        """Ignore PCAN header comments and non-data bus records instead of
        reporting them as unparseable lines.
        """
        if line.lstrip().startswith(';') or self._non_data.match(line):
            return _IGNORED
        return super().parse_line(line)

    def unpack(self, match_object: re.Match[str]) -> DataFrame | None:
        channel = self.parse_channel(match_object)
        frame_id = int(match_object.group('can_id'), 16)
        is_extended_frame = len(match_object.group('can_id')) > 4
        data, is_remote_frame = self.parse_data(match_object)
        if not is_remote_frame and len(data) < int(match_object.group('dlc')):
            # For CAN FD, the count can be a length code, not a byte count.
            # Either way, fewer bytes than the declared value is too short.
            return None
        try:
            timestamp = datetime.timedelta(milliseconds=float(match_object.group('timestamp')))
        except (ValueError, OverflowError):
            # Out-of-range offsets exceed timedelta limits; treat as malformed.
            return None
        return DataFrame(channel=channel, frame_id=frame_id, is_extended_frame=is_extended_frame,
                         data=data, is_remote_frame=is_remote_frame, timestamp=timestamp,
                         timestamp_format=TimestampFormat.RELATIVE)

    def parse_channel(self, match_object: re.Match[str]) -> str:
        return 'pcanx'

    def parse_data(self, match_object: re.Match[str]) -> tuple[bytes, bool]:
        # Records of frames without data may end at the length column
        data = match_object.group('can_data') or ''
        if data == 'RTR':
            is_remote_frame = True
            data = bytes(0)
        else:
            is_remote_frame = False
            data = bytes.fromhex(data)

        return data, is_remote_frame


class PCANTracePatternV11(PCANTracePatternV10):
    """
    Adds "Type" 'Rx' column to 1.0 and 1/10 microsecond resolution
    1)      6357.2 Rx        0401  8    00 00 00 00 00 00 00 00

    >>> PCANTracePatternV11().match("  1)      6357.2  Rx        0401  8    00 00 00 00 00 00 00 00") #doctest: +ELLIPSIS
    <logreader.DataFrame object at ...>
    """
    pattern = re.compile(
        r'^\s*?\d+\)\s*?(?P<timestamp>\d+\.\d+)\s+(?P<type>\w+)\s+(?P<can_id>[0-9A-F]+)\s+(?P<dlc>[0-9])(\s+(?P<can_data>RTR|(?:[0-9A-F]{2} *)*))?$')
    # PCAN really spells Warning as 'Warng'.
    _non_data = re.compile(r'^\s*\d+\)\s*\d+\.\d+\s+(?:Error|Warng)\b')


class PCANTracePatternV12(PCANTracePatternV11):
    """
    Adds "Bus" column and 1 microsecond resolution to 1.1
    1)      6357.213 1  Rx        0401  8    00 00 00 00 00 00 00 00

    >>> PCANTracePatternV12().match("  1)      6357.213 1  Rx        0401  8    00 00 00 00 00 00 00 00") #doctest: +ELLIPSIS
    <logreader.DataFrame object at ...>
    """
    pattern = re.compile(
        r'^\s*?\d+\)\s*?(?P<timestamp>\d+\.\d+)\s+(?P<channel>1[0-6]|[0-9])\s+(?P<type>\w+)\s+(?P<can_id>[0-9A-F]+)\s+(?P<dlc>[0-9])(\s+(?P<can_data>RTR|(?:[0-9A-F]{2} *)*))?$')
    _non_data = re.compile(r'^\s*\d+\)\s*\d+\.\d+\s+\d+\s+(?:Error|Warng)\b')

    def parse_channel(self, match_object: re.Match[str]) -> str:
        return 'pcan' + match_object.group('channel')


class PCANTracePatternV13(PCANTracePatternV12):
    """
    Adds "Reserved" '-' column to 1.2
    1)      6357.213 1  Rx        0401 -  8    00 00 00 00 00 00 00 00

    >>> PCANTracePatternV13().match("  1)      6357.213 1  Rx        0401 -  8    00 00 00 00 00 00 00 00") #doctest: +ELLIPSIS
    <logreader.DataFrame object at ...>
    """
    pattern = re.compile(
        r'^\s*?\d+\)\s*?(?P<timestamp>\d+\.\d+)\s+(?P<channel>1[0-6]|[0-9])\s+(?P<type>\w+)\s+(?P<can_id>[0-9A-F]+)\s+-\s+(?P<dlc>[0-9])(\s+(?P<can_data>RTR|(?:[0-9A-F]{2} *)*))?$')


class PCANTracePatternV20(PCANTracePatternV13):
    """
     1      1059.900 DT 0300 Rx 7 00 00 00 00 04 00 00

    >>> PCANTracePatternV20().match(" 1      1059.900 DT 0300 Rx 7 00 00 00 00 04 00 00") #doctest: +ELLIPSIS
    <logreader.DataFrame object at ...>
    """
    pattern = re.compile(
        r'^\s*?\d+?\s*?(?P<timestamp>\d+\.\d+)\s+(?P<type>\w+)\s+(?P<can_id>[0-9A-F]+)\s+(?P<rxtx>\w+)\s+(?P<dlc>[0-9]{1,4})(\s+(?P<can_data>(?:[0-9A-F]{2} *)*))?$')
    # PCAN v2.x non-data types: Error, Status, Event, Error Counter.
    _non_data = re.compile(r'^\s*\d+\s+\d+\.\d+\s+(?:ER|ST|EV|EC)\b')

    def parse_channel(self, match_object: re.Match[str]) -> str:
        return 'pcanx'

    def parse_data(self, match_object: re.Match[str]) -> tuple[bytes, bool]:
        if match_object.group('type') == 'RR':
            is_remote_frame = True
            data = bytes(0)
        else:
            data, is_remote_frame = super().parse_data(match_object)
        return data, is_remote_frame


class PCANTracePatternV21(PCANTracePatternV20):
    """
    "Reserved" '-' and "Bus" to 2.0
     1      1059.900 DT 1 0300 Rx - 7 00 00 00 00 04 00 00

    >>> PCANTracePatternV21().match(" 1      1059.900 DT 1 0300 Rx - 7 00 00 00 00 04 00 00") #doctest: +ELLIPSIS
    <logreader.DataFrame object at ...>
    """
    pattern = re.compile(
        r'^\s*?\d+?\s*?(?P<timestamp>\d+\.\d+)\s+(?P<type>\w+)\s+(?P<channel>1[0-6]|[0-9])\s+(?P<can_id>[0-9A-F]+)\s+(?P<rxtx>.+)\s+-\s+(?P<dlc>[0-9]{1,4})(\s+(?P<can_data>(?:[0-9A-F]{2} *)*))?$')

    def parse_channel(self, match_object: re.Match[str]) -> str:
        return 'pcan' + match_object.group('channel')


class Parser:
    """A CAN log file parser.

    Automatically detects the format of the logfile by trying parser patterns
    until the first successful match.

    >>> with open('candump.log') as fd: #doctest: +SKIP
            for frame in cantools.logreader.Parser(fd):
                print(f'{frame.timestamp}: {frame.frame_id}')
    """

    def __init__(self, stream: io.TextIOBase | TextIO | None = None, *, tz: TimezoneType = TZ_LOCAL) -> None:
        '''
        :param tz: The timezone which returned datetime objects should have when parsing `candump -l`, `candump -L` or `candump -ta`.
                   (It cannot be applied to `candump -tA` because the information is missing which timezone the time stamps have.
                    `candump -td`, `candump -tz` (including `-l` and `-L` output) and PCAN traces return relative time stamps as timedelta objects instead.)
                   With `tz=None` naive datetime objects representing the local system time will be returned.
                   With `tz=TZ_LOCAL` timezone-aware datetime objects in the local system time will be returned.
                   TZ_LOCAL should be preferred over None to avoid confusion with the naive datetime objects returned when parsing a `candump -tA` log.

        WARNING: Be careful with the datetime objects returned when parsing a `candump -tA` log. They are naive because the information is missing which timezone they represent.
        Usually naive datetime objects are assumed to represent the local system time but these objects are in the time zone where the log has been recorded.
        '''
        self.stream = stream
        self.pattern: BasePattern | None = None
        self.tz = tz
        self._patterns = (
            CandumpDefaultPattern(),
            CandumpTimestampedPattern(tz),
            CandumpAbsoluteLogPattern(),
            CandumpDefaultLogPattern(tz),
            PCANTracePatternV21(),
            PCANTracePatternV20(),
            PCANTracePatternV13(),
            PCANTracePatternV12(),
            PCANTracePatternV11(),
            PCANTracePatternV10(),
        )

    def _detect(self, line: str) -> tuple[BasePattern | None, ParseResult]:
        """Try all patterns and return ``(selected_pattern, result)``.

        Returns both so the first frame is not parsed twice. Non-data records
        (comments, headers, leading error frames) return ``(None, result)`` so
        they do not prematurely lock in a log format.
        """
        # PCAN comments are free text and can resemble candump frames.
        if line.lstrip().startswith(';'):
            return None, _IGNORED
        for p in self._patterns:
            result = p.parse_line(line)
            if isinstance(result, DataFrame):
                return p, result
            if isinstance(result, IgnoredRecord):
                return None, result

        return None, None

    def detect_pattern(self, line: str) -> BasePattern | None:
        return self._detect(line)[0]

    def parse_line(self, line: str) -> ParseResult:
        """Return a frame, an IgnoredRecord for a recognized non-data
        record, or None for an unparseable line. Only frames select a format.
        """
        if self.pattern is None:
            self.pattern, result = self._detect(line)
            return result
        return self.pattern.parse_line(line)

    def parse(self, line: str) -> DataFrame | None:
        """Return a parsed ``DataFrame``, or ``None`` for non-data and
        unparseable lines.
        """
        result = self.parse_line(line)
        return result if isinstance(result, DataFrame) else None

    @overload
    def iterlines(self) -> Iterator[tuple[str, DataFrame]]:
        pass

    @overload
    def iterlines(self, keep_unknowns: Literal[True]) -> Iterator[tuple[str, DataFrame | None]]:
        pass

    def iterlines(self, keep_unknowns: bool = False) -> Iterator[tuple[str, DataFrame | None]]:
        """Returns an generator that yields (str, DataFrame) tuples with the
        raw log entry and a parsed log entry. If keep_unknowns=True, (str,
        None) tuples will be returned for log entries that couldn't be decoded.
        If keep_unknowns=False, non-parseable log entries is discarded.
        """
        if self.stream is None:
            return
        while True:
            nl = self.stream.readline()
            if nl == '':
                return
            nl = nl.strip('\r\n')
            frame = self.parse(nl)
            if frame:
                yield nl, frame
            elif keep_unknowns:
                yield nl, None
            else:
                continue

    def __iter__(self) -> Iterator[DataFrame]:
        """Returns DataFrame log entries. Non-parseable log entries is
        discarded."""
        for _, frame in self.iterlines():
            yield frame
