
import unittest

from parameterized import parameterized

from cantools.database.can.signal import Signal
from cantools.database.conversion import (
    IdentityConversion,
    NamedSignalConversion,
)
from cantools.database.errors import DecodeError
from cantools.database.utils import (
    cdd_offset_to_dbc_start_bit,
    create_encode_decode_formats,
    decode_data,
    encode_data,
    sawtooth_to_network_bitnum,
)


class CanToolsDatabaseUtilsTest(unittest.TestCase):

    @parameterized.expand((
        ("0", 0, 7),
        ("1", 1, 6),
        ("2", 2, 5),
        ("3", 3, 4),
        ("4", 4, 3),
        ("5", 5, 2),
        ("6", 6, 1),
        ("7", 7, 0),
        ("8", 8, 15),
        ("15", 15, 8),
        ("32", 32, 39),
        ("64", 64, 71),
        ("65", 65, 70),
    ))
    def test_sawtooth_to_network_bitnum(self, _name, sawtooth_bitnum, expected_network_bitnum):

        network_bitnum = sawtooth_to_network_bitnum(sawtooth_bitnum)
        self.assertEqual(network_bitnum, expected_network_bitnum)

    @parameterized.expand((
        ("BE-0-8", "big_endian", 0, 8, 7),
        ("LE-0-8", "little_endian", 0, 8, 0),

        ("BE-0-4", "big_endian", 0, 4, 3),
        ("LE-0-4", "little_endian", 0, 4, 0),

        ("BE-4-4", "big_endian", 4, 4, 7),
        ("LE-4-4", "little_endian", 4, 4, 4),

        ("BE-0-16", "big_endian", 0, 16, 7),
        ("LE-0-16", "little_endian", 0, 16, 0),

        ("BE-0-32", "big_endian", 0, 32, 7),
        ("LE-0-32", "little_endian", 0, 32, 0),

        ("BE-32-16", "big_endian", 32, 16, 39),
        ("LE-32-16", "little_endian", 32, 16, 32),
    ))
    def test_cdd_offset_to_dbc_start_bit(self, _name, byte_order, offset, bit_length, expected_dbc_start_bit):

        dbc_start_bit = cdd_offset_to_dbc_start_bit(offset, bit_length, byte_order)
        self.assertEqual(dbc_start_bit, expected_dbc_start_bit)

    def test_create_encode_decode_formats_omits_empty_layers(self):
        empty_formats = create_encode_decode_formats([], 8)
        self.assertEqual(empty_formats.big_endian_layers, [])
        self.assertEqual(empty_formats.little_endian_layers, [])
        self.assertEqual(empty_formats.padding_mask, (1 << 64) - 1)
        self.assertEqual(
            decode_data(bytes(8), 8, [], empty_formats, True, True, False, True),
            {})
        self.assertEqual(encode_data({}, [], empty_formats, True), 0)

        with self.assertRaises(DecodeError):
            decode_data(bytes(7), 8, [], empty_formats, True, True, False, True)

        le_signal = Signal('LeSignal', start=0, length=8, byte_order='little_endian')
        le_formats = create_encode_decode_formats([le_signal], 8)
        self.assertEqual(le_formats.big_endian_layers, [])
        self.assertEqual(len(le_formats.little_endian_layers), 1)

        be_signal = Signal('BeSignal', start=7, length=8, byte_order='big_endian')
        be_formats = create_encode_decode_formats([be_signal], 8)
        self.assertEqual(len(be_formats.big_endian_layers), 1)
        self.assertEqual(be_formats.little_endian_layers, [])

        le_data = bytes([0x2a]) + bytes(7)
        self.assertEqual(
            decode_data(le_data, 8, [le_signal], le_formats, True, True, False, True),
            {'LeSignal': 42})
        self.assertEqual(
            encode_data({'LeSignal': 42}, [le_signal], le_formats, True),
            int.from_bytes(le_data, 'big'))

        with self.assertRaises(DecodeError):
            decode_data(le_data[:7], 8, [le_signal], le_formats,
                        True, True, False, True)
        self.assertEqual(
            decode_data(le_data[:7], 8, [le_signal], le_formats,
                        True, True, True, False),
            {'LeSignal': 42})
        self.assertEqual(
            decode_data(le_data + b'\x01', 8, [le_signal], le_formats,
                        True, True, False, True),
            {'LeSignal': 42})

        be_data = bytes([0x2a]) + bytes(7)
        self.assertEqual(
            decode_data(be_data, 8, [be_signal], be_formats, True, True, False, True),
            {'BeSignal': 42})
        self.assertEqual(
            encode_data({'BeSignal': 42}, [be_signal], be_formats, True),
            int.from_bytes(be_data, 'big'))

        mixed_le = Signal('LeSignal', start=0, length=8, byte_order='little_endian')
        mixed_be = Signal('BeSignal', start=23, length=8, byte_order='big_endian')
        mixed_formats = create_encode_decode_formats([mixed_le, mixed_be], 8)
        self.assertEqual(len(mixed_formats.big_endian_layers), 1)
        self.assertEqual(len(mixed_formats.little_endian_layers), 1)
        mixed_data = bytes([0x2a, 0x00, 0x2a]) + bytes(5)
        self.assertEqual(
            decode_data(mixed_data, 8, [mixed_le, mixed_be], mixed_formats,
                        True, True, False, True),
            {'LeSignal': 42, 'BeSignal': 42})
        self.assertEqual(
            encode_data({'LeSignal': 42, 'BeSignal': 42}, [mixed_le, mixed_be],
                        mixed_formats, True),
            int.from_bytes(mixed_data, 'big'))

        overlap_signal = Signal('OverlapSignal', start=0, length=4,
                                byte_order='little_endian')
        overlap_formats = create_encode_decode_formats(
            [le_signal, overlap_signal], 8)
        self.assertEqual(len(overlap_formats.little_endian_layers), 2)
        self.assertEqual(
            decode_data(le_data, 8, [le_signal, overlap_signal],
                        overlap_formats, True, True, False, True),
            {'LeSignal': 42, 'OverlapSignal': 10})
        self.assertEqual(
            encode_data({'LeSignal': 42, 'OverlapSignal': 10},
                        [le_signal, overlap_signal], overlap_formats, True),
            int.from_bytes(le_data, 'big'))

    def test_overlapping_big_endian_codec_layers(self):
        full_signal = Signal('Full', start=7, length=8, byte_order='big_endian')
        overlap_signal = Signal('Overlap', start=7, length=4,
                                byte_order='big_endian')
        signals = [full_signal, overlap_signal]
        formats = create_encode_decode_formats(signals, 8)
        self.assertEqual(len(formats.big_endian_layers), 2)
        self.assertEqual(formats.little_endian_layers, [])

        data = bytes([0x2a]) + bytes(7)
        self.assertEqual(
            decode_data(data, 8, signals, formats, True, True, False, True),
            {'Full': 42, 'Overlap': 2})
        self.assertEqual(
            encode_data({'Full': 42, 'Overlap': 2}, signals, formats, True),
            int.from_bytes(data, 'big'))

    def test_mixed_endian_codec_layers_with_overlap(self):
        le_full = Signal('LeFull', start=0, length=8, byte_order='little_endian')
        le_overlap = Signal('LeOverlap', start=0, length=4,
                            byte_order='little_endian')
        be_full = Signal('BeFull', start=23, length=8, byte_order='big_endian')
        signals = [le_full, le_overlap, be_full]
        formats = create_encode_decode_formats(signals, 8)
        self.assertEqual(len(formats.big_endian_layers), 1)
        self.assertEqual(len(formats.little_endian_layers), 2)

        data = bytes([0x2a, 0x00, 0x2a]) + bytes(5)
        self.assertEqual(
            decode_data(data, 8, signals, formats, True, True, False, True),
            {'LeFull': 42, 'LeOverlap': 10, 'BeFull': 42})
        self.assertEqual(
            encode_data({'LeFull': 42, 'LeOverlap': 10, 'BeFull': 42},
                        signals, formats, True),
            int.from_bytes(data, 'big'))


    def test_identity_conversion_fast_paths(self):
        int_signal = Signal('IntSignal', start=0, length=8,
                            byte_order='little_endian')
        float_signal = Signal('FloatSignal', start=8, length=32,
                              byte_order='little_endian',
                              conversion=IdentityConversion(is_float=True))
        signals = [int_signal, float_signal]
        formats = create_encode_decode_formats(signals, 8)
        values = {'IntSignal': 42, 'FloatSignal': 1.5}

        encoded = encode_data(values, signals, formats, True)
        data = encoded.to_bytes(8, 'big')

        decoded = decode_data(data, 8, signals, formats, True, True, False, True)
        self.assertEqual(decoded, values)
        self.assertEqual(list(decoded), ['IntSignal', 'FloatSignal'])

        # Disabling scaling and/or choices must still return identity raw values.
        for decode_choices in (True, False):
            self.assertEqual(
                decode_data(data, 8, signals, formats, decode_choices, False,
                            False, True),
                {'IntSignal': 42, 'FloatSignal': 1.5})

        # Truncated decoding keeps only the signals in the available bytes.
        self.assertEqual(
            decode_data(data[:1], 8, signals, formats, True, True, True, False),
            {'IntSignal': 42})

        # Non-float identity conversions still round float inputs.
        rounded_signal = Signal('Rounded', start=0, length=8,
                                byte_order='little_endian')
        rounded_formats = create_encode_decode_formats([rounded_signal], 8)
        rounded = encode_data({'Rounded': 1.6}, [rounded_signal],
                              rounded_formats, True)
        self.assertEqual(
            decode_data(rounded.to_bytes(8, 'big'), 8, [rounded_signal],
                        rounded_formats, True, True, False, True),
            {'Rounded': 2})

    def test_identity_and_choice_conversion_fast_paths(self):
        identity = Signal('Identity', start=0, length=8,
                          byte_order='little_endian')
        choice = Signal(
            'Choice',
            start=8,
            length=8,
            byte_order='little_endian',
            conversion=NamedSignalConversion(scale=1,
                                             offset=0,
                                             choices={0: 'Off', 1: 'On'},
                                             is_float=False))
        signals = [identity, choice]
        formats = create_encode_decode_formats(signals, 2)
        encoded = encode_data({'Identity': 7, 'Choice': 'On'}, signals,
                              formats, True)
        data = encoded.to_bytes(2, 'big')

        decoded = decode_data(data, 2, signals, formats, True, True, False, True)
        self.assertEqual(decoded, {'Identity': 7, 'Choice': 'On'})
        self.assertEqual(list(decoded), ['Identity', 'Choice'])

        self.assertEqual(
            decode_data(data, 2, signals, formats, False, False, False, True),
            {'Identity': 7, 'Choice': 1})
        self.assertEqual(
            decode_data(data, 2, signals, formats, True, False, False, True),
            {'Identity': 7, 'Choice': 'On'})
        self.assertEqual(
            decode_data(data, 2, signals, formats, False, True, False, True),
            {'Identity': 7, 'Choice': 1})


if __name__ == '__main__':
    unittest.main()
