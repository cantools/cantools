"""Tests for the C source generator."""

import re
import unittest
import warnings

from cantools.database.can import Database, Message, Signal, c_source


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

    def test_one_signal_name_is_used_in_one_message_only(self):
        """Two messages carrying WiperOn do not generate the same member."""

        database = _database_with([
            _message(1, 'DASHBOARD', [_signal('WiperOn', 0)]),
            _message(2, 'PERIPHERY', [_signal('WiperOn', 0)]),
        ])
        header, *_ = _generate(database)

        self.assertEqual(re.findall(r'^    \w+ (\w+);', header, re.MULTILINE),
                         ['wiper_on', 'wiper_on_2'])

    def test_a_global_signal_rename_is_warned_about(self):
        """A signal renamed across messages says so, and names the message."""

        database = _database_with([
            _message(1, 'DASHBOARD', [_signal('WiperOn', 0)]),
            _message(2, 'PERIPHERY', [_signal('WiperOn', 0)]),
        ])

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            _generate(database)

        messages = [str(warning.message) for warning in caught]

        self.assertTrue(any('wiper_on_2' in message and 'PERIPHERY' in message
                            for message in messages), messages)

    def test_the_same_signal_in_one_message_is_still_deduped(self):
        """The global pass does not undo the per-message one."""

        database = _database_with([
            _message(1, 'MSG', [_signal('SIG_A', 0), _signal('sig_a', 8)]),
            _message(2, 'OTHER', [_signal('SIG_A', 0)]),
        ])
        header, *_ = _generate(database)

        self.assertEqual(re.findall(r'^    \w+ (\w+);', header, re.MULTILINE),
                         ['sig_a', 'sig_a_2', 'sig_a_3'])


if __name__ == '__main__':
    unittest.main()
