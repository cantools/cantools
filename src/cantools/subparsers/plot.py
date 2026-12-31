
'''
Decode "candump" CAN frames, PCAN traces or the output of "cantools decode"
read from standard input and plot them using matplotlib.
You can select which signals to plot by specifying them on the command line.
Each signal is one argument and has the pattern "[bo.]sg[:fmt]"
where bo is the name of the message, sg is the name of the signal
and fmt is the format of the graph.
The wildcards * (any number of any character)
and ? (exactly one arbitrary character)
can be used inside of sg and bo.
If bo is omitted it defaults to *.

fmt is passed to matplotlib and can be used to specify
the line style, markers and color.
For example the following values can be combined:
Line style:
    '-'  solid line style,
    '--' dashed line style,
    '-.' dash-dot line style and
    ':'  dotted line style.
Markers:
    '.' point marker,
    ',' pixel marker,
    'o' circle marker,
    's' square marker,
    'D' diamond marker,
    'x' x marker
    and many more.
Colors:
    'b' blue,
    'g' green,
    'r' red,
    'c' cyan,
    'm' magenta,
    'y' yellow,
    'k' black and
    'w' white.
    'C0'...'C9' the colors defined by the current style
https://matplotlib.org/api/_as_gen/matplotlib.pyplot.plot.html

If the first character of fmt is a '|' stem is used instead of plot.

Signals can be separated by a '-' to show them in different subplots.

Signals can be separated by a ',' to make them refer to different vertical axes in the same subplot.
I recommend using this with the option --auto-color-ylabels.

All signals (independent of the subplot and vertical axis) share the same horizontal axis.
'''

import argparse
import datetime
import re
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from matplotlib.artist import Artist
    from matplotlib.axes import Axes

from argparse_addons import Integer  # type: ignore

try:
    from matplotlib import pyplot as plt
except ImportError:
    plt = None  # type: ignore[assignment,unused-ignore]

from .. import database, errors, logreader
from ..database.namedsignalvalue import NamedSignalValue
from ..logreader import TimestampFormat

# X-axis coordinates: naive datetime for absolute timestamps, float seconds for
# relative timestamps, or integer line numbers (compatible with float) for
# --line-numbers.
Coordinate = datetime.datetime | float
PlotValue = float | str

PYPLOT_BASE_COLORS = "bgrcmykwC"


class MatplotlibNotInstalledError(errors.Error):

    def __init__(self) -> None:
        super().__init__("The matplotlib package not installed and is required "
                         "for producing plots.")


if plt is not None:
    #TODO: I am not allowing "%H:%M" as input (for --start or --stop) because it could be misinterpreted as "%M:%S". Should this output format be changed?
    # I don't think the ambiguity is a problem for the output because if it is not obvious from the context it can be easily clarified with --xlabel.
    # However, it seems very unintuitive if the same format which is used for output is not allowed for input.
    # If you do change it, remember to uncomment the tests in test_plot_unittests.py.
    plt.rcParams["date.autoformatter.hour"] = "%H:%M"
    plt.rcParams["date.autoformatter.minute"] = "%H:%M"
    plt.rcParams["date.autoformatter.microsecond"] = "%H:%M:%S.%f"


def _records(lines: 'Iterable[str]') -> 'Iterator[tuple[str, logreader.ParseResult]]':
    """Yield ``(line, result)`` for each non-empty log line in ``lines``.

    Uses ``logreader.Parser(tz=None)`` so absolute timestamps are naive
    datetimes compatible with matplotlib. Strips single-line ``cantools decode``
    `` :: ...`` suffixes when needed and skips multiline decoded signal blocks
    (including indented container entries) so decoded output neither advances
    line numbers nor triggers syntax errors.
    """
    parser = logreader.Parser(tz=None)
    expect_message = False
    in_message = False
    for raw in lines:
        line = raw.rstrip('\r\n')
        if not line:
            continue

        # Only a frame ending in " ::" introduces a multiline decode block.
        # Nested container entries are indented, including their closing ')'.
        if expect_message and line.endswith('('):
            expect_message = False
            in_message = True
            continue
        if in_message and line == ')':
            in_message = False
            continue

        text = line.rstrip()
        frame = parser.parse_line(text)
        # Try parsing the full line first because a quoted candump ASCII column
        # can itself contain ' ::', and long candump already allows '::'
        # suffixes; compact candump and PCAN patterns need the suffix stripped.
        if frame is None and ' ::' in text:
            frame = parser.parse_line(text.partition(' ::')[0].rstrip())
        if in_message and frame is None and line.startswith('    '):
            continue
        in_message = False
        expect_message = isinstance(frame, logreader.DataFrame) and text.endswith(' ::')
        yield line, frame


class TimeAxis:

    '''
    Parses the values for the horizontal axis
    and generates the corresponding axis label.
    Preferably timestamps are used but if none
    are given it falls back to line numbers.
    '''

    def __init__(self, start: str | None = None, stop: str | None = None) -> None:
        self.timestamp_format: TimestampFormat | None = None
        self.first_timestamp: datetime.datetime | None = None
        self.reference_time: datetime.datetime | None = None
        # Keep raw --start/--stop strings until the first data frame reveals
        # the timestamp format, avoiding mutation of argparse.Namespace.
        self._start = start
        self._stop = stop
        self.start: Coordinate | None = None
        self.stop: Coordinate | None = None

    def use_line_numbers(self) -> None:
        """Select the line-number axis and parse ``--start``/``--stop`` as
        integer line counts.
        """
        self.timestamp_format = TimestampFormat.MISSING
        self.start = int(self._start) if self._start is not None else None
        self.stop = int(self._stop) if self._stop is not None else None

    def observe_reference(self, timestamp: logreader.TimestampType) -> None:
        """Record an absolute timestamp from a leading non-data record (such as
        a CAN error frame) as a fallback date for partial ``--start``/``--stop``
        bounds, without locking in the axis format or label.
        """
        if self.timestamp_format is None and self.reference_time is None and isinstance(timestamp, datetime.datetime):
            self.reference_time = timestamp

    def init_start_stop(self, timestamp: logreader.TimestampType) -> None:
        """Initialize the axis format and parsed ``--start``/``--stop`` bounds
        from the first data frame's timestamp.
        """
        if isinstance(timestamp, datetime.datetime):
            self.timestamp_format = TimestampFormat.ABSOLUTE
            self.first_timestamp = timestamp
            reference = self.reference_time or timestamp
            if self._start is not None:
                # Let --start set both the axis label date and the fallback
                # date/time for any omitted leading fields in --stop.
                reference = self.parse_user_input_absolute_time(self._start, reference)
                self.start = self.first_timestamp = reference
            if self._stop is not None:
                self.stop = self.parse_user_input_absolute_time(self._stop, reference)
        elif isinstance(timestamp, datetime.timedelta):
            self.timestamp_format = TimestampFormat.RELATIVE
            if self._start is not None:
                self.start = self.parse_user_input_relative_time(self._start)
            if self._stop is not None:
                self.stop = self.parse_user_input_relative_time(self._stop)
        else:
            self.use_line_numbers()

    def parse_user_input_relative_time(self, user_input: str) -> float:
        """Parse a numeric second offset or timedelta-like string into seconds."""
        try:
            # Round-trip through timedelta to match logreader's microsecond
            # resolution and reject out-of-range offsets consistently.
            return datetime.timedelta(seconds=float(user_input)).total_seconds()
        except (ValueError, OverflowError):
            pass

        patterns_hour = ['%H:%M:', '%H:%M:%S', '%H:%M:%S.%f']
        patterns_minute = [':%M:%S', '%M:%S.', '%M:%S.%f']
        patterns_day = ['%d day', '%d days']

        day_time_sep = ', '
        for pattern_day in tuple(patterns_day):
            for pattern_time in ['%H:%M', *patterns_hour]:
                patterns_day.append(pattern_day+day_time_sep+pattern_time)

        for pattern in patterns_minute + patterns_hour + patterns_day:
            t = self.strptimedelta(user_input, pattern)
            if t is not None:
                return t.total_seconds()

        raise ValueError(f"Failed to parse relative time {user_input!r}.\n\nPlease note that an input like 'xx:xx' is ambiguous. It could be either 'HH:MM' or 'MM:SS'. Please specify what you want by adding a leading or trailing colon: 'HH:MM:' or ':MM:SS' (or 'MM:SS.').")

    def strptimedelta(
        self,
        user_input: str,
        pattern: str,
    ) -> datetime.timedelta | None:
        """Return a timedelta or None if the pattern does not match."""
        # I cannot use `datetime.datetime.strptime(user_input, pattern) - datetime.datetime.strptime("", "")` because it treats no day as 1 day
        p = pattern
        p = p.replace('%H', '{hour}')
        p = p.replace('%M', '{min}')
        p = p.replace('%S', '{s}')
        p = p.replace('%f', '{ms}')
        p = p.replace('%d', '{day}')
        p = re.escape(p)
        p = p.replace(r'\{hour\}', '(?P<hour>[0-9][0-9]?)')
        p = p.replace(r'\{min\}', '(?P<min>[0-9][0-9]?)')
        p = p.replace(r'\{s\}', '(?P<s>[0-9][0-9]?)')
        p = p.replace(r'\{ms\}', '(?P<ms>[0-9]+)')
        p = p.replace(r'\{day\}', '(?P<day>[0-9][0-9]?)')
        p += '$'
        m = re.match(p, user_input)
        if m is None:
            return None

        d = m.groupdict('0')
        seconds = float(d.pop('s','0') + '.' + d.pop('ms','0'))
        return datetime.timedelta(days=int(d.get('day', 0)), hours=int(d.get('hour', 0)),
                                  minutes=int(d.get('min', 0)), seconds=seconds)

    def parse_user_input_absolute_time(
        self,
        user_input: str,
        first_timestamp: datetime.datetime | None,
    ) -> datetime.datetime:
        """Parse a full or partial timestamp, filling omitted leading date/time
        fields from ``first_timestamp``.
        """
        patterns_year = ['%Y-%m-%d', '%d.%m.%Y']
        patterns_month = ['%m-%d', '%d.%m.']
        patterns_day = ['%d.']
        patterns_hour = ['%H:%M:', '%H:%M:%S', '%H:%M:%S.%f']
        patterns_minute = [':%M:%S', '%M:%S.', '%M:%S.%f']
        patterns_second = ['%S', '%S.%f']

        date_time_sep = ' '
        for patterns in (patterns_year, patterns_month, patterns_day):
            for pattern_date in tuple(patterns):
                for pattern_time in ['%H:%M', *patterns_hour]:
                    patterns.append(pattern_date+date_time_sep+pattern_time)

        patterns_year.append('%Y-%m')

        for attrs, patterns in [
            (['year', 'month', 'day', 'hour', 'minute'], patterns_second),
            (['year', 'month', 'day', 'hour'], patterns_minute),
            (['year', 'month', 'day'], patterns_hour),
            (['year', 'month'], patterns_day),
            (['year'], patterns_month),
            ([], patterns_year),
        ]:
            for p in patterns:
                try:
                    # HACK: ensure that an absolute year is specified
                    # to make it work with python >= 3.15 (and get
                    # around the deprecation warning for earlier
                    # versions). We use 1904 because it is a leap year
                    # and because it should be clear that this is not
                    # the real year of the specified date.
                    if '%Y' not in p and '%d' in p:
                        out = datetime.datetime.strptime('1904 ' + user_input, '%Y ' + p)  # noqa: DTZ007
                    else:
                        out = datetime.datetime.strptime(user_input, p)  # noqa: DTZ007
                except ValueError:
                    pass
                else:
                    kw = {a:getattr(first_timestamp,a) for a in attrs}
                    out = out.replace(**kw)
                    return out

        raise ValueError(f"Failed to parse absolute time {user_input!r}.\n\nPlease note that an input like 'xx:xx' is ambiguous. It could be either 'HH:MM' or 'MM:SS'. Please specify what you want by adding a leading or trailing colon: 'HH:MM:' or ':MM:SS' (or 'MM:SS.').")

    def coordinate(
        self,
        frame: logreader.DataFrame,
        linenumber: int,
    ) -> Coordinate:
        """Convert ``frame`` into its x-axis coordinate, locking in the axis
        format on the first frame and rejecting mixed timestamp kinds.
        """
        if self.timestamp_format is None:
            self.init_start_stop(frame.timestamp)

        if self.timestamp_format == TimestampFormat.MISSING:
            return linenumber
        if frame.timestamp_format != self.timestamp_format:
            raise ValueError(f"Mixed absolute and relative timestamps at line {linenumber}. "
                             "Use --line-numbers to plot this log.")
        if isinstance(frame.timestamp, datetime.timedelta):
            return frame.timestamp.total_seconds()
        assert isinstance(frame.timestamp, datetime.datetime)
        return frame.timestamp

    def is_ignored_line(self, linenumber: int) -> bool:
        '''
        Whether --start or --stop exclude a line which could not be parsed.
        This is unknown if timestamps are used.
        '''
        if self.timestamp_format != TimestampFormat.MISSING:
            return False

        return self.before_start(linenumber) or self.after_stop(linenumber)

    def before_start(self, x: Coordinate) -> bool:
        if isinstance(x, datetime.datetime):
            return isinstance(self.start, datetime.datetime) and x < self.start
        return isinstance(self.start, int | float) and x < self.start

    def after_stop(self, x: Coordinate) -> bool:
        if isinstance(x, datetime.datetime):
            return isinstance(self.stop, datetime.datetime) and x > self.stop
        return isinstance(self.stop, int | float) and x > self.stop

    def get_label(self) -> str:
        if self.timestamp_format == TimestampFormat.RELATIVE:
            label = "relative time"
        elif self.timestamp_format == TimestampFormat.ABSOLUTE:
            label = "absolute time"
        else:
            label = "line number"

        if isinstance(self.first_timestamp, datetime.datetime):
            label += self.first_timestamp.strftime(" (start: %d.%m.%Y)")

        return label

def _do_decode(args: argparse.Namespace) -> None:
    '''
    The entry point of the program.
    It iterates over all input lines, parses them
    and passes the data to a Plotter object.
    '''
    if plt is None:
        raise MatplotlibNotInstalledError()

    if args.list_styles:
        print("available matplotlib styles:")
        for style in plt.style.available:
            print(f"- {style}")
        return

    if args.show_errors:
        args.show_invalid_syntax = True
        args.show_unknown_frames = True
        args.show_invalid_data = True
    if args.quiet:
        args.ignore_invalid_syntax = True
        args.ignore_unknown_frames = True
        args.ignore_invalid_data = True

    dbase = database.load_file(args.database,
                               encoding=args.encoding,
                               frame_id_mask=args.frame_id_mask,
                               prune_choices=args.prune,
                               strict=not args.no_strict)
    if not isinstance(dbase, database.can.Database):
        raise TypeError(f"Database '{args.database}' is not a CAN database")
    axis = TimeAxis(args.start, args.stop)
    # we cannot use a timestamp if we have failed to parse the line
    if args.line_numbers or args.show_invalid_syntax:
        axis.use_line_numbers()

    if args.style is not None:
        plt.style.use(args.style)

    plotter = Plotter(dbase, args)

    for line_number, (line, frame) in enumerate(_records(sys.stdin), 1):
        if frame is None:
            if not axis.is_ignored_line(line_number):
                plotter.failed_to_parse_line(line_number, line)
            continue

        if isinstance(frame, logreader.IgnoredRecord):
            axis.observe_reference(frame.timestamp)
            continue
        timestamp = axis.coordinate(frame, line_number)
        if axis.before_start(timestamp):
            continue
        if axis.after_stop(timestamp):
            break
        if frame.is_remote_frame:
            # Remote frames carry no signal values to plot.
            continue
        plotter.add_msg(timestamp, frame.frame_id, frame.data, frame.is_extended_frame)

    plotter.plot(axis.get_label())


class Plotter:

    '''
    Decodes the data received from _do_decode further
    and stores them in a Signals object.
    Shows or exports the data plotted by Signals.
    '''

    # ------- initialization -------

    def __init__(self, dbase: database.can.Database, args: argparse.Namespace) -> None:
        self.dbase = dbase
        self.decode_choices: bool = not args.no_decode_choices
        self.allow_truncated: bool = args.no_strict
        self.show_invalid_syntax: bool = args.show_invalid_syntax
        self.show_unknown_frames: bool = args.show_unknown_frames
        self.show_invalid_data: bool = args.show_invalid_data
        self.ignore_invalid_syntax: bool = args.ignore_invalid_syntax
        self.ignore_unknown_frames: bool = args.ignore_unknown_frames
        self.ignore_invalid_data: bool = args.ignore_invalid_data
        self.output_filename: str | None = args.output_file
        self.signals = Signals(args.signals, args.case_sensitive, args.break_time, args, args.auto_color_ylabels, dbase)

        self.x_invalid_syntax: list[Coordinate] = []
        self.x_unknown_frames: list[Coordinate] = []
        self.x_invalid_data: list[Coordinate] = []

    # ------- while reading data -------

    def get_message(self, frame_id: int, is_extended_frame: bool) -> database.can.Message:
        if is_extended_frame:
            try:
                return self.dbase.get_message_by_frame_id(
                    frame_id, force_extended_id=True)
            except KeyError:
                # also accept standard frame ids which are padded with zeros
                pass

        return self.dbase.get_message_by_frame_id(frame_id)

    def add_msg(
        self,
        timestamp: Coordinate,
        frame_id: int,
        data: bytes,
        is_extended_frame: bool,
    ) -> None:
        try:
            message = self.get_message(frame_id, is_extended_frame)
        except KeyError:
            if self.show_unknown_frames:
                self.x_unknown_frames.append(timestamp)
            if not self.ignore_unknown_frames:
                print(f'Unknown frame id {frame_id} (0x{frame_id:x})')
            return

        try:
            # Plot only consumes flat signal mappings, not container layouts.
            decoded_signals = message.decode_simple(data,
                                                    self.decode_choices,
                                                    allow_truncated=self.allow_truncated)
        except Exception as e:
            if self.show_invalid_data:
                self.x_invalid_data.append(timestamp)
            if not self.ignore_invalid_data:
                print(f'Failed to parse data of frame id {frame_id} (0x{frame_id:x}): {e}')
            return

        for signal, raw_value in decoded_signals.items():
            # Convert NamedSignalValue to plain str for matplotlib's category axis.
            y: PlotValue = str(raw_value) if isinstance(raw_value, NamedSignalValue) else raw_value
            signal = message.name + '.' + signal
            self.signals.add_value(signal, timestamp, y)

    def failed_to_parse_line(self, timestamp: Coordinate, line: str) -> None:
        if self.show_invalid_syntax:
            self.x_invalid_syntax.append(timestamp)
        if not self.ignore_invalid_syntax:
            print(f"Failed to parse line: {line!r}")

    # ------- at end -------

    def plot(self, xlabel: str) -> None:
        assert plt is not None
        self.signals.plot(xlabel, self.x_invalid_syntax, self.x_unknown_frames, self.x_invalid_data)
        if self.output_filename:
            plt.savefig(self.output_filename)
            print(f"Result written to {self.output_filename}")
        else:
            plt.show()

class Signals:

    '''
    Parses the command line options which signals should be plotted
    and saves the corresponding values in Graph objects.
    Automatically inserts None values as specified by break_time.
    Plots the values using matplotlib.pyplot.
    '''

    # added between signal names used as default ylabel
    YLABEL_SEP = ', '

    # before re.escape
    SEP_SUBPLOT = '-'
    SEP_AXES = ','

    SEP_FMT = ':'
    FMT_STEM = '|'

    # after re.escape
    SEP_SG = re.escape('.')

    WILDCARD_MANY = re.escape('*')
    WILDCARD_ONE  = re.escape('?')

    COLOR_INVALID_SYNTAX = '#ff0000'
    COLOR_UNKNOWN_FRAMES = '#ffab00'
    COLOR_INVALID_DATA   = '#ff00ff'
    ERROR_LINEWIDTH = 1

    FIRST_SUBPLOT = 1
    FIRST_AXIS = 0

    # ------- initialization -------

    def __init__(
        self,
        signals: list[str],
        case_sensitive: bool,
        break_time: float,
        global_subplot_args: argparse.Namespace,
        auto_color_ylabels: bool,
        dbase: database.can.Database,
    ) -> None:
        self.dbase = dbase
        self.args = signals
        self.global_subplot_args = global_subplot_args
        self.signals: list[Signal] = []
        self.values: dict[str, Graph] = {}
        self.re_flags = 0 if case_sensitive else re.IGNORECASE
        self.break_time = break_time
        self.subplot = self.FIRST_SUBPLOT
        self.subplot_axis = self.FIRST_AXIS
        self.subplot_args: dict[tuple[int, int], argparse.Namespace] = {}
        self.subplot_argparser = argparse.ArgumentParser()
        self.subplot_argparser.add_argument('signals', nargs='*')
        add_subplot_options(self.subplot_argparser)

        i0 = 0
        while True:
            try:
                i1: int | None = signals.index(self.SEP_SUBPLOT, i0)
            except ValueError:
                i1 = None

            try:
                i12: int | None = signals.index(self.SEP_AXES, i0)
            except ValueError:
                i12 = None
            if i1 is None or (i12 is not None and i12 < i1):
                i1 = i12

            subplot_signals = signals[i0:i1]
            subplot_args = self.subplot_argparser.parse_args(subplot_signals)
            if auto_color_ylabels and subplot_args.color is None:
                subplot_args.color = f"C{self.subplot_axis}"
            self.subplot_args[(self.subplot, self.subplot_axis)] = subplot_args
            self._ylabel = ""
            for sg in subplot_args.signals:
                self.add_signal(sg)
            if subplot_args.ylabel is None and self._ylabel:
                subplot_args.ylabel = self._ylabel

            if i1 is None:
                break

            if signals[i1] == self.SEP_SUBPLOT:
                self.subplot += 1
                self.subplot_axis = self.FIRST_AXIS
            else:
                self.subplot_axis += 1
            i0 = i1 + 1

        if not self.signals:
            self.add_signal('*')

        self.compile_reo()

    def gap_marker(self, previous: Coordinate, current: Coordinate) -> Coordinate | None:
        """Return a coordinate for inserting a ``None`` line break when the gap
        between ``previous`` and ``current`` exceeds ``break_time``.
        """
        if isinstance(previous, datetime.datetime):
            assert isinstance(current, datetime.datetime)
            if (current - previous).total_seconds() > self.break_time:
                return previous + datetime.timedelta(seconds=self.break_time / 2)
        else:
            assert not isinstance(current, datetime.datetime)
            # Relative seconds come from timedeltas. Discard floating-point
            # subtraction noise at the exact gap threshold.
            if round(current - previous, 6) > self.break_time:
                return previous + self.break_time / 2
        return None

    def add_signal(self, signal: str) -> None:
        if self.SEP_FMT in signal:
            signal, fmt = signal.split(self.SEP_FMT, 1)
            if fmt.startswith(self.FMT_STEM):
                fmt = fmt[len(self.FMT_STEM):]
                plt_func = 'stem'
            else:
                plt_func = 'plot'
        else:
            fmt = ''
            plt_func = 'plot'

        if self._ylabel:
            self._ylabel += self.YLABEL_SEP
        self._ylabel += signal

        signal = re.escape(signal)
        if self.SEP_SG not in signal:
            signal = self.WILDCARD_MANY + self.SEP_SG + signal
        signal = signal.replace(self.WILDCARD_MANY, '.*')
        signal = signal.replace(self.WILDCARD_ONE, '.')
        signal += '$'
        reo = re.compile(signal, self.re_flags)

        sgo = Signal(reo, self.subplot, self.subplot_axis, plt_func, fmt)
        self.signals.append(sgo)

    def compile_reo(self) -> None:
        self.reo = re.compile('|'.join(sg.reo.pattern for sg in self.signals), re.IGNORECASE)

    # ------- while reading data -------

    def add_value(self, signal: str, x: Coordinate, y: PlotValue) -> None:
        if not self.is_displayed_signal(signal):
            return

        graph = self.values.get(signal)
        if graph is None:
            graph = Graph()
            self.values[signal] = graph
        elif self.break_time > 0:
            marker = self.gap_marker(graph.x[-1], x)
            if marker is not None:
                graph.x.append(marker)
                graph.y.append(None)
        graph.x.append(x)
        graph.y.append(y)

    def is_displayed_signal(self, signal: str) -> re.Match[str] | None:
        return self.reo.match(signal)

    # ------- at end -------

    SUBPLOT_DIRECT_NAMES = ('title', 'ylabel')
    def plot(
        self,
        xlabel: str,
        x_invalid_syntax: list[Coordinate],
        x_unknown_frames: list[Coordinate],
        x_invalid_data: list[Coordinate],
    ) -> None:
        assert plt is not None
        self.default_xlabel = xlabel
        splot: Axes | None = None
        last_subplot = self.FIRST_SUBPLOT - 1
        last_axis = self.FIRST_AXIS - 1
        axis_format_uninitialized = True
        sorted_signal_names = sorted(self.values.keys())
        self.legend_handles: list[Artist] = []
        self.legend_labels: list[str] = []
        for sgo in self.signals:
            if sgo.subplot > last_subplot:
                if splot is None:
                    axes = None
                else:
                    axes = splot.axes
                    self.finish_subplot(splot, self.subplot_args[(last_subplot, last_axis)])

                splot = plt.subplot(self.subplot, 1, sgo.subplot, sharex=axes)

                last_subplot = sgo.subplot
                last_axis = sgo.axis
            elif sgo.axis > last_axis:
                assert splot is not None
                self.finish_axis(splot, self.subplot_args[(last_subplot, last_axis)])
                splot = splot.twinx()
                last_axis = sgo.axis

            assert splot is not None
            plotted = False
            for signal_name in sorted_signal_names:
                graph = self.values[signal_name]
                if not sgo.match(signal_name):
                    continue
                if graph.plotted_signal:
                    if not self.is_replotting_desired(sgo, graph.plotted_signal):
                        continue
                else:
                    graph.plotted_signal = sgo

                x = graph.x
                y = graph.y
                if axis_format_uninitialized and x:
                    # Relative timestamps are floats; line numbers are ints and
                    # absolute timestamps are datetimes, so only relative axes
                    # get timedelta formatting.
                    if isinstance(x[0], float):
                        assert splot.axes is not None
                        splot.axes.xaxis.set_major_formatter(lambda x,pos: str(datetime.timedelta(seconds=x)))
                    axis_format_uninitialized = False
                plt_func = getattr(splot, sgo.plt_func)
                if self.global_subplot_args.show_units and self.subplot_args[(sgo.subplot, sgo.axis)].show_units:
                    unit = self.get_signal_unit(signal_name)
                    if unit:
                        signal_name = f"{signal_name} [{unit}]"
                color = self.subplot_args[(sgo.subplot, sgo.axis)].color
                no_color = self.contains_no_color(sgo.fmt)
                groups: list[tuple[list[Coordinate], list[PlotValue | None]]]
                if any(isinstance(v, str) for v in y) and None in y:
                    # Matplotlib's string category axis rejects None, so drop
                    # break values for stem or split line plots into segments.
                    if sgo.plt_func == 'stem':
                        stem_y: list[PlotValue | None] = [str(yi) for yi in y if yi is not None]
                        groups = [(
                            [xi for xi, yi in zip(x, y, strict=True) if yi is not None],
                            stem_y,
                        )]
                    else:
                        groups = []
                        seg_x: list[Coordinate] = []
                        seg_y: list[PlotValue | None] = []
                        for xi, yi in [*zip(x, y, strict=True), (None, None)]:
                            if xi is not None and yi is not None:
                                seg_x.append(xi)
                                seg_y.append(str(yi))
                            elif seg_x:
                                groups.append((seg_x, seg_y))
                                seg_x, seg_y = [], []
                else:
                    groups = [(x, y)]

                kwargs = {'label': signal_name}
                for i, (seg_x, seg_y) in enumerate(groups):
                    container = plt_func(seg_x, seg_y, sgo.fmt, **kwargs)
                    if i == 0 and color is not None and no_color:
                        for line in container:
                            line.set_color(color)
                    if i == 0 and len(groups) > 1:
                        kwargs = {'color': container[0].get_color()} if no_color else {}
                plotted = True

            if not plotted:
                print(f"WARNING: signal {sgo.reo.pattern!r} with format {sgo.fmt!r} was not plotted.")

        assert splot is not None
        self.plot_error(splot, x_invalid_syntax, 'invalid syntax', self.COLOR_INVALID_SYNTAX)
        self.plot_error(splot, x_unknown_frames, 'unknown frames', self.COLOR_UNKNOWN_FRAMES)
        self.plot_error(splot, x_invalid_data, 'invalid data', self.COLOR_INVALID_DATA)
        self.finish_subplot(splot, self.subplot_args[(last_subplot, last_axis)])

    def finish_axis(self, splot: 'Axes', subplot_args: argparse.Namespace) -> None:
        kw = {key:val for key,val in vars(subplot_args).items() if val is not None and key in self.SUBPLOT_DIRECT_NAMES}
        for key in self.SUBPLOT_DIRECT_NAMES:
            if key not in kw:
                val = getattr(self.global_subplot_args, key)
                if val is not None:
                    kw[key] = val
        if kw:
            splot.set(**kw)

        if subplot_args.xlabel is not None:
            xlabel = subplot_args.xlabel
        elif self.global_subplot_args.xlabel is not None:
            xlabel = self.global_subplot_args.xlabel
        else:
            xlabel = self.default_xlabel
        splot.set_xlabel(xlabel)

        if subplot_args.ymin is None:
            subplot_args.ymin = self.global_subplot_args.ymin
        if subplot_args.ymax is None:
            subplot_args.ymax = self.global_subplot_args.ymax
        if subplot_args.ymin is not None or subplot_args.ymax is not None:
            assert splot.axes is not None
            splot.axes.set_ylim(subplot_args.ymin, subplot_args.ymax)

        if subplot_args.color is not None:
            splot.yaxis.label.set_color(subplot_args.color)
            splot.tick_params(axis='y', which='both', colors=subplot_args.color)

        handles, labels = splot.get_legend_handles_labels()
        self.legend_handles.extend(handles)
        self.legend_labels.extend(labels)

    def finish_subplot(self, splot: 'Axes', subplot_args: argparse.Namespace) -> None:
        self.finish_axis(splot, subplot_args)
        splot.legend(self.legend_handles, self.legend_labels)
        self.legend_handles = []
        self.legend_labels = []

    def contains_no_color(self, fmt: str) -> bool:
        for c in fmt:
            if c in PYPLOT_BASE_COLORS:
                return False
        return True

    def plot_error(
        self,
        splot: 'Axes',
        xs: list[Coordinate],
        label: str,
        color: str,
    ) -> None:
        if xs:
            label += f" ({len(xs)})"
            coords = iter(xs)
            splot.axvline(next(coords), color=color, linewidth=self.ERROR_LINEWIDTH, label=label)  # type: ignore[arg-type]
            for x in coords:
                splot.axvline(x, color=color, linewidth=self.ERROR_LINEWIDTH)  # type: ignore[arg-type]

    def is_replotting_desired(
        self,
        current_signal: 'Signal',
        previously_plotted_signal: 'Signal',
    ) -> bool:
        if current_signal.reo.pattern == previously_plotted_signal.reo.pattern:
            # if the user bothers to type out the same regex twice
            # it is probably intended to be plotted twice
            return True
        # if the user bothers to type out a complete signal name without wildcards
        # he/she probably means to plot this signal even if it has been plotted already
        # (a wildcard is an unescaped dot in the pattern)
        return '.' not in current_signal.reo.pattern.replace(self.SEP_SG, '')

    def get_signal_unit(self, signal_name: str) -> str | None:
        msg, signal = re.split(self.SEP_SG, signal_name)
        return self.dbase.get_message_by_name(msg).get_signal_by_name(signal).unit

class Signal:

    '''
    Stores meta information about signals to be plotted:
    - a regex matching all signals it refers to
    - the format how it should be plotted
    - the subplot in which to display the signal

    It does *not* store the values to be plotted.
    They are stored in Graph.
    Signal and Graph have a one-to-many-relationship.
    '''

    # ------- initialization -------

    def __init__(
        self, reo: "re.Pattern[str]",
        subplot: int,
        axis: int,
        plt_func: str,
        fmt: str,
    ) -> None:
        self.reo = reo
        self.subplot = subplot
        self.axis = axis
        self.plt_func = plt_func
        self.fmt = fmt

    # ------- while reading data -------

    def match(self, signal: str) -> re.Match[str] | None:
        return self.reo.match(signal)

class Graph:

    '''
    A container for the values to be plotted.
    The corresponding signal names are the keys in Signals.values.
    The format how to plot this data is stored in Signals.signals (a list of Signal objects).

    plotted_signal stores a Signal object with which this graph has been plotted already
    to avoid undesired replotting of the same data in case the user gives two regex
    matching the same signal, one more specific to match a certain signal with a special format
    and one more generic matching the rest with another format.
    '''

    __slots__ = ('plotted_signal', 'x', 'y')

    def __init__(self) -> None:
        self.x: list[Coordinate] = []
        self.y: list[PlotValue | None] = []
        self.plotted_signal: Signal | None = None


class RawDescriptionArgumentDefaultsHelpFormatter(
    argparse.RawDescriptionHelpFormatter, argparse.ArgumentDefaultsHelpFormatter):
    pass


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    '''
    Is called from ../__init__.py.
    It adds the options for this subprogram to the argparse parser.
    It sets the entry point for this subprogram by setting a default values for func.
    '''
    plot_parser = subparsers.add_parser(
        'plot',
        description=__doc__,
        formatter_class=RawDescriptionArgumentDefaultsHelpFormatter)
    plot_parser.add_argument(
        '-c', '--no-decode-choices',
        action='store_true',
        help='Do not convert scaled values to choice strings.')
    plot_parser.add_argument(
        '-e', '--encoding',
        help='File encoding of dbc file.')
    plot_parser.add_argument(
        '-m', '--frame-id-mask',
        type=Integer(0),
        help=('Only compare selected frame id bits to find the message in the '
              'database. By default the candump and database frame ids must '
              'be equal for a match.'))
    plot_parser.add_argument(
        '-I', '--case-sensitive',
        action='store_true',
        help='Match the signal names case sensitive.')
    plot_parser.add_argument(
        '-l', '--line-numbers',
        action='store_true',
        help='Use line numbers instead of time stamps on the horizontal axis (useful with `candump -td`).')
    plot_parser.add_argument(
        '-t', '--break-time',
        default=100,
        type=float,
        help=('If the time distance between two consecutive signals is longer than this value '
              'the line in the plot will be interrupted. The value is given in seconds '
              '(if timestamps are used) or input lines (if line numbers are used). '
              '-1 means infinite. '))

    plot_parser.add_argument(
        '--show-invalid-syntax',
        action='store_true',
        help='Show a marker for lines which could not be parsed. This implies -l.')
    plot_parser.add_argument(
        '--show-unknown-frames',
        action='store_true',
        help='Show a marker for messages which are not contained in the database file.')
    plot_parser.add_argument(
        '--show-invalid-data',
        action='store_true',
        help='Show a marker for messages with data which could not be parsed.')
    plot_parser.add_argument(
        '-s', '--show-errors',
        action='store_true',
        help='Show all error messages in the plot. This is an abbreviation for all --show-* options. This implies -l.')

    plot_parser.add_argument(
        '--ignore-invalid-syntax',
        action='store_true',
        help='Don\'t print an error message for lines which could not be parsed.')
    plot_parser.add_argument(
        '--ignore-unknown-frames',
        action='store_true',
        help='Don\'t print an error message for messages which are not contained in the database file.')
    plot_parser.add_argument(
        '--ignore-invalid-data',
        action='store_true',
        help='Don\'t print an error message for messages with data which could not be parsed.')
    plot_parser.add_argument(
        '-q', '--quiet',
        action='store_true',
        help='Don\'t print any error messages. This is an abbreviation for all --ignore-* options.')

    plot_parser.add_argument(
        '-o', '--output-file',
        help='A file to write the plot to instead of displaying it in a window.')

    plot_parser.add_argument(
        '-ss', '--start',
        help='A start time or line number. Everything before is ignored. '
             'This filters the lines/messages to be processed. It does *not* set the minimum value of the x-axis.')
    plot_parser.add_argument(
        '-to', '--stop',
        help='An end time or line number. Everything after is ignored. '
             'This filters the lines/messages to be processed. It does *not* set the maximum value of the x-axis.')

    plot_parser.add_argument(
        '--style',
        help='The matplotlib style to be used.')
    plot_parser.add_argument(
        '--list-styles',
        action='store_true',
        help='Print all available matplotlib styles without drawing a plot.')
    plot_parser.add_argument(
        '-ac', '--auto-color-ylabels',
        action='store_true',
        help='This is equivalent to applying --color C0 to the first y-axis, --color C1 to the second and so on.')
    plot_parser.add_argument(
        '--prune',
        action='store_true',
        help='Try to shorten the names of named signal choices.')
    plot_parser.add_argument(
        '--no-strict',
        action='store_true',
        help='Skip database consistency checks.')

    plot_parser.add_argument(
        'database',
        help='Database file.')
    plot_parser.add_argument(
        'signals',
        nargs='*',
        help='The signals to be plotted.')
    plot_parser.set_defaults(func=_do_decode)

    subplot_arggroup = plot_parser.add_argument_group('subplot arguments',
        '''\
The following options can be used to configure the subplots/axes.
If they shall apply to a specific subplot/axis they must be placed among the signals for that subplot/axis and a -- must mark the end of the global optional arguments.
Otherwise they are used as default value for each subplot/axis.
''')
    add_subplot_options(subplot_arggroup)

def add_subplot_options(arg_group: argparse._ActionsContainer) -> argparse._ActionsContainer:
    arg_group.add_argument('--title')
    arg_group.add_argument('--color',
        help='The color to be used for the y-label and the signals (unless a different color is given for the signal). '
             'All string formats explained in the following link are allowed: https://matplotlib.org/tutorials/colors/colors.html')
    arg_group.add_argument('--xlabel')
    arg_group.add_argument('--ylabel')
    arg_group.add_argument('--ymin', type=float)
    arg_group.add_argument('--ymax', type=float)
    arg_group.add_argument(
        '--no-units',
        dest='show_units',
        action='store_false',
        help='Do not show units in legend labels.')
    return arg_group
