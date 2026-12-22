"""Tests for the C source generator."""

import re

from cantools.database.can import Database, Message, c_source


def _database_with_case_colliding_messages():
    messages = [
        Message(frame_id=frame_id, name=name, length=8, senders=[], signals=[])
        for frame_id, name in ((1, 'MSG_CASE_TEST'), (2, 'msg_case_test'))
    ]

    return Database(messages=messages)


def test_messages_differing_only_in_case_get_distinct_names():
    """MSG_CASE_TEST and msg_case_test must not generate the same C names."""

    database = _database_with_case_colliding_messages()
    header, source, *_ = c_source.generate(database,
                                          'collide',
                                          'collide.h',
                                          'collide.c',
                                          'collide_fuzzer.c')

    structs = re.findall(r'^struct (\w+_t) \{', header, re.MULTILINE)
    assert structs == ['collide_msg_case_test_t', 'collide_msg_case_test_2_t']

    pack_functions = re.findall(r'^int (\w+)_pack\(', source, re.MULTILINE)
    assert pack_functions == ['collide_msg_case_test', 'collide_msg_case_test_2']
