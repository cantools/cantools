"""SYM default values (/d:) must be kept as the signal's initial value."""

import unittest

import cantools.database

SYM = '''FormatVersion=6.0 // Do not edit this line!
Title="defaults"

{SIGNALS}
Sig=Level unsigned 8 /u:% /f:0.5 /max:127.5 /d:25
Sig=Name string 2 /d:rAB

{SENDRECEIVE}

[EngineData]
ID=100h
Len=8
Var=Coolant unsigned 0,8 /u:degC /f:0.5 /o:-40 /max:87.5 /d:20
Var=Mode unsigned 8,8 /d:3
Var=Plain unsigned 16,8
Sig=Level 24
Sig=Name 32
'''


class SymDefaultValuesTest(unittest.TestCase):

    def assert_defaults(self, message):
        coolant = message.get_signal_by_name('Coolant')
        self.assertEqual(coolant.initial, 20)
        self.assertEqual(coolant.raw_initial, 120)

        mode = message.get_signal_by_name('Mode')
        self.assertEqual(mode.initial, 3)
        self.assertEqual(mode.raw_initial, 3)

        level = message.get_signal_by_name('Level')
        self.assertEqual(level.initial, 25)
        self.assertEqual(level.raw_initial, 50)

        self.assertIsNone(message.get_signal_by_name('Plain').raw_initial)
        self.assertIsNone(message.get_signal_by_name('Name').raw_initial)

    def test_load(self):
        db = cantools.database.load_string(SYM, 'sym')
        self.assert_defaults(db.get_message_by_name('EngineData'))

    def test_sym_round_trip(self):
        db = cantools.database.load_string(SYM, 'sym')
        db = cantools.database.load_string(db.as_sym_string(), 'sym')
        self.assert_defaults(db.get_message_by_name('EngineData'))

    def test_sym_to_dbc(self):
        db = cantools.database.load_string(SYM, 'sym')
        db = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        message = db.get_message_by_name('EngineData')
        self.assertEqual(message.get_signal_by_name('Coolant').raw_initial, 120)
        self.assertEqual(message.get_signal_by_name('Mode').raw_initial, 3)
        self.assertEqual(message.get_signal_by_name('Level').raw_initial, 50)

    def test_jopp_6_0(self):
        db = cantools.database.load_file('tests/files/sym/jopp-6.0.sym')
        signal = db.get_message_by_name('Message1').get_signal_by_name('Signal1')
        self.assertEqual(signal.initial, 1)


if __name__ == '__main__':
    unittest.main()
