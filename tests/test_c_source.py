"""Tests for the C source generator."""

import re
import unittest
import warnings

from cantools.database.can import Database, Message, Signal, c_source
from cantools.database.conversion import BaseConversion


def _database_with(messages):
    return Database(messages=messages)


def _generate(database, name='collide'):
    return c_source.generate(database, name, f'{name}.h', f'{name}.c', f'{name}_fuzzer.c')


def _message(frame_id, name, signals=()):
    return Message(frame_id=frame_id,
                   name=name,
                   length=8,
                   senders=[],
                   signals=list(signals))


def _signal(name, start=0):
    return Signal(name=name,
                  start=start,
                  length=8,
                  byte_order='little_endian',
                  is_signed=False)


class CSourceNameCollisionTest(unittest.TestCase):
    """Two names that normalise to one C identifier must not both be used."""

    def test_messages_differing_only_in_case_get_distinct_names(self):
        """MSG_CASE_TEST and msg_case_test must not generate the same names."""

        database = _database_with([_message(1, 'MSG_CASE_TEST'),
                                   _message(2, 'msg_case_test')])
        header, source, fuzzer, _ = _generate(database)

        self.assertEqual(re.findall(r'^struct (\w+_t) \{', header, re.MULTILINE),
                         ['collide_msg_case_test_t', 'collide_msg_case_test_2_t'])
        self.assertEqual(re.findall(r'^int (\w+)_pack\(', source, re.MULTILINE),
                         ['collide_msg_case_test', 'collide_msg_case_test_2'])
        self.assertEqual(re.findall(r'^#define COLLIDE_(\w+)_FRAME_ID ', header, re.MULTILINE),
                         ['MSG_CASE_TEST', 'MSG_CASE_TEST_2'])
        self.assertEqual(re.findall(r'^    test_(\w+)\(data_p', fuzzer, re.MULTILINE),
                         ['collide_msg_case_test', 'collide_msg_case_test_2'])

    def test_a_rename_never_takes_the_name_of_a_later_message(self):
        """MSG_A, msg_a and MSG_A_2 leave msg_a_2 to the message it names."""

        database = _database_with([_message(1, 'MSG_A'),
                                   _message(2, 'msg_a'),
                                   _message(3, 'MSG_A_2')])
        header, *_ = _generate(database)

        self.assertEqual(re.findall(r'^struct (\w+_t) \{', header, re.MULTILINE),
                         ['collide_msg_a_t', 'collide_msg_a_3_t', 'collide_msg_a_2_t'])

    def test_collisions_beyond_case_only_differences(self):
        """FooBar/foo_bar and A__B/A_B collide after normalisation too."""

        database = _database_with([_message(1, 'FooBar'),
                                   _message(2, 'foo_bar'),
                                   _message(3, 'A__B'),
                                   _message(4, 'A_B')])
        header, *_ = _generate(database)

        self.assertEqual(re.findall(r'^struct (\w+_t) \{', header, re.MULTILINE),
                         ['collide_foo_bar_t', 'collide_foo_bar_2_t',
                          'collide_a_b_t', 'collide_a_b_2_t'])

    def test_a_rename_is_warned_about(self):
        """The suffix depends on message order, so a rename is not silent."""

        database = _database_with([_message(1, 'MSG_A'), _message(2, 'msg_a')])

        with self.assertWarns(UserWarning):
            _generate(database)

    def test_no_warning_without_a_collision(self):
        database = _database_with([_message(1, 'MSG_A'), _message(2, 'MSG_B')])

        with warnings.catch_warnings():
            warnings.simplefilter('error')
            _generate(database)

    def test_signals_differing_only_in_case_get_distinct_members(self):
        """SIG_A and sig_a in one message must not share a struct member."""

        database = _database_with([_message(1, 'MSG',
                                            [_signal('SIG_A', 0), _signal('sig_a', 8)])])
        header, *_ = _generate(database)

        self.assertEqual(re.findall(r'^    \w+ (\w+);', header, re.MULTILINE),
                         ['sig_a', 'sig_a_2'])

    def test_a_signal_name_may_repeat_across_messages(self):
        """Two messages carrying WiperOn keep the same member name."""

        database = _database_with([
            _message(1, 'DASHBOARD', [_signal('WiperOn', 0)]),
            _message(2, 'PERIPHERY', [_signal('WiperOn', 0)]),
        ])
        header, *_ = _generate(database)

        self.assertEqual(re.findall(r'^    \w+ (\w+);', header, re.MULTILINE),
                         ['wiper_on', 'wiper_on'])

    def test_a_signal_rename_in_one_message_is_warned_about(self):
        """SIG_A and sig_a in one message are renamed, and the rename says so."""

        database = _database_with([_message(1, 'MSG',
                                            [_signal('SIG_A', 0), _signal('sig_a', 8)])])

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            _generate(database)

        messages = [str(warning.message) for warning in caught]

        self.assertTrue(any('sig_a_2' in message and 'MSG' in message
                            for message in messages), messages)


class CSourceEmptyMessageTest(unittest.TestCase):
    """A message with length 0 gets the same functions as any other."""

    def test_functions_of_an_empty_message_follow_the_node(self):
        """Every declared function is defined, and no other one."""

        database = _database_with([Message(frame_id=1,
                                           name='EMPTY',
                                           length=0,
                                           senders=['ECU1'],
                                           signals=[])])

        for node_name, expected in ((None, ['pack', 'unpack', 'init']),
                                    ('ECU1', ['pack', 'init']),
                                    ('ECU2', [])):
            header, source, *_ = c_source.generate(database,
                                                   'db',
                                                   'db.h',
                                                   'db.c',
                                                   'db_fuzzer.c',
                                                   node_name=node_name)
            pattern = r'^int db_empty_(\w+)\('

            self.assertEqual(re.findall(pattern, header, re.MULTILINE), expected)
            self.assertEqual(re.findall(pattern, source, re.MULTILINE), expected)


class CSourceDigitNameTest(unittest.TestCase):
    """A signal name of a KCD or SYM file can start with a digit."""

    def test_signal_names_starting_with_a_digit(self):
        signals = [_signal('12V ok', start=0), _signal('1', start=8), _signal('_1', start=16)]
        signals[1].is_signed = True
        header, source, _, _ = _generate(_database_with([_message(1, 'msg', signals)]))

        self.assertEqual(re.findall(r'^    u?int8_t (\w+);', header, re.MULTILINE),
                         ['_12_v_ok', '__1', '_1'])
        self.assertIn('__1 = (uint8_t)src_p->__1;', source)
        self.assertIn('collide_msg_1_encode(', header)


class CSourceRangeTest(unittest.TestCase):
    """The range check must fit the values that a signal can hold."""

    def _check_of(self, length, minimum, maximum, is_signed=False, factor=1, offset=0):
        signal = Signal(name='value',
                        start=0,
                        length=length,
                        is_signed=is_signed,
                        conversion=BaseConversion.factory(factor, offset),
                        minimum=minimum,
                        maximum=maximum)
        source = _generate(_database_with([_message(1, 'msg', [signal])]))[1]

        return re.search(r'_value_is_in_range\(.*?return \((.*?)\);\n\}', source, re.DOTALL).group(1)

    def test_no_value_is_in_an_unreachable_range(self):
        """`value <= -10u` would accept every value."""

        self.assertEqual(self._check_of(8, -50, -10), 'false')
        self.assertEqual(self._check_of(8, 0, 5, factor=0.5, offset=10), 'false')
        self.assertEqual(self._check_of(6, -100, -50, is_signed=True), 'false')
        self.assertEqual(self._check_of(6, 80, 100), 'false')
        self.assertEqual(self._check_of(6, 0, 20, factor=-1, offset=100), 'false')

    def test_limits_do_not_exceed_the_bits_of_the_signal(self):
        """A 6 bits signal in a `uint8_t` must not accept 64."""

        self.assertEqual(self._check_of(6, 10, 100), '(value >= 10u) && (value <= 63u)')
        self.assertEqual(self._check_of(6, None, 100), 'value <= 63u')
        self.assertEqual(self._check_of(6, -50, 10, is_signed=True), '(value >= -32) && (value <= 10)')
        self.assertEqual(self._check_of(6, None, 50, is_signed=True, factor=-1), '(value >= -32) && (value <= 31)')
        self.assertEqual(self._check_of(8, -10, 300), 'true')

    def test_limits_of_a_signal_with_factor_zero(self):
        """All raw values have the physical value `offset`."""

        for minimum, maximum in ((0, 2), (0, None), (None, 2)):
            self.assertEqual(self._check_of(2, minimum, maximum, factor=0), 'value <= 3u')
            self.assertEqual(self._check_of(8, minimum, maximum, factor=0.0, offset=1.5), 'true')

    def test_range_comment_of_a_signal_with_factor_zero(self):
        """There are no raw limits, but the physical ones are kept."""

        for minimum, maximum, expected in ((0, 2, '- (0..2 -)'), (0, None, '- (0.. -)'), (None, 2, '- (..2 -)'), (None, None, '-')):
            signal = _signal('signal')
            signal.conversion = BaseConversion.factory(scale=0)
            signal.minimum, signal.maximum = minimum, maximum
            header, _, _, _ = _generate(_database_with([_message(1, 'msg', [signal])]))
            self.assertIn(f'* Range: {expected}\n', header)


class CSourceLongSignalTest(unittest.TestCase):
    """No C integer holds a signal longer than 64 bits."""

    def test_signal_longer_than_64_bits(self):
        signal = Signal(name='blob', start=0, length=65)
        database = _database_with([Message(frame_id=1,
                                           name='LONG',
                                           length=16,
                                           senders=['ECU1'],
                                           signals=[signal])])

        with self.assertRaisesRegex(ValueError,
                                    "Signal 'blob' in message 'LONG' is 65 "
                                    "bits long"):
            _generate(database)

        # ECU2 neither sends nor receives the message.
        c_source.generate(database, 'db', 'db.h', 'db.c', 'db_fuzzer.c',
                          node_name='ECU2')
        signal.length = 64
        _generate(database)

if __name__ == '__main__':
    unittest.main()
