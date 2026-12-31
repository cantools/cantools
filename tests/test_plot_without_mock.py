#!/usr/bin/env python3

import os
import platform
import tempfile
import unittest
import warnings
from io import StringIO
from unittest import mock

import matplotlib.pyplot as plt
import numpy as np
import pytest

import cantools


class CanToolsPlotTest(unittest.TestCase):

    DBC_FILE = os.path.join(os.path.split(__file__)[0], 'files/dbc/abs.dbc')
    DBC_FILE_MOTOHAWK = os.path.join(os.path.split(__file__)[0], 'files/dbc/motohawk.dbc')
    FN_OUT = "out.pdf"

    def test_pcan_relative_error_markers(self) -> None:
        self.addCleanup(plt.close, 'all')
        plt.figure()
        argv = ['cantools', 'plot', '--quiet', '--show-unknown-frames', '--show-invalid-data',
                self.DBC_FILE, '*FL']
        data = """\
1 1000.000 DT 1 0343 Rx - 8 B5 04 CB 04 AE 04 BC 04
2 1234.500 DT 1 07FF Rx - 1 00
3 1500.000 DT 1 0343 Rx - 1 00
4 2000.000 DT 1 0343 Rx - 8 65 04 57 04 5E 04 74 04
"""
        with (
            mock.patch('sys.stdin', StringIO(data)),
            mock.patch('sys.argv', argv),
            mock.patch.object(plt, 'show'),
        ):
            cantools._main()
        ax = plt.gca()
        self.assertEqual(ax.get_xlabel(), 'relative time')
        self.assertEqual([np.asarray(line.get_xdata()).tolist() for line in ax.lines],
                         [[1.0, 2.0], [1.2345, 1.2345], [1.5, 1.5]])

    @pytest.mark.xfail(platform.python_implementation() == "PyPy",
                       reason="matplotlib might fail on PyPy")
    def test_plot_tz(self):
        self.assertFalse(os.path.exists(self.FN_OUT))
        argv = ['cantools', 'plot', '-o', self.FN_OUT, self.DBC_FILE]
        input_data = """\
 (000.000000)  vcan0  00000343   [8]  C5 04 B7 04 9B 04 C5 04
 (001.001787)  vcan0  00000343   [8]  69 04 69 04 77 04 7E 04
 (002.003592)  vcan0  00000343   [8]  29 04 30 04 29 04 22 04
 (003.005400)  vcan0  00000343   [8]  FC 03 20 04 20 04 FC 03
 (004.006942)  vcan0  00000343   [8]  DE 03 D0 03 D0 03 C9 03
 (005.008400)  vcan0  00000343   [8]  7E 03 85 03 8C 03 77 03
 (006.009926)  vcan0  00000343   [8]  65 03 3B 03 50 03 65 03
 (007.011457)  vcan0  00000343   [8]  17 03 3B 03 34 03 10 03
 (008.013215)  vcan0  00000343   [8]  00 03 F2 02 15 03 F9 02
 (009.014779)  vcan0  00000343   [8]  CB 02 BC 02 B5 02 D2 02
"""

        with mock.patch('sys.stdin', StringIO(input_data)), mock.patch('sys.argv', argv):
            cantools._main()

        self.assertTrue(os.path.exists(self.FN_OUT))
        os.remove(self.FN_OUT)

    @pytest.mark.xfail(platform.python_implementation() == "PyPy",
                       reason="matplotlib might fail on PyPy")
    def test_plot_style(self):
        self.assertFalse(os.path.exists(self.FN_OUT))
        argv = ['cantools', 'plot', '--style', 'seaborn-v0_8-muted', '-o', self.FN_OUT, self.DBC_FILE]
        input_data = """\
 (000.000000)  vcan0  00000343   [8]  C5 04 B7 04 9B 04 C5 04
 (001.001787)  vcan0  00000343   [8]  69 04 69 04 77 04 7E 04
 (002.003592)  vcan0  00000343   [8]  29 04 30 04 29 04 22 04
 (003.005400)  vcan0  00000343   [8]  FC 03 20 04 20 04 FC 03
 (004.006942)  vcan0  00000343   [8]  DE 03 D0 03 D0 03 C9 03
 (005.008400)  vcan0  00000343   [8]  7E 03 85 03 8C 03 77 03
 (006.009926)  vcan0  00000343   [8]  65 03 3B 03 50 03 65 03
 (007.011457)  vcan0  00000343   [8]  17 03 3B 03 34 03 10 03
 (008.013215)  vcan0  00000343   [8]  00 03 F2 02 15 03 F9 02
 (009.014779)  vcan0  00000343   [8]  CB 02 BC 02 B5 02 D2 02
"""

        with mock.patch('sys.stdin', StringIO(input_data)), mock.patch('sys.argv', argv):
            cantools._main()

        self.assertTrue(os.path.exists(self.FN_OUT))
        os.remove(self.FN_OUT)

    def test_plot_list_styles(self):
        self.assertFalse(os.path.exists(self.FN_OUT))
        argv = ['cantools', 'plot', '--list-styles', '']
        stdout = StringIO()

        expected = "available matplotlib styles:"
        expected += "".join(f"\n- {s}" for s in plt.style.available)
        expected += "\n"

        with mock.patch('sys.stdout', stdout), mock.patch('sys.argv', argv):
            cantools._main()

        self.assertEqual(stdout.getvalue(), expected)

    @pytest.mark.xfail(platform.python_implementation() == "PyPy",
                       reason="matplotlib might fail on PyPy")
    def test_plot_choice_signal_with_break_time(self):
        self.addCleanup(plt.close, 'all')
        argv = ['cantools', 'plot', self.DBC_FILE_MOTOHAWK, 'ExampleMessage.Enable']
        input_data = """\
(000.000000) vcan0 1F0 [8] 80 00 00 00 00 00 00 00
(001.000000) vcan0 1F0 [8] 00 00 00 00 00 00 00 00
(150.000000) vcan0 1F0 [8] 80 00 00 00 00 00 00 00
(151.000000) vcan0 1F0 [8] 80 00 00 00 00 00 00 00
"""

        with (
            mock.patch('sys.stdin', StringIO(input_data)),
            mock.patch('sys.argv', argv),
            mock.patch.object(plt, 'show'),
        ):
            cantools._main()

        ax = plt.gca()
        self.assertEqual(len(ax.lines), 2)
        self.assertEqual(list(ax.lines[0].get_xdata()), [0.0, 1.0])
        self.assertEqual(list(ax.lines[1].get_xdata()), [150.0, 151.0])
        self.assertEqual(list(ax.lines[0].get_ydata()), ['Enabled', 'Disabled'])
        self.assertEqual(list(ax.lines[1].get_ydata()), ['Enabled', 'Enabled'])
        self.assertEqual(ax.lines[0].get_color(), ax.lines[1].get_color())
        self.assertEqual(ax.get_legend_handles_labels()[1], ['ExampleMessage.Enable [-]'])
        self.assertEqual([t.get_text() for t in ax.get_yticklabels()], ['Enabled', 'Disabled'])

    @pytest.mark.xfail(platform.python_implementation() == "PyPy",
                       reason="matplotlib might fail on PyPy")
    def test_plot_choice_signal_with_break_time_colors_and_line_numbers(self):
        dbc = """\
BO_ 100 StateMsg: 2 Vector__XXX
 SG_ S1 : 0|8@1+ (1,0) [0|255] "" Vector__XXX
 SG_ S2 : 8|8@1+ (1,0) [0|255] "" Vector__XXX

VAL_ 100 S1 0 "Off" 1 "On" ;
VAL_ 100 S2 0 "Idle" 1 "Run" ;
"""
        input_data = """\
(000.000000) vcan0 064 [2] 00 00
(001.000000) vcan0 064 [2] 01 01
(150.000000) vcan0 064 [2] 00 01
(151.000000) vcan0 064 [2] 01 00
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            dbc_path = os.path.join(tmpdir, 'states.dbc')
            with open(dbc_path, 'w', encoding='utf-8') as f:
                f.write(dbc)

            # Default colors: each signal keeps one color across segments
            # and does not advance the color cycle twice.
            self.addCleanup(plt.close, 'all')
            with (
                mock.patch('sys.stdin', StringIO(input_data)),
                mock.patch('sys.argv', ['cantools', 'plot', '--no-units', dbc_path]),
                mock.patch.object(plt, 'show'),
            ):
                cantools._main()
            ax = plt.gca()
            self.assertEqual(len(ax.lines), 4)
            self.assertEqual(ax.lines[0].get_color(), ax.lines[1].get_color())
            self.assertEqual(ax.lines[2].get_color(), ax.lines[3].get_color())
            self.assertNotEqual(ax.lines[0].get_color(), ax.lines[2].get_color())
            self.assertEqual(ax.get_legend_handles_labels()[1], ['StateMsg.S1', 'StateMsg.S2'])
            plt.close('all')

            # Explicit format color overrides --color with no warning.
            with (
                warnings.catch_warnings(record=True) as caught,
                mock.patch('sys.stdin', StringIO(input_data)),
                mock.patch('sys.argv', ['cantools', 'plot', '--no-units', dbc_path, '--', '--color', 'C4', 'S1:r-']),
                mock.patch.object(plt, 'show'),
            ):
                warnings.simplefilter('always')
                cantools._main()
            ax = plt.gca()
            self.assertEqual(caught, [])
            self.assertEqual([line.get_color() for line in ax.lines], ['r', 'r'])
            plt.close('all')

            # Subplot --color applies to every segment when fmt has no color.
            with (
                mock.patch('sys.stdin', StringIO(input_data)),
                mock.patch('sys.argv', ['cantools', 'plot', '--no-units', dbc_path, '--', '--color', 'C4', 'S1:--']),
                mock.patch.object(plt, 'show'),
            ):
                cantools._main()
            ax = plt.gca()
            self.assertEqual([line.get_color() for line in ax.lines], ['C4', 'C4'])
            plt.close('all')

            # Works with --line-numbers as well.
            line_input = """\
(000.000000) vcan0 064 [2] 00 00
(001.000000) vcan0 064 [2] 01 01
(002.000000) vcan0 065 [1] 00
(003.000000) vcan0 065 [1] 00
(004.000000) vcan0 064 [2] 00 01
(005.000000) vcan0 064 [2] 01 00
"""
            with (
                mock.patch('sys.stdin', StringIO(line_input)),
                mock.patch('sys.argv', ['cantools', 'plot', '--no-units', '--quiet', '--line-numbers', '--break-time', '1', dbc_path, 'S1']),
                mock.patch.object(plt, 'show'),
            ):
                cantools._main()
            ax = plt.gca()
            self.assertEqual(len(ax.lines), 2)
            self.assertEqual(list(ax.lines[0].get_xdata()), [1, 2])
            self.assertEqual(list(ax.lines[1].get_xdata()), [5, 6])
            self.assertEqual(ax.get_legend_handles_labels()[1], ['StateMsg.S1'])

    @pytest.mark.xfail(platform.python_implementation() == "PyPy",
                       reason="matplotlib might fail on PyPy")
    def test_plot_choice_signal_stem_with_break_time(self):
        self.addCleanup(plt.close, 'all')
        argv = ['cantools', 'plot', self.DBC_FILE_MOTOHAWK, 'ExampleMessage.Enable:|']
        input_data = """\
(000.000000) vcan0 1F0 [8] 80 00 00 00 00 00 00 00
(150.000000) vcan0 1F0 [8] 00 00 00 00 00 00 00 00
"""

        with (
            mock.patch('sys.stdin', StringIO(input_data)),
            mock.patch('sys.argv', argv),
            mock.patch.object(plt, 'show'),
        ):
            cantools._main()

        ax = plt.gca()
        segments = ax.collections[0].get_segments()
        self.assertEqual([float(seg[0][0]) for seg in segments], [0.0, 150.0])
        self.assertEqual(ax.get_legend_handles_labels()[1], ['ExampleMessage.Enable [-]'])
        self.assertEqual([t.get_text() for t in ax.get_yticklabels()], ['Enabled', 'Disabled'])

    @pytest.mark.xfail(platform.python_implementation() == "PyPy",
                       reason="matplotlib might fail on PyPy")
    def test_plot_partially_mapped_choice_signal_with_break_time(self):
        self.addCleanup(plt.close, 'all')
        dbc = """\
BO_ 100 StateMsg: 1 Vector__XXX
 SG_ State : 0|8@1+ (1,0) [0|255] "" Vector__XXX

VAL_ 100 State 0 "Off" 1 "On" ;
"""
        cases = [
            (
                'str_first',
                "(000.000000) vcan0 064 [1] 00\n(150.000000) vcan0 064 [1] 02\n(151.000000) vcan0 064 [1] 01\n",
                ['State'],
                ['Off', '2', 'On'],
                [[0.0], [150.0, 151.0]],
                [['Off'], ['2', 'On']],
            ),
            (
                'int_first',
                "(000.000000) vcan0 064 [1] 02\n(150.000000) vcan0 064 [1] 00\n",
                ['State'],
                ['2', 'Off'],
                [[0.0], [150.0]],
                [['2'], ['Off']],
            ),
            (
                'stem_mixed',
                "(000.000000) vcan0 064 [1] 00\n(150.000000) vcan0 064 [1] 02\n",
                ['State:|'],
                ['Off', '2'],
                [0.0, 150.0],
                None,
            ),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            dbc_path = os.path.join(tmpdir, 'partial.dbc')
            with open(dbc_path, 'w', encoding='utf-8') as f:
                f.write(dbc)

            for name, input_data, signal_args, expected_ticks, expected_xs, expected_ys in cases:
                with self.subTest(case=name):
                    argv = ['cantools', 'plot', '--no-units', dbc_path, *signal_args]
                    with (
                        mock.patch('sys.stdin', StringIO(input_data)),
                        mock.patch('sys.argv', argv),
                        mock.patch.object(plt, 'show'),
                    ):
                        cantools._main()
                    ax = plt.gca()
                    self.assertEqual([t.get_text() for t in ax.get_yticklabels()], expected_ticks)
                    self.assertEqual(ax.get_legend_handles_labels()[1], ['StateMsg.State'])
                    if expected_ys is None:
                        segments = ax.collections[0].get_segments()
                        self.assertEqual([float(seg[0][0]) for seg in segments], expected_xs)
                    else:
                        self.assertEqual(len(ax.lines), 2)
                        self.assertEqual([list(line.get_xdata()) for line in ax.lines], expected_xs)
                        self.assertEqual([list(line.get_ydata()) for line in ax.lines], expected_ys)
                        self.assertEqual(ax.lines[0].get_color(), ax.lines[1].get_color())
                    plt.close('all')

if __name__ == '__main__':
    unittest.main()
