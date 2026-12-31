"""SYM default values (/d:) must be kept as the signal's initial value."""

import math
import unittest

from parameterized import parameterized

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

ENUM_SYM = '''FormatVersion=6.0 // Do not edit this line!
Title="enum default"

{ENUMS}
Enum=Gears(0="Park", 1="Reverse", 2="Drive")

{SENDRECEIVE}

[Gear]
ID=101h
Len=1
Var=Gear unsigned 0,8 /e:Gears /d:2
'''

NUMBERS_SYM = '''FormatVersion=6.0 // Do not edit this line!
Title="number defaults"

{SENDRECEIVE}

[Numbers]
ID=102h
Len=16
Var=Signed signed 0,8 /d:-5
Var=Scaled signed 8,8 /f:0.5 /d:-20
Var=Single float 16,32 /d:-1.5
Var=Double double 48,64 /d:2.25
'''

SHARED_NAME_SYM = '''FormatVersion=6.0 // Do not edit this line!
Title="shared signal names"

{SENDRECEIVE}

[First]
ID=103h
Len=1
Var=Speed unsigned 0,8 /d:1

[Second]
ID=104h
Len=1
Var=Speed unsigned 0,8 /d:2
'''

MULTIPLEXED_SYM = '''FormatVersion=6.0 // Do not edit this line!
Title="multiplexed defaults"

{SENDRECEIVE}

[Muxed]
ID=105h
Len=2
Mux=Selector 0,8 1
Var=Value unsigned 8,8 /d:10

[Muxed]
Len=2
Mux=Selector 0,8 2
Var=Value unsigned 8,8 /d:20
'''

SINGLE_VARIABLE_SYM = '''FormatVersion=6.0 // Do not edit this line!
Title="single variable"

{{SENDRECEIVE}}

[Single]
ID=106h
Len=8
{}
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

    def test_enum_default(self):
        db = cantools.database.load_string(ENUM_SYM, 'sym')
        signal = db.get_message_by_name('Gear').get_signal_by_name('Gear')
        self.assertEqual(signal.raw_initial, 2)
        self.assertEqual(signal.initial, 'Drive')
        self.assertIn(' /d:2 /e:', db.as_sym_string())

        db = cantools.database.load_string(db.as_sym_string(), 'sym')
        signal = db.get_message_by_name('Gear').get_signal_by_name('Gear')
        self.assertEqual(signal.raw_initial, 2)
        self.assertEqual(signal.initial, 'Drive')

    def test_negative_and_float_defaults(self):
        db = cantools.database.load_string(NUMBERS_SYM, 'sym')

        for _ in range(2):
            message = db.get_message_by_name('Numbers')
            self.assertEqual(message.get_signal_by_name('Signed').raw_initial, -5)
            self.assertEqual(message.get_signal_by_name('Scaled').raw_initial, -40)
            self.assertEqual(message.get_signal_by_name('Scaled').initial, -20)
            self.assertEqual(message.get_signal_by_name('Single').raw_initial, -1.5)
            self.assertEqual(message.get_signal_by_name('Double').raw_initial, 2.25)
            db = cantools.database.load_string(db.as_sym_string(), 'sym')

    def test_shared_name_with_different_defaults(self):
        db = cantools.database.load_string(SHARED_NAME_SYM, 'sym')
        sym = db.as_sym_string()

        self.assertIn('"Speed" unsigned 8 /d:1', sym)
        self.assertIn('"Speed" unsigned 0,8 /d:2', sym)

        db = cantools.database.load_string(sym, 'sym')
        self.assertEqual(
            db.get_message_by_name('First').get_signal_by_name('Speed').raw_initial,
            1)
        self.assertEqual(
            db.get_message_by_name('Second').get_signal_by_name('Speed').raw_initial,
            2)

    def test_multiplexed_different_defaults(self):
        db = cantools.database.load_string(MULTIPLEXED_SYM, 'sym')
        message = db.get_message_by_name('Muxed')
        defaults = {
            tuple(signal.multiplexer_ids): signal.raw_initial
            for signal in message.signals
            if signal.name == 'Value'
        }
        self.assertEqual(defaults, {(1,): 10, (2,): 20})

    def test_multiplexed_same_defaults_are_merged(self):
        db = cantools.database.load_string(
            MULTIPLEXED_SYM.replace('/d:20', '/d:10'), 'sym')
        signal = db.get_message_by_name('Muxed').get_signal_by_name('Value')
        self.assertEqual(signal.multiplexer_ids, [1, 2])
        self.assertEqual(signal.raw_initial, 10)

    @parameterized.expand([
        ('unsigned_inf', 'unsigned 0,8', 'inf'),
        ('unsigned_nan', 'unsigned 0,8', 'nan'),
        ('unsigned_huge', 'unsigned 0,8', '1e400'),
        ('float_inf', 'float 0,32', 'inf'),
        ('float_nan', 'float 0,32', 'nan'),
    ])
    def test_non_finite_default_is_ignored(self, _name, type_, default):
        db = cantools.database.load_string(
            SINGLE_VARIABLE_SYM.format(f'Var=Value {type_} /d:{default}'), 'sym')
        signal = db.get_message_by_name('Single').get_signal_by_name('Value')
        self.assertIsNone(signal.raw_initial)

    @parameterized.expand([
        ('inf', math.inf),
        ('minus_inf', -math.inf),
        ('nan', math.nan),
    ])
    def test_non_finite_default_is_not_dumped(self, _name, raw_initial):
        db = cantools.database.load_string(
            SINGLE_VARIABLE_SYM.format('Var=Value double 0,64'), 'sym')
        signal = db.get_message_by_name('Single').get_signal_by_name('Value')
        signal.raw_initial = raw_initial
        sym = db.as_sym_string()

        self.assertNotIn('/d:', sym)
        db = cantools.database.load_string(sym, 'sym')
        signal = db.get_message_by_name('Single').get_signal_by_name('Value')
        self.assertIsNone(signal.raw_initial)

    def test_zero_factor_default_is_ignored(self):
        db = cantools.database.load_string(
            SINGLE_VARIABLE_SYM.format('Var=Value unsigned 0,8 /f:0 /d:5'), 'sym')
        signal = db.get_message_by_name('Single').get_signal_by_name('Value')
        self.assertEqual(signal.scale, 0)
        self.assertIsNone(signal.raw_initial)

    @parameterized.expand([
        ('digit_hex', 'unsigned 0,8', '0FFh', 255),
        ('alpha_hex', 'unsigned 0,8', 'FFh', 255),
        ('negative_digit_hex', 'signed 0,8', '-0Ah', -10),
        ('negative_alpha_hex', 'signed 0,8', '-Ah', -10),
        ('scaled_hex', 'unsigned 0,8 /f:0.5', '0Ah', 20),
    ])
    def test_hex_default(self, _name, type_, default, raw_initial):
        db = cantools.database.load_string(
            SINGLE_VARIABLE_SYM.format(f'Var=Value {type_} /d:{default}'), 'sym')
        signal = db.get_message_by_name('Single').get_signal_by_name('Value')
        self.assertEqual(signal.raw_initial, raw_initial)


if __name__ == '__main__':
    unittest.main()
