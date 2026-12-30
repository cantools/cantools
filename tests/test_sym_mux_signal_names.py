"""Same-named signals in different multiplexer branches of a SYM message
must keep their own definition and name when the database is dumped."""

import unittest

from parameterized import parameterized

import cantools.database

MUX_SYM = '''FormatVersion=6.0 // Do not edit this line!
Title="same-named multiplexed signals"

{{SENDRECEIVE}}

[Muxed]
ID=100h
Len=3
Mux=Selector 0,8 1h
{}

[Muxed]
Len=3
Mux=Selector 0,8 2h
{}
'''


def signals_by_id(message, name):
    return {tuple(signal.multiplexer_ids): signal
            for signal in message.signals
            if signal.name == name}


class SymMultiplexedSignalNamesTest(unittest.TestCase):

    @parameterized.expand([
        ('scale', 'Var=Value unsigned 8,8 /f:2', 'Var=Value unsigned 8,8 /f:3'),
        ('length', 'Var=Value unsigned 8,8', 'Var=Value unsigned 8,16'),
        ('start', 'Var=Value unsigned 8,8', 'Var=Value unsigned 16,8'),
        ('unit', 'Var=Value unsigned 8,8 /u:V', 'Var=Value unsigned 8,8 /u:A'),
        ('default', 'Var=Value unsigned 8,8 /d:10', 'Var=Value unsigned 8,8 /d:20'),
    ])
    def test_sym_round_trip(self, _name, first, second):
        db = cantools.database.load_string(MUX_SYM.format(first, second), 'sym')
        message = db.get_message_by_name('Muxed')
        expected = signals_by_id(message, 'Value')
        self.assertEqual(list(expected), [(1,), (2,)])

        dumped = db.as_sym_string()
        self.assertNotIn('Value_2', dumped)

        reloaded = cantools.database.load_string(dumped, 'sym')
        reloaded_message = reloaded.get_message_by_name('Muxed')
        self.assertEqual([signal.name for signal in reloaded_message.signals],
                         [signal.name for signal in message.signals])
        actual = signals_by_id(reloaded_message, 'Value')
        self.assertEqual(list(actual), [(1,), (2,)])

        for ids, signal in expected.items():
            self.assertEqual(actual[ids].start, signal.start)
            self.assertEqual(actual[ids].length, signal.length)
            self.assertEqual(actual[ids].conversion.scale, signal.conversion.scale)
            self.assertEqual(actual[ids].unit, signal.unit)
            self.assertEqual(actual[ids].raw_initial, signal.raw_initial)

        for selector in (1, 2):
            data = bytes([selector, 10, 1])
            self.assertEqual(reloaded_message.decode(data), message.decode(data))

    def test_shared_definition_is_written_once(self):
        db = cantools.database.load_string(
            '''FormatVersion=6.0 // Do not edit this line!
Title="shared signal"

{SIGNALS}
Sig=Value unsigned 8 /f:2

{SENDRECEIVE}

[Muxed]
ID=100h
Len=3
Mux=Selector 0,8 1h
Sig=Value 8

[Muxed]
Len=3
Mux=Selector 0,8 2h
Sig=Value 16
''', 'sym')
        dumped = db.as_sym_string()
        self.assertEqual(dumped.count('Sig="Value" unsigned 8 /f:2'), 1)
        self.assertNotIn('Var=', dumped)
        self.assertNotIn('Value_2', dumped)

        reloaded = cantools.database.load_string(dumped, 'sym')
        starts = {ids: signal.start for ids, signal in
                  signals_by_id(reloaded.get_message_by_name('Muxed'),
                                'Value').items()}
        self.assertEqual(starts, {(1,): 8, (2,): 16})

    def test_signal_in_several_branches_is_kept(self):
        db = cantools.database.load_string(
            MUX_SYM.format('Var=Value unsigned 8,8 /f:2',
                           'Var=Value unsigned 8,8 /f:2'), 'sym')
        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        signal = reloaded.get_message_by_name('Muxed').get_signal_by_name('Value')
        self.assertEqual(signal.multiplexer_ids, [1, 2])
        self.assertEqual(signal.conversion.scale, 2)

    def test_multiplexer_id_without_signals_is_written(self):
        # The choices of a multiplexer add ids without signals to the
        # signal tree, and each is still written as a Mux= block.
        db = cantools.database.load_string(
            '''VERSION ""
BS_:
BU_:
BO_ 256 Muxed: 3 Vector__XXX
 SG_ Selector M : 0|8@1+ (1,0) [0|0] "" Vector__XXX
 SG_ Value m1 : 8|8@1+ (2,0) [0|0] "" Vector__XXX
 SG_ Other m2 : 8|8@1+ (3,0) [0|0] "" Vector__XXX

VAL_ 256 Selector 1 "One" 2 "Two" 3 "Three" ;
''', 'dbc')
        dumped = db.as_sym_string()
        self.assertIn('Mux="Selector" 0,8 3h', dumped)

        reloaded = cantools.database.load_string(dumped, 'sym')
        self.assertEqual(reloaded.get_message_by_name('Muxed').signal_tree,
                         [{'Selector': {1: ['Value'], 2: ['Other']}}])


if __name__ == '__main__':
    unittest.main()
