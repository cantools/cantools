# Serialize a CAN database to DBC format.

import re
import sys
import typing
from collections import OrderedDict
from copy import deepcopy

from cantools.database.can.internal_database import InternalDatabase
from cantools.typechecking import Choices

from ....errors import ParseError
from ....utils import (
    SORT_SIGNALS_DEFAULT,
    sort_signals_by_start_bit_reversed,
    type_sort_attribute,
    type_sort_attributes,
    type_sort_choices,
    type_sort_signals,
)
from ...message import Message
from ...signal import Signal
from .dbc_attribute import DbcAttribute, DbcAttributeType
from .dbc_attribute_definition import (
    DbcAttributeDefinition,
    DbcAttributeDefinitionType,
)
from .dbc_loader import (
    ATTRIBUTE_DEFINITION_VFRAMEFORMAT,
    _get_enum_vframeformat_definition,
    dbc_assert_type,
    get_dbc_frame_id,
)
from .dbc_specifics import DbcSpecifics

DBC_FMT = (
    'VERSION "{version}"\r\n'
    '\r\n'
    '\r\n'
    'NS_ : \r\n'
    '\tNS_DESC_\r\n'
    '\tCM_\r\n'
    '\tBA_DEF_\r\n'
    '\tBA_\r\n'
    '\tVAL_\r\n'
    '\tCAT_DEF_\r\n'
    '\tCAT_\r\n'
    '\tFILTER\r\n'
    '\tBA_DEF_DEF_\r\n'
    '\tEV_DATA_\r\n'
    '\tENVVAR_DATA_\r\n'
    '\tSGTYPE_\r\n'
    '\tSGTYPE_VAL_\r\n'
    '\tBA_DEF_SGTYPE_\r\n'
    '\tBA_SGTYPE_\r\n'
    '\tSIG_TYPE_REF_\r\n'
    '\tVAL_TABLE_\r\n'
    '\tSIG_GROUP_\r\n'
    '\tSIG_VALTYPE_\r\n'
    '\tSIGTYPE_VALTYPE_\r\n'
    '\tBO_TX_BU_\r\n'
    '\tBA_DEF_REL_\r\n'
    '\tBA_REL_\r\n'
    '\tBA_DEF_DEF_REL_\r\n'
    '\tBU_SG_REL_\r\n'
    '\tBU_EV_REL_\r\n'
    '\tBU_BO_REL_\r\n'
    '\tSG_MUL_VAL_\r\n'
    '\r\n'
    'BS_:\r\n'
    '\r\n'
    'BU_: {bu}\r\n'
    '{val_table}'
    '\r\n'
    '\r\n'
    '{bo}\r\n'
    '\r\n'
    '{bo_tx_bu}\r\n'
    '{ev}\r\n'
    '\r\n'
    '{cm}\r\n'
    '{ba_def}\r\n'
    '{ba_def_rel}'
    '{ba_def_def}\r\n'
    '{ba_def_def_rel}'
    '{ba}\r\n'
    '{ba_rel}'
    '{val}\r\n'
    '{signal_types}\r\n'
    '{sig_group}\r\n'
    '{sig_mux_values}\r\n'
)

# Signal types.
SIGNAL_TYPE_FLOAT = 1
SIGNAL_TYPE_DOUBLE = 2

FLOAT_SIGNAL_TYPES = [
    SIGNAL_TYPE_FLOAT,
    SIGNAL_TYPE_DOUBLE
]

FLOAT_LENGTH_TO_SIGNAL_TYPE = {
    16: SIGNAL_TYPE_FLOAT,
    32: SIGNAL_TYPE_FLOAT,
    64: SIGNAL_TYPE_DOUBLE
}

ATTRIBUTE_DEFINITION_LONG_ENVVAR_NAME = DbcAttributeDefinition(
    'SystemEnvVarLongSymbol',
    default_value='',
    kind='EV_',
    type_name='STRING')
ATTRIBUTE_DEFINITION_LONG_NODE_NAME = DbcAttributeDefinition(
    'SystemNodeLongSymbol',
    default_value='',
    kind='BU_',
    type_name='STRING')

ATTRIBUTE_DEFINITION_LONG_MESSAGE_NAME = DbcAttributeDefinition(
    'SystemMessageLongSymbol',
    default_value='',
    kind='BO_',
    type_name='STRING')

ATTRIBUTE_DEFINITION_LONG_SIGNAL_NAME = DbcAttributeDefinition(
    'SystemSignalLongSymbol',
    default_value='',
    kind='SG_',
    type_name='STRING')

ATTRIBUTE_DEFINITION_BAUDRATE = DbcAttributeDefinition(
    name='Baudrate',
    default_value=125_000,
    type_name='INT',
    minimum=0,
    maximum=10*1024*1024)

ATTRIBUTE_DEFINITION_BAUDRATE_CANFD = DbcAttributeDefinition(
    name='BaudrateCANFD',
    default_value=2_000_000,
    type_name='INT',
    minimum=0,
    maximum=16*1024*1024)

ATTRIBUTE_DEFINITION_CANFD_BRS = DbcAttributeDefinition(
    name='CANFD_BRS',
    default_value='1',
    kind='BO_',
    type_name='ENUM',
    choices=['0', '1'])

ATTRIBUTE_DEFINITION_GENMSGCYCLETIME = DbcAttributeDefinition(
    name='GenMsgCycleTime',
    default_value=0,
    kind='BO_',
    type_name='INT',
    minimum=0,
    maximum=2**16-1)

ATTRIBUTE_DEFINITION_GENMSGSENDTYPE = DbcAttributeDefinition(
    name='GenMsgSendType',
    default_value='',
    kind='BO_',
    type_name='STRING')

ATTRIBUTE_DEFINITION_GENSIGSTARTVALUE = DbcAttributeDefinition[float](
    name='GenSigStartValue',
    default_value=0.0,
    kind='SG_',
    type_name='FLOAT',
    minimum=0,
    maximum=100000000000)

ATTRIBUTE_DEFINITION_SPN = DbcAttributeDefinition(
    name='SPN',
    default_value=0,
    kind='SG_',
    type_name='INT',
    minimum=0,
    maximum=524287)


class LongNamesConverter:
    def __init__(self, long_names: list[str]) -> None:

        self.long_to_short: dict[str, str] = {}
        self.short_to_long: dict[str, str] = {}

        for long_name in sorted(long_names, key=lambda s: (len(s), s)):
            short_name = long_name[:32]
            index = -1
            while short_name in self.short_to_long:
                index += 1
                short_name = f'{short_name[:27]}_{index:04d}'

            self.long_to_short[long_name] = short_name
            self.short_to_long[short_name] = long_name


def get_dbc_name(name: str) -> str:
    """Sanitize a name into a valid ASCII DBC identifier."""
    # Replace special chars with '_' (DBC identifiers are ASCII only).
    name = re.sub(r'\W', '_', name, flags=re.ASCII)
    # Prepend '_' if empty or starts with a digit.
    if not name or name[0].isdigit():
        name = '_' + name

    return name


def _make_unique_dbc_names(names: list[str]) -> list[str]:
    """Sanitize a sequence of names for DBC while keeping them unique.

    Names that are already valid DBC identifiers stay unchanged. Names that
    need sanitization receive a numeric suffix (_2, _3, ...) if their
    sanitized form collides with another name in the sequence.
    """
    sanitized = [get_dbc_name(name) for name in names]
    # Reserve names that are already valid DBC identifiers so sanitizing
    # a colliding neighbor cannot force them to be renamed.
    used = {
        name
        for name, clean in zip(names, sanitized, strict=True)
        if name == clean
    }
    result: list[str] = []

    for name, clean in zip(names, sanitized, strict=True):
        if name == clean:
            result.append(clean)
            continue

        # Disambiguate colliding sanitized names with _2, _3, ...
        candidate = clean
        suffix = 1
        while candidate in used:
            suffix += 1
            candidate = f'{clean}_{suffix}'

        used.add(candidate)
        result.append(candidate)

    return result


def get_attribute_definition(database: InternalDatabase, name: str, default: DbcAttributeDefinitionType) -> DbcAttributeDefinitionType:
    if database.dbc is None:
        database.dbc = DbcSpecifics()

    if name not in database.dbc.attribute_definitions:
        database.dbc.attribute_definitions[name] = default

    return database.dbc.attribute_definitions[name]


def get_long_envvar_name_attribute_definition(database: InternalDatabase) -> DbcAttributeDefinition[str]:
    return dbc_assert_type(get_attribute_definition(database,
                                                    'SystemEnvVarLongSymbol',
                                                    ATTRIBUTE_DEFINITION_LONG_ENVVAR_NAME), DbcAttributeDefinition)


def get_long_node_name_attribute_definition(database: InternalDatabase) -> DbcAttributeDefinition[str]:
    return dbc_assert_type(get_attribute_definition(database,
                                                    'SystemNodeLongSymbol',
                                                    ATTRIBUTE_DEFINITION_LONG_NODE_NAME), DbcAttributeDefinition)


def get_long_message_name_attribute_definition(database: InternalDatabase) -> DbcAttributeDefinition[str]:
    return dbc_assert_type(get_attribute_definition(database,
                                                    'SystemMessageLongSymbol',
                                                    ATTRIBUTE_DEFINITION_LONG_MESSAGE_NAME), DbcAttributeDefinition)


def get_long_signal_name_attribute_definition(database: InternalDatabase) -> DbcAttributeDefinition[str]:
    return dbc_assert_type(get_attribute_definition(database,
                                                    'SystemSignalLongSymbol',
                                                    ATTRIBUTE_DEFINITION_LONG_SIGNAL_NAME), DbcAttributeDefinition)


def try_remove_attribute(dbc: DbcSpecifics, name: str) -> None:
    if dbc is not None and name in dbc.attributes:
        dbc.attributes.pop(name)


def _collect_node_names(database: InternalDatabase) -> list[str]:
    """Collect unique node names across declarations and reference sites.

    Collecting from all reference sites (not only ``database.nodes``)
    ensures undeclared sender/receiver/relation/envvar node names are mapped
    consistently.
    """
    names: list[str] = [node.name for node in database.nodes]

    for message in database.messages:
        names.extend(message.senders)
        names.extend(sorted(message.message_receivers))
        for signal in message.signals:
            names.extend(signal.receivers)

    if database.dbc is not None:
        if database.dbc.relation_attributes is not None:
            relation_attributes = database.dbc.relation_attributes
            for node_map in relation_attributes.node_message_relations.values():
                names.extend(node_map)
            for signal_map in relation_attributes.node_signal_relations.values():
                for node_map in signal_map.values():
                    names.extend(node_map)

        for envvar in database.dbc.environment_variables.values():
            names.extend(envvar.access_nodes)

    return list(dict.fromkeys(names))


def _remove_special_chars_nodes(database: InternalDatabase) -> None:
    """Sanitize node names uniquely and update all node references."""
    all_node_names = _collect_node_names(database)
    node_name_map = dict(
        zip(all_node_names, _make_unique_dbc_names(all_node_names), strict=True)
    )
    _rename_nodes(database, node_name_map)


def _rename_nodes(database: InternalDatabase, node_name_map: dict[str, str]) -> None:
    """Apply the same name mapping to declarations and all node references."""
    def rename(name: str) -> str:
        # A shared sender or receiver list can already contain the new name.
        return node_name_map.get(name, name)

    for node in database.nodes:
        node.name = rename(node.name)

    # Mutate sender/receiver lists in place to preserve caller list aliases.
    for message in database.messages:
        message.senders[:] = [rename(sender) for sender in message.senders]
        if message.message_receivers:
            mapped_receivers = {
                rename(receiver) for receiver in message.message_receivers
            }
            message.message_receivers.clear()
            message.message_receivers.update(mapped_receivers)
        for signal in message.signals:
            signal.receivers[:] = [
                rename(receiver) for receiver in signal.receivers
            ]

    if database.dbc is not None:
        for envvar in database.dbc.environment_variables.values():
            envvar.access_nodes[:] = [
                rename(node_name) for node_name in envvar.access_nodes
            ]

        # Re-key node relation attribute maps (BU_BO_REL_ and BU_SG_REL_).
        if database.dbc.relation_attributes is not None:
            relation_attributes = database.dbc.relation_attributes
            for frame_id, node_map in relation_attributes.node_message_relations.items():
                relation_attributes.node_message_relations[frame_id] = OrderedDict(
                    (rename(node_name), attrs)
                    for node_name, attrs in node_map.items()
                )

            for signal_map in relation_attributes.node_signal_relations.values():
                for signal_name, node_map in signal_map.items():
                    signal_map[signal_name] = OrderedDict(
                        (rename(node_name), attrs)
                        for node_name, attrs in node_map.items()
                    )


def _remove_special_chars_messages(database: InternalDatabase) -> None:
    """Sanitize message names uniquely across the database."""
    new_message_names = _make_unique_dbc_names(
        [message.name for message in database.messages]
    )

    for message, new_message_name in zip(
        database.messages, new_message_names, strict=True
    ):
        message.name = new_message_name


def _remove_special_chars_signal_groups(
    message: Message,
    signal_name_map: dict[str, str],
) -> None:
    """Sanitize signal group names and update their signal references."""
    if message.signal_groups is None:
        return

    group_names = [signal_group.name for signal_group in message.signal_groups]
    new_group_names = _make_unique_dbc_names(group_names)

    for signal_group, new_group_name in zip(
        message.signal_groups, new_group_names, strict=True
    ):
        signal_group.name = new_group_name
        signal_group.signal_names = [
            signal_name_map.get(sig_name, get_dbc_name(sig_name))
            for sig_name in signal_group.signal_names
        ]


def _remove_special_chars_signals(database: InternalDatabase) -> None:
    """Sanitize signal names per message and update signal references."""
    relation_attributes = (
        database.dbc.relation_attributes if database.dbc is not None else None
    )

    for message in database.messages:
        signal_names = [signal.name for signal in message.signals]
        new_signal_names = _make_unique_dbc_names(signal_names)
        signal_name_map = dict(zip(signal_names, new_signal_names, strict=True))

        for signal, new_signal_name in zip(
            message.signals, new_signal_names, strict=True
        ):
            signal.name = new_signal_name
            if signal.multiplexer_signal is not None:
                signal.multiplexer_signal = signal_name_map.get(
                    signal.multiplexer_signal,
                    get_dbc_name(signal.multiplexer_signal),
                )

        _remove_special_chars_signal_groups(message, signal_name_map)

        # Re-key signal relation attributes (BU_SG_REL_) for this frame.
        if relation_attributes is not None:
            frame_id = get_dbc_frame_id(message)
            frame_signal_map = relation_attributes.node_signal_relations.get(frame_id)
            if frame_signal_map is not None:
                relation_attributes.node_signal_relations[frame_id] = OrderedDict(
                    (
                        signal_name_map.get(sig_name, get_dbc_name(sig_name)),
                        node_map,
                    )
                    for sig_name, node_map in frame_signal_map.items()
                )


def remove_special_chars(database: InternalDatabase) -> InternalDatabase:
    """Sanitize node, message, signal and signal group names for DBC."""
    _remove_special_chars_nodes(database)
    _remove_special_chars_messages(database)
    _remove_special_chars_signals(database)

    return database


def make_node_names_unique(database: InternalDatabase, shorten_long_names: bool) -> None:
    # Undeclared receivers can already occupy a declared node's short name.
    converter = LongNamesConverter(_collect_node_names(database))
    node_name_map: dict[str, str] = {}

    for node in database.nodes:
        long_name = node.name
        short_name = converter.long_to_short[long_name]
        try_remove_attribute(node.dbc, 'SystemNodeLongSymbol')

        if (long_name == short_name) or not shorten_long_names:
            continue

        if node.dbc is None:
            node.dbc = DbcSpecifics()

        node.dbc.attributes['SystemNodeLongSymbol'] = DbcAttribute(
            long_name,
            get_long_node_name_attribute_definition(database))
        node_name_map[long_name] = short_name

    if node_name_map:
        _rename_nodes(database, node_name_map)


def make_message_names_unique(database: InternalDatabase, shorten_long_names: bool) -> None:
    converter = LongNamesConverter([message.name for message in database.messages])

    for message in database.messages:
        long_name = message.name
        short_name = converter.long_to_short[long_name]
        if message.dbc is not None:
            try_remove_attribute(message.dbc, 'SystemMessageLongSymbol')

        if (long_name == short_name) or not shorten_long_names:
            continue

        if message.dbc is None:
            message.dbc = DbcSpecifics()

        message.dbc.attributes['SystemMessageLongSymbol'] = DbcAttribute(
            long_name,
            get_long_message_name_attribute_definition(database))
        message.name = short_name


def update_signal_relation_attribute_names(database: InternalDatabase,
                                           message: Message,
                                           converter: LongNamesConverter,
                                           shorten_long_names: bool) -> None:
    if database.dbc is None or database.dbc.relation_attributes is None or not shorten_long_names:
        return

    frame_id = get_dbc_frame_id(message)

    signal_map = database.dbc.relation_attributes.node_signal_relations.get(frame_id)
    if signal_map is None:
        return

    updated_signal_map = OrderedDict()
    for signal_name, value in signal_map.items():
        signal_name = converter.long_to_short.get(signal_name, signal_name)
        updated_signal_map[signal_name] = value

    database.dbc.relation_attributes.node_signal_relations[frame_id] = updated_signal_map


def make_signal_names_unique(database: InternalDatabase, shorten_long_names: bool) -> None:
    for message in database.messages:
        converter = LongNamesConverter([signal.name for signal in message.signals])
        update_signal_relation_attribute_names(
            database,
            message,
            converter,
            shorten_long_names)

        for signal in message.signals:
            long_name = signal.name
            short_name = converter.long_to_short[long_name]
            try_remove_attribute(signal.dbc, 'SystemSignalLongSymbol')

            if (long_name == short_name) or not shorten_long_names:
                continue

            if signal.dbc is None:
                signal.dbc = DbcSpecifics()

            signal.dbc.attributes['SystemSignalLongSymbol'] = DbcAttribute(
                long_name,
                get_long_signal_name_attribute_definition(database))
            signal.name = short_name

        if shorten_long_names:
            for signal in message.signals:
                if signal.multiplexer_signal is not None:
                    signal.multiplexer_signal = converter.long_to_short.get(
                        signal.multiplexer_signal,
                        signal.multiplexer_signal)

        if shorten_long_names and message.signal_groups:
            for signal_group in message.signal_groups:
                # A group may name a signal the message does not have
                # (any more). Drop it, as there is nothing to refer to.
                signal_group.signal_names = [
                    converter.long_to_short[long_name]
                    for long_name in signal_group.signal_names
                    if long_name in converter.long_to_short
                ]


def make_envvar_names_unique(database: InternalDatabase, shorten_long_names: bool) -> None:
    if database.dbc is None:
        return

    envvars = database.dbc.environment_variables.values()
    converter = LongNamesConverter([envvar.name for envvar in envvars])

    for envvar in envvars:
        long_name = envvar.name
        short_name = converter.long_to_short[long_name]
        try_remove_attribute(envvar.dbc, 'SystemEnvVarLongSymbol')

        if (long_name == short_name) or not shorten_long_names:
            continue

        envvar.dbc.attributes['SystemEnvVarLongSymbol'] = DbcAttribute(
            long_name,
            get_long_envvar_name_attribute_definition(database))
        envvar.name = short_name


def make_names_unique(database: InternalDatabase, shorten_long_names: bool) -> InternalDatabase:
    """Make message, signal and node names unique and add attributes for
    their long names.

    """

    make_node_names_unique(database, shorten_long_names)
    make_message_names_unique(database, shorten_long_names)
    make_signal_names_unique(database, shorten_long_names)
    make_envvar_names_unique(database, shorten_long_names)

    return database


def _dump_version(database: InternalDatabase) -> str:
    return '' if database.version is None else _escape_display_text(database.version)


def _dump_nodes(database: InternalDatabase) -> list[str]:
    node_names: list[str] = []

    for node in database.nodes:
        node_names.append(node.name)

    return node_names


def _escape_display_text(text: str) -> str:
    return text.replace('"', '\\"')


def _dump_value_tables(database: InternalDatabase) -> list[str]:
    val_table: list[str] = []

    if database.dbc is not None:
        for name, choices in database.dbc.value_tables.items():
            choices_list = [
                f'{number} "{_escape_display_text(str(text))}"'
                for number, text in sorted(choices.items(), reverse=True)
            ]
            val_table.append('VAL_TABLE_ {} {} ;'.format(name, ' '.join(choices_list)))

    return [*val_table, '']


# The largest finite values of 16 and 32 bits floating point signals.
MAX_FLOAT16 = float.fromhex('0x1.ffcp+15')
MAX_FLOAT32 = float.fromhex('0x1.fffffep+127')


def _dump_signal_range(signal: Signal) -> tuple[float, float]:
    """DBC has no one-sided range, so take a missing bound from the raw
    value range instead of writing 0, which can give min > max. An
    infinite bound becomes the largest finite number.

    """

    minimum, maximum = signal.minimum, signal.maximum

    if (minimum is None) != (maximum is None):
        raw_range: tuple[float, float]

        if signal.conversion.is_float:
            raw_limit = {16: MAX_FLOAT16, 32: MAX_FLOAT32}.get(signal.length, sys.float_info.max)
            raw_range = (-raw_limit, raw_limit)
        elif signal.is_signed:
            raw_range = (-(1 << (signal.length - 1)), (1 << (signal.length - 1)) - 1)
        else:
            raw_range = (0, (1 << signal.length) - 1)

        scaled_range = sorted(signal.scale * value + signal.offset for value in raw_range)

        if minimum is None:
            minimum = scaled_range[0]
        else:
            maximum = scaled_range[1]

    minimum = 0 if minimum is None else minimum
    maximum = 0 if maximum is None else maximum

    # DBC has no way to write infinity.
    return max(minimum, -sys.float_info.max), min(maximum, sys.float_info.max)


def _dump_messages(database: InternalDatabase, sort_signals: type_sort_signals) -> list[str]:
    message_lines: list[str] = []

    def format_mux(signal: Signal) -> str:
        # a multiplexer which is itself multiplexed has both markers, e.g. 'm2M'
        marker = ''
        if signal.multiplexer_ids is not None:
            marker += f'm{signal.multiplexer_ids[0]}'
        if signal.is_multiplexer:
            marker += 'M'
        return f' {marker}' if marker else ''

    def format_receivers(message: Message, signal: Signal) -> str:
        receivers = signal.receivers or sorted(message.message_receivers)
        if receivers:
            return ' ' + ','.join(receivers)
        else:
            return 'Vector__XXX'

    def format_senders(message: Message) -> str:
        if message.senders:
            return message.senders[0]
        else:
            return 'Vector__XXX'

    for message in database.messages:
        msg: list[str] = []
        msg.append(
            f'BO_ {get_dbc_frame_id(message)} {message.name}: {message.length} {format_senders(message)}')

        if callable(sort_signals):
            signals = sort_signals(message.signals)
        else:
            signals = message.signals
        for signal in signals:
            minimum, maximum = _dump_signal_range(signal)
            fmt = (' SG_ {name}{mux} : {start}|{length}@{byte_order}{sign}'
                   ' ({scale},{offset})'
                   ' [{minimum}|{maximum}] "{unit}" {receivers}')
            msg.append(fmt.format(
                name=signal.name,
                mux=format_mux(signal),
                start=signal.start,
                length=signal.length,
                receivers=format_receivers(message, signal),
                byte_order=(0 if signal.byte_order == 'big_endian' else 1),
                sign=('-' if signal.is_signed else '+'),
                scale=signal.scale,
                offset=signal.offset,
                minimum=minimum,
                maximum=maximum,
                unit='' if signal.unit is None else _escape_display_text(signal.unit)))

        message_lines.append('\r\n'.join(msg))

    return message_lines


def _dump_senders(database: InternalDatabase) -> list[str]:
    sender_lines: list[str] = []

    for message in database.messages:
        if len(message.senders) > 1:
            sender_lines.append(
                'BO_TX_BU_ {frame_id} : {senders};'.format(
                    frame_id=get_dbc_frame_id(message),
                    senders=','.join(message.senders)))

    return sender_lines


def _dump_comments(database: InternalDatabase, sort_signals: type_sort_signals) -> list[str]:
    comment_lines: list[str] = []

    global_comment = database.comment
    if isinstance(global_comment, dict):
        # DBC has no languages; prefer the language-less comment
        global_comment = next(
            (global_comment[lang] for lang in (None, 'FOR-ALL')
             if lang in global_comment),
            next(iter(global_comment.values()), None))

    if global_comment is not None:
        escaped_comment = global_comment.replace('"', '\\"')
        comment_lines.append(f'CM_ "{escaped_comment}";')

    for node in database.nodes:
        if node.comment is not None:
            comment_lines.append(
                'CM_ BU_ {name} "{comment}";'.format(
                    name=node.name,
                    comment=node.comment.replace('"', '\\"')))

    for message in database.messages:
        if message.comment is not None:
            comment_lines.append(
                'CM_ BO_ {frame_id} "{comment}";'.format(
                    frame_id=get_dbc_frame_id(message),
                    comment=message.comment.replace('"', '\\"')))

        if callable(sort_signals):
            signals = sort_signals(message.signals)
        else:
            signals = message.signals
        for signal in signals:
            if signal.comment is not None:
                comment_lines.append(
                    'CM_ SG_ {frame_id} {name} "{comment}";'.format(
                        frame_id=get_dbc_frame_id(message),
                        name=signal.name,
                        comment=signal.comment.replace('"', '\\"')))

    if database.dbc is not None:
        # Dump environment variable comments (CM_ EV_ <name> "comment";)
        for envvar in database.dbc.environment_variables.values():
            if envvar.comment is not None:
                escaped_comment = envvar.comment.replace('"', '\\"')
                comment_lines.append(f'CM_ EV_ {envvar.name} "{escaped_comment}";')

    return comment_lines


def _dump_signal_types(database: InternalDatabase) -> list[str]:
    signal_type_lines: list[str] = []

    for message in database.messages:
        for signal in message.signals:
            if not signal.is_float:
                continue

            signal_type_lines.append(
                f'SIG_VALTYPE_ {get_dbc_frame_id(message)} {signal.name} : {FLOAT_LENGTH_TO_SIGNAL_TYPE[signal.length]};')

    return signal_type_lines


def _need_startval_def(database: InternalDatabase) -> bool:
    return any(s.raw_initial is not None
               for m in database.messages
               for s in m.signals)


def _need_spn_def(database: InternalDatabase) -> bool:
    return any(s.spn is not None
               for m in database.messages
               for s in m.signals)


def _need_cycletime_def(database: InternalDatabase) -> bool:
    # If the user has added cycle times to a database which didn't start with them,
    # we need to add the global attribute definition so the output DBC is valid
    return any(m.cycle_time is not None
               for m in database.messages)


def _need_sendtype_def(database: InternalDatabase) -> bool:
    return any(m.send_type is not None for m in database.messages)


def _bus_is_canfd(database: InternalDatabase) -> bool:
    if database.dbc is None:
        return False

    bus_type = database.dbc.attributes.get('BusType', None)
    if bus_type is None:
        return False
    return bus_type.value == 'CAN FD'


V_FRAME_FORMATS = ('StandardCAN', 'ExtendedCAN', 'J1939PG',
                   'StandardCAN_FD', 'ExtendedCAN_FD')


def _need_vframeformat_def(database: InternalDatabase) -> bool:
    # A CAN FD frame is only marked as such by its "VFrameFormat"
    # attribute. Databases loaded from other formats (e.g., ARXML) or
    # created in code have no DBC "BusType" attribute, so their CAN FD
    # frames need the definition as well.
    return any(m.is_fd for m in database.messages)


def _add_fd_vframeformat_choices(definition: DbcAttributeDefinitionType) -> None:
    # An integer "VFrameFormat" holds indices into the same choices as the
    # enumeration below (e.g. "INT 0 3" for classic CAN only). Widen its
    # range to the last of them, or the CAN FD indices written for the
    # messages lie outside the file's own definition.
    if definition.type_name == 'INT' and definition.maximum is not None:
        definition.maximum = max(definition.maximum,
                                 len(ATTRIBUTE_DEFINITION_VFRAMEFORMAT.choices) - 1)
    # A "VFrameFormat" enumeration without the CAN FD choices (e.g. the
    # classic CANdb++ template) cannot mark a frame as CAN FD. Extend it
    # with the remaining choices of ATTRIBUTE_DEFINITION_VFRAMEFORMAT, so
    # the CAN FD choices get their standard indices and the existing
    # indices keep their meaning. A choice the enumeration already has is
    # not added twice.
    if definition.type_name != 'ENUM':
        return
    choices = definition.choices
    choices.extend([
        'reserved' if choice in choices else choice
        for choice in ATTRIBUTE_DEFINITION_VFRAMEFORMAT.choices[len(choices):]
    ])


def _dump_attribute_definitions(database: InternalDatabase) -> list[str]:
    attribute_definition_lines: list[str] = []

    if database.dbc is None:
        return attribute_definition_lines

    definitions = database.dbc.attribute_definitions

    # define "GenMsgCycleTime" attribute for specifying the cycle
    # times of messages if it has not been explicitly defined
    if 'GenMsgCycleTime' not in definitions and _need_cycletime_def(database):
        definitions['GenMsgCycleTime'] = ATTRIBUTE_DEFINITION_GENMSGCYCLETIME

    # Without an existing enumeration, store names without assigning vendor indices.
    if 'GenMsgSendType' not in definitions and _need_sendtype_def(database):
        definitions['GenMsgSendType'] = ATTRIBUTE_DEFINITION_GENMSGSENDTYPE

    if 'GenSigStartValue' not in definitions and _need_startval_def(database):
        definitions['GenSigStartValue'] = ATTRIBUTE_DEFINITION_GENSIGSTARTVALUE
    if 'SPN' not in definitions and _need_spn_def(database):
        definitions['SPN'] = ATTRIBUTE_DEFINITION_SPN

    # create 'Baudrate' attribute definition
    if len(database.buses) == 1 and database.buses[0].baudrate is not None:
        # add a definition of the `Baudrate` attribute if it is needed
        # and not yet present
        if 'Baudrate' not in definitions:
            definitions['Baudrate'] = ATTRIBUTE_DEFINITION_BAUDRATE
    # remove the definition of the `Baudrate` attribute if it is
    # not needed
    elif 'Baudrate' in definitions:
        del definitions['Baudrate']

    # create 'BaudrateCANFD' attribute definition (Vector CANdb++ name)
    if len(database.buses) == 1 and database.buses[0].fd_baudrate is not None:
        if 'BaudrateCANFD' not in definitions:
            definitions['BaudrateCANFD'] = ATTRIBUTE_DEFINITION_BAUDRATE_CANFD
        # Prefer the Vector attribute name when writing.
        if 'BaudrateFD' in definitions:
            del definitions['BaudrateFD']
    elif 'BaudrateCANFD' in definitions:
        del definitions['BaudrateCANFD']

    # create 'VFrameFormat' and 'CANFD_BRS' attribute definitions if
    # bus is CAN FD, or if CAN FD frames would otherwise be written
    # without a frame format
    if _bus_is_canfd(database) or (
            'VFrameFormat' not in definitions
            and _need_vframeformat_def(database)):
        if 'VFrameFormat' not in definitions:
            definitions['VFrameFormat'] = ATTRIBUTE_DEFINITION_VFRAMEFORMAT
        if 'CANFD_BRS' not in definitions:
            definitions['CANFD_BRS'] = ATTRIBUTE_DEFINITION_CANFD_BRS
    if 'VFrameFormat' in definitions and _need_vframeformat_def(database):
        _add_fd_vframeformat_choices(definitions['VFrameFormat'])

    def get_kind(definition: DbcAttributeDefinitionType) -> str:
        return '' if definition.kind is None else definition.kind + ' '

    for definition in definitions.values():
        if definition.type_name == 'ENUM':
            choices = ','.join([f'"{_escape_display_text(str(choice))}"'
                                for choice in definition.choices])
            attribute_definition_lines.append(
                f'BA_DEF_ {get_kind(definition)} "{definition.name}" {definition.type_name}  {choices};')
        elif definition.type_name in ['INT', 'FLOAT', 'HEX']:
            attribute_definition_lines.append(
                f'BA_DEF_ {get_kind(definition)} "{definition.name}" {definition.type_name}{definition.formatted_minimum}{definition.formatted_maximum};')
        elif definition.type_name == 'STRING':
            attribute_definition_lines.append(
                f'BA_DEF_ {get_kind(definition)} "{definition.name}" {definition.type_name} ;')

    return attribute_definition_lines


def _dump_relation_attribute_definitions(database: InternalDatabase) -> list[str]:
    relation_attribute_definition_lines: list[str] = []

    if database.dbc is None:
        return relation_attribute_definition_lines

    definitions = database.dbc.relation_attribute_definitions

    for definition in definitions.values():
        if definition.type_name == 'ENUM':
            choices = ','.join([f'"{_escape_display_text(str(choice))}"'
                                for choice in definition.choices])
            relation_attribute_definition_lines.append(
                f'BA_DEF_REL_ {definition.kind}  "{definition.name}" {definition.type_name}  {choices};')
        elif definition.type_name in ['INT', 'FLOAT', 'HEX']:
            relation_attribute_definition_lines.append(
                f'BA_DEF_REL_ {definition.kind}  "{definition.name}" {definition.type_name}{definition.formatted_minimum}{definition.formatted_maximum};')
        elif definition.type_name == 'STRING':
            relation_attribute_definition_lines.append(
                f'BA_DEF_REL_ {definition.kind}  "{definition.name}" {definition.type_name} ;')

    return relation_attribute_definition_lines


def _dump_attribute_definition_defaults(database: InternalDatabase) -> list[str]:
    attribute_definition_default_lines: list[str] = []

    if database.dbc is None:
        return attribute_definition_default_lines

    definitions = database.dbc.attribute_definitions

    for definition in definitions.values():
        if definition.default_value is not None:
            value = definition.default_value
            if definition.type_name in ['STRING', 'ENUM']:
                value = _escape_display_text(str(value))
                fmt = 'BA_DEF_DEF_  "{name}" "{value}";'
            else:
                fmt = 'BA_DEF_DEF_  "{name}" {value};'

            attribute_definition_default_lines.append(fmt.format(name=definition.name,
                                                                 value=value))

    return attribute_definition_default_lines


def _dump_relation_attribute_definition_defaults(database: InternalDatabase) -> list[str]:
    relation_attribute_definition_default_lines: list[str] = []

    if database.dbc is None:
        return relation_attribute_definition_default_lines

    definitions = database.dbc.relation_attribute_definitions

    for definition in definitions.values():
        if definition.default_value is not None:
            value = definition.default_value
            if definition.type_name in ['STRING', 'ENUM']:
                value = _escape_display_text(str(value))
                fmt = 'BA_DEF_DEF_REL_ "{name}" "{value}";'
            else:
                fmt = 'BA_DEF_DEF_REL_ "{name}" {value};'

            relation_attribute_definition_default_lines.append(
                fmt.format(name=definition.name,
                           value=value))

    return relation_attribute_definition_default_lines


def _sync_send_type(message: Message,
                    definition: DbcAttributeDefinitionType,
                    attributes: OrderedDict[str, DbcAttributeType]) -> None:
    name = definition.name
    send_type = message.send_type
    if send_type is None:
        attributes.pop(name, None)
        return
    if not isinstance(send_type, str):
        raise TypeError(f'Expected a name for GenMsgSendType on message {message.name}.')

    is_default = send_type == definition.default_value
    if definition.type_name == 'ENUM':
        choices = definition.choices
        # Preserve the original index when multiple choices have the same name.
        old = attributes.get(name)
        if (old is not None and isinstance(old.value, int)
                and 0 <= old.value < len(choices) and choices[old.value] == send_type
                and (not is_default or choices.count(send_type) > 1)):
            return
        if is_default:
            attributes.pop(name, None)
            return
        if send_type not in choices:
            raise ValueError(f'Unknown GenMsgSendType {send_type!r} for message {message.name}.')
        attributes[name] = DbcAttribute(
            value=choices.index(send_type),
            definition=dbc_assert_type(definition, DbcAttributeDefinition))
    elif definition.type_name == 'STRING':
        # An explicit empty string is distinct from an unset send type.
        if send_type and is_default:
            attributes.pop(name, None)
            return
        attributes[name] = DbcAttribute(
            value=send_type,
            definition=dbc_assert_type(definition, DbcAttributeDefinition))
    else:
        raise ValueError(f'Cannot write GenMsgSendType for message {message.name} '
                         f'with definition type {definition.type_name}.')


def _dump_attributes(database: InternalDatabase, sort_signals: type_sort_signals, sort_attributes: type_sort_attributes) -> list[str]:
    attribute_lines: list[str] = []

    if database.dbc is None:
        return attribute_lines

    attributes: list[type_sort_attribute] = []

    # remove the old 'Baudrate' attribute if it exists. We synchronize
    # that DBC attribute with the `.baudrate` attribute of the
    # high-level bus description object below.
    if 'Baudrate' in database.dbc.attributes:
        del database.dbc.attributes['Baudrate']

    # Same for the CAN FD data-phase rate. Prefer Vector's BaudrateCANFD
    # and drop the BaudrateFD alias so dumps use a single attribute name.
    if 'BaudrateCANFD' in database.dbc.attributes:
        del database.dbc.attributes['BaudrateCANFD']
    if 'BaudrateFD' in database.dbc.attributes:
        del database.dbc.attributes['BaudrateFD']

    # add a new 'Baudrate' attribute
    baudrate = None
    fd_baudrate = None
    if len(database.buses) == 1:
        baudrate = database.buses[0].baudrate
        fd_baudrate = database.buses[0].fd_baudrate
    if baudrate is not None:
        baudrate_attribute_definition = database.dbc.attribute_definitions.get('Baudrate')
        if baudrate_attribute_definition is None:
            raise ParseError('Database defines a baudrate but no definition for '
                             'the corresponding attribute')
        database.dbc.attributes['Baudrate'] = DbcAttribute[int](
            value=int(baudrate),
            definition=typing.cast('DbcAttributeDefinition[int]', baudrate_attribute_definition))

    if fd_baudrate is not None:
        fd_baudrate_attribute_definition = database.dbc.attribute_definitions.get(
            'BaudrateCANFD')
        if fd_baudrate_attribute_definition is None:
            raise ParseError('Database defines an FD baudrate but no definition '
                             'for the corresponding attribute')
        database.dbc.attributes['BaudrateCANFD'] = DbcAttribute[int](
            value=int(fd_baudrate),
            definition=typing.cast('DbcAttributeDefinition[int]',
                                   fd_baudrate_attribute_definition))

    for attribute in database.dbc.attributes.values():
        attributes.append(('dbc', attribute, None, None, None, None))

    for envvar in database.dbc.environment_variables.values():
        if envvar.dbc is not None:
            for attribute in envvar.dbc.attributes.values():
                attributes.append(('envvar', attribute, None, None, None, envvar))

    for node in database.nodes:
        if node.dbc is not None:
            for attribute in node.dbc.attributes.values():
                attributes.append(('node', attribute, node, None, None, None))

    for message in database.messages:
        msg_attributes = OrderedDict[str, DbcAttributeType]()
        if message.dbc is not None:
            msg_attributes = deepcopy(message.dbc.attributes)

        # synchronize the attribute for the message cycle time with
        # the cycle time specified by the message object
        msg_cycle_time = message.cycle_time or 0

        gen_msg_cycle_time_def = database.dbc.attribute_definitions.get('GenMsgCycleTime')

        if gen_msg_cycle_time_def is not None and msg_cycle_time != gen_msg_cycle_time_def.default_value:
            msg_attributes['GenMsgCycleTime'] = DbcAttribute(
                value=msg_cycle_time,
                definition=dbc_assert_type(gen_msg_cycle_time_def, DbcAttributeDefinition),
            )
        elif 'GenMsgCycleTime' in msg_attributes:
            del msg_attributes['GenMsgCycleTime']

        send_type_def = database.dbc.attribute_definitions.get('GenMsgSendType')
        if send_type_def is not None and send_type_def.kind == 'BO_':
            _sync_send_type(message, send_type_def, msg_attributes)

        # if bus is CAN FD, set VFrameFormat
        v_frame_format_def = None
        if database.dbc is not None:
            v_frame_format_def = database.dbc.attribute_definitions.get('VFrameFormat')
        if v_frame_format_def is not None:
            if message.protocol == 'j1939':
                v_frame_format_str = 'J1939PG'
            elif message.is_fd and message.is_extended_frame:
                v_frame_format_str = 'ExtendedCAN_FD'
            elif message.is_fd:
                v_frame_format_str = 'StandardCAN_FD'
            elif message.is_extended_frame:
                v_frame_format_str = 'ExtendedCAN'
            else:
                v_frame_format_str = 'StandardCAN'
            v_frame_format_def = _get_enum_vframeformat_definition(v_frame_format_def)
            # a loaded frame format is overwritten even with the default, or it goes
            # stale; other loaded values (e.g. 'reserved') are kept
            loaded_v_frame_format_str = None
            if 'VFrameFormat' in msg_attributes:
                loaded_v_frame_format_str = v_frame_format_def.choices[
                    int(msg_attributes['VFrameFormat'].value)]
            # only set the VFrameFormat if it is valid according to the attribute definition
            if (
                v_frame_format_str in v_frame_format_def.choices
                and (v_frame_format_str != v_frame_format_def.default_value
                     or loaded_v_frame_format_str in V_FRAME_FORMATS)
            ):
                msg_attributes['VFrameFormat'] = DbcAttribute(
                    value=str(v_frame_format_def.choices.index(v_frame_format_str)),
                    definition=v_frame_format_def,
                )


        # output all message attributes
        for attribute in msg_attributes.values():
            attributes.append(('message', attribute, None, message, None, None))

        # handle the signals contained in the message
        if callable(sort_signals):
            signals = sort_signals(message.signals)
        else:
            signals = message.signals
        for signal in signals:
            # retrieve the ordered dictionary of signal attributes
            sig_attributes = signal.dbc.attributes

            # synchronize the attribute for the signal start value with
            # the start value specified by the message object
            if signal.raw_initial is None and 'GenSigStartValue' in sig_attributes:
                del sig_attributes['GenSigStartValue']
            elif signal.raw_initial is not None:
                # the database may define GenSigStartValue as INT, so use its
                # definition and convert the value to its type like the loader
                gen_sig_start_value_def = dbc_assert_type(
                    database.dbc.attribute_definitions.get('GenSigStartValue'),
                    DbcAttributeDefinition)
                start_value: int | float
                if gen_sig_start_value_def.type_name in ('INT', 'HEX', 'ENUM'):
                    start_value = int(signal.raw_initial)
                else:
                    start_value = float(signal.raw_initial)
                sig_attributes['GenSigStartValue'] = DbcAttribute(
                    value=start_value,
                    definition=gen_sig_start_value_def)

            # synchronize the attribute for the J1939 suspect parameter
            # number with the SPN specified by the signal object
            spn_def = database.dbc.attribute_definitions.get('SPN')
            if signal.spn is None:
                sig_attributes.pop('SPN', None)
            elif spn_def is not None and ('SPN' in sig_attributes
                                          or signal.spn != spn_def.default_value):
                sig_attributes['SPN'] = DbcAttribute(
                    value=signal.spn,
                    definition=dbc_assert_type(spn_def, DbcAttributeDefinition))

            # output all signal attributes
            for attribute in sig_attributes.values():
                attributes.append(('signal', attribute, None, message, signal, None))

    if callable(sort_attributes):
        attributes = sort_attributes(attributes)

    for attribute_kind, attribute_to_dump, node_to_dump, message_to_dump, signal_to_dump, envvar_to_dump in attributes:
        if attribute_kind == 'dbc':
            attribute_lines.append(f'BA_ "{attribute_to_dump.definition.name}" '
                                   f'{attribute_to_dump.formatted_value};')
        elif attribute_kind == 'envvar':
            if envvar_to_dump is None:
                raise ParseError(
                    f'Need to dump environment variable, but none has been specified')
            attribute_lines.append(f'BA_ "{attribute_to_dump.definition.name}" '
                                   f'{attribute_to_dump.definition.kind} '
                                   f'{envvar_to_dump.name} '
                                   f'{attribute_to_dump.formatted_value};')

        elif attribute_kind == 'node':
            if node_to_dump is None:
                raise ParseError(
                    'Need to dump node, but none has been specified')
            attribute_lines.append(f'BA_ "{attribute_to_dump.definition.name}" '
                                   f'{attribute_to_dump.definition.kind} '
                                   f'{node_to_dump.name} '
                                   f'{attribute_to_dump.formatted_value};')

        elif attribute_kind == 'message':
            if message_to_dump is None:
                raise ParseError(
                    'Need to dump message, but none has been specified')
            attribute_lines.append(f'BA_ "{attribute_to_dump.definition.name}" '
                                   f'{attribute_to_dump.definition.kind} '
                                   f'{get_dbc_frame_id(message_to_dump)} '
                                   f'{attribute_to_dump.formatted_value};')

        elif attribute_kind == 'signal':
            if message_to_dump is None:
                raise ParseError(
                    'Need to dump message, but none has been specified')
            if signal_to_dump is None:
                raise ParseError(
                    'Need to dump signal, but none has been specified')
            attribute_lines.append(f'BA_ "{attribute_to_dump.definition.name}" '
                                   f'{attribute_to_dump.definition.kind} '
                                   f'{get_dbc_frame_id(message_to_dump)} '
                                   f'{signal_to_dump.name} '
                                   f'{attribute_to_dump.formatted_value};')

    return attribute_lines


def _dump_relation_attributes(database: InternalDatabase, sort_signals: type_sort_signals) -> list[str]:
    relation_attribute_lines: list[str] = []

    if database.dbc is None or database.dbc.relation_attributes is None:
        return relation_attribute_lines

    relation_attributes = database.dbc.relation_attributes
    for frame_id, signal_map in relation_attributes.node_signal_relations.items():
        for signal_name, node_map in signal_map.items():
            for node_name, attribute_map in node_map.items():
                for attribute in attribute_map.values():
                    relation_attribute_lines.append(f'BA_REL_ "{attribute.definition.name}" '
                                                    f'BU_SG_REL_ '
                                                    f'{node_name} '
                                                    f'SG_ '
                                                    f'{frame_id} '
                                                    f'{signal_name} '
                                                    f'{attribute.formatted_value};')
    for frame_id, node_map in relation_attributes.node_message_relations.items():
        for node_name, attribute_map in node_map.items():
            for attribute in attribute_map.values():
                relation_attribute_lines.append(f'BA_REL_ "{attribute.definition.name}" '
                                                f'BU_BO_REL_ '
                                                f'{node_name} '
                                                f'{frame_id} '
                                                f'{attribute.formatted_value};')

    return relation_attribute_lines


def _dump_choices(database: InternalDatabase, sort_signals: type_sort_signals, sort_choices: type_sort_choices) -> list[str]:
    choice_lines: list[str] = []

    for message in database.messages:
        if callable(sort_signals):
            signals = sort_signals(message.signals)
        else:
            signals = message.signals
        for signal in signals:
            if signal.choices is None:
                continue

            if sort_choices:
                choices = sort_choices(signal.choices)
            else:
                choices = signal.choices

            choice_lines.append(
                f'VAL_ {get_dbc_frame_id(message)} {signal.name} {_dump_choice_pairs(choices)} ;')

    if database.dbc is not None:
        for envvar in database.dbc.environment_variables.values():
            if not envvar.choices:
                continue

            choices = sort_choices(envvar.choices) if sort_choices else envvar.choices
            choice_lines.append(f'VAL_ {envvar.name} {_dump_choice_pairs(choices)} ;')

    return choice_lines


def _dump_choice_pairs(choices: Choices) -> str:
    return ' '.join(f'{value} "{_escape_display_text(str(text))}"'
                    for value, text in choices.items())


def _dump_signal_groups(database: InternalDatabase) -> list[str]:
    signal_group_lines: list[str] = []

    for message in database.messages:
        if message.signal_groups is None:
            continue

        for signal_group in message.signal_groups:
            all_sig_names = [sig.name for sig in message.signals]
            signal_group.signal_names = list(filter(lambda sig_name: sig_name in all_sig_names, signal_group.signal_names))
            signal_group_lines.append(
                'SIG_GROUP_ {frame_id} {signal_group_name} {repetitions} : {signal_names};'.format(
                    frame_id=get_dbc_frame_id(message),
                    signal_group_name=signal_group.name,
                    repetitions=signal_group.repetitions,
                    signal_names=' '.join(signal_group.signal_names)
                ))

    return signal_group_lines


def _is_extended_mux_needed(messages: list[Message]) -> bool:
    """Check for messages with more than one mux signal or signals with
    more than one multiplexer value.

    """

    for message in messages:
        multiplexers = [
            signal.name
            for signal in message.signals
            if signal.is_multiplexer
        ]

        if len(multiplexers) > 1:
            return True

        for signal in message.signals:
            if signal.multiplexer_ids and len(signal.multiplexer_ids) > 1:
                return True

    return False


def _create_mux_ranges(multiplexer_ids: list[int]) -> list[list[int]]:
    """Create a list of ranges based on a list of single values.

    Example:
        Input:  [1, 2, 3, 5,      7, 8, 9]
        Output: [[1, 3], [5, 5], [7, 9]]

    """

    ordered = sorted(multiplexer_ids)
    # Anything but ordered[0] - 1
    prev_value = ordered[0]
    ranges: list[list[int]] = []

    for value in ordered:
        if value == prev_value + 1:
            ranges[-1][1] = value
        else:
            ranges.append([value, value])

        prev_value = value

    return ranges


def _dump_signal_mux_values(database: InternalDatabase) -> list[str]:
    """Create multiplex entries ("SG_MUL_VAL_") if extended multiplexing
    is used.

    """

    if not _is_extended_mux_needed(database.messages):
        return []

    sig_mux_values_lines: list[str] = []

    for message in database.messages:
        for signal in message.signals:
            if not signal.multiplexer_ids:
                continue

            ranges = ', '.join([
                f'{minimum}-{maximum}'
                for minimum, maximum in _create_mux_ranges(signal.multiplexer_ids)
            ])

            sig_mux_values_lines.append(
                f'SG_MUL_VAL_ {get_dbc_frame_id(message)} {signal.name} {signal.multiplexer_signal} {ranges};')

    return sig_mux_values_lines


def _dump_environment_variables(database: InternalDatabase) -> list[str]:
    """Dump environment variables (EV_ and ENVVAR_DATA_ entries)."""
    envvar_lines: list[str] = []

    if database.dbc is None:
        return envvar_lines

    for envvar in database.dbc.environment_variables.values():
        # escape unit quotes
        unit = envvar.unit.replace('"', '\\"')
        envvar_lines.append(
            f'EV_ {envvar.name}: {envvar.env_type} [{envvar.minimum}|{envvar.maximum}] "{unit}" {envvar.initial_value} {envvar.env_id} {envvar.access_type} {",".join(envvar.access_nodes)};'
        )

    for envvar in database.dbc.environment_variables.values():
        if envvar.data_size is not None:
            envvar_lines.append(
                f'ENVVAR_DATA_ {envvar.name}: {envvar.data_size};'
            )

    return envvar_lines


def dump_string(database: InternalDatabase,
                sort_signals:type_sort_signals=SORT_SIGNALS_DEFAULT,
                sort_attribute_signals:type_sort_signals=SORT_SIGNALS_DEFAULT,
                sort_attributes:type_sort_attributes=None,
                sort_choices:type_sort_choices=None,
                shorten_long_names:bool=True) -> str:
    """Format database in DBC file format.
       sort_signals defines how to sort signals in message definitions
       sort_attribute_signals defines how to sort signals in metadata -
          comments, value table definitions and attributes

    """

    if sort_signals == SORT_SIGNALS_DEFAULT:
        sort_signals = sort_signals_by_start_bit_reversed
    if sort_attribute_signals == SORT_SIGNALS_DEFAULT:
        sort_attribute_signals = sort_signals_by_start_bit_reversed

    # Make a deep copy of the database as names and attributes will be
    # modified for items with long names.
    database = deepcopy(database)

    # Only names written to SG_ lines should participate in receiver renaming.
    for message in database.messages:
        if message.message_receivers and all(signal.receivers for signal in message.signals):
            message.message_receivers.clear()

    if database.dbc is None:
        database.dbc = DbcSpecifics()

    database = remove_special_chars(database)
    database = make_names_unique(database, shorten_long_names)
    bu = _dump_nodes(database)
    val_table = _dump_value_tables(database)
    bo = _dump_messages(database, sort_signals)
    bo_tx_bu = _dump_senders(database)
    cm = _dump_comments(database, sort_attribute_signals)
    signal_types = _dump_signal_types(database)
    ba_def = _dump_attribute_definitions(database)
    ba_def_rel = _dump_relation_attribute_definitions(database)
    ba_def_def = _dump_attribute_definition_defaults(database)
    ba_def_def_rel = _dump_relation_attribute_definition_defaults(database)
    ba = _dump_attributes(database, sort_attribute_signals, sort_attributes)
    ba_rel = _dump_relation_attributes(database, sort_attribute_signals)
    val = _dump_choices(database, sort_attribute_signals, sort_choices)
    sig_group = _dump_signal_groups(database)
    sig_mux_values = _dump_signal_mux_values(database)
    ev = _dump_environment_variables(database)

    return DBC_FMT.format(version=_dump_version(database),
                          bu=' '.join(bu),
                          val_table='\r\n'.join(val_table),
                          bo='\r\n\r\n'.join(bo),
                          bo_tx_bu='\r\n'.join(bo_tx_bu),
                          ev='\r\n\r\n'.join(ev),
                          cm='\r\n'.join(cm),
                          signal_types='\r\n'.join(signal_types),
                          ba_def='\r\n'.join(ba_def),
                          ba_def_rel=''.join([elem+'\r\n' for elem in ba_def_rel]),
                          ba_def_def='\r\n'.join(ba_def_def),
                          ba_def_def_rel=''.join([elem+'\r\n' for elem in ba_def_def_rel]),
                          ba='\r\n'.join(ba),
                          ba_rel=''.join([elem+'\r\n' for elem in ba_rel]),
                          val='\r\n'.join(val),
                          sig_group='\r\n'.join(sig_group),
                          sig_mux_values='\r\n'.join(sig_mux_values))
