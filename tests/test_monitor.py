import argparse
import traceback
import unittest

try:
    import curses
    have_curses = True
except (ImportError, ModuleNotFoundError):
    # on windows, the batteries for the curses package are not
    # included by default (there is a "windows-curses" package
    # available, though)
    have_curses = False

from unittest.mock import Mock, call, patch

import can

if have_curses:
    from cantools.subparsers.monitor import Monitor


class Args(argparse.Namespace):

    def __init__(self,
                 database,
                 single_line=False):
        kwargs = {
            "database": database,
            "encoding": None,
            "frame_id_mask": None,
            "prune": False,
            "no_strict": False,
            "single_line": single_line,
            "fd": False,
            "channel": 'vcan0',
            "filter_regex": '',
            "interface": "socketcan",
            "bitrate": None,
            "bus_kwargs": [],
        }
        super().__init__(**kwargs)


class StdScr:

    def __init__(self, user_input=None, resolution=None):
        if resolution is None:
            resolution = [(30, 64)]

        self.getmaxyx = Mock(side_effect=resolution)
        self.nodelay = Mock()
        self.clear = Mock()
        self.addstr = Mock()
        self.refresh = Mock()
        self.keypad = Mock()
        self.erase = Mock()

        if user_input is None:
            user_input = ['q']

        self.getkey = Mock(side_effect=user_input)
        self.move = Mock()

@unittest.skipIf(not have_curses,
                 "The curses module is not available on your system")
class CanToolsMonitorTest(unittest.TestCase):

    maxDiff = None

    color_pair_side_effect = [ "default", "green", "cyan", "cyan inverted" ]

    def setUp(self):
        sleep_patcher = patch('cantools.subparsers.monitor.time.sleep')
        sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def assert_called(self, mock, expected, verbose=False):
        try:
            self.assertEqual(mock.call_args_list, expected)
        except AssertionError:
            if verbose:
                nl = ",\n "
                print(f"Assertion failed:")
                print(f"Expected: {nl.join(str(x) for x in expected)}")
                print(f"Got: {nl.join(str(x) for x in mock.call_args_list)}")
                print("Traceback:")
                traceback.print_stack()
            raise

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_immediate_quit(self,
                            use_default_colors,
                            curs_set,
                            init_pair,
                            is_term_resized,
                            color_pair,
                            _create_bus,
                            notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/motohawk.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.run(1)

        # Check mocks.
        self.assert_called(use_default_colors, [call()])
        self.assert_called(curs_set, [call(False)])
        self.assert_called(
            init_pair,
            [
                call(1, curses.COLOR_BLACK, curses.COLOR_GREEN),
                call(2, curses.COLOR_BLACK, curses.COLOR_CYAN),
                call(3, curses.COLOR_CYAN, curses.COLOR_BLACK)
            ])
        self.assert_called(color_pair, [call(1), call(2)])
        self.assert_called(_create_bus, [call(args)])
        self.assert_called(
            stdscr.addstr,
            [
                call(0,
                     0,
                     'Received: 0, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(29,
                     0,
                     'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_can_fd(self,
                    use_default_colors,
                    curs_set,
                    init_pair,
                    is_term_resized,
                    color_pair,
                    _create_bus,
                    notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/motohawk.dbc')
        args.fd = True
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.run(1)

        # Check mocks.
        self.assert_called(_create_bus, [call(args)])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_display_one_frame(self,
                               _use_default_colors,
                               _curs_set,
                               _init_pair,
                               is_term_resized,
                               color_pair,
                               _create_bus,
                               _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/motohawk.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29,
                     0,
                     'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_display_one_frame_single_line(self,
                                           _use_default_colors,
                                           _curs_set,
                                           _init_pair,
                                           is_term_resized,
                                           color_pair,
                                           _create_bus,
                                           _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/motohawk.dbc',
                    single_line=True)
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2,
                     0,
                     "       0.000  ExampleMessage(Enable: Enabled, "
                     "AverageRadius: 3.2 m, Temperature: 250.55 degK)"),
                call(29,
                     0,
                     'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_reject_muxed_data_invalid_mux_index(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/msxii_system_can.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x24\x00\x98\x98\x0b\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 1'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  BATTERY_VT(undecoded, expected multiplexer id 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34 or 35, but got 36: 0x240098980b00)'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_display_muxed_data(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/msxii_system_can.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x00\x00\x98\x98\x0b\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=0('),
                call(3, 0, "                  BATTERY_VT_INDEX: 0,"),
                call(4, 0, '                  MODULE_VOLTAGE_00: 39064,'),
                call(5, 0, '                  MODULE_TEMP_00: 11'),
                call(6, 0, '              )'),
                call(29,
                     0,
                     'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_display_muxed_data_single_line(self,
                                            _use_default_colors,
                                            _curs_set,
                                            _init_pair,
                                            is_term_resized,
                                            color_pair,
                                            _create_bus,
                                            _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/msxii_system_can.dbc',
                    single_line=True)
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x00\x00\x98\x98\x0b\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2,
                     0,
                     "       0.000  BATTERY_VT :: BATTERY_VT_INDEX=0(BATTERY_VT_INDEX: 0, "
                     "MODULE_VOLTAGE_00: 39064, MODULE_TEMP_00: 11)"),
                call(29,
                     0,
                     'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_display_muxed_data_multiple_single_line(self,
                                                     _use_default_colors,
                                                     _curs_set,
                                                     _init_pair,
                                                     is_term_resized,
                                                     color_pair,
                                                     _create_bus,
                                                     _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/multiplex_2.dbc',
                    single_line=True)
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=0xc00fefe,
            is_extended_id=True,
            data=b'\x00\x00\x00\x00\x02\x00\x00\x00',
            timestamp=0.0))
        monitor.on_message_received(can.Message(
            arbitration_id=0xc00fefe,
            is_extended_id=True,
            data=b'\x00\x00\x00\x00\x01\x00\x00\x00',
            timestamp=1.0))
        monitor.on_message_received(can.Message(
            arbitration_id=0xc00fefe,
            is_extended_id=True,
            data=b'\x01\x00\x00\x00\x01\x00\x00\x00',
            timestamp=2.0))
        monitor.on_message_received(can.Message(
            arbitration_id=0xc00fefe,
            is_extended_id=True,
            data=b'\x20\x00\x00\x00\x01\x00\x00\x00',
            timestamp=3.0))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 4, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2,
                     0,
                     "       1.000  Extended :: S0=0 :: S1=0 :: S6=1(S0: 0, S1: 0, S2: 0, S3: 0, S6: 1, S7: 0)"),
                call(3,
                     0,
                     "       0.000  Extended :: S0=0 :: S1=0 :: S6=2(S0: 0, S1: 0, S2: 0, S3: 0, S6: 2, S8: 0)"),
                call(4,
                     0,
                     "       3.000  Extended :: S0=0 :: S1=2 :: S6=1(S0: 0, S1: 2, S4: 0, S6: 1, S7: 0)"),
                call(5,
                     0,
                     "       2.000  Extended :: S0=1 :: S1=0 :: S6=1(S0: 1, S5: 0, S6: 1, S7: 0)"),
                call(29,
                     0,
                     'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_display_one_frame_input_twice(self,
                                           _use_default_colors,
                                           _curs_set,
                                           _init_pair,
                                           is_term_resized,
                                           color_pair,
                                           _create_bus,
                                           _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/motohawk.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00',
            timestamp=1.0))
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xd0\x00\x00\x00\x00\x00',
            timestamp=2.1))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       1.100  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.54 degK'),
                call(6, 0, '              )'),
                call(29,
                     0,
                     'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_filter(self,
                    _use_default_colors,
                    _curs_set,
                    _init_pair,
                    is_term_resized,
                    color_pair,
                    _create_bus,
                    _notifier):
        # Prepare mocks.
        stdscr = StdScr(user_input=[
            'f', 'Y', '[', '\b', '\n', 'f', '\b', 'E', 'X', '\n', 'q'
        ])
        args = Args('tests/files/dbc/motohawk.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                # No filter.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # 'f' pressed.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'Filter regex: ', 'cyan'),
                call(29, 14, ' ', 'cyan inverted'),
                call(29, 15, '                                                 ', 'cyan'),

                # No match on 'Y'.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: Y'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(29, 0, 'Filter regex: Y', 'cyan'),
                call(29, 15, ' ', 'cyan inverted'),
                call(29, 16, '                                                ', 'cyan'),

                # Invalid filter 'Y['.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: Y['),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'Filter regex: Y[', 'cyan'),
                call(29, 16, ' ', 'cyan inverted'),
                call(29, 17, '                                               ', 'cyan'),

                # No match on 'Y'.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: Y'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(29, 0, 'Filter regex: Y', 'cyan'),
                call(29, 15, ' ', 'cyan inverted'),
                call(29, 16, '                                                ', 'cyan'),

                # Hit enter to hide filter prompt.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: Y'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # 'f' pressed again.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: Y'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(29, 0, 'Filter regex: Y', 'cyan'),
                call(29, 15, ' ', 'cyan inverted'),
                call(29, 16, '                                                ', 'cyan'),

                # Backspace.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'Filter regex: ', 'cyan'),
                call(29, 14, ' ', 'cyan inverted'),
                call(29, 15, '                                                 ', 'cyan'),

                # Match on 'E'.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: E'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'Filter regex: E', 'cyan'),
                call(29, 15, ' ', 'cyan inverted'),
                call(29, 16, '                                                ', 'cyan'),

                # Match 'x' with uppercase 'X'
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: EX'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'Filter regex: EX', 'cyan'),
                call(29, 16, ' ', 'cyan inverted'),
                call(29, 17, '                                               ', 'cyan'),

                # Hit enter to hide filter.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: EX'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_filter_backspace(self,
                              _use_default_colors,
                              _curs_set,
                              _init_pair,
                              is_term_resized,
                              color_pair,
                              _create_bus,
                              _notifier):
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        for backspace in ['KEY_BACKSPACE', '\b', '\x7f']:
            with self.subTest(backspace=backspace):
                stdscr = StdScr(user_input=['f', 'E', 'X', backspace, '\n', 'q'])
                monitor = Monitor(stdscr, Args('tests/files/dbc/motohawk.dbc'))
                monitor.run(1)

                self.assertEqual(stdscr.addstr.call_args_list[-3],
                                 call(0, 0, 'Received: 0, Discarded: 0, Errors: 0, Filter: E'))

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_filter_signal(self,
                    _use_default_colors,
                    _curs_set,
                    _init_pair,
                    is_term_resized,
                    color_pair,
                    _create_bus,
                    _notifier):
        # Prepare mocks.
        stdscr = StdScr(user_input=[
            'f', 'f', 'a', '\n', 'q'
        ])
        args = Args('tests/files/dbc/foobar.dbc')
        args.fd = True
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=74544,
            is_extended_id=True,
            data=b'\x00\x00\x00\x00\x00\x00\x00\x00'))
        monitor.on_message_received(can.Message(
            arbitration_id=74545,
            is_extended_id=True,
            data=b'\x00\x00\x00\x00\x00'))
        monitor.on_message_received(can.Message(
            arbitration_id=74546,
            is_extended_id=True,
            data=b'\x00\x00\x00\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 3, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  Bar('),
                call(3, 0, '                  Binary32: 0.0'),
                call(4, 0, '              )'),
                call(5, 0, '       0.000  Foo('),
                call(6, 0, '                  Foo: 250.0 degK,'),
                call(7, 0, '                  Bar: 0.0 m'),
                call(8, 0, '              )'),
                call(9, 0, '       0.000  Fum('),
                call(10, 0, '                  Fum: 0,'),
                call(11, 0, '                  Fam: Disabled'),
                call(12, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # 'f' pressed to start filtering
                call(0, 0, 'Received: 3, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  Bar('),
                call(3, 0, '                  Binary32: 0.0'),
                call(4, 0, '              )'),
                call(5, 0, '       0.000  Foo('),
                call(6, 0, '                  Foo: 250.0 degK,'),
                call(7, 0, '                  Bar: 0.0 m'),
                call(8, 0, '              )'),
                call(9, 0, '       0.000  Fum('),
                call(10, 0, '                  Fum: 0,'),
                call(11, 0, '                  Fam: Disabled'),
                call(12, 0, '              )'),
                call(29, 0, 'Filter regex: ', 'cyan'),
                call(29, 14, ' ', 'cyan inverted'),
                call(29, 15, '                                                 ', 'cyan'),

                # Match on 'f'
                call(0, 0, 'Received: 3, Discarded: 0, Errors: 0, Filter: f'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  Foo('),
                call(3, 0, '                  Foo: 250.0 degK,'),
                call(4, 0, '                  Bar: 0.0 m'),
                call(5, 0, '              )'),
                call(6, 0, '       0.000  Fum('),
                call(7, 0, '                  Fum: 0,'),
                call(8, 0, '                  Fam: Disabled'),
                call(9, 0, '              )'),
                call(29, 0, 'Filter regex: f', 'cyan'),
                call(29, 15, ' ', 'cyan inverted'),
                call(29, 16, '                                                ', 'cyan'),

                # Match on 'fa'
                call(0, 0, 'Received: 3, Discarded: 0, Errors: 0, Filter: fa'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  Fum('),
                call(3, 0, '                  Fam: Disabled'),
                call(4, 0, '              )'),
                call(29, 0, 'Filter regex: fa', 'cyan'),
                call(29, 16, ' ', 'cyan inverted'),
                call(29, 17, '                                               ', 'cyan'),

                # Enter
                call(0, 0, 'Received: 3, Discarded: 0, Errors: 0, Filter: fa'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  Fum('),
                call(3, 0, '                  Fam: Disabled'),
                call(4, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_filter_muxed_signal(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr(user_input=[
            'f', 'E', '_', '0', '1', '\n', 'q'
        ])
        args = Args('tests/files/dbc/msxii_system_can.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x00\x00\x98\x98\x0b\x00'))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x01\x00\x98\x98\x0b\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=0('),
                call(3, 0, '                  BATTERY_VT_INDEX: 0,'),
                call(4, 0, '                  MODULE_VOLTAGE_00: 39064,'),
                call(5, 0, '                  MODULE_TEMP_00: 11'),
                call(6, 0, '              )'),
                call(7, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=1('),
                call(8, 0, '                  BATTERY_VT_INDEX: 1,'),
                call(9, 0, '                  MODULE_VOLTAGE_01: 39064,'),
                call(10, 0, '                  MODULE_TEMP_01: 11'),
                call(11, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # 'f' pressed to start filtering
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=0('),
                call(3, 0, '                  BATTERY_VT_INDEX: 0,'),
                call(4, 0, '                  MODULE_VOLTAGE_00: 39064,'),
                call(5, 0, '                  MODULE_TEMP_00: 11'),
                call(6, 0, '              )'),
                call(7, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=1('),
                call(8, 0, '                  BATTERY_VT_INDEX: 1,'),
                call(9, 0, '                  MODULE_VOLTAGE_01: 39064,'),
                call(10, 0, '                  MODULE_TEMP_01: 11'),
                call(11, 0, '              )'),
                call(29, 0, 'Filter regex: ', 'cyan'),
                call(29, 14, ' ', 'cyan inverted'),
                call(29, 15, '                                                 ', 'cyan'),

                # Match on 'E'
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0, Filter: E'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=0('),
                call(3, 0, '                  BATTERY_VT_INDEX: 0,'),
                call(4, 0, '                  MODULE_VOLTAGE_00: 39064,'),
                call(5, 0, '                  MODULE_TEMP_00: 11'),
                call(6, 0, '              )'),
                call(7, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=1('),
                call(8, 0, '                  BATTERY_VT_INDEX: 1,'),
                call(9, 0, '                  MODULE_VOLTAGE_01: 39064,'),
                call(10, 0, '                  MODULE_TEMP_01: 11'),
                call(11, 0, '              )'),
                call(29, 0, 'Filter regex: E', 'cyan'),
                call(29, 15, ' ', 'cyan inverted'),
                call(29, 16, '                                                ', 'cyan'),

                # Match on 'E_'
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0, Filter: E_'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=0('),
                call(3, 0, '                  MODULE_VOLTAGE_00: 39064,'),
                call(4, 0, '                  MODULE_TEMP_00: 11'),
                call(5, 0, '              )'),
                call(6, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=1('),
                call(7, 0, '                  MODULE_VOLTAGE_01: 39064,'),
                call(8, 0, '                  MODULE_TEMP_01: 11'),
                call(9, 0, '              )'),
                call(29, 0, 'Filter regex: E_', 'cyan'),
                call(29, 16, ' ', 'cyan inverted'),
                call(29, 17, '                                               ', 'cyan'),

                # Match on 'E_0'
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0, Filter: E_0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=0('),
                call(3, 0, '                  MODULE_VOLTAGE_00: 39064'),
                call(4, 0, '              )'),
                call(5, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=1('),
                call(6, 0, '                  MODULE_VOLTAGE_01: 39064'),
                call(7, 0, '              )'),
                call(29, 0, 'Filter regex: E_0', 'cyan'),
                call(29, 17, ' ', 'cyan inverted'),
                call(29, 18, '                                              ', 'cyan'),

                # Match on 'E_01'
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0, Filter: E_01'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=1('),
                call(3, 0, '                  MODULE_VOLTAGE_01: 39064'),
                call(4, 0, '              )'),
                call(29, 0, 'Filter regex: E_01', 'cyan'),
                call(29, 18, ' ', 'cyan inverted'),
                call(29, 19, '                                             ', 'cyan'),

                # Enter
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0, Filter: E_01'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=1('),
                call(3, 0, '                  MODULE_VOLTAGE_01: 39064'),
                call(4, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_filter_container_signal(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr(user_input=[
            'f', 'e', '3', '_', 'c', '\n', 'q'
        ])
        args = Args('tests/files/arxml/system-4.2.arxml')
        args.no_strict = True
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=102,
            is_extended_id=False,
            data=b'\x0A\x0B\x0C\x09\xE2\xD8\x7F\xD6\x00\x86\xB2\x65\x4F\x1D\x2E\x3F\x07\xC0\x00\x5C\x84\x00\x00\x00\x01\x02\x03\x04\x7A\x0E\x00\x00\x04\x05\x06\x06\x2D\x04\x00\x00\x76\x03\x07\x08\x09\x0A\xC6\xEA\x00\x00\x00\x00\x00\x00\x00\x00'))
        monitor.run(1)


        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  OneToContainThemAll('),
                call(3, 0, '                  message1,'),
                call(4, 0, '                  message2,'),
                call(5, 0, '                  message3,'),
                call(6, 0, '                  message3_secured,'),
                call(7, 0, '                  multiplexed_message'),
                call(8, 0, '              )'),
                call(9, 0, '       0.000  OneToContainThemAll :: message1('),
                call(10, 0, '                  message1_SeqCounter: 55522,'),
                call(11, 0, '                  message1_CRC: 54911,'),
                call(12, 0, '                  signal6: zero,'),
                call(13, 0, '                  signal1: 0 m,'),
                call(14, 0, '                  signal5: 3853682176.0'),
                call(15, 0, '              )'),
                call(16, 0, '       0.000  OneToContainThemAll :: message2('),
                call(17, 0, '                  signal3: 3,'),
                call(18, 0, '                  signal2: 279,'),
                call(19, 0, '                  signal4: two'),
                call(20, 0, '              )'),
                call(21, 0, '       0.000  OneToContainThemAll :: message3('),
                call(22, 0, '                  message3_CRC: 122,'),
                call(23, 0, '                  message3_SeqCounter: 14'),
                call(24, 0, '              )'),
                call(25, 0, '       0.000  OneToContainThemAll :: message3_secured('),
                call(26, 0, '                  message3_CRC: 45,'),
                call(27, 0, '                  message3_SeqCounter: 4,'),
                call(28, 0, '                  message3_secured_Freshness: 29,'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # 'f' pressed to start filtering
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  OneToContainThemAll('),
                call(3, 0, '                  message1,'),
                call(4, 0, '                  message2,'),
                call(5, 0, '                  message3,'),
                call(6, 0, '                  message3_secured,'),
                call(7, 0, '                  multiplexed_message'),
                call(8, 0, '              )'),
                call(9, 0, '       0.000  OneToContainThemAll :: message1('),
                call(10, 0, '                  message1_SeqCounter: 55522,'),
                call(11, 0, '                  message1_CRC: 54911,'),
                call(12, 0, '                  signal6: zero,'),
                call(13, 0, '                  signal1: 0 m,'),
                call(14, 0, '                  signal5: 3853682176.0'),
                call(15, 0, '              )'),
                call(16, 0, '       0.000  OneToContainThemAll :: message2('),
                call(17, 0, '                  signal3: 3,'),
                call(18, 0, '                  signal2: 279,'),
                call(19, 0, '                  signal4: two'),
                call(20, 0, '              )'),
                call(21, 0, '       0.000  OneToContainThemAll :: message3('),
                call(22, 0, '                  message3_CRC: 122,'),
                call(23, 0, '                  message3_SeqCounter: 14'),
                call(24, 0, '              )'),
                call(25, 0, '       0.000  OneToContainThemAll :: message3_secured('),
                call(26, 0, '                  message3_CRC: 45,'),
                call(27, 0, '                  message3_SeqCounter: 4,'),
                call(28, 0, '                  message3_secured_Freshness: 29,'),
                call(29, 0, 'Filter regex: ', 'cyan'),
                call(29, 14, ' ', 'cyan inverted'),
                call(29, 15, '                                                 ', 'cyan'),

                # Match on 'e'
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: e'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  OneToContainThemAll('),
                call(3, 0, '                  message1,'),
                call(4, 0, '                  message2,'),
                call(5, 0, '                  message3,'),
                call(6, 0, '                  message3_secured,'),
                call(7, 0, '                  multiplexed_message'),
                call(8, 0, '              )'),
                call(9, 0, '       0.000  OneToContainThemAll :: message1('),
                call(10, 0, '                  message1_SeqCounter: 55522,'),
                call(11, 0, '                  message1_CRC: 54911,'),
                call(12, 0, '                  signal6: zero,'),
                call(13, 0, '                  signal1: 0 m,'),
                call(14, 0, '                  signal5: 3853682176.0'),
                call(15, 0, '              )'),
                call(16, 0, '       0.000  OneToContainThemAll :: message2('),
                call(17, 0, '                  signal3: 3,'),
                call(18, 0, '                  signal2: 279,'),
                call(19, 0, '                  signal4: two'),
                call(20, 0, '              )'),
                call(21, 0, '       0.000  OneToContainThemAll :: message3('),
                call(22, 0, '                  message3_CRC: 122,'),
                call(23, 0, '                  message3_SeqCounter: 14'),
                call(24, 0, '              )'),
                call(25, 0, '       0.000  OneToContainThemAll :: message3_secured('),
                call(26, 0, '                  message3_CRC: 45,'),
                call(27, 0, '                  message3_SeqCounter: 4,'),
                call(28, 0, '                  message3_secured_Freshness: 29,'),
                call(29, 0, 'Filter regex: e', 'cyan'),
                call(29, 15, ' ', 'cyan inverted'),
                call(29, 16, '                                                ', 'cyan'),

                # Match on 'e3'
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: e3'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  OneToContainThemAll('),
                call(3, 0, '                  message1,'),
                call(4, 0, '                  message2,'),
                call(5, 0, '                  message3,'),
                call(6, 0, '                  message3_secured,'),
                call(7, 0, '                  multiplexed_message'),
                call(8, 0, '              )'),
                call(9, 0, '       0.000  OneToContainThemAll :: message3('),
                call(10, 0, '                  message3_CRC: 122,'),
                call(11, 0, '                  message3_SeqCounter: 14'),
                call(12, 0, '              )'),
                call(13, 0, '       0.000  OneToContainThemAll :: message3_secured('),
                call(14, 0, '                  message3_CRC: 45,'),
                call(15, 0, '                  message3_SeqCounter: 4,'),
                call(16, 0, '                  message3_secured_Freshness: 29,'),
                call(17, 0, '                  message3_secured_Authenticator: 515'),
                call(18, 0, '              )'),
                call(29, 0, 'Filter regex: e3', 'cyan'),
                call(29, 16, ' ', 'cyan inverted'),
                call(29, 17, '                                               ', 'cyan'),

                # Match on 'e3_'
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: e3_'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  OneToContainThemAll('),
                call(3, 0, '                  message1,'),
                call(4, 0, '                  message2,'),
                call(5, 0, '                  message3,'),
                call(6, 0, '                  message3_secured,'),
                call(7, 0, '                  multiplexed_message'),
                call(8, 0, '              )'),
                call(9, 0, '       0.000  OneToContainThemAll :: message3('),
                call(10, 0, '                  message3_CRC: 122,'),
                call(11, 0, '                  message3_SeqCounter: 14'),
                call(12, 0, '              )'),
                call(13, 0, '       0.000  OneToContainThemAll :: message3_secured('),
                call(14, 0, '                  message3_CRC: 45,'),
                call(15, 0, '                  message3_SeqCounter: 4,'),
                call(16, 0, '                  message3_secured_Freshness: 29,'),
                call(17, 0, '                  message3_secured_Authenticator: 515'),
                call(18, 0, '              )'),
                call(29, 0, 'Filter regex: e3_', 'cyan'),
                call(29, 17, ' ', 'cyan inverted'),
                call(29, 18, '                                              ', 'cyan'),

                # Match on 'e3_c'
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: e3_c'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  OneToContainThemAll :: message3('),
                call(3, 0, '                  message3_CRC: 122'),
                call(4, 0, '              )'),
                call(5, 0, '       0.000  OneToContainThemAll :: message3_secured('),
                call(6, 0, '                  message3_CRC: 45'),
                call(7, 0, '              )'),
                call(29, 0, 'Filter regex: e3_c', 'cyan'),
                call(29, 18, ' ', 'cyan inverted'),
                call(29, 19, '                                             ', 'cyan'),

                # Enter
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0, Filter: e3_c'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  OneToContainThemAll :: message3('),
                call(3, 0, '                  message3_CRC: 122'),
                call(4, 0, '              )'),
                call(5, 0, '       0.000  OneToContainThemAll :: message3_secured('),
                call(6, 0, '                  message3_CRC: 45'),
                call(7, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_container_multiplex(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/arxml/system-4.2.arxml')
        args.no_strict = True
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        # OneToContainThemAll with message1 and multiplexed SELECT_HELLO
        monitor.on_message_received(can.Message(
            arbitration_id=102,
            is_extended_id=False,
            data=b'\n\x0b\x0c\t{\x00\xc8\x01\x01\x00\x00\xa0@\x07\x08\t\n\x11\x02\x00\x00\x00\x00\x00\x00\x00\x00'))
        # OneToContainThemAll with message1 and multiplexed SELECT_WORLD
        monitor.on_message_received(can.Message(
            arbitration_id=102,
            is_extended_id=False,
            timestamp=10,
            data=b'\n\x0b\x0c\tA\x01\x8e\x02\x00\x00\x00\x80@\x07\x08\t\nQ\x02\x00\x00\x00\x00\x00\x00\x00\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '      10.000  OneToContainThemAll('),
                call(3, 0, '                  message1,'),
                call(4, 0, '                  multiplexed_message'),
                call(5, 0, '              )'),
                call(6, 0, '      10.000  OneToContainThemAll :: message1('),
                call(7, 0, '                  message1_SeqCounter: 321,'),
                call(8, 0, '                  message1_CRC: 654,'),
                call(9, 0, '                  signal6: zero,'),
                call(10, 0, '                  signal1: 0 m,'),
                call(11, 0, '                  signal5: 4.0'),
                call(12, 0, '              )'),
                call(13, 0, '       0.000  OneToContainThemAll :: multiplexed_message :: OneToContainThemAll_selector1=SELECT_HELLO('),
                call(14, 0, '                  MultiplexedStatic: 1,'),
                call(15, 0, '                  Hello: 2,'),
                call(16, 0, '                  OneToContainThemAll_selector1: SELECT_HELLO,'),
                call(17, 0, '                  MultiplexedStatic2: 2'),
                call(18, 0, '              )'),
                call(19, 0, '      10.000  OneToContainThemAll :: multiplexed_message :: OneToContainThemAll_selector1=SELECT_WORLD('),
                call(20, 0, '                  MultiplexedStatic: 1,'),
                call(21, 0, '                  World2: 0,'),
                call(22, 0, '                  World1: 1,'),
                call(23, 0, '                  OneToContainThemAll_selector1: SELECT_WORLD,'),
                call(24, 0, '                  MultiplexedStatic2: 2'),
                call(25, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_container_undecoded(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/arxml/system-4.2.arxml')
        args.no_strict = True
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        # OneToContainThemAll with message1 and an unknown contained message
        monitor.on_message_received(can.Message(
            arbitration_id=102,
            is_extended_id=False,
            data=b'\n\x0b\x0c\t{\x00\xc8\x01\x04V\x0eI@\xdd\xee\xff\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  OneToContainThemAll('),
                call(3, 0, '                  message1,'),
                call(4, 0, '                  0xddeeff'),
                call(5, 0, '              )'),
                call(6, 0, '       0.000  OneToContainThemAll :: 0xddeeff('),
                call(7, 0, '                  undecoded: <empty>'),
                call(8, 0, '              )'),
                call(9, 0, '       0.000  OneToContainThemAll :: message1('),
                call(10, 0, '                  message1_SeqCounter: 123,'),
                call(11, 0, '                  message1_CRC: 456,'),
                call(12, 0, '                  signal6: zero,'),
                call(13, 0, '                  signal1: 5 m,'),
                call(14, 0, '                  signal5: 3.1414999961853027'),
                call(15, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_container_undecodable_contained_message(self,
                                                     _use_default_colors,
                                                     _curs_set,
                                                     _init_pair,
                                                     is_term_resized,
                                                     color_pair,
                                                     _create_bus,
                                                     _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/arxml/system-4.2.arxml', single_line=True)
        args.no_strict = True
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        # OneToContainThemAll with 2 of the 9 bytes of message1
        monitor.on_message_received(can.Message(
            arbitration_id=102,
            is_extended_id=False,
            data=b'\n\x0b\x0c\x02\x01\x02'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  OneToContainThemAll(message1)'),
                call(3, 0, '       0.000  OneToContainThemAll :: message1(undecoded: 0x0102)'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_container_multiplex_singleline(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/arxml/system-4.2.arxml')
        args.no_strict = True
        args.single_line = True
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        # OneToContainThemAll with message1 and multiplexed SELECT_HELLO
        monitor.on_message_received(can.Message(
            arbitration_id=102,
            is_extended_id=False,
            data=b'\n\x0b\x0c\t{\x00\xc8\x01\x01\x00\x00\xa0@\x07\x08\t\n\x11\x02\x00\x00\x00\x00\x00\x00\x00\x00'))
        # OneToContainThemAll with message1 and multiplexed SELECT_WORLD
        monitor.on_message_received(can.Message(
            arbitration_id=102,
            is_extended_id=False,
            timestamp=10,
            data=b'\n\x0b\x0c\tA\x01\x8e\x02\x00\x00\x00\x80@\x07\x08\t\nQ\x02\x00\x00\x00\x00\x00\x00\x00\x00'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '      10.000  OneToContainThemAll(message1, multiplexed_message)'),
                call(3, 0, '      10.000  OneToContainThemAll :: message1(message1_SeqCounter: 321, message1_CRC: 654, signal6: zero, signal1: 0 m, signal5: 4.0)'),
                call(4, 0, '       0.000  OneToContainThemAll :: multiplexed_message :: OneToContainThemAll_selector1=SELECT_HELLO(MultiplexedStatic: 1, Hello: 2, OneToContainThemAll_selector1: SELECT_HELLO, MultiplexedStatic2: 2)'),
                call(5, 0, '      10.000  OneToContainThemAll :: multiplexed_message :: OneToContainThemAll_selector1=SELECT_WORLD(MultiplexedStatic: 1, World2: 0, World1: 1, OneToContainThemAll_selector1: SELECT_WORLD, MultiplexedStatic2: 2)'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_reset(self,
                   _use_default_colors,
                   _curs_set,
                   _init_pair,
                   is_term_resized,
                   color_pair,
                   _create_bus,
                   _notifier):
        # Prepare mocks.
        stdscr = StdScr(user_input=[
            'f', 'E', '\n', 'p', ' ', 'r', 'f', '\n', 'q'
        ])
        args = Args('tests/files/dbc/motohawk.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00',
            timestamp=3))

        # Discarded.
        monitor.on_message_received(can.Message(
            arbitration_id=497,
            is_extended_id=False,
            data=b'\xc0\x06\xb0\x00\x00\x00\x00\x00',
            timestamp=6))

        monitor.tick(1)
        monitor.tick(1)
        monitor.tick(1)

        # Input another before pause.
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xc0\x00\x00\x00\x00\x00',
            timestamp=7))

        monitor.tick(1)

        # Input when paused. Will not be displayed.
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xd0\x00\x00\x00\x00\x00',
            timestamp=10))

        monitor.tick(1)
        monitor.tick(1)
        monitor.tick(1)

        # Input after reset.
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\x00\x00\x00\x00\x00\x00',
            timestamp=11))

        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                # One ok and one with bad frame id.
                call(0, 0, 'Received: 2, Discarded: 1, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # 'f' pressed.
                call(0, 0, 'Received: 2, Discarded: 1, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'Filter regex: ', 'cyan'),
                call(29, 14, ' ', 'cyan inverted'),
                call(29, 15, '                                                 ', 'cyan'),

                # 'E' pressed.
                call(0, 0, 'Received: 2, Discarded: 1, Errors: 0, Filter: E'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'Filter regex: E', 'cyan'),
                call(29, 15, ' ', 'cyan inverted'),
                call(29, 16, '                                                ', 'cyan'),

                # '\n' pressed.
                call(0, 0, 'Received: 3, Discarded: 1, Errors: 0, Filter: E'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       4.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.54 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # 'p' pressed. Input frame not displayed.

                # 'r' pressed.
                call(0, 0, 'Received: 0, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # Input after reset. 'f' pressed.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.48 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'Filter regex: ', 'cyan'),
                call(29, 14, ' ', 'cyan inverted'),
                call(29, 15, '                                                 ', 'cyan'),

                # '\n' pressed.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.48 degK'),
                call(6, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')

                # 'q' pressed, no redraw.
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_reset_forgets_old_messages(self,
                                        _use_default_colors,
                                        _curs_set,
                                        _init_pair,
                                        is_term_resized,
                                        color_pair,
                                        _create_bus,
                                        _notifier):
        # Prepare mocks.
        stdscr = StdScr(user_input=['r', 'f', 'E', '\n'])
        args = Args('tests/files/dbc/motohawk.dbc')
        args.filter_regex = 'Temperature'
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        good = can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00')
        too_short = can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0')

        monitor = Monitor(stdscr, args)
        monitor.on_message_received(good)
        monitor.on_message_received(too_short)
        monitor.tick(1)

        # 'r' was pressed.
        stdscr.addstr.reset_mock()
        monitor.tick(1)
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 0, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

        # A new filter does not bring back messages from before the reset.
        monitor.tick(2)
        stdscr.addstr.reset_mock()
        monitor.redraw()
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 0, Discarded: 0, Errors: 0, Filter: E'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_play_pause(self,
                        _use_default_colors,
                        _curs_set,
                        _init_pair,
                        is_term_resized,
                        color_pair,
                        _create_bus,
                        _notifier):
        # Prepare mocks.
        stdscr = StdScr(user_input=[
            ' ', ' ', 'p', ' ', ' ', 'p', ' ', ' ', ' ', 'q'
        ])
        args = Args('tests/files/dbc/motohawk.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)

        for timestamp in range(4):
            monitor.on_message_received(can.Message(
                arbitration_id=496,
                is_extended_id=False,
                data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00',
                timestamp=timestamp))

            monitor.tick(1)

        # Display most recently received at unpause.
        monitor.tick(1)
        monitor.tick(1)
        monitor.tick(1)

        for timestamp in range(5, 7):
            monitor.on_message_received(can.Message(
                arbitration_id=496,
                is_extended_id=False,
                data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00',
                timestamp=timestamp))

            monitor.tick(1)

        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                # Received when playing.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29
                     ,
                     0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan'),

                call(0, 0, 'Received: 2, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       1.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29
                     ,
                     0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan'),

                call(0, 0, 'Received: 3, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       2.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29
                     ,
                     0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan'),

                # Received when paused, displayed at unpause.
                call(0, 0, 'Received: 4, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       3.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29
                     ,
                     0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan'),

                # Received when playing.
                call(0, 0, 'Received: 5, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       5.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29
                     ,
                     0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan'),

                call(0, 0, 'Received: 6, Discarded: 0, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       6.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29,
                     0,
                     'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_resize(self,
                    _use_default_colors,
                    _curs_set,
                    _init_pair,
                    is_term_resized,
                    color_pair,
                    _create_bus,
                    _notifier):
        # Prepare mocks.
        stdscr = StdScr(user_input=[' ', ' ', 'q'],
                        resolution=[(30, 40), (25, 35), (25, 35), (20, 30)])
        args = Args('tests/files/dbc/motohawk.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = True

        # Run monitor.
        monitor = Monitor(stdscr, args)

        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00',
            timestamp=1))

        monitor.tick(1)
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                # 25 x 35.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE              ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(24, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset', 'cyan'),

                # 25 x 35.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE              ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(24, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset', 'cyan'),

                # 20 x 30.
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE         ', 'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(19, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_display_paginated_data(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr(user_input=[
            ' ', 'KEY_NPAGE', 'KEY_NPAGE', 'KEY_NPAGE', 'KEY_PPAGE', 'q'
        ])
        args = Args('tests/files/dbc/msxii_system_can.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x00\x00\x98\x98\x0b\x00',
            timestamp=0))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x01\x00\x98\x98\x0b\x00',
            timestamp=1))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x02\x00\x98\x98\x0b\x00',
            timestamp=2))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x03\x00\x98\x98\x0b\x00',
            timestamp=3))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x04\x00\x98\x98\x0b\x00',
            timestamp=4))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x05\x00\x98\x98\x0b\x00',
            timestamp=5))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x06\x00\x98\x98\x0b\x00',
            timestamp=6))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x07\x00\x98\x98\x0b\x00',
            timestamp=7))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x08\x00\x98\x98\x0b\x00',
            timestamp=8))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x09\x00\x98\x98\x0b\x00',
            timestamp=9))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x0a\x00\x98\x98\x0b\x00',
            timestamp=10))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x0b\x00\x98\x98\x0b\x00',
            timestamp=11))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x0c\x00\x98\x98\x0b\x00',
            timestamp=12))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x0d\x00\x98\x98\x0b\x00',
            timestamp=13))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x0e\x00\x98\x98\x0b\x00',
            timestamp=14))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x0f\x00\x98\x98\x0b\x00',
            timestamp=15))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x10\x00\x98\x98\x0b\x00',
            timestamp=16))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x11\x00\x98\x98\x0b\x00',
            timestamp=17))
        monitor.on_message_received(can.Message(
            arbitration_id=1025,
            is_extended_id=False,
            data=b'\x12\x00\x98\x98\x0b\x00',
            timestamp=18))
        monitor.tick(1)
        monitor.run(1)

        self.maxDiff = None
        unittest.util._MAX_LENGTH=20000

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                # Start on page 1
                call(0, 0, 'Received: 19, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  BATTERY_VT :: BATTERY_VT_INDEX=0('),
                call(3, 0, '                  BATTERY_VT_INDEX: 0,'),
                call(4, 0, '                  MODULE_VOLTAGE_00: 39064,'),
                call(5, 0, '                  MODULE_TEMP_00: 11'),
                call(6, 0, '              )'),
                call(7, 0, '       1.000  BATTERY_VT :: BATTERY_VT_INDEX=1('),
                call(8, 0, '                  BATTERY_VT_INDEX: 1,'),
                call(9, 0, '                  MODULE_VOLTAGE_01: 39064,'),
                call(10, 0, '                  MODULE_TEMP_01: 11'),
                call(11, 0, '              )'),
                call(12, 0, '      10.000  BATTERY_VT :: BATTERY_VT_INDEX=10('),
                call(13, 0, '                  BATTERY_VT_INDEX: 10,'),
                call(14, 0, '                  MODULE_VOLTAGE_10: 39064,'),
                call(15, 0, '                  MODULE_TEMP_10: 11'),
                call(16, 0, '              )'),
                call(17, 0, '      11.000  BATTERY_VT :: BATTERY_VT_INDEX=11('),
                call(18, 0, '                  BATTERY_VT_INDEX: 11,'),
                call(19, 0, '                  MODULE_VOLTAGE_11: 39064,'),
                call(20, 0, '                  MODULE_TEMP_11: 11'),
                call(21, 0, '              )'),
                call(22, 0, '      12.000  BATTERY_VT :: BATTERY_VT_INDEX=12('),
                call(23, 0, '                  BATTERY_VT_INDEX: 12,'),
                call(24, 0, '                  MODULE_VOLTAGE_12: 39064,'),
                call(25, 0, '                  MODULE_TEMP_12: 11'),
                call(26, 0, '              )'),
                call(27, 0, '      13.000  BATTERY_VT :: BATTERY_VT_INDEX=13('),
                call(28, 0, '                  BATTERY_VT_INDEX: 13,'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # Move to page 2
                call(0, 0, 'Received: 19, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '                  MODULE_VOLTAGE_13: 39064,'),
                call(3, 0, '                  MODULE_TEMP_13: 11'),
                call(4, 0, '              )'),
                call(5, 0, '      14.000  BATTERY_VT :: BATTERY_VT_INDEX=14('),
                call(6, 0, '                  BATTERY_VT_INDEX: 14,'),
                call(7, 0, '                  MODULE_VOLTAGE_14: 39064,'),
                call(8, 0, '                  MODULE_TEMP_14: 11'),
                call(9, 0, '              )'),
                call(10, 0, '      15.000  BATTERY_VT :: BATTERY_VT_INDEX=15('),
                call(11, 0, '                  BATTERY_VT_INDEX: 15,'),
                call(12, 0, '                  MODULE_VOLTAGE_15: 39064,'),
                call(13, 0, '                  MODULE_TEMP_15: 11'),
                call(14, 0, '              )'),
                call(15, 0, '      16.000  BATTERY_VT :: BATTERY_VT_INDEX=16('),
                call(16, 0, '                  BATTERY_VT_INDEX: 16,'),
                call(17, 0, '                  MODULE_VOLTAGE_16: 39064,'),
                call(18, 0, '                  MODULE_TEMP_16: 11'),
                call(19, 0, '              )'),
                call(20, 0, '      17.000  BATTERY_VT :: BATTERY_VT_INDEX=17('),
                call(21, 0, '                  BATTERY_VT_INDEX: 17,'),
                call(22, 0, '                  MODULE_VOLTAGE_17: 39064,'),
                call(23, 0, '                  MODULE_TEMP_17: 11'),
                call(24, 0, '              )'),
                call(25, 0, '      18.000  BATTERY_VT :: BATTERY_VT_INDEX=18('),
                call(26, 0, '                  BATTERY_VT_INDEX: 18,'),
                call(27, 0, '                  MODULE_VOLTAGE_18: 39064,'),
                call(28, 0, '                  MODULE_TEMP_18: 11'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # Move to page 3
                call(0, 0, 'Received: 19, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '              )'),
                call(3, 0, '       2.000  BATTERY_VT :: BATTERY_VT_INDEX=2('),
                call(4, 0, '                  BATTERY_VT_INDEX: 2,'),
                call(5, 0, '                  MODULE_VOLTAGE_02: 39064,'),
                call(6, 0, '                  MODULE_TEMP_02: 11'),
                call(7, 0, '              )'),
                call(8, 0, '       3.000  BATTERY_VT :: BATTERY_VT_INDEX=3('),
                call(9, 0, '                  BATTERY_VT_INDEX: 3,'),
                call(10, 0, '                  MODULE_VOLTAGE_03: 39064,'),
                call(11, 0, '                  MODULE_TEMP_03: 11'),
                call(12, 0, '              )'),
                call(13, 0, '       4.000  BATTERY_VT :: BATTERY_VT_INDEX=4('),
                call(14, 0, '                  BATTERY_VT_INDEX: 4,'),
                call(15, 0, '                  MODULE_VOLTAGE_04: 39064,'),
                call(16, 0, '                  MODULE_TEMP_04: 11'),
                call(17, 0, '              )'),
                call(18, 0, '       5.000  BATTERY_VT :: BATTERY_VT_INDEX=5('),
                call(19, 0, '                  BATTERY_VT_INDEX: 5,'),
                call(20, 0, '                  MODULE_VOLTAGE_05: 39064,'),
                call(21, 0, '                  MODULE_TEMP_05: 11'),
                call(22, 0, '              )'),
                call(23, 0, '       6.000  BATTERY_VT :: BATTERY_VT_INDEX=6('),
                call(24, 0, '                  BATTERY_VT_INDEX: 6,'),
                call(25, 0, '                  MODULE_VOLTAGE_06: 39064,'),
                call(26, 0, '                  MODULE_TEMP_06: 11'),
                call(27, 0, '              )'),
                call(28, 0, '       7.000  BATTERY_VT :: BATTERY_VT_INDEX=7('),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # Move to page 4
                call(0, 0, 'Received: 19, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '                  MODULE_TEMP_04: 11'),
                call(3, 0, '              )'),
                call(4, 0, '       5.000  BATTERY_VT :: BATTERY_VT_INDEX=5('),
                call(5, 0, '                  BATTERY_VT_INDEX: 5,'),
                call(6, 0, '                  MODULE_VOLTAGE_05: 39064,'),
                call(7, 0, '                  MODULE_TEMP_05: 11'),
                call(8, 0, '              )'),
                call(9, 0, '       6.000  BATTERY_VT :: BATTERY_VT_INDEX=6('),
                call(10, 0, '                  BATTERY_VT_INDEX: 6,'),
                call(11, 0, '                  MODULE_VOLTAGE_06: 39064,'),
                call(12, 0, '                  MODULE_TEMP_06: 11'),
                call(13, 0, '              )'),
                call(14, 0, '       7.000  BATTERY_VT :: BATTERY_VT_INDEX=7('),
                call(15, 0, '                  BATTERY_VT_INDEX: 7,'),
                call(16, 0, '                  MODULE_VOLTAGE_07: 39064,'),
                call(17, 0, '                  MODULE_TEMP_07: 11'),
                call(18, 0, '              )'),
                call(19, 0, '       8.000  BATTERY_VT :: BATTERY_VT_INDEX=8('),
                call(20, 0, '                  BATTERY_VT_INDEX: 8,'),
                call(21, 0, '                  MODULE_VOLTAGE_08: 39064,'),
                call(22, 0, '                  MODULE_TEMP_08: 11'),
                call(23, 0, '              )'),
                call(24, 0, '       9.000  BATTERY_VT :: BATTERY_VT_INDEX=9('),
                call(25, 0, '                  BATTERY_VT_INDEX: 9,'),
                call(26, 0, '                  MODULE_VOLTAGE_09: 39064,'),
                call(27, 0, '                  MODULE_TEMP_09: 11'),
                call(28, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),

                # Move back to page 3
                call(0, 0, 'Received: 19, Discarded: 0, Errors: 0'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '                  BATTERY_VT_INDEX: 16,'),
                call(3, 0, '                  MODULE_VOLTAGE_16: 39064,'),
                call(4, 0, '                  MODULE_TEMP_16: 11'),
                call(5, 0, '              )'),
                call(6, 0, '      17.000  BATTERY_VT :: BATTERY_VT_INDEX=17('),
                call(7, 0, '                  BATTERY_VT_INDEX: 17,'),
                call(8, 0, '                  MODULE_VOLTAGE_17: 39064,'),
                call(9, 0, '                  MODULE_TEMP_17: 11'),
                call(10, 0, '              )'),
                call(11, 0, '      18.000  BATTERY_VT :: BATTERY_VT_INDEX=18('),
                call(12, 0, '                  BATTERY_VT_INDEX: 18,'),
                call(13, 0, '                  MODULE_VOLTAGE_18: 39064,'),
                call(14, 0, '                  MODULE_TEMP_18: 11'),
                call(15, 0, '              )'),
                call(16, 0, '       2.000  BATTERY_VT :: BATTERY_VT_INDEX=2('),
                call(17, 0, '                  BATTERY_VT_INDEX: 2,'),
                call(18, 0, '                  MODULE_VOLTAGE_02: 39064,'),
                call(19, 0, '                  MODULE_TEMP_02: 11'),
                call(20, 0, '              )'),
                call(21, 0, '       3.000  BATTERY_VT :: BATTERY_VT_INDEX=3('),
                call(22, 0, '                  BATTERY_VT_INDEX: 3,'),
                call(23, 0, '                  MODULE_VOLTAGE_03: 39064,'),
                call(24, 0, '                  MODULE_TEMP_03: 11'),
                call(25, 0, '              )'),
                call(26, 0, '       4.000  BATTERY_VT :: BATTERY_VT_INDEX=4('),
                call(27, 0, '                  BATTERY_VT_INDEX: 4,'),
                call(28, 0, '                  MODULE_VOLTAGE_04: 39064,'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_bad_message_length_error(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/bad_message_length.dbc')
        args.no_strict = True
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=1,
            is_extended_id=False,
            data=b'\x24'))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 1'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  Message1(undecoded, unpacking failed: 0x24)'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_malformed_and_correct_frame(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                _create_bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/foobar.dbc')
        args.no_strict = True
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        # malformed message
        monitor.on_message_received(can.Message(
            arbitration_id=0x12332,
            is_extended_id=True,
            data=b'\x00'))
        monitor.update_messages()
        monitor.redraw()
        # correct message
        monitor.on_message_received(can.Message(
            arbitration_id=0x12332,
            is_extended_id=True,
            data=b'\x11\x22\x33\x44'))
        monitor.update_messages()
        monitor.redraw()

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                # malformed message
                call(0, 0, 'Received: 1, Discarded: 0, Errors: 1'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  Bar(undecoded, 3 bytes too short: 0x00)'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan'),
                # correct message replaces the error
                call(0, 0, 'Received: 2, Discarded: 0, Errors: 1'),
                call(1, 0, '   TIMESTAMP  MESSAGE                                           ', 'green'),
                call(2, 0, '       0.000  Bar('),
                call(3, 0, '                  Binary32: 716.5322875976562'),
                call(4, 0, '              )'),
                call(29, 0, 'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ', 'cyan')
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized', return_value=False)
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_undecodable_message_is_kept_when_filtering(self, *_mocks):
        # The motohawk message is 8 bytes long.
        for text in ['', 'Average', 'Enable']:
            with self.subTest(text):
                stdscr = StdScr(user_input=['f', *text, '\n', 'q'])
                monitor = Monitor(stdscr, Args('tests/files/dbc/motohawk.dbc'))
                monitor.on_message_received(can.Message(
                    arbitration_id=496,
                    is_extended_id=False,
                    data=b'\xc0\x06',
                    timestamp=1.0))
                monitor.run()

                stdscr.addstr.reset_mock()
                monitor.redraw()
                self.assertIn(
                    call(2, 0, '       0.000  ExampleMessage(undecoded, 6 bytes too short: 0xc006)'),
                    stdscr.addstr.call_args_list)

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized', return_value=False)
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_filter_is_applied_after_undecodable_message(self, *_mocks):
        datas = [
            ('NoMatch', []),
            ('Average', [
                call(2, 0, '       1.000  ExampleMessage('),
                call(3, 0, '                  AverageRadius: 3.2 m'),
                call(4, 0, '              )')
            ])
        ]

        for filter_regex, expected in datas:
            with self.subTest(filter_regex):
                stdscr = StdScr()
                args = Args('tests/files/dbc/motohawk.dbc')
                args.filter_regex = filter_regex
                monitor = Monitor(stdscr, args)

                for timestamp, data in [(1.0, b'\xc0\x06'),
                                        (2.0, b'\xc0\x06\xe0\x00\x00\x00\x00\x00')]:
                    monitor.on_message_received(can.Message(
                        arbitration_id=496,
                        is_extended_id=False,
                        data=data,
                        timestamp=timestamp))

                monitor.run(1)

                # Skip the stats, the title and the menu.
                self.assertEqual(stdscr.addstr.call_args_list[2:-1], expected)

    def check_messages(self, args, frame_id, steps):
        """Receive one frame per step and check the messages on screen, also
        after they have been formatted again because the filter was edited.

        """

        stdscr = StdScr()
        monitor = Monitor(stdscr, args)

        for timestamp, (data, expected) in enumerate(steps):
            monitor.on_message_received(can.Message(
                arbitration_id=frame_id,
                is_extended_id=False,
                data=data,
                timestamp=float(timestamp)))
            monitor.update()

            for edited in [False, True]:
                with self.subTest(data=data, edited=edited):
                    if edited:
                        monitor.process_user_input_filter('KEY_LEFT')

                    stdscr.addstr.reset_mock()
                    monitor.redraw()
                    # Skip the stats, the title and the menu.
                    self.assertEqual(
                        [c.args[2] for c in stdscr.addstr.call_args_list[2:-1]],
                        expected)

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized', return_value=False)
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_undecodable_multiplexed_message(self, *_mocks):
        invalid = (
            b'\x24\x00\x98\x98\x0b\x00',
            'BATTERY_VT(undecoded, expected multiplexer id '
            + ', '.join(str(i) for i in range(35))
            + ' or 35, but got 36: 0x240098980b00)')
        short = (b'\x01', 'BATTERY_VT(undecoded, 5 bytes too short: 0x01)')
        index_0 = 'BATTERY_VT :: BATTERY_VT_INDEX=0('
        index_1 = 'BATTERY_VT :: BATTERY_VT_INDEX=1('

        for data, error in [invalid, short]:
            for filter_regex, signals_0, signals_1 in [
                    ('NoMatch', None, None),
                    ('VOLTAGE', 'MODULE_VOLTAGE_00: 39064', 'MODULE_VOLTAGE_01: 39064')]:
                def shown(timestamp, name, signals):
                    if signals is None:
                        return []
                    return [f'       {timestamp}.000  {name}{signals})']

                args = Args('tests/files/dbc/msxii_system_can.dbc', single_line=True)
                args.filter_regex = filter_regex
                self.check_messages(args, 1025, [
                    (data, [f'       0.000  {error}']),
                    (b'\x00\x00\x98\x98\x0b\x00', shown(1, index_0, signals_0)),
                    # An error is shown next to the last valid messages.
                    (data, [f'       2.000  {error}', *shown(1, index_0, signals_0)]),
                    (b'\x01\x00\x98\x98\x0b\x00',
                     [*shown(1, index_0, signals_0), *shown(3, index_1, signals_1)])
                ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized', return_value=False)
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_undecodable_container_message(self, *_mocks):
        # The container ends before the data of the first contained message.
        error = ('undecoded, Malformed container message "OneToContainThemAll": '
                 'Contained message 1 would exceed total message size.')
        args = Args('tests/files/arxml/system-4.2.arxml', single_line=True)
        args.no_strict = True
        args.filter_regex = 'NoMatch'
        self.check_messages(args, 102, [
            (b'\n\x0b\x0c\t{',
             [f'       0.000  OneToContainThemAll({error}: 0x0a0b0c097b)']),
            (b'\n\x0b\x0c\t{\x00\xc8\x01\x04V\x0eI@', [])
        ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized', return_value=False)
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_undecodable_contained_message(self, *_mocks):
        # 2 of the 9 bytes of message1.
        short = b'\n\x0b\x0c\x02\x01\x02'
        valid = b'\n\x0b\x0c\t{\x00\xc8\x01\x04V\x0eI@'
        name = 'OneToContainThemAll :: message1'

        for filter_regex, expected in [
                ('NoMatch', []),
                ('signal1', [f'       1.000  {name}(signal1: 5 m)'])]:
            args = Args('tests/files/arxml/system-4.2.arxml', single_line=True)
            args.no_strict = True
            args.filter_regex = filter_regex
            self.check_messages(args, 102, [
                (short, [f'       0.000  {name}(undecoded: 0x0102)']),
                (valid, expected),
                (short, [f'       2.000  {name}(undecoded: 0x0102)'])
            ])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized', return_value=False)
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_undecodable_contained_multiplexed_message(self, *_mocks):
        name = 'OneToContainThemAll :: multiplexed_message'
        args = Args('tests/files/arxml/system-4.2.arxml', single_line=True)
        args.no_strict = True
        args.filter_regex = '^Hello'
        self.check_messages(args, 102, [
            (b'\x07\x08\t\x01\x11', [f'       0.000  {name}(undecoded: 0x11)']),
            (b'\x07\x08\t\n\x11\x02\x00\x00\x00\x00\x00\x00\x00\x00',
             [f'       1.000  {name} :: OneToContainThemAll_selector1=SELECT_HELLO(Hello: 2)'])
        ])

    @patch('can.Notifier')
    @patch('can.Bus')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_bus_kwargs_parsing(self,
                                _use_default_colors,
                                _curs_set,
                                _init_pair,
                                is_term_resized,
                                color_pair,
                                bus,
                                _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/motohawk.dbc')
        args.interface = 'socketcand'
        args.channel = 'can0'
        args.bus_kwargs = {'host': '192.168.0.10', 'port': 29536}
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.run(1)

        # Check mocks.
        self.assert_called(bus, [call(single_handle=True, interface='socketcand', channel='can0',
                                      host='192.168.0.10', port=29536, bitrate=None, fd=False)])

    @patch('can.Notifier')
    @patch('can.cli.create_bus_from_namespace')
    @patch('curses.color_pair')
    @patch('curses.is_term_resized')
    @patch('curses.init_pair')
    @patch('curses.curs_set')
    @patch('curses.use_default_colors')
    def test_error_and_remote_frames_are_discarded(self,
                                                   _use_default_colors,
                                                   _curs_set,
                                                   _init_pair,
                                                   is_term_resized,
                                                   color_pair,
                                                   _create_bus,
                                                   _notifier):
        # Prepare mocks.
        stdscr = StdScr()
        args = Args('tests/files/dbc/motohawk.dbc')
        color_pair.side_effect = lambda i: self.color_pair_side_effect[i]
        is_term_resized.return_value = False

        # Run monitor.
        monitor = Monitor(stdscr, args)
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            data=b'\xc0\x06\xe0\x00\x00\x00\x00\x00'))
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            is_error_frame=True,
            data=bytes(8)))
        monitor.on_message_received(can.Message(
            arbitration_id=496,
            is_extended_id=False,
            is_remote_frame=True,
            dlc=8))
        monitor.run(1)

        # Check mocks.
        self.assert_called(
            stdscr.addstr,
            [
                call(0, 0, 'Received: 3, Discarded: 2, Errors: 0'),
                call(1,
                     0,
                     '   TIMESTAMP  MESSAGE                                           ',
                     'green'),
                call(2, 0, '       0.000  ExampleMessage('),
                call(3, 0, "                  Enable: Enabled,"),
                call(4, 0, '                  AverageRadius: 3.2 m,'),
                call(5, 0, '                  Temperature: 250.55 degK'),
                call(6, 0, '              )'),
                call(29,
                     0,
                     'q: Quit, f: Filter, p: Play/Pause, r: Reset                     ',
                     'cyan')
            ])


if __name__ == '__main__':
    unittest.main()
