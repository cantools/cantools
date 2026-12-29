from collections import namedtuple

import bitstruct  # type: ignore

from .errors import Error

FrameId = namedtuple('FrameId',
                     [
                         'priority',
                         'reserved',
                         'data_page',
                         'pdu_format',
                         'pdu_specific',
                         'source_address',
                     ])


PGN = namedtuple('PGN',
                 [
                     'reserved',
                     'data_page',
                     'pdu_format',
                     'pdu_specific'
                 ])


def is_pdu_format_1(pdu_format):
    return (pdu_format < 240)


def _check_range(name, value, maximum):
    if not 0 <= value <= maximum:
        raise Error(f'Expected {name} 0..{maximum}, but got {value}.')


def frame_id_pack(priority,
                  reserved,
                  data_page,
                  pdu_format,
                  pdu_specific,
                  source_address):
    """Pack given values as a frame id and return it as an integer.

    """

    _check_range('priority', priority, 7)
    _check_range('reserved', reserved, 1)
    _check_range('data page', data_page, 1)
    _check_range('PDU format', pdu_format, 255)
    _check_range('PDU specific', pdu_specific, 255)
    _check_range('source address', source_address, 255)

    return ((priority << 26)
            | (reserved << 25)
            | (data_page << 24)
            | (pdu_format << 16)
            | (pdu_specific << 8)
            | source_address)


def frame_id_unpack(frame_id):
    """Unpack given frame id and return a tuple of priority, reserved,
    data page, PDU format, PDU specific and source address.

    """

    try:
        packed = bitstruct.pack('u29', frame_id)
    except bitstruct.Error:
        raise Error(f'Expected a frame id 0..0x1fffffff, but got {hex(frame_id)}.') from None

    return FrameId(*bitstruct.unpack('u3u1u1u8u8u8', packed))


def pgn_pack(reserved, data_page, pdu_format, pdu_specific=0):
    """Pack given values as a parameter group number (PGN) and return it
    as an integer.

    """

    _check_range('reserved', reserved, 1)
    _check_range('data page', data_page, 1)
    _check_range('PDU format', pdu_format, 255)
    _check_range('PDU specific', pdu_specific, 255)

    if pdu_format < 240 and pdu_specific != 0:
        raise Error(
            f'Expected PDU specific 0 when PDU format is 0..239, but got {pdu_specific}.')

    return ((reserved << 17)
            | (data_page << 16)
            | (pdu_format << 8)
            | pdu_specific)


def pgn_unpack(pgn):
    """Unpack given parameter group number (PGN) and return a tuple of
    Reserved, Data Page, PDU Format and PDU Specific.

    """

    try:
        packed = bitstruct.pack('u18', pgn)
    except bitstruct.Error:
        raise Error(f'Expected a parameter group number 0..0x3ffff, but got {hex(pgn)}.') from None

    return PGN(*bitstruct.unpack('u1u1u8u8', packed))


def pgn_from_frame_id(frame_id):
    """Get the parameter group number (PGN) from given frame id.

    """

    unpacked = frame_id_unpack(frame_id)

    if unpacked.pdu_format < 240:
        pdu_specific = 0
    else:
        pdu_specific = unpacked.pdu_specific

    return pgn_pack(unpacked.reserved,
                    unpacked.data_page,
                    unpacked.pdu_format,
                    pdu_specific)
