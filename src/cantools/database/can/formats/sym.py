# Load and dump a CAN database in SYM format.

import collections
import logging
import math
import re
from collections import OrderedDict as odict
from collections.abc import Callable
from itertools import groupby
from typing import TYPE_CHECKING

import textparser
from textparser import (
    MISMATCH,
    Any,
    DelimitedList,
    Optional,
    Parser,
    Pattern,
    Sequence,
    Token,
    TokenizeError,
    ZeroOrMore,
    ZeroOrMoreDict,
    choice,
    tokenize_init,
)

from ...conversion import BaseConversion
from ...errors import ParseError
from ...namedsignalvalue import NamedSignalValue
from ...utils import (
    SORT_SIGNALS_DEFAULT,
    get_raw_multiplexer_ids,
    sort_signals_by_start_bit,
    type_sort_signals,
)
from ..internal_database import InternalDatabase
from ..message import Message
from ..signal import Signal
from .utils import merge_repeated_signals, num, parse_int

if TYPE_CHECKING:
    from collections.abc import Iterator

LOGGER = logging.getLogger(__name__)

# PCAN Symbol Editor will fail to open a SYM File with signals of a longer length
MAX_SIGNAL_NAME_LENGTH = 32
# If a message is in the SEND section of a SYM file, it is sent by the ECU
SEND_MESSAGE_SENDER = 'ECU'
# If a message is in the RECEIVE section of a SYM file, it is sent by the Peripheral devices
RECEIVE_MESSAGE_SENDER = 'Peripherals'


class _HexWord(Pattern):
    """Recognize hex values where the grammar expects a number, not a name."""

    def match(self, tokens):
        token = tokens.peek()
        if (token.kind == 'WORD'
                and re.fullmatch(r'-?[A-F][0-9A-F]*h', token.value)):
            return tokens.get_value()
        return MISMATCH


class SymParser60(Parser):
    """Create the SYM 6.0 parser.

    """

    KEYWORDS = {
        'FormatVersion',
        'Title',
        'UniqueVariables',
        'FloatDecimalPlaces',
        'BRS',
        'Enum',
        'Sig',
        'ID',
        'Len',
        'Mux',
        'CycleTime',
        'Timeout',
        'MinInterval',
        'Color',
        'Var',
        'Type'
    }

    def tokenize(self, string):
        names = {
            'LPAREN':      '(',
            'RPAREN':      ')',
            'LBRACE':      '[',
            'RBRACE':      ']',
            'COMMA':       ',',
            'ASSIGN':      '=',
            'ENUMS':       '{ENUMS}',
            'SIGNALS':     '{SIGNALS}',
            'SEND':        '{SEND}',
            'RECEIVE':     '{RECEIVE}',
            'SENDRECEIVE': '{SENDRECEIVE}',
            'U':           '/u:',
            'F':           '/f:',
            'O':           '/o:',
            'MIN':         '/min:',
            'MAX':         '/max:',
            'SPN':         '/spn:',
            'D':           '/d:',
            'LN':          '/ln:',
            'E':           '/e:',
            'P':           '/p:',
            'M':           '-m',
            'H':           '-h',
            'B':           '-b',
            'S':           '-s',
            'T':           '-t',
            'V':           '-v',
            'DP':          '-p'
        }

        re_string = r'"(\\"|[^"])*?"'

        token_specs = [
            ('SKIP',               r'[ \r\n\t]+'),
            ('COMMENT',            r'//.*?(?:\n|\Z)'),
            ('HEXNUMBER',          r'-?\d+\.?[0-9A-F]*([eE][+-]?\d+)?(h)'),
            ('NUMBER',             r'-?\d+(\.\d+)?([eE][+-]?\d+)?'),
            ('STRING',             re_string),
            ('U',                  fr'/u:({re_string}|\S+)'),
            ('F',                  r'/f:'),
            ('O',                  r'/o:'),
            ('MIN',                r'/min:'),
            ('MAX',                r'/max:'),
            ('SPN',                r'/spn:'),
            ('D',                  r'/d:'),
            ('LN',                 r'/ln:'),
            ('E',                  r'/e:'),
            ('P',                  r'/p:'),
            ('M',                  r'\-m'),
            ('H',                  r'\-h'),
            ('B',                  r'\-b'),
            ('S',                  r'\-s'),
            ('T',                  r'\-t'),
            ('V',                  r'\-v'),
            ('DP',                 r'\-p'),
            ('LPAREN',             r'\('),
            ('RPAREN',             r'\)'),
            ('LBRACE',             r'\['),
            ('RBRACE',             r'\]'),
            ('COMMA',              r','),
            ('ASSIGN',             r'='),
            ('ENUMS',              r'\{ENUMS\}'),
            ('SIGNALS',            r'\{SIGNALS\}'),
            ('SEND',               r'\{SEND\}'),
            ('RECEIVE',            r'\{RECEIVE\}'),
            ('SENDRECEIVE',        r'\{SENDRECEIVE\}'),
            ('WORD',               r'-[A-F][0-9A-F]*h\b|[^\s=\(\]\-]+'),
            ('MISMATCH',           r'.')
        ]

        tokens, token_regex = tokenize_init(token_specs)

        for mo in re.finditer(token_regex, string, re.DOTALL):
            kind = mo.lastgroup

            if kind == 'SKIP':
                pass
            elif kind == 'STRING':
                value = mo.group(kind)[1:-1].replace('\\"', '"')
                tokens.append(Token(kind, value, mo.start()))
            elif kind != 'MISMATCH':
                value = mo.group(kind)

                if value in self.KEYWORDS:
                    kind = value

                if kind in names:
                    kind = names[kind]

                tokens.append(Token(kind, value, mo.start()))
            else:
                raise TokenizeError(string, mo.start())

        return tokens

    def grammar(self):
        word = choice('WORD', *list(self.KEYWORDS))
        hex_number = choice('HEXNUMBER', _HexWord())
        version = Sequence('FormatVersion', '=', 'NUMBER', 'COMMENT')
        title = Sequence('Title' , '=', 'STRING')
        unique_variables = Sequence('UniqueVariables' , '=', word)
        float_decimal_places = Sequence('FloatDecimalPlaces' , '=', 'NUMBER')
        bit_rate_switch = Sequence('BRS' , '=', word)

        enum_value = Sequence('NUMBER', '=', 'STRING')
        delim = Sequence(',', Optional('COMMENT'))
        enum = Sequence('Enum', '=', word,
                        '(', Optional(DelimitedList(enum_value, delim=delim)), ')',
                        Optional('COMMENT'))

        sig_unit = '/u:'
        sig_factor = Sequence('/f:', 'NUMBER')
        sig_offset = Sequence('/o:', 'NUMBER')
        sig_min = Sequence('/min:', 'NUMBER')
        sig_max = Sequence('/max:', 'NUMBER')
        sig_spn = Sequence('/spn:', 'NUMBER')
        sig_default = Sequence('/d:', choice('NUMBER', hex_number, 'WORD'))
        sig_long_name = Sequence('/ln:', 'STRING')
        sig_enum = Sequence('/e:', word)
        sig_places = Sequence('/p:', 'NUMBER')

        signal = Sequence('Sig', '=', Any(), word,
                          Optional('NUMBER'),
                          Optional(choice('-h', '-b')),
                          Optional('-m'),
                          ZeroOrMore(choice(sig_unit,
                                            sig_factor,
                                            sig_offset,
                                            sig_min,
                                            sig_max,
                                            sig_default,
                                            sig_long_name,
                                            sig_enum,
                                            sig_places,
                                            sig_spn)),
                          Optional('COMMENT'))

        variable = Sequence('Var', '=', Any(), word,
                            'NUMBER', ',', 'NUMBER',
                            ZeroOrMore(choice('-v', '-m', '-s', '-h')),
                            ZeroOrMore(choice(sig_unit,
                                              sig_factor,
                                              sig_offset,
                                              sig_min,
                                              sig_max,
                                              sig_default,
                                              sig_long_name,
                                              sig_enum,
                                              sig_places,
                                              sig_spn)),
                            Optional('COMMENT'))

        symbol = Sequence('[', Any(), ']',
                          ZeroOrMoreDict(choice(
                              Sequence('ID', '=', hex_number,
                                       Optional(hex_number),
                                       Optional('COMMENT')),
                              Sequence('Len', '=', 'NUMBER'),
                              Sequence('Mux', '=', Any(), 'NUMBER', ',',
                                       'NUMBER', choice('NUMBER', hex_number),
                                       ZeroOrMore(choice('-t', '-m')),
                                       Optional('COMMENT')),
                              Sequence('CycleTime', '=', 'NUMBER', Optional('-p')),
                              Sequence('Timeout', '=', 'NUMBER'),
                              Sequence('MinInterval', '=', 'NUMBER'),
                              Sequence('Color', '=', hex_number),
                              variable,
                              Sequence('Sig', '=', Any(), 'NUMBER'),
                              Sequence('Type', '=', Any()),
                              # Bare comments are grouped under '/' in the dict.
                              'COMMENT')))

        enums = Sequence('{ENUMS}', ZeroOrMore(choice(enum, 'COMMENT')))
        signals = Sequence('{SIGNALS}', ZeroOrMore(choice(signal, 'COMMENT')))
        send = Sequence('{SEND}', ZeroOrMore(choice(symbol, 'COMMENT')))
        receive = Sequence('{RECEIVE}', ZeroOrMore(choice(symbol, 'COMMENT')))
        sendreceive = Sequence('{SENDRECEIVE}', ZeroOrMore(choice(symbol, 'COMMENT')))

        section = choice(enums,
                         signals,
                         send,
                         receive,
                         sendreceive)

        grammar = Sequence(Optional('COMMENT'),
                           version,
                           ZeroOrMore(choice(unique_variables,
                                             float_decimal_places,
                                             title,
                                             bit_rate_switch,
                                             'COMMENT')),
                           ZeroOrMore(section))

        return grammar


def _get_section_tokens(tokens, name):
    rows = []
    for section in tokens[3]:
        if section[0] == name:
            rows.extend([row for row in section[1] if isinstance(row, list)])

    return rows


def _load_comment(tokens):
    return tokens[3:].rstrip('\r\n')


def _get_enum(enums, name):
    try:
        return enums[name]
    except KeyError:
        raise ParseError(f"Enum '{name}' is not defined.") from None


def _load_enums(tokens):
    section = _get_section_tokens(tokens, '{ENUMS}')
    all_enums = {}

    for _, _, name, _, values, _, _ in section:
        if values:
            values = values[0]

        enum = odict()
        for v in values:
            value = num(v[0])
            value_name = v[2]
            enum[value] = NamedSignalValue(value, value_name)

        all_enums[name] = enum

    return all_enums


def _load_signal_type_and_length(name, type_, tokens, enums):
    # Default values.
    is_signed = False
    is_float = False
    length = 0
    enum = None
    minimum = None
    maximum = None

    def length_from_tokens():
        if not tokens:
            raise ParseError(f"Missing length of signal '{name}'.")

        return parse_int(tokens[0], f"the length of signal '{name}'")

    if type_ == 'signed':
        is_signed = True
        length = length_from_tokens()
    elif type_ == 'unsigned':
        length = length_from_tokens()
    elif type_ == 'float':
        is_float = True
        length = 32
    elif type_ == 'double':
        is_float = True
        length = 64
    elif type_ == 'bit':
        # As unsigned integer for now.
        length = 1
        minimum = 0
        maximum = 1
    elif type_ == 'char':
        # As unsigned integer for now.
        length = 8
    elif type_ in ['string', 'raw']:
        # As unsigned integer for now.
        length = length_from_tokens()
    else:
        # Enum. As unsigned integer for now.
        length = length_from_tokens()
        enum = _get_enum(enums, type_)

    return is_signed, is_float, length, enum, minimum, maximum


def _load_signal_attributes(tokens, enum, enums, minimum, maximum, spn):
    # Default values.
    factor = 1
    offset = 0
    unit = None
    default = None

    for item in tokens:
        if isinstance(item, list):
            key, value = item

            if key == '/f:':
                factor = num(value)
            elif key == '/o:':
                offset = num(value)
            elif key == '/min:':
                minimum = num(value)
            elif key == '/max:':
                maximum = num(value)
            elif key == '/e:':
                enum = _get_enum(enums, value)
            elif key == '/spn:':
                spn = parse_int(value, 'the SPN')
            elif key == '/d:':
                default = _load_default(value)
            else:
                LOGGER.debug("Ignoring unsupported message attribute '%s'.", key)
        elif item.startswith('/u:"'):
            unit = item[4:-1].replace('\\"', '"')
        elif item.startswith('/u:'):
            unit = item[3:]
        else:
            raise ParseError(f'Internal error {item}.')

    return unit, factor, offset, enum, minimum, maximum, spn, default


def _load_default(value):
    """Return a SYM /d: default value as a number, or None if it is not one."""
    try:
        if re.fullmatch(r'-?[0-9A-F]+h', value):
            default = int(value[:-1], 16)
        else:
            default = num(value)
    except (ValueError, ParseError):
        LOGGER.debug("Ignoring non-numeric default value '%s'.", value)
        return None

    if not math.isfinite(default):
        LOGGER.debug("Ignoring non-finite default value '%s'.", value)
        return None

    return default


def _default_to_raw(default, conversion):
    """Convert a SYM /d: default value, which is a physical value, to a raw one."""
    if default is None:
        return None
    if conversion.scale == 0:
        LOGGER.debug("Ignoring default value %s of a signal with factor 0.", default)
        return None
    return conversion.scaled_to_raw(default)


def _load_signal(tokens, enums):
    # Default values.
    name = tokens[2]
    byte_order = 'little_endian'
    comment = None
    spn = None

    # Type and length.
    (is_signed,
     is_float,
     length,
     enum,
     minimum,
     maximum) = _load_signal_type_and_length(name,
                                             tokens[3],
                                             tokens[4],
                                             enums)

    # Byte order.
    if tokens[6] == ['-m']:
        byte_order = 'big_endian'

    # Comment.
    if tokens[8]:
        comment = _load_comment(tokens[8][0])

    # The rest.
    unit, factor, offset, enum, minimum, maximum, spn, default = _load_signal_attributes(
        tokens[7],
        enum,
        enums,
        minimum,
        maximum,
        spn)

    conversion = BaseConversion.factory(
        scale=factor,
        offset=offset,
        choices=enum,
        is_float=is_float,
    )

    return Signal(name=name,
                  start=offset,
                  length=length,
                  receivers=[],
                  byte_order=byte_order,
                  is_signed=is_signed,
                  conversion=conversion,
                  minimum=minimum,
                  maximum=maximum,
                  unit=unit,
                  comment=comment,
                  is_multiplexer=False,
                  spn=spn,
                  raw_initial=_default_to_raw(default, conversion))


def _load_signals(tokens, enums):
    section = _get_section_tokens(tokens, '{SIGNALS}')
    signals = {}

    for signal in section:
        signal = _load_signal(signal, enums)
        signals[signal.name] = signal

    return signals


def _load_message_signal(tokens,
                         signals,
                         multiplexer_signal,
                         multiplexer_ids):
    name = tokens[2]

    try:
        signal = signals[name]
    except KeyError:
        raise ParseError(f"Signal '{name}' is not defined.") from None

    start = parse_int(tokens[3], f"the start bit of signal '{name}'")
    start = _convert_start(start, signal.byte_order)

    conversion = BaseConversion.factory(
        scale=signal.scale,
        offset=signal.offset,
        choices=signal.choices,
        is_float=signal.is_float,
    )

    return Signal(name=signal.name,
                  start=start,
                  length=signal.length,
                  receivers=signal.receivers,
                  byte_order=signal.byte_order,
                  is_signed=signal.is_signed,
                  conversion=conversion,
                  minimum=signal.minimum,
                  maximum=signal.maximum,
                  unit=signal.unit,
                  comment=signal.comment,
                  is_multiplexer=signal.is_multiplexer,
                  multiplexer_ids=multiplexer_ids,
                  multiplexer_signal=multiplexer_signal,
                  spn=signal.spn,
                  raw_initial=signal.raw_initial)

def _convert_start(start, byte_order):
    if byte_order == 'big_endian':
        start = (8 * (start // 8) + (7 - (start % 8)))
    return start

def _load_message_variable(tokens,
                           enums,
                           multiplexer_signal,
                           multiplexer_ids):
    # Default values.
    name = tokens[2]
    byte_order = 'little_endian'
    start = parse_int(tokens[4], f"the start bit of variable '{name}'")
    comment = None
    spn = None

    # Type and length.
    (is_signed,
     is_float,
     length,
     enum,
     minimum,
     maximum) = _load_signal_type_and_length(name,
                                             tokens[3],
                                             [tokens[6]],
                                             enums)

    # Byte order.
    if '-m' in tokens[7]:
        byte_order = 'big_endian'

    # Comment.
    if tokens[9]:
        comment = _load_comment(tokens[9][0])

    # The rest.
    unit, factor, offset, enum, minimum, maximum, spn, default = _load_signal_attributes(
        tokens[8],
        enum,
        enums,
        minimum,
        maximum,
        spn)

    start = _convert_start(start, byte_order)

    conversion = BaseConversion.factory(
        scale=factor,
        offset=offset,
        choices=enum,
        is_float=is_float,
    )

    return Signal(name=name,
                  start=start,
                  length=length,
                  receivers=[],
                  byte_order=byte_order,
                  is_signed=is_signed,
                  conversion=conversion,
                  minimum=minimum,
                  maximum=maximum,
                  unit=unit,
                  comment=comment,
                  is_multiplexer=False,
                  multiplexer_ids=multiplexer_ids,
                  multiplexer_signal=multiplexer_signal,
                  spn=spn,
                  raw_initial=_default_to_raw(default, conversion))


def _load_message_signals_inner(message_tokens,
                                signals,
                                enums,
                                multiplexer_signal=None,
                                multiplexer_ids=None):
    return [
        _load_message_signal(signal,
                             signals,
                             multiplexer_signal,
                             multiplexer_ids)
        for signal in message_tokens[3].get('Sig', [])
    ] + [
        _load_message_variable(variable,
                               enums,
                               multiplexer_signal,
                               multiplexer_ids)
        for variable in message_tokens[3].get('Var', [])
    ]


def _mux_branch_tokens(message_tokens, message_section_tokens):
    """The multiplexer branches of a message: the same-named sections
    without an ID that directly follow it. A same-named section with
    an ID is a separate message, even if it is multiplexed too, and
    the branches after it belong to that message.

    """
    branches = []
    following = False
    for tokens in message_section_tokens:
        if tokens is message_tokens:
            following = True
        elif following:
            if tokens[1] != message_tokens[1] or 'ID' in tokens[3]:
                break
            branches.append(tokens)

    return branches


def _load_muxed_message_signals(message_tokens,
                                message_section_tokens,
                                signals,
                                enums):
    def get_mutliplexer_ids(mux_tokens):
        base = 10
        mux_id = mux_tokens[6]
        if mux_id.endswith('h'):
            base = 16
            mux_id = mux_id[:-1]

        return [parse_int(mux_id,
                          f"the multiplexer value of '{mux_tokens[2]}'",
                          base)]

    mux_tokens = message_tokens[3]['Mux'][0]
    multiplexer_signal = mux_tokens[2]
    if '-m' in mux_tokens[7]:
        byte_order = 'big_endian'
    else:
        byte_order = 'little_endian'
    start = parse_int(mux_tokens[3],
                      f"the start bit of multiplexer '{multiplexer_signal}'")
    start = _convert_start(start, byte_order)
    if mux_tokens[8]:
        comment = _load_comment(mux_tokens[8][0])
    else:
        comment = None
    result = [
        Signal(name=multiplexer_signal,
               start=start,
               length=parse_int(
                   mux_tokens[5],
                   f"the length of multiplexer '{multiplexer_signal}'"),
               byte_order=byte_order,
               is_multiplexer=True,
               comment=comment,
        )
    ]

    multiplexer_ids = get_mutliplexer_ids(mux_tokens)
    result += _load_message_signals_inner(message_tokens,
                                          signals,
                                          enums,
                                          multiplexer_signal,
                                          multiplexer_ids)

    for tokens in _mux_branch_tokens(message_tokens,
                                     message_section_tokens):
        try:
            mux_tokens = tokens[3]['Mux'][0]
        except KeyError:
            raise ParseError(
                f"Missing Mux entry in a definition of the multiplexed "
                f"message '{tokens[1]}'.") from None

        multiplexer_ids = get_mutliplexer_ids(mux_tokens)
        result += _load_message_signals_inner(tokens,
                                              signals,
                                              enums,
                                              multiplexer_signal,
                                              multiplexer_ids)

    # The multiplexer signal is the first one and has no multiplexer ids.
    return [result[0], *merge_repeated_signals(result[1:])]


def _is_multiplexed(message_tokens):
    return 'Mux' in message_tokens[3]


def _load_message_signals(message_tokens,
                          message_section_tokens,
                          signals,
                          enums):
    if _is_multiplexed(message_tokens):
        return _load_muxed_message_signals(message_tokens,
                                           message_section_tokens,
                                           signals,
                                           enums)
    else:
        return _load_message_signals_inner(message_tokens,
                                           signals,
                                           enums)


def _get_senders(section_name: str) -> list[str]:
    """Generates a list of senders for a message based on the Send, Receive or Send/Receive
    flag defined in the SYM file. Since the Message object only has a senders property on it,
    it is easiest to translate Send flags into a sender named 'ECU', and translate Receive flags
    into a sender named 'Peripherals'. This is not the cleanest representation of the data,
    however, SYM files are unique in only having a Send, Receive or Send/Receive Direction. Most
    other file formats specify a list of custom-named sending devices
    """
    if section_name == '{SEND}':
        return [SEND_MESSAGE_SENDER]
    elif section_name == '{RECEIVE}':
        return [RECEIVE_MESSAGE_SENDER]
    elif section_name == '{SENDRECEIVE}':
        return [SEND_MESSAGE_SENDER, RECEIVE_MESSAGE_SENDER]
    else:
        raise ParseError(f'Unexpected message section named {section_name}')


def _load_message_length(message_tokens, message_section_tokens):
    name = message_tokens[1]
    length = 8

    if 'Len' in message_tokens[3]:
        length = parse_int(message_tokens[3]['Len'][0][2],
                           f"the length of message '{name}'")

    if not _is_multiplexed(message_tokens):
        return length

    # Each section of a multiplexed message may state its own length, and
    # the message has to be long enough for the longest one.
    for tokens in _mux_branch_tokens(message_tokens,
                                     message_section_tokens):
        if 'Len' in tokens[3]:
            length = max(length,
                         parse_int(tokens[3]['Len'][0][2],
                                   f"the length of message '{name}'"))

    return length


def _load_message(frame_id,
                  is_extended_frame,
                  is_fd,
                  message_tokens,
                  message_section_tokens,
                  signals,
                  enums,
                  strict,
                  sort_signals,
                  section_name):
    #print(message_tokens)
    # Default values.
    name = message_tokens[1]
    length = _load_message_length(message_tokens, message_section_tokens)
    cycle_time = None
    comment = None

    # Cycle time.
    try:
        cycle_time = num(message_tokens[3]['CycleTime'][0][2])
    except (KeyError, IndexError):
        pass

    # Comment.
    if message_tokens[3]['ID'][0][-1]:
        comment = _load_comment(message_tokens[3]['ID'][0][-1][0])

    return Message(frame_id=frame_id,
                   is_extended_frame=is_extended_frame,
                   name=name,
                   length=length,
                   unused_bit_pattern=0xff,
                   senders=_get_senders(section_name),
                   send_type=None,
                   cycle_time=cycle_time,
                   signals=_load_message_signals(message_tokens,
                                                 message_section_tokens,
                                                 signals,
                                                 enums),
                   comment=comment,
                   bus_name=None,
                   strict=strict,
                   is_fd=is_fd,
                   sort_signals=sort_signals)


def _parse_message_frame_ids(message):
    name = message[1]

    def to_int(string):
        return parse_int(string, f"the frame id of message '{name}'", 16)

    def is_extended_frame(string, type_str):
        # Length of 9 includes terminating 'h' for hex
        return len(string) == 9 or type_str.lower() in ['extended', 'fdextended']

    message = message[3]

    message_id = message['ID'][0]
    minimum = to_int(message_id[2][:-1])

    if message_id[3]:
        maximum = to_int(message_id[3][0][1:-1])
    else:
        maximum = minimum

    frame_ids = range(minimum, maximum + 1)

    message_type = 'Standard'
    if 'Type' in message:
        message_type = message['Type'][0][2]

    return (frame_ids,
            is_extended_frame(message_id[2], message_type),
            message_type.lower() in ['fdstandard', 'fdextended'])


def _load_message_section(section_name, tokens, signals, enums, strict, sort_signals):
    def has_frame_id(message):
        return 'ID' in message[3]

    message_section_tokens = _get_section_tokens(tokens, section_name)
    messages = []

    for message_tokens in message_section_tokens:
        if not has_frame_id(message_tokens):
            continue

        frame_ids, is_extended_frame, is_fd = _parse_message_frame_ids(message_tokens)

        for frame_id in frame_ids:
            message = _load_message(frame_id,
                                    is_extended_frame,
                                    is_fd,
                                    message_tokens,
                                    message_section_tokens,
                                    signals,
                                    enums,
                                    strict,
                                    sort_signals,
                                    section_name)
            messages.append(message)

    return messages


def _load_messages(tokens, signals, enums, strict, sort_signals):
    messages = _load_message_section('{SEND}', tokens, signals, enums, strict, sort_signals)
    messages += _load_message_section('{RECEIVE}', tokens, signals, enums, strict, sort_signals)
    messages += _load_message_section('{SENDRECEIVE}', tokens, signals, enums, strict, sort_signals)

    return messages


def _load_version(tokens):
    return tokens[1][2]


def _get_signal_name(signal: Signal) -> str:
    return signal.name[:MAX_SIGNAL_NAME_LENGTH]

def _get_enum_name(signal: Signal) -> str:
    """Returns the name of an enum for a signal. Returns the shortened
    signal name, plus the letter 'E', since the cantools database doesn't
    store enum names, unlike the SYM file
    """
    # Enum names are unquoted identifiers, unlike signal names.
    name = re.sub(r'[^0-9A-Za-z_]', '_', _get_signal_name(signal))
    if name[:1].isdecimal():
        name = '_' + name
    return name[:MAX_SIGNAL_NAME_LENGTH - 1] + 'E'

class _SymSignals:
    """Decides where each signal of a database is defined in a SYM file.

    {SIGNALS} holds one definition per signal name, which every message
    refers to with a Sig= line. Signals sharing that name but differing
    in type, length, scaling, choices etc. are written as Var= lines in
    their message instead, so they keep their own definition.

    """

    def __init__(self, database: InternalDatabase,
                 sort_signals: Callable[[list[Signal]], list[Signal]] | None) -> None:
        self.shared: dict[str, Signal] = {}
        self._names: dict[int, str] = {}
        self._variables: set[int] = set()
        self._enum_names: dict[int, str] = {}
        self._enums: dict[str, Signal] = {}

        for message in database.messages:
            signals = sort_signals(message.signals) if sort_signals else message.signals
            names: set[str] = set()
            written_names: dict[str, str] = {}

            for signal in signals:
                # Signals in different multiplexer branches of a message
                # may share a name, and are written with the same name.
                name = written_names.get(signal.name)
                if name is None:
                    name = _get_unique_signal_name(signal, names)
                    written_names[signal.name] = name
                self._names[id(signal)] = name
                shared = self.shared.setdefault(name, signal)

                if signal is not shared and not _same_definition(signal, shared):
                    self._variables.add(id(signal))

                if signal.choices:
                    self._enum_names[id(signal)] = _get_unique_enum_name(
                        signal, self._enums)

    def name(self, signal: Signal) -> str:
        return self._names[id(signal)]

    def is_variable(self, signal: Signal) -> bool:
        return id(signal) in self._variables

    def enum_name(self, signal: Signal) -> str:
        return self._enum_names[id(signal)]

    def enums(self) -> dict[str, Signal]:
        """Returns a signal with the choices of each enum, by enum name."""
        return self._enums


def _get_unique_signal_name(signal: Signal, names: set[str]) -> str:
    """Returns the name to write for a signal of a message. Cutting long
    names to MAX_SIGNAL_NAME_LENGTH can give two signals of a message the
    same name, so a number is added to make it unique in the message.

    """
    name = _get_signal_name(signal)
    suffix = 1
    while name in names:
        suffix += 1
        name = (signal.name[:MAX_SIGNAL_NAME_LENGTH - len(str(suffix)) - 1]
                + f'_{suffix}')
    names.add(name)
    return name


def _same_definition(signal: Signal, other: Signal) -> bool:
    return (_dump_signal_type(signal) == _dump_signal_type(other)
            and _dump_signal_attributes(signal, '') == _dump_signal_attributes(other, '')
            and signal.choices == other.choices)


def _get_unique_enum_name(signal: Signal, enum_choices: dict[str, Signal]) -> str:
    """Returns the name of the enum to use for the choices of a signal. Signals
    with equal choices share an enum, and differing choices get differing
    enum names.

    """
    enum_name = _get_enum_name(signal)
    suffix = 1
    while (other := enum_choices.setdefault(enum_name, signal)) is not signal:
        if other.choices == signal.choices:
            break
        suffix += 1
        enum_name = (_get_enum_name(signal)[:MAX_SIGNAL_NAME_LENGTH - len(str(suffix))]
                     + str(suffix))
    return enum_name


def _dump_string(value: str) -> str:
    # The loader reads \" inside a quoted string as a literal quote.
    return '"' + value.replace('"', '\\"') + '"'

def _dump_choice(enum_name: str, signal: Signal) -> str:
    # Example:
    # Enum=DPF_Actv_Options(0="notActive", 1="active", 2="rgnrtnNddAtmtcllyInttdActvRgnrt", 3="notAvailable")
    enum_str = f'Enum={enum_name}('
    for choice_count, (choice_number, choice_value) in enumerate((signal.choices or {}).items()):
        if choice_count % 10 == 0 and choice_count != 0:
            enum_str += ',\n'
        elif choice_count > 0:
            enum_str += ", "
        enum_str += f'{choice_number}={_dump_string(str(choice_value))}'
    enum_str += ')'
    return enum_str

def _dump_choices(sym_signals: _SymSignals) -> str:
    choices = [_dump_choice(enum_name, signal)
               for enum_name, signal in sym_signals.enums().items()]

    if choices:
        return '{ENUMS}\n' + '\n'.join(choices)
    else:
        return ''

def _get_signal_type(signal: Signal) -> str:
    if signal.is_float:
        if signal.length == 64:
            return 'double'
        else:
            return 'float'
    elif signal.is_signed:
        return 'signed'
    else:
        if signal.length == 1 and signal.minimum == 0 and signal.maximum == 1:
            return 'bit'

        return 'unsigned'

def _dump_comment(comment: str) -> str:
    # A SYM comment ends at the end of its line, so line breaks in a
    # comment (allowed in DBC, KCD and ARXML) are written as spaces.
    return ' // ' + re.sub(r'\r\n?|\n', ' ', comment)

def _dump_signal_type(signal: Signal) -> str:
    type_str = f'{_get_signal_type(signal)} {signal.length}'
    if signal.byte_order == 'big_endian':
        type_str += ' -m'
    return type_str

def _dump_signal_attributes(signal: Signal, enum_name: str) -> str:
    signal_str = ''
    if signal.unit:
        signal_str += f' /u:{_dump_string(signal.unit)}'
    if signal.conversion.scale != 1:
        signal_str += f' /f:{signal.conversion.scale}'
    if signal.conversion.offset != 0:
        signal_str += f' /o:{signal.conversion.offset}'
    if signal.maximum is not None:
        signal_str += f' /max:{signal.maximum}'
    if signal.minimum is not None:
        signal_str += f' /min:{signal.minimum}'
    if signal.spn and signal.spn != 0:
        signal_str += f' /spn:{signal.spn}'
    if signal.raw_initial is not None:
        default = signal.conversion.raw_to_scaled(signal.raw_initial, decode_choices=False)
        # SYM has no way to write inf or nan as a default value.
        if isinstance(default, (int, float)) and math.isfinite(default):
            signal_str += f' /d:{default}'
    if signal.choices:
        signal_str += f' /e:{enum_name}'
    if signal.comment:
        signal_str += _dump_comment(signal.comment)

    return signal_str

def _dump_signal(signal: Signal, sym_signals: _SymSignals) -> str:
    # Example:
    # Sig=alt_current unsigned 16 /u:A /f:0.05 /o:-1600 /max:1676.75 /d:0 // Alternator Current
    enum_name = sym_signals.enum_name(signal) if signal.choices else ''
    return (f'Sig={_dump_string(sym_signals.name(signal))} {_dump_signal_type(signal)}'
            + _dump_signal_attributes(signal, enum_name))

def _dump_variable(signal: Signal, sym_signals: _SymSignals) -> str:
    # Example:
    # Var=alt_current unsigned 0,16 /u:A /f:0.05 /o:-1600
    enum_name = sym_signals.enum_name(signal) if signal.choices else ''
    variable_str = (f'Var={_dump_string(sym_signals.name(signal))} {_get_signal_type(signal)} '
                    f'{_convert_start(signal.start, signal.byte_order)},{signal.length}')
    if signal.byte_order == 'big_endian':
        variable_str += ' -m'
    return variable_str + _dump_signal_attributes(signal, enum_name)

def _dump_signals(sym_signals: _SymSignals) -> str:
    signal_dumps = [_dump_signal(signal, sym_signals)
                    for signal in sym_signals.shared.values()]

    if signal_dumps:
        return '{SIGNALS}\n' + '\n'.join(signal_dumps)
    else:
        return ''

def _dump_message(message: Message, signals: list[Signal], sym_signals: _SymSignals,
                  min_frame_id: int | None, max_frame_id: int | None = None,
                  multiplexer_id: int | None = None, multiplexer_signal: Signal | None = None) -> str:
    # Example:
    # [TestMessage]
    # ID=14A30000h
    # Type=Extended
    # Len=8
    # Sig=test_signal 0
    extended = ''
    if message.is_fd:
        if message.is_extended_frame:
            extended = 'Type=FDExtended\n'
        else:
            extended = 'Type=FDStandard\n'
    elif message.is_extended_frame:
        extended = 'Type=Extended\n'
    frame_id = ''
    frame_id_range = ''
    frame_id_newline = ''
    comment = ''
    # Frame id should be excluded for multiplexed messages after the first listed message instance
    if min_frame_id is not None:
        if message.is_extended_frame:
            frame_id = f'ID={min_frame_id:08X}h'
        else:
            frame_id = f'ID={min_frame_id:03X}h'
        if max_frame_id is not None:
            if message.is_extended_frame:
                frame_id_range = f'-{max_frame_id:08X}h'
            else:
                frame_id_range = f'-{max_frame_id:03X}h'
        frame_id_newline = '\n'
        if message.comment is not None:
            comment = _dump_comment(message.comment)
    message_str = (f'[{_dump_string(message.name)}]\n'
                   f'{frame_id}{frame_id_range}{comment}{frame_id_newline}'
                   f'{extended}Len={message.length}\n')
    if message.cycle_time:
        message_str += f'CycleTime={message.cycle_time}\n'
    if multiplexer_id is not None and multiplexer_signal is not None:
        m_flag = ''
        if multiplexer_signal.byte_order == 'big_endian':
            m_flag = '-m'
        if multiplexer_id < 0 and multiplexer_signal.is_signed:
            # The Mux= line has no type, so the multiplexer is unsigned
            # when it is loaded back.
            multiplexer_id += 1 << multiplexer_signal.length
        hex_multiplexer_id = f'{abs(multiplexer_id):X}'
        if not hex_multiplexer_id[0].isdigit():
            # SYM hex numbers start with a digit.
            hex_multiplexer_id = '0' + hex_multiplexer_id
        if multiplexer_id < 0:
            hex_multiplexer_id = '-' + hex_multiplexer_id
        multiplexer_signal_name = multiplexer_signal.name
        if not multiplexer_signal_name:
            raise ValueError(f"The name of the multiplexer signal with ID {hex_multiplexer_id} is empty. The database is corrupt.")
        start = _convert_start(multiplexer_signal.start, multiplexer_signal.byte_order)
        mux_str = (f'Mux={_dump_string(multiplexer_signal_name)} '
                   f'{start},{multiplexer_signal.length} {hex_multiplexer_id}h {m_flag}')
        if multiplexer_signal.comment:
            # The loader reads the multiplexer signal's comment from the
            # Mux line, not from its entry in {SIGNALS}.
            mux_str = mux_str.rstrip() + _dump_comment(multiplexer_signal.comment)
        message_str += mux_str + '\n'
    for signal in signals:
        if sym_signals.is_variable(signal):
            message_str += _dump_variable(signal, sym_signals) + '\n'
        else:
            start = _convert_start(signal.start, signal.byte_order)
            message_str += f'Sig={_dump_string(sym_signals.name(signal))} {start}\n'
    return message_str

def _dump_one_message(message: Message, sym_signals: _SymSignals,
                      min_frame_id: int, max_frame_id: int | None) -> list[str]:
    message_dumps = []
    if message.is_multiplexed():
        # _dump_messages() allows one multiplexer per message, so one
        # pass sorts the signals into the multiplexer, the signals of each
        # multiplexer id and the non-multiplexed signals. Signals in
        # different branches may share a name, so they are not looked up
        # by name.
        multiplexer_signal: Signal | None = None
        signals_by_multiplexer_id: dict[int, list[Signal]] = {}
        signals_with_ids: list[Signal] = []
        non_multiplexed_signals: list[Signal] = []
        for signal in message.signals:
            if signal.is_multiplexer:
                multiplexer_signal = signal
            elif signal.multiplexer_ids is not None:
                signals_with_ids.append(signal)
            elif signal.multiplexer_signal is None:
                non_multiplexed_signals.append(signal)

        assert multiplexer_signal is not None

        # The signal tree has the raw values of the multiplexer as ids.
        for signal in signals_with_ids:
            multiplexer_ids = get_raw_multiplexer_ids(multiplexer_signal,
                                                      signal.multiplexer_ids or [])
            for multiplexer_id in multiplexer_ids:
                signals_by_multiplexer_id.setdefault(multiplexer_id, []).append(signal)

        for signal_tree_signal in message.signal_tree:
            if isinstance(signal_tree_signal, collections.abc.Mapping):
                _signal_name, multiplexed_signals = next(iter(signal_tree_signal.items()))
                is_first_message = True
                # The signal tree also lists multiplexer ids without
                # signals, which are written as empty Mux= blocks.
                for multiplexer_id in multiplexed_signals:
                    message_dumps.append(_dump_message(message, signals_by_multiplexer_id.get(multiplexer_id, []) + non_multiplexed_signals, sym_signals,
                                                       min_frame_id if is_first_message else None, max_frame_id, multiplexer_id, multiplexer_signal))
                    is_first_message = False
    else:
        message_dumps.append(_dump_message(message, message.signals, sym_signals, min_frame_id, max_frame_id))

    return message_dumps

def _message_section(message: Message) -> str:
    if message.senders == [SEND_MESSAGE_SENDER]:
        return '{SEND}'
    elif message.senders == [RECEIVE_MESSAGE_SENDER]:
        return '{RECEIVE}'
    else:
        return '{SENDRECEIVE}'

def _same_message_definition(message: Message, other: Message,
                             sym_signals: _SymSignals) -> bool:
    """True if writing only ``message`` with a frame id range covering
    ``other`` would not change what loading the file back gives for
    ``other``: both render to the same SYM text (apart from the frame
    id) in the same section.

    """
    return (_message_section(message) == _message_section(other)
            and _dump_one_message(message, sym_signals, 0, None)
            == _dump_one_message(other, sym_signals, 0, None))

def _dump_messages(database: InternalDatabase, sym_signals: _SymSignals) -> str:
    # The loader reads one Mux= signal per message, so independent or
    # nested multiplexers would load back as a different message.
    for message in database.messages:
        num_multiplexers = sum(signal.is_multiplexer for signal in message.signals)
        if num_multiplexers > 1:
            raise ValueError(f"Message '{message.name}' has {num_multiplexers} multiplexer "
                             "signals, but only one can be written to SYM.")
        for signal in message.signals:
            # The types float and double have a fixed length, whatever
            # length is written next to them.
            if signal.is_float and signal.length not in (32, 64):
                raise ValueError(f"Signal '{signal.name}' in message '{message.name}' is a "
                                 f"{signal.length} bits floating point signal, which cannot "
                                 "be written to SYM.")

    sections: dict[str, list[str]] = {'{SEND}': [],
                                      '{RECEIVE}': [],
                                      '{SENDRECEIVE}': []}
    messages_with_name: Iterator[Message]
    for _message_name, messages_with_name in groupby(sorted(database.messages, key=lambda m: m.name), key=lambda m: m.name):
        # Cantools represents SYM CAN ID range with multiple messages - need to dedup multiple cantools messages
        # into a single message with a CAN ID range
        messages_with_name_list = sorted(messages_with_name,
                                         key=lambda m: m.frame_id)
        message = messages_with_name_list[0]
        min_frame_id = message.frame_id
        max_frame_id = messages_with_name_list[-1].frame_id
        entries: list[tuple[Message, int, int | None]]
        if (len(messages_with_name_list) > 1
                and max_frame_id - min_frame_id + 1 == len(messages_with_name_list)
                and all(_same_message_definition(message, other, sym_signals)
                        for other in messages_with_name_list)):
            entries = [(message, min_frame_id, max_frame_id)]
        else:
            # An id range loads back as copies of the first message, so
            # messages that share a name but not a definition (or whose
            # ids are not consecutive) are written one by one instead of
            # silently losing the differing ones.
            entries = [(separate, separate.frame_id, None)
                       for separate in messages_with_name_list]

        for entry_message, entry_min, entry_max in entries:
            if entry_message.is_multiplexed():
                # SYM has no syntax for an unconditional signal in a
                # multiplexed message; _dump_one_message() repeats the
                # non-multiplexed signals from the signal tree in every
                # Mux= block, so loading the file back makes them
                # conditional on the written multiplexer ids. That is
                # the standard PCAN representation and works for every
                # defined id, but the change of meaning should not be
                # silent.
                unconditional = [
                    signal_name
                    for signal_name in entry_message.signal_tree
                    if not isinstance(signal_name, collections.abc.Mapping)]
                if unconditional:
                    LOGGER.warning(
                        "Message '%s' has unconditional signal(s) %s "
                        "alongside a multiplexer. SYM cannot represent "
                        "that, so they are repeated in every Mux= block "
                        "and load back as conditional on the written "
                        "multiplexer ids.",
                        entry_message.name, ', '.join(unconditional))
            sections[_message_section(entry_message)].extend(
                _dump_one_message(entry_message, sym_signals,
                                  entry_min, entry_max))

    return ''.join(f'{section}\n' + '\n'.join(dumps) + '\n'
                   for section, dumps in sections.items() if dumps)

def dump_string(database: InternalDatabase, *, sort_signals:type_sort_signals=SORT_SIGNALS_DEFAULT) -> str:
    """Format given database in SYM file format.

    """
    if sort_signals == SORT_SIGNALS_DEFAULT:
        sort_signals = sort_signals_by_start_bit

    sym_str = 'FormatVersion=6.0 // Do not edit this line!\n'
    sym_str += 'Title="SYM Database"\n\n'

    sym_signals = _SymSignals(database, sort_signals)
    sym_str += _dump_choices(sym_signals) + '\n\n'
    sym_str += _dump_signals(sym_signals) + '\n\n'
    sym_str += _dump_messages(database, sym_signals)

    return sym_str

def load_string(string:str, strict:bool=True, sort_signals:type_sort_signals=sort_signals_by_start_bit) -> InternalDatabase:
    """Parse given string.

    """

    if not re.search('^FormatVersion=6.0', string, re.MULTILINE):
        raise ParseError('Only SYM version 6.0 is supported.')

    try:
        tokens = SymParser60().parse(string)
    except (TokenizeError, textparser.ParseError) as e:
        raise ParseError(str(e)) from e

    version = _load_version(tokens)
    enums = _load_enums(tokens)
    signals = _load_signals(tokens, enums)
    messages = _load_messages(tokens, signals, enums, strict, sort_signals)

    return InternalDatabase(messages,
                            [],
                            [],
                            version)
