import unittest
from collections import OrderedDict

import cantools.database
from cantools.database import Database, Message, Signal
from cantools.database.can import Node
from cantools.database.can.formats.dbc.dbc_specifics import DbcSpecifics

# A text that ends with a backslash would escape the closing double quote of
# its DBC string, so the written file could not be loaded again.
TEXT = 'C:\\logs\\'


def _database(**texts):
    signal = Signal('Value', 0, 8,
                    comment=texts.get('signal_comment'),
                    unit=texts.get('unit'))
    signal.choices = {0: texts.get('choice', 'Off'), 1: 'On'}
    message = Message(1, 'Frame', 1, [signal],
                      comment=texts.get('message_comment'),
                      senders=['Node'])
    node = Node('Node', comment=texts.get('node_comment'))
    specifics = DbcSpecifics(value_tables=OrderedDict(
        [('Labels', {1: texts.get('value_table', 'One')})]))

    return Database([message], [node], version=texts.get('version'),
                    dbc_specifics=specifics)


class DbcTrailingBackslashTest(unittest.TestCase):

    def test_text_ending_with_a_backslash_is_refused(self):
        for field in ['signal_comment',
                      'message_comment',
                      'node_comment',
                      'unit',
                      'choice',
                      'value_table',
                      'version']:
            with self.subTest(field=field):
                database = _database(**{field: TEXT})

                with self.assertRaises(ValueError) as context:
                    database.as_dbc_string()

                self.assertEqual(
                    str(context.exception),
                    'Cannot write "C:\\logs\\" to a DBC file, because it ends '
                    'with a backslash, which would escape the closing double '
                    'quote.')

    def test_string_attribute_ending_with_a_backslash_is_refused(self):
        database = cantools.database.load_file(
            'tests/files/dbc/string_attribute_escaping.dbc')
        database.messages[0].dbc.attributes['MessageText'].value = TEXT

        with self.assertRaises(ValueError):
            database.as_dbc_string()

    def test_other_backslashes_are_still_written(self):
        text = 'C:\\logs\\today'
        database = _database(signal_comment=text,
                             message_comment=text,
                             node_comment=text,
                             unit=text,
                             choice=text,
                             value_table=text)
        database = cantools.database.load_string(database.as_dbc_string(),
                                                 database_format='dbc')
        message = database.messages[0]
        signal = message.signals[0]

        self.assertEqual(signal.comment, text)
        self.assertEqual(message.comment, text)
        self.assertEqual(database.nodes[0].comment, text)
        self.assertEqual(signal.unit, text)
        self.assertEqual(str(signal.choices[0]), text)
        self.assertEqual(str(database.dbc.value_tables['Labels'][1]), text)


if __name__ == '__main__':
    unittest.main()
