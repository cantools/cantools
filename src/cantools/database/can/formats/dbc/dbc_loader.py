# Load a CAN database in DBC format.

import re
import typing
from collections import OrderedDict, defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import TypeVar

import textparser
from textparser import (
    Any,
    AnyUntil,
    DelimitedList,
    Grammar,
    MatchObject,
    OneOrMore,
    OneOrMoreDict,
    Optional,
    Parser,
    Sequence,
    Token,
    TokenizeError,
    ZeroOrMore,
    choice,
    tokenize_init,
)

from cantools.database.can.internal_database import InternalDatabase
from cantools.typechecking import Choices

from ....conversion import BaseConversion
from ....errors import ParseError
from ....namedsignalvalue import NamedSignalValue
from ....utils import (
    sort_signals_by_start_bit,
    type_sort_signals,
)
from ...bus import Bus
from ...message import Message
from ...node import Node
from ...signal import Signal
from ...signal_group import SignalGroup
from ..utils import num, parse_int
from .dbc_attribute import DbcAttribute, DbcAttributeType
from .dbc_attribute_definition import (
    DbcAttributeDefinition,
    DbcAttributeDefinitionType,
    DbcAttributeValue,
)
from .dbc_environment_variable import DbcEnvironmentVariable
from .dbc_specifics import DbcSpecifics

# make mypy complain if we assign a value to the empty dictionary but
# do not pay the runtime performance penalty of MappingProxyType.
if typing.TYPE_CHECKING:
    from types import MappingProxyType

EMPTY_DICT = typing.cast("MappingProxyType[typing.Any, typing.Any]", {})

# Type alias for the parsed token dict produced by DbcParser.parse()
DbcTokens = dict[str, list[MatchObject]]

# A list of tokens as produced by textparser's
# Sequence/ZeroOrMore/OneOrMoreDict patterns.
TokenList = list[MatchObject]

# attribute_name -> attribute_object
DbcAttributeMap = OrderedDict[str, DbcAttributeType]

# The internalized attributes for the whole dataset returned by
# _load_attributes()
@dataclass(slots=True, kw_only=True)
class DbcAttributes:
    # global database attributes:
    #     database[attribute_name] -> attribute_object
    database: DbcAttributeMap = field(default_factory=OrderedDict)

    # message-specific attributes:
    #     messages[dbc_frame_id][attribute_name] -> attribute_object
    messages: OrderedDict[int, DbcAttributeMap] = field(default_factory=OrderedDict)

    # signal-specific attributes:
    #     signals[dbc_frame_id][signal_name][attribute_name] -> attribute_object
    signals: OrderedDict[int, OrderedDict[str, DbcAttributeMap]] = field(default_factory=OrderedDict)

    # node-specific attributes:
    #     nodes[node_name][attribute_name] -> attribute_object
    nodes: OrderedDict[str, DbcAttributeMap] = field(default_factory=OrderedDict)

    # environment-variable-specific attributes:
    #     envvars[envvar_name][attribute_name] -> attribute_object
    envvars: OrderedDict[str, DbcAttributeMap] = field(default_factory=OrderedDict)


# The type of the object returned by _load_relation_attributes()
@dataclass(slots=True, kw_only=True)
class DbcRelationAttributes:
    # BU_SG_REL_ attributes:
    #     node_signal_relations[frame_id][signal_name][node_name][attribute_name] -> attribute_object
    node_signal_relations: OrderedDict[int, OrderedDict[str, OrderedDict[str, DbcAttributeMap]]] = field(default_factory=OrderedDict)

    # BU_BO_REL_ attributes:
    #     node_message_relations[frame_id][node_name][attribute_name] -> attribute_object
    node_message_relations: OrderedDict[int, OrderedDict[str, DbcAttributeMap]] = field(default_factory=OrderedDict)


# The type of the object returned by _load_comments()
@dataclass(slots=True, kw_only=True)
class DbcComments:
    # comment for the database as a whole
    database: str | None = None

    # comments for all nodes on the CAN bus:
    #     nodes[node_name] -> node_comment
    nodes: dict[str, str] = field(default_factory=dict)

    # comments for environment variables mentioned in the database:
    #     envvars[envvar_name] -> envvar_comment
    envvars: dict[str, str] = field(default_factory=dict)

    # comments for messages featured by the database:
    #     messages[message_arbitration_id] -> message_comment
    messages: dict[int, str] = field(default_factory=dict)

    # comments for all signals featured by the database:
    #     signals[message_arbitration_id][signal_name] -> signal_comment
    signals: dict[int, dict[str, str]] = field(default_factory=dict)

# Signal multiplexer values:
#   mux_values_dict[frame_id][mux_signal_name][signal_name] -> list[mux_id]
MuxSignalValues = dict[str, dict[str, list[int]]]
MuxValues = dict[int, MuxSignalValues]

# Attribute definition defaults from BA_DEF_DEF_ tokens:
#   attrib_default_dict[attribute_name] -> attribute_value
DbcAttributeDefaults = OrderedDict[str, DbcAttributeValue]

# Value tables:
#   value_tables_dict[value_table_name] -> { choice_int_value: choice_string_value }
ValueTables = OrderedDict[str, Choices]

# Choices dict:
#   choices[frame_id][signal_name] -> { choice_int_value: choice_string_value }
ChoicesDict = defaultdict[int, dict[str, Choices]]

_T = TypeVar('_T')
def dbc_assert_type(x: object, t: type[_T]) -> _T:
    """Ensure that object `x` is of type `t`

    Return `x` if this is the case, else raise a `ParseError`.
    """
    if not isinstance(x, t):
        raise ParseError(
            f'Expected {t.__name__}, got {type(x).__name__}: {x!r}')
    return x

# Signal types.
SIGNAL_TYPE_FLOAT = 1
SIGNAL_TYPE_DOUBLE = 2

FLOAT_SIGNAL_TYPES = [
    SIGNAL_TYPE_FLOAT,
    SIGNAL_TYPE_DOUBLE
]

ATTRIBUTE_DEFINITION_VFRAMEFORMAT = DbcAttributeDefinition(
    name='VFrameFormat',
    default_value='StandardCAN',
    kind='BO_',
    type_name='ENUM',
    choices=['StandardCAN', 'ExtendedCAN',
             'reserved', 'J1939PG',
             'reserved', 'reserved',
             'reserved', 'reserved',
             'reserved', 'reserved',
             'reserved', 'reserved',
             'reserved', 'reserved',
             'StandardCAN_FD', 'ExtendedCAN_FD'])

def _decimal(value: str) -> Decimal:
    try:
        return Decimal(value)
    except InvalidOperation as e:
        raise ValueError(f'Invalid numeric value "{value}"') from e

def to_int(value: DbcAttributeValue) -> int:
    if isinstance(value, str):
        try:
            return int(_decimal(value))
        except (ValueError, OverflowError):
            raise ParseError(
                f"Expected an integer attribute value, but got '{value}'.") from None
    return int(value)

def to_float(value: DbcAttributeValue) -> float:
    if isinstance(value, str):
        try:
            return float(_decimal(value))
        except ValueError:
            raise ParseError(
                f"Expected a number as attribute value, but got '{value}'.") from None
    return float(value)

class DbcParser(Parser):

    def tokenize(self, string: str) -> list[Token]:
        keywords = {
            'BA_',
            'BA_DEF_',
            'BA_DEF_DEF_',
            'BA_DEF_DEF_REL_',
            'BA_DEF_REL_',
            'BA_DEF_SGTYPE_',
            'BA_REL_',
            'BA_SGTYPE_',
            'BO_',
            'BO_TX_BU_',
            'BS_',
            'BU_',
            'BU_BO_REL_',
            'BU_EV_REL_',
            'BU_SG_REL_',
            'CAT_',
            'CAT_DEF_',
            'CM_',
            'ENVVAR_DATA_',
            'EV_',
            'EV_DATA_',
            'FILTER',
            'NS_',
            'NS_DESC_',
            'SG_',
            'SG_MUL_VAL_',
            'SGTYPE_',
            'SGTYPE_VAL_',
            'SIG_GROUP_',
            'SIG_TYPE_REF_',
            'SIG_VALTYPE_',
            'SIGTYPE_VALTYPE_',
            'VAL_',
            'VAL_TABLE_',
            'VERSION'
        }

        names = {
            'LPAREN': '(',
            'RPAREN': ')',
            'LBRACE': '[',
            'RBRACE': ']',
            'COMMA':  ',',
            'AT':     '@',
            'SCOLON': ';',
            'COLON':  ':',
            'PIPE':   '|',
            'SIGN':   '+/-'
        }

        token_specs = [
            ('SKIP',     r'[ \r\n\t]+|//[^\n]*'),
            ('NUMBER',   r'[-+]?\d+\.?\d*([eE][+-]?\d+)?'),
            ('WORD',     r'[A-Za-z0-9_]+'),
            ('STRING',   r'"(\\"|[^"])*?"'),
            ('LPAREN',   r'\('),
            ('RPAREN',   r'\)'),
            ('LBRACE',   r'\['),
            ('RBRACE',   r'\]'),
            ('COMMA',    r','),
            ('PIPE',     r'\|'),
            ('AT',       r'@'),
            ('SIGN',     r'[+-]'),
            ('SCOLON',   r';'),
            ('COLON',    r':'),
            ('MISMATCH', r'.')
        ]

        tokens, token_regex = tokenize_init(token_specs)

        for mo in re.finditer(token_regex, string, re.DOTALL):
            kind: str = mo.lastgroup  # type: ignore[assignment]

            if kind == 'SKIP':
                pass
            elif kind == 'STRING':
                value = mo.group(kind)[1:-1].replace('\\"', '"')
                tokens.append(Token(kind, value, mo.start()))
            elif kind != 'MISMATCH':
                value = mo.group(kind)

                if value in keywords:
                    kind = value

                if kind in names:
                    kind = names[kind]

                tokens.append(Token(kind, value, mo.start()))
            else:
                raise TokenizeError(string, mo.start())

        return tokens

    def grammar(self) -> Grammar:
        version = Sequence('VERSION', 'STRING')

        ns = Sequence('NS_', ':', AnyUntil(Sequence(Any(), ':')))

        bs = Sequence('BS_', ':')

        nodes = Sequence('BU_', ':', ZeroOrMore('WORD'))

        signal = Sequence(
            'SG_', choice(Sequence('WORD', 'WORD'), Sequence('WORD')), ':',
            'NUMBER', '|', 'NUMBER', '@', 'NUMBER', '+/-',
            '(', 'NUMBER', ',', 'NUMBER', ')',
            '[', 'NUMBER', '|', 'NUMBER', ']',
            'STRING',
            DelimitedList('WORD'))

        message = Sequence(
            'BO_', 'NUMBER', 'WORD', ':', 'NUMBER', 'WORD', ZeroOrMore(signal))

        environment_variable = Sequence(
            'EV_', 'WORD', ':', 'NUMBER',
            '[', 'NUMBER', '|', 'NUMBER', ']',
            'STRING', 'NUMBER', 'NUMBER', 'WORD', DelimitedList('WORD'), ';')

        environment_variable_data = Sequence(
            'ENVVAR_DATA_', 'WORD', ':', 'NUMBER', ';')

        comment = Sequence(
            'CM_',
            choice(
                Sequence('SG_', 'NUMBER', 'WORD', 'STRING'),
                Sequence('BO_', 'NUMBER', 'STRING'),
                Sequence('EV_', 'WORD', 'STRING'),
                Sequence('BU_', 'WORD', 'STRING'),
                'STRING'),
            ';')

        attribute_definition = Sequence(
            'BA_DEF_',
            Optional(choice('SG_', 'BO_', 'EV_', 'BU_')),
            'STRING',
            'WORD',
            Optional(choice(DelimitedList('STRING'), ZeroOrMore('NUMBER'))),
            ';')

        attribute_definition_default = Sequence(
            'BA_DEF_DEF_', 'STRING', choice('NUMBER', 'STRING'), ';')

        attribute = Sequence(
            'BA_', 'STRING',
            ZeroOrMore(choice(Sequence('BO_', 'NUMBER'),
                              Sequence('SG_', 'NUMBER', 'WORD'),
                              Sequence('BU_', 'WORD'),
                              Sequence('EV_', 'WORD'))),
            choice('NUMBER', 'WORD', 'STRING'),
            ';')

        relation_attribute_definition = Sequence(
            'BA_DEF_REL_',
            Optional(choice('BU_SG_REL_', 'BU_BO_REL_', 'BU_EV_REL_')),
            'STRING',
            'WORD',
            Optional(choice(DelimitedList('STRING'), OneOrMore('NUMBER'))),
            ';')

        relation_attribute_default_definition = Sequence(
            'BA_DEF_DEF_REL_', 'STRING', choice('NUMBER', 'STRING'), ';')

        signal_relation_attribute = Sequence(
            'BA_REL_', 'STRING', 'BU_SG_REL_', 'WORD', 'SG_', 'NUMBER',
            'WORD', choice('NUMBER', 'STRING'), ';')

        message_relation_attribute = Sequence(
            'BA_REL_', 'STRING', 'BU_BO_REL_', 'WORD', 'NUMBER',
            choice('NUMBER', 'STRING'), ';')

        choice_ = Sequence(
            'VAL_',
            Optional('NUMBER'),
            'WORD',
            ZeroOrMore(Sequence('NUMBER', 'STRING')),
            ';')

        value_table = Sequence(
            'VAL_TABLE_', 'WORD', ZeroOrMore(Sequence('NUMBER', 'STRING')), ';')

        signal_type = Sequence(
            'SIG_VALTYPE_', 'NUMBER', 'WORD', ':', 'NUMBER', ';')

        signal_multiplexer_values = Sequence(
            'SG_MUL_VAL_',
            'NUMBER',
            'WORD',
            'WORD',
            DelimitedList(Sequence('NUMBER', 'NUMBER')),
            ';')

        message_add_sender = Sequence(
            'BO_TX_BU_', 'NUMBER', ':', DelimitedList('WORD'), ';')

        signal_group = Sequence(
            'SIG_GROUP_', 'NUMBER', 'WORD', 'NUMBER', ':', ZeroOrMore('WORD'), ';')

        return Grammar(OneOrMoreDict(choice(message,
                                            comment,
                                            attribute_definition,
                                            value_table,
                                            choice_,
                                            attribute,
                                            signal_relation_attribute,
                                            message_relation_attribute,
                                            relation_attribute_definition,
                                            attribute_definition_default,
                                            relation_attribute_default_definition,
                                            signal_group,
                                            signal_type,
                                            signal_multiplexer_values,
                                            message_add_sender,
                                            environment_variable,
                                            environment_variable_data,
                                            nodes,
                                            ns,
                                            bs,
                                            version)))


def get_dbc_frame_id(message: Message) -> int:
    frame_id = message.frame_id

    if message.is_extended_frame:
        frame_id |= 0x80000000

    return frame_id


def _get_node_long_name(attributes: DbcAttributes, node_short_name: str) -> str:
    attrib = attributes.nodes.get(node_short_name, EMPTY_DICT).get('SystemNodeLongSymbol')
    if attrib is not None:
        return str(attrib.value)
    return node_short_name


def _get_envvar_long_name(attributes: DbcAttributes, envvar_short_name: str) -> str:
    attrib = attributes.envvars.get(envvar_short_name, EMPTY_DICT).get('SystemEnvVarLongSymbol')
    if attrib is not None:
        return str(attrib.value)
    return envvar_short_name


def _load_comments(tokens: DbcTokens) -> DbcComments:
    comments = DbcComments()

    for _comment_tokens in tokens.get('CM_', []):
        comment_tokens = dbc_assert_type(_comment_tokens, list)
        if not isinstance(comment_tokens[1], list):
            # Unqualified CM_ entries describe the entire database.
            # Preserve CANdb++ behavior by concatenating them.
            if comments.database is None:
                comments.database = ''
            comments.database += dbc_assert_type(comment_tokens[1], str)
            continue

        item: TokenList = comment_tokens[1]
        kind = dbc_assert_type(item[0], str)

        if kind == 'SG_':
            # signal comment
            frame_id = parse_int(dbc_assert_type(item[1], str),
                                 'the frame id of CM_ SG_')
            signal_name = dbc_assert_type(item[2], str)
            if frame_id not in comments.signals:
                comments.signals[frame_id] = {}
            message_signal_comments = comments.signals[frame_id]
            message_signal_comments[signal_name] = dbc_assert_type(item[3], str)
        elif kind == 'BO_':
            # message comment
            frame_id = parse_int(dbc_assert_type(item[1], str),
                                 'the frame id of CM_ BO_')
            comments.messages[frame_id] = dbc_assert_type(item[2], str)
        elif kind == 'BU_':
            # node comment
            node_name = dbc_assert_type(item[1], str)
            comments.nodes[node_name] = dbc_assert_type(item[2], str)
        elif kind == 'EV_':
            # environment variable comment
            envvar_name = dbc_assert_type(item[1], str)
            comments.envvars[envvar_name] = dbc_assert_type(item[2], str)

    return comments


def _load_attribute_definitions(tokens: DbcTokens) -> list[MatchObject]:
    return tokens.get('BA_DEF_', [])


def _load_attribute_definition_defaults(tokens: DbcTokens) -> DbcAttributeDefaults:
    attribute_definition_defaults: DbcAttributeDefaults = OrderedDict()

    for _attribute_definition_default_tokens in tokens.get('BA_DEF_DEF_', []):
        attribute_definition_default_tokens = dbc_assert_type(_attribute_definition_default_tokens, list)
        attribute_definition_defaults[dbc_assert_type(attribute_definition_default_tokens[1], str)] = typing.cast('DbcAttributeValue', attribute_definition_default_tokens[2])

    return attribute_definition_defaults


def _load_relation_attribute_definitions(tokens: DbcTokens) -> list[MatchObject]:
    return tokens.get('BA_DEF_REL_', [])


def _load_relation_attribute_definition_defaults(tokens: DbcTokens) -> DbcAttributeDefaults:
    relation_attribute_definition_defaults: DbcAttributeDefaults = OrderedDict()

    for _relation_attribute_definition_default_tokens in tokens.get('BA_DEF_DEF_REL_', []):
        relation_attribute_definition_default_tokens = dbc_assert_type(_relation_attribute_definition_default_tokens, list)
        relation_attribute_definition_defaults[dbc_assert_type(relation_attribute_definition_default_tokens[1], str)] = typing.cast('DbcAttributeValue', relation_attribute_definition_default_tokens[2])

    return relation_attribute_definition_defaults


def _load_attributes(tokens: DbcTokens, definitions: OrderedDict[str, DbcAttributeDefinitionType]) -> DbcAttributes:
    attributes = DbcAttributes()

    def to_attribute_object(attribute_tokens: TokenList) -> DbcAttributeType:
        raw_value = dbc_assert_type(attribute_tokens[3], str)
        attribute_name = dbc_assert_type(attribute_tokens[1], str)

        try:
            definition = definitions[attribute_name]
        except KeyError:
            raise ParseError(
                f"Attribute '{attribute_name}' is not defined.") from None

        if definition.type_name in ['INT', 'HEX', 'ENUM']:
            return DbcAttribute[int](value=to_int(raw_value),
                                     definition=typing.cast('DbcAttributeDefinition[int]', definition))
        elif definition.type_name == 'FLOAT':
            return DbcAttribute[float](value=to_float(raw_value),
                                       definition=typing.cast('DbcAttributeDefinition[float]', definition))

        return DbcAttribute[str](value=raw_value,
                                 definition=typing.cast('DbcAttributeDefinition[str]', definition))

    for _attribute_tokens in tokens.get('BA_', []):
        attribute_tokens = dbc_assert_type(_attribute_tokens, list)
        attribute_name = dbc_assert_type(attribute_tokens[1], str)

        if not isinstance(attribute_tokens[2], list):
            raise ParseError('Second token of attribute must be a list, '
                             f'got {type(attribute_tokens[2]).__name__}')
        if len(attribute_tokens[2]) > 0:
            attribute_items = dbc_assert_type(dbc_assert_type(attribute_tokens[2], list)[0], list)
            attribute_kind = dbc_assert_type(attribute_items[0], str)

            if attribute_kind == 'SG_':
                frame_id_dbc = parse_int(dbc_assert_type(attribute_items[1], str),
                                         'the frame id of BA_ SG_')

                if frame_id_dbc not in attributes.signals:
                    attributes.signals[frame_id_dbc] = OrderedDict()
                message_signal_attrs = attributes.signals[frame_id_dbc]

                signal_name = dbc_assert_type(attribute_items[2], str)
                if signal_name not in message_signal_attrs:
                    message_signal_attrs[signal_name] = OrderedDict()
                signal_attrs = message_signal_attrs[signal_name]

                signal_attrs[attribute_name] = to_attribute_object(attribute_tokens)
            elif attribute_kind == 'BO_':
                frame_id_dbc = parse_int(dbc_assert_type(attribute_items[1], str),
                                         'the frame id of BA_ BO_')

                if frame_id_dbc not in attributes.messages:
                    attributes.messages[frame_id_dbc] = OrderedDict()
                message_attrs = attributes.messages[frame_id_dbc]

                message_attrs[attribute_name] = to_attribute_object(attribute_tokens)
            elif attribute_kind == 'BU_':
                node_name = dbc_assert_type(attribute_items[1], str)

                if node_name not in attributes.nodes:
                    attributes.nodes[node_name] = OrderedDict()
                attributes.nodes[node_name][attribute_name] = to_attribute_object(attribute_tokens)
            elif attribute_kind == 'EV_':
                envvar_name = dbc_assert_type(attribute_items[1], str)

                if envvar_name not in attributes.envvars:
                    attributes.envvars[envvar_name] = OrderedDict()
                envvar_attribs = attributes.envvars[envvar_name]

                envvar_attribs[attribute_name] = to_attribute_object(attribute_tokens)
        else:
            db_attrs = attributes.database
            db_attrs[attribute_name] = to_attribute_object(attribute_tokens)

    return attributes


def _load_relation_attributes(tokens: DbcTokens,
                              definitions: OrderedDict[str, DbcAttributeDefinitionType],
                              attributes: DbcAttributes) -> DbcRelationAttributes:
    relation_attributes = DbcRelationAttributes()

    def to_relation_attribute_object(attribute_tokens: TokenList, value: DbcAttributeValue) -> DbcAttributeType:
        definition = definitions[dbc_assert_type(attribute_tokens[1], str)]

        if definition.type_name in ['INT', 'HEX', 'ENUM']:
            return DbcAttribute[int](value=to_int(value),
                                     definition=typing.cast('DbcAttributeDefinition[int]', definition))
        elif definition.type_name == 'FLOAT':
            return DbcAttribute[float](value=to_float(value),
                                       definition=typing.cast('DbcAttributeDefinition[float]', definition))
        else:
            return DbcAttribute[str](str(value),
                                     definition=typing.cast('DbcAttributeDefinition[str]', definition))

    for _relation_attribute_tokens in tokens.get('BA_REL_', []):
        relation_attribute_tokens = dbc_assert_type(_relation_attribute_tokens, list)
        attribute_name = dbc_assert_type(relation_attribute_tokens[1], str)
        relation_type = dbc_assert_type(relation_attribute_tokens[2], str)
        node_name = _get_node_long_name(attributes, dbc_assert_type(relation_attribute_tokens[3], str))

        if relation_type == 'BU_SG_REL_':
            frame_id_dbc = parse_int(dbc_assert_type(relation_attribute_tokens[5], str),
                                     'the frame id of BA_REL_ BU_SG_REL_')
            signal_name = dbc_assert_type(relation_attribute_tokens[6], str)

            if frame_id_dbc not in relation_attributes.node_signal_relations:
                relation_attributes.node_signal_relations[frame_id_dbc] = OrderedDict()
            if signal_name not in relation_attributes.node_signal_relations[frame_id_dbc]:
                relation_attributes.node_signal_relations[frame_id_dbc][signal_name] = OrderedDict()
            if node_name not in relation_attributes.node_signal_relations[frame_id_dbc][signal_name]:
                relation_attributes.node_signal_relations[frame_id_dbc][signal_name][node_name] = OrderedDict()

            relation_attributes.node_signal_relations[frame_id_dbc][signal_name][node_name][attribute_name] = \
                to_relation_attribute_object(relation_attribute_tokens, dbc_assert_type(relation_attribute_tokens[7], str))

        elif relation_type == 'BU_BO_REL_':
            frame_id_dbc = parse_int(dbc_assert_type(relation_attribute_tokens[4], str),
                                     'the frame id of BA_REL_ BU_BO_REL_')

            if frame_id_dbc not in relation_attributes.node_message_relations:
                relation_attributes.node_message_relations[frame_id_dbc] = OrderedDict()
            if node_name not in relation_attributes.node_message_relations[frame_id_dbc]:
                relation_attributes.node_message_relations[frame_id_dbc][node_name] = OrderedDict()

            relation_attributes.node_message_relations[frame_id_dbc][node_name][attribute_name] = \
                to_relation_attribute_object(relation_attribute_tokens, dbc_assert_type(relation_attribute_tokens[5], str))

    return relation_attributes


def _load_value_tables(tokens: DbcTokens) -> OrderedDict[str, Choices]:
    """Load value tables, that is, choice definitions.

    """

    value_tables: OrderedDict[str, Choices] = OrderedDict()

    for _value_table_tokens in tokens.get('VAL_TABLE_', []):
        value_table_tokens = dbc_assert_type(_value_table_tokens, list)
        name = dbc_assert_type(value_table_tokens[1], str)
        number_text_pairs = dbc_assert_type(value_table_tokens[2], list)
        value_table: Choices = OrderedDict()

        for number, text in number_text_pairs:
            value = parse_int(number, f'a value of VAL_TABLE_ {name}')
            value_table[value] = NamedSignalValue(value, text)

        value_tables[name] = value_table

    return value_tables


def _load_environment_variables(tokens: DbcTokens, comments: DbcComments, attributes: DbcAttributes, attribute_definitions: OrderedDict[str, DbcAttributeDefinitionType]) -> OrderedDict[str, DbcEnvironmentVariable]:
    environment_variables: OrderedDict[str, DbcEnvironmentVariable] = OrderedDict()

    for _envvar_tokens in tokens.get('EV_', []):
        envvar_tokens = dbc_assert_type(_envvar_tokens, list)
        short_name = dbc_assert_type(envvar_tokens[1], str)
        long_name = _get_envvar_long_name(attributes, short_name)
        environment_variables[long_name] = DbcEnvironmentVariable(
            name=long_name,
            env_type=parse_int(dbc_assert_type(envvar_tokens[3], str),
                               f'the type of EV_ {short_name}'),
            minimum=num(dbc_assert_type(envvar_tokens[5], str)),
            maximum=num(dbc_assert_type(envvar_tokens[7], str)),
            unit=dbc_assert_type(envvar_tokens[9], str),
            initial_value=num(dbc_assert_type(envvar_tokens[10], str)),
            env_id=parse_int(dbc_assert_type(envvar_tokens[11], str),
                             f'the id of EV_ {short_name}'),
            access_type=dbc_assert_type(envvar_tokens[12], str),
            access_nodes=[
                _get_node_long_name(attributes, dbc_assert_type(access_node, str))
                for access_node in dbc_assert_type(envvar_tokens[13], list)
            ],
            comment=comments.envvars.get(short_name),
            data_size=None,
            dbc_specifics=DbcSpecifics(attributes=attributes.envvars.get(short_name),
                                       attribute_definitions=attribute_definitions))

    for _envvar_data_tokens in tokens.get('ENVVAR_DATA_', []):
        envvar_data_tokens = dbc_assert_type(_envvar_data_tokens, list)
        short_name = dbc_assert_type(envvar_data_tokens[1], str)
        long_name = _get_envvar_long_name(attributes, short_name)
        envvar = environment_variables.get(long_name)

        # an ENVVAR_DATA_ entry for an unknown variable is ignored rather
        # than rejected, so that the rest of the database still loads
        if envvar is not None:
            envvar.data_size = int(dbc_assert_type(envvar_data_tokens[3], str))

    for _choice_tokens in tokens.get('VAL_', []):
        choice_tokens = dbc_assert_type(_choice_tokens, list)
        if choice_tokens[1]:
            # The choices of a signal have a frame id.
            continue

        short_name = dbc_assert_type(choice_tokens[2], str)
        long_name = _get_envvar_long_name(attributes, short_name)
        envvar = environment_variables.get(long_name)

        if envvar is not None:
            envvar.choices = _load_choice_pairs(choice_tokens) or None

    return environment_variables

def _load_choice_pairs(choice_tokens: TokenList) -> Choices:
    name = dbc_assert_type(choice_tokens[2], str)
    choices: Choices = OrderedDict()

    for number, text in dbc_assert_type(choice_tokens[3], list):
        value = parse_int(number, f'a value of VAL_ {name}')
        choices[value] = NamedSignalValue(value, text)

    return choices

def _load_choices(tokens: DbcTokens) -> ChoicesDict:
    choices: ChoicesDict = defaultdict(dict)

    for _choice_tokens in tokens.get('VAL_', []):
        choice_tokens = dbc_assert_type(_choice_tokens, list)
        frame_id_list = dbc_assert_type(choice_tokens[1], list)
        if len(frame_id_list) == 0:
            # The choices of an environment variable have no frame id.
            continue

        signal_name = dbc_assert_type(choice_tokens[2], str)
        od = _load_choice_pairs(choice_tokens)

        if len(od) == 0:
            continue

        frame_id = parse_int(frame_id_list[0],
                             f'the frame id of VAL_ {signal_name}')
        choices[frame_id][signal_name] = od

    return choices

def _load_message_senders(tokens: DbcTokens, attributes: DbcAttributes) -> defaultdict[int, list[str]]:
    """Load additional message senders.

    """

    message_senders: defaultdict[int, list[str]] = defaultdict(list)

    for _sender_tokens in tokens.get('BO_TX_BU_', []):
        sender_tokens = dbc_assert_type(_sender_tokens, list)
        frame_id = parse_int(dbc_assert_type(sender_tokens[1], str),
                             'the frame id of BO_TX_BU_')
        message_senders[frame_id] += [
            _get_node_long_name(attributes, sender) for sender in dbc_assert_type(sender_tokens[3], list)
        ]

    return message_senders


def _load_signal_types(tokens: DbcTokens) -> defaultdict[int, dict[str, int]]:
    """Load signal types.

    """

    signal_types: defaultdict[int, dict[str, int]] = defaultdict(dict)

    for _signal_type_tokens in tokens.get('SIG_VALTYPE_', []):
        signal_type_tokens = dbc_assert_type(_signal_type_tokens, list)
        frame_id = parse_int(dbc_assert_type(signal_type_tokens[1], str),
                             'the frame id of SIG_VALTYPE_')
        signal_name = dbc_assert_type(signal_type_tokens[2], str)
        signal_types[frame_id][signal_name] = parse_int(
            dbc_assert_type(signal_type_tokens[4], str),
            f'the type of SIG_VALTYPE_ {signal_name}')

    return signal_types


def _load_signal_multiplexer_values(tokens: DbcTokens) -> MuxValues:
    """Load additional signal multiplexer values.

    """

    signal_multiplexer_values: MuxValues = defaultdict(dict)

    for _signal_multiplexer_value_tokens in tokens.get('SG_MUL_VAL_', []):
        signal_multiplexer_value_tokens = dbc_assert_type(_signal_multiplexer_value_tokens, list)
        frame_id = parse_int(dbc_assert_type(signal_multiplexer_value_tokens[1], str),
                             'the frame id of SG_MUL_VAL_')
        signal_name = dbc_assert_type(signal_multiplexer_value_tokens[2], str)
        multiplexer_signal_name = dbc_assert_type(signal_multiplexer_value_tokens[3], str)
        multiplexer_ids: list[int] = []

        for lower_str, upper_str in dbc_assert_type(signal_multiplexer_value_tokens[4], list):
            lower = parse_int(lower_str,
                              f'a multiplexer value of SG_MUL_VAL_ {signal_name}')
            upper = parse_int(upper_str[1:],
                              f'a multiplexer value of SG_MUL_VAL_ {signal_name}')
            # TODO: Probably store ranges as tuples to not run out of
            #       memory on huge ranges.
            multiplexer_ids.extend(range(lower, upper + 1))

        multiplexer_signal = signal_multiplexer_values[frame_id].setdefault(multiplexer_signal_name, {})
        multiplexer_signal[signal_name] = multiplexer_ids

    return signal_multiplexer_values


def _load_signal_groups(tokens: DbcTokens, attributes: DbcAttributes) -> defaultdict[int, list[SignalGroup]]:
    """Load signal groups.

    """

    signal_groups: defaultdict[int, list[SignalGroup]] = defaultdict(list)

    def get_signal_attributes(frame_id_dbc: int, signal_short_name: str) -> DbcAttributeMap:
        """Get attributes for given signal.

        """

        message_signal_attribs: dict[str, DbcAttributeMap]|None = attributes.signals.get(frame_id_dbc)
        if message_signal_attribs is None:
            return OrderedDict()

        if (signal_attribs := message_signal_attribs.get(signal_short_name)) is not None:
            return signal_attribs

        return OrderedDict()

    def get_signal_long_name(frame_id_dbc: int, signal_short_name: str) -> str:
        signal_attributes = get_signal_attributes(frame_id_dbc, signal_short_name)
        if (attrib := signal_attributes.get('SystemSignalLongSymbol')) is not None:
            return str(attrib.value)

        return signal_short_name

    for _signal_group_tokens in tokens.get('SIG_GROUP_',[]):
        signal_group_tokens = dbc_assert_type(_signal_group_tokens, list)
        name = dbc_assert_type(signal_group_tokens[2], str)
        frame_id = parse_int(dbc_assert_type(signal_group_tokens[1], str),
                             f'the frame id of SIG_GROUP_ {name}')
        repetitions = parse_int(dbc_assert_type(signal_group_tokens[3], str),
                                f'the repetitions of SIG_GROUP_ {name}')
        signal_names = [get_signal_long_name(frame_id, sn) for sn in dbc_assert_type(signal_group_tokens[5], list)]
        signal_groups[frame_id].append(SignalGroup(name=name,
                                                   repetitions=repetitions,
                                                   signal_names=signal_names))

    return signal_groups


def _load_signals(tokens: list[MatchObject],
                  comments: DbcComments,
                  attributes: DbcAttributes,
                  definitions: OrderedDict[str, DbcAttributeDefinitionType] | None,
                  choices: ChoicesDict,
                  signal_types: dict[int, dict[str, int]],
                  signal_multiplexer_values: MuxValues,
                  frame_id_dbc: int,
                  multiplexer_signal: str | None) -> list[Signal]:
    multiplexer_of_signal: dict[str, str] = {}

    frame_mux_values: MuxSignalValues|None = signal_multiplexer_values.get(frame_id_dbc)
    if frame_mux_values is None:
        frame_mux_values = MuxSignalValues()

    for multiplexer_name, items in frame_mux_values.items():
        for name in items:
            multiplexer_of_signal[name] = multiplexer_name

    def get_signal_attributes(frame_id_dbc: int, signal_short_name: str) -> DbcAttributeMap:
        """Get attributes for given signal.

        """
        message_signal_attribs: dict[str, DbcAttributeMap]|None = attributes.signals.get(frame_id_dbc)
        if message_signal_attribs is None:
            return OrderedDict()

        if (signal_attribs := message_signal_attribs.get(signal_short_name)) is not None:
            return signal_attribs

        return OrderedDict()

    def get_signal_comment(frame_id_dbc: int, signal_name: str) -> str | None:
        """Get comment for given signal.

        """
        message_signal_comments = comments.signals.get(frame_id_dbc)
        if message_signal_comments is None:
            return None
        return message_signal_comments.get(signal_name)
    def get_signal_choices(frame_id_dbc: int, signal_name: str) -> Choices | None:
        """Get choices for given signal.

        """
        message_choices = choices.get(frame_id_dbc)
        if message_choices is None:
            return None

        return message_choices.get(signal_name)

    def get_signal_is_multiplexer(signal_tokens: TokenList) -> bool:
        mux_field = dbc_assert_type(signal_tokens[1], list)
        if mux_field[0] in frame_mux_values:
            # SG_MUL_VAL_ selects other signals by this one, so it is a
            # multiplexer even if its own marker does not say so
            return True

        if len(mux_field) == 2:
            # normal signal -> mux marker == None
            # multiplexer signal -> mux marker == 'M'
            # multiplexed signal -> mux marker == 'm<multiplexer_id>'
            mux_marker = dbc_assert_type(mux_field[1], str)
            return mux_marker.endswith('M')
        else:
            return False

    def get_signal_multiplexer_ids(mux_field: list[str], multiplexer_signal_name: str | None) -> list[int] | None:
        ids: list[int] = []

        # determine the name of the multiplexer signal for the given
        # payload signal
        if multiplexer_signal_name is not None:
            if len(mux_field) == 2:
                mux_marker = mux_field[1]
                if not mux_marker.endswith('M'):
                    if not mux_marker.startswith('m'):
                        raise ParseError('multiplexed signals must specify a '
                                         'm<ID> as their multiplexer marker')
                    ids.append(int(mux_field[1][1:]))
        else:
            multiplexer_signal_name = multiplexer_of_signal.get(signal_name)

        # if we did not find a multiplexer which contains the signal
        # of interest, return None
        if multiplexer_signal_name is None:
            return None

        mux_entry = frame_mux_values.get(multiplexer_signal_name)
        if mux_entry is not None and signal_name in mux_entry:
            ids.extend(mux_entry[signal_name])

        if ids:
            # make the IDs unique (and sort them)
            return list(set(ids))

        return None

    def get_multiplexer_signal_name(mux_field: list[str], multiplexer_signal_name: str | None) -> str | None:
        if len(mux_field) != 2:
            # non-multiplexed signal
            return None

        signal_name = mux_field[0]
        if multiplexer_signal_name is None:
            multiplexer_signal_name = multiplexer_of_signal.get(signal_name)
        elif signal_name == multiplexer_signal_name:
            # the multiplexer signal itself is not one of the signals
            # which it multiplexes
            return None

        if multiplexer_signal_name is None:
            return None

        return get_signal_long_name(frame_id_dbc, multiplexer_signal_name)

    def get_signal_receivers(receivers: list[str]) -> list[str]:
        if receivers == ['Vector__XXX']:
            receivers = []

        return [_get_node_long_name(attributes, receiver) for receiver in receivers]

    def get_signal_range(minimum: str, maximum: str) -> tuple[int | float | None, int | float | None]:
        min_val = num(minimum)
        max_val = num(maximum)

        # [0|0] means that there is no range. Some tools write [0.0|0.0].
        if min_val == max_val == 0:
            return None, None

        return min_val, max_val

    def get_signal_is_float(frame_id_dbc: int, signal: str) -> bool:
        """Get is_float for given signal.

        """

        frame_signal_types = signal_types.get(frame_id_dbc)
        if frame_signal_types is None:
            return False
        signal_type = frame_signal_types.get(signal)
        return signal_type in FLOAT_SIGNAL_TYPES

    def get_signal_long_name(frame_id_dbc: int, signal_short_name: str) -> str:
        signal_attributes = get_signal_attributes(frame_id_dbc, signal_short_name)
        if signal_attributes is None:
            return signal_short_name

        if (attrib := signal_attributes.get('SystemSignalLongSymbol')) is not None:
            return str(attrib.value)

        return signal_short_name

    def get_signal_initial_value(frame_id_dbc: int, signal_short_name: str) -> int | float | None:
        signal_attributes = get_signal_attributes(frame_id_dbc, signal_short_name)
        if signal_attributes is None:
            return None

        if (attrib := signal_attributes.get('GenSigStartValue')) is not None:
            if not isinstance(attrib.value, (int, float)):
                raise ParseError(
                    f'Expected int or float, got {type(attrib.value).__name__}: {attrib.value!r}')

            return attrib.value

        return None

    def get_signal_spn(frame_id_dbc: int, name: str) -> int | None:
        signal_attributes = get_signal_attributes(frame_id_dbc, name)
        if signal_attributes is None:
            return None
        elif (spn_attrib := signal_attributes.get('SPN')) is not None:
            return dbc_assert_type(spn_attrib.value, int)

        if definitions is not None and 'SPN' in definitions:
            return typing.cast('int | None', definitions['SPN'].default_value)

        return None

    signals = []

    for _signal_tokens in tokens:
        signal_tokens = dbc_assert_type(_signal_tokens, list)
        mux_field = dbc_assert_type(signal_tokens[1], list)
        signal_name = mux_field[0]
        minimum, maximum = get_signal_range(
            dbc_assert_type(signal_tokens[15], str),
            dbc_assert_type(signal_tokens[17], str),
        )
        signals.append(
            Signal(name=get_signal_long_name(frame_id_dbc, signal_name),
                   start=parse_int(dbc_assert_type(signal_tokens[3], str),
                                   f'the start bit of SG_ {signal_name}'),
                   length=parse_int(dbc_assert_type(signal_tokens[5], str),
                                    f'the length of SG_ {signal_name}'),
                   receivers=get_signal_receivers(dbc_assert_type(signal_tokens[20], list)),
                   byte_order=('big_endian'
                               if signal_tokens[7] == '0'
                               else 'little_endian'),
                   is_signed=(signal_tokens[8] == '-'),
                   raw_initial=get_signal_initial_value(frame_id_dbc, signal_name),
                   conversion=BaseConversion.factory(
                       scale=num(dbc_assert_type(signal_tokens[10], str)),
                       offset=num(dbc_assert_type(signal_tokens[12], str)),
                       is_float=get_signal_is_float(frame_id_dbc, signal_name),
                       choices=get_signal_choices(frame_id_dbc, signal_name),
                   ),
                   minimum=minimum,
                   maximum=maximum,
                   unit=(None if signal_tokens[19] == '' else dbc_assert_type(signal_tokens[19], str)),
                   spn=get_signal_spn(frame_id_dbc, signal_name),
                   dbc_specifics=DbcSpecifics(attributes=get_signal_attributes(frame_id_dbc, signal_name),
                                              attribute_definitions=definitions),
                   comment=get_signal_comment(frame_id_dbc, signal_name),
                   is_multiplexer=get_signal_is_multiplexer(signal_tokens),
                   multiplexer_ids=get_signal_multiplexer_ids(mux_field, multiplexer_signal),
                   multiplexer_signal=get_multiplexer_signal_name(mux_field, multiplexer_signal)))

    return signals


def _get_enum_vframeformat_definition(attribute_definition: DbcAttributeDefinitionType) -> DbcAttributeDefinition[str]:
    """Get VFrameFormat attribute definition as ENUM.

    VFrameFormat can be defined as either an INT or an ENUM attribute in DBC files. If it is not defined,
    cantools uses :py:data:`ATTRIBUTE_DEFINITION_VFRAMEFORMAT`. If the attribute is defined in the DBC as an ENUM,
    then cantools uses the file's definition directly. If the DBC defines the attribute as an INT, then
    we must convert that to an ENUM using the choices defined in :py:data:`ATTRIBUTE_DEFINITION_VFRAMEFORMAT`.
    """

    if attribute_definition.type_name != 'INT':
        return dbc_assert_type(attribute_definition, DbcAttributeDefinition)

    default_value = attribute_definition.default_value
    if default_value is None:
        raise ParseError('Default value for VFrameFormat attribute must be defined '
                         'if the attribute is defined as an INT.')
    enum_attribute = deepcopy(ATTRIBUTE_DEFINITION_VFRAMEFORMAT)
    index = to_int(default_value)

    if enum_attribute.choices is None or not 0 <= index < len(enum_attribute.choices):
        raise ParseError(f'Default value {default_value} of the VFrameFormat '
                         'attribute is out of range.')

    enum_attribute.default_value = enum_attribute.choices[index]

    return enum_attribute

def _load_messages(tokens: DbcTokens,
                   comments: DbcComments,
                   attributes: DbcAttributes,
                   definitions: OrderedDict[str, DbcAttributeDefinitionType],
                   choices: ChoicesDict,
                   message_senders: dict[int, list[str]],
                   signal_types: dict[int, dict[str, int]],
                   signal_multiplexer_values: MuxValues,
                   strict: bool,
                   bus_name: str | None,
                   signal_groups: dict[int, list[SignalGroup]],
                   sort_signals: type_sort_signals) -> list[Message]:
    """Load messages.

    """

    def get_message_attributes(frame_id_dbc: int) -> DbcAttributeMap | None:
        """Get attributes for given message.

        """

        return attributes.messages.get(frame_id_dbc)

    def get_message_comment(frame_id_dbc: int) -> str | None:
        """Get comment for given message.

        """

        return comments.messages.get(frame_id_dbc)

    def get_message_send_type(frame_id_dbc: int) -> str | None:
        """Get send type for a given message.

        """

        send_type_def = definitions.get('GenMsgSendType')
        if send_type_def is None:
            return None

        result: str | None = None
        message_attributes = get_message_attributes(frame_id_dbc)
        if message_attributes is not None:
            send_type_attr = message_attributes.get('GenMsgSendType')
            if send_type_attr is not None:
                raw_result = send_type_attr.value
                if send_type_def.choices and raw_result is not None:
                    index = to_int(raw_result)

                    if not 0 <= index < len(send_type_def.choices):
                        raise ParseError(f'GenMsgSendType {raw_result} of the message '
                                         f'with frame id {frame_id_dbc} is out of range.')

                    result = send_type_def.choices[index]
                else:
                    result = dbc_assert_type(raw_result, str)

        if result is None and send_type_def.default_value is not None:
            # An empty STRING default denotes an unset send type.
            if send_type_def.type_name == 'STRING' and send_type_def.default_value == '':
                return None
            result = dbc_assert_type(send_type_def.default_value, str)

        return result

    def get_message_cycle_time(frame_id_dbc: int) -> int | None:
        """Get cycle time for a given message.

        """
        message_attributes = get_message_attributes(frame_id_dbc)

        gen_msg_cycle_time_def = definitions.get('GenMsgCycleTime')
        if gen_msg_cycle_time_def is None:
            return None

        if message_attributes:
            gen_msg_cycle_time_attr = message_attributes.get('GenMsgCycleTime')
            if gen_msg_cycle_time_attr:
                return typing.cast('int | None', gen_msg_cycle_time_attr.value or None)

        return typing.cast('int | None', gen_msg_cycle_time_def.default_value or None)


    def get_message_frame_format(frame_id_dbc: int) -> str | None:
        """Get frame format for a given message"""

        message_attributes = get_message_attributes(frame_id_dbc)
        ref_definitions = definitions.get('VFrameFormat', None)
        if ref_definitions is None:
            return None

        ref_definitions = _get_enum_vframeformat_definition(ref_definitions)

        frame_format: str | None = None
        if message_attributes is not None and 'VFrameFormat' in message_attributes:
            frame_format_choice = message_attributes['VFrameFormat'].value
            index = dbc_assert_type(frame_format_choice, int)

            if not 0 <= index < len(ref_definitions.choices):
                raise ParseError(f'VFrameFormat {frame_format_choice} of the message '
                                 f'with frame id {frame_id_dbc} is out of range.')

            frame_format = ref_definitions.choices[index]
        elif ref_definitions.default_value is not None:
            frame_format = str(ref_definitions.default_value)

        return frame_format

    def get_message_protocol(frame_id_dbc: int) -> str | None:
        """Get protocol for a given message.

        """

        frame_format = get_message_frame_format(frame_id_dbc)

        if frame_format == 'J1939PG':
            return 'j1939'
        else:
            return None

    def get_message_long_name(frame_id_dbc: int, message_short_name: str) -> str:
        message_attributes = get_message_attributes(frame_id_dbc)

        if message_attributes is not None and 'SystemMessageLongSymbol' in message_attributes:
            return str(message_attributes['SystemMessageLongSymbol'].value)

        return message_short_name

    def get_message_signal_groups(frame_id_dbc: int) -> list[SignalGroup] | None:
        return signal_groups.get(frame_id_dbc)

    messages = []

    for _message_tokens in tokens.get('BO_', []):
        message_tokens = dbc_assert_type(_message_tokens, list)
        # Any message named VECTOR__INDEPENDENT_SIG_MSG contains
        # signals not assigned to any message. Cantools does not yet
        # support unassigned signals. Discard them for now.
        if message_tokens[2] == 'VECTOR__INDEPENDENT_SIG_MSG':
            continue

        # Frame id.
        frame_id_dbc = parse_int(dbc_assert_type(message_tokens[1], str),
                                 f'the frame id of BO_ {message_tokens[2]}')
        frame_id = frame_id_dbc & 0x7fffffff
        is_extended_frame = bool(frame_id_dbc & 0x80000000)
        frame_format = get_message_frame_format(frame_id_dbc)
        if frame_format is not None:
            is_fd = frame_format.endswith('CAN_FD')
        else:
            is_fd = False

        # Senders.
        senders = [_get_node_long_name(attributes, dbc_assert_type(message_tokens[5], str))]

        for node in message_senders.get(frame_id_dbc, []):
            if node not in senders:
                senders.append(node)

        if senders == ['Vector__XXX']:
            senders = []

        # Signal multiplexing.
        multiplexer_signal: str | None = None

        for _signal_tokens in dbc_assert_type(message_tokens[6], list):
            signal_tokens = dbc_assert_type(_signal_tokens, list)
            mux_field = dbc_assert_type(signal_tokens[1], list)
            if len(mux_field) == 2 and mux_field[1].endswith('M'):
                if multiplexer_signal is None:
                    multiplexer_signal = mux_field[0]
                else:
                    multiplexer_signal = None
                    break

        all_signals_tokens = dbc_assert_type(message_tokens[6], list)
        signals = _load_signals(all_signals_tokens,
                                comments,
                                attributes,
                                definitions,
                                choices,
                                signal_types,
                                signal_multiplexer_values,
                                frame_id_dbc,
                                multiplexer_signal)

        messages.append(
            Message(frame_id=frame_id,
                    is_extended_frame=is_extended_frame,
                    name=get_message_long_name(frame_id_dbc, dbc_assert_type(message_tokens[2], str)),
                    length=parse_int(dbc_assert_type(message_tokens[4], str),
                                     f'the length of BO_ {message_tokens[2]}',
                                     0),
                    senders=senders,
                    send_type=get_message_send_type(frame_id_dbc),
                    cycle_time=get_message_cycle_time(frame_id_dbc),
                    dbc_specifics=DbcSpecifics(attributes=get_message_attributes(frame_id_dbc),
                                               attribute_definitions=definitions),
                    signals=signals,
                    comment=get_message_comment(frame_id_dbc),
                    strict=strict,
                    unused_bit_pattern=0xff,
                    protocol=get_message_protocol(frame_id_dbc),
                    bus_name=bus_name,
                    signal_groups=get_message_signal_groups(frame_id_dbc),
                    sort_signals=sort_signals,
                    is_fd=is_fd))

    return messages


def _load_version(tokens: DbcTokens) -> str | None:
    version_tokens = tokens.get('VERSION', [])
    if not version_tokens:
        return None
    return typing.cast('str | None', dbc_assert_type(version_tokens[0], list)[1])


def _load_bus(attributes: DbcAttributes) -> Bus | None:
    bus_name_attr = attributes.database.get('DBName')
    bus_name = ''
    if bus_name_attr is not None:
        bus_name = dbc_assert_type(bus_name_attr.value, str)

    bus_baudrate_attr = attributes.database.get('Baudrate')
    bus_baudrate = None
    if bus_baudrate_attr is not None:
        bus_baudrate = int(float(bus_baudrate_attr.value))

    # Prefer Vector's BaudrateCANFD; accept BaudrateFD as a compatibility alias.
    bus_fd_baudrate_attr = attributes.database.get('BaudrateCANFD')
    if bus_fd_baudrate_attr is None:
        bus_fd_baudrate_attr = attributes.database.get('BaudrateFD')
    bus_fd_baudrate = None
    if bus_fd_baudrate_attr is not None:
        bus_fd_baudrate = int(float(bus_fd_baudrate_attr.value))

    if not any([bus_name, bus_baudrate, bus_fd_baudrate]):
        return None

    return Bus(bus_name,
               baudrate=bus_baudrate,
               fd_baudrate=bus_fd_baudrate)


def _load_nodes(tokens: DbcTokens, comments: DbcComments, attributes: DbcAttributes, attribute_definitions: OrderedDict[str, DbcAttributeDefinitionType]) -> list[Node] | None:
    nodes = None

    for _node_tokens in tokens.get('BU_', []):
        node_tokens = dbc_assert_type(_node_tokens, list)
        nodes = [Node(name=_get_node_long_name(attributes, node_short_name),
                      comment=comments.nodes.get(node_short_name),
                      dbc_specifics=DbcSpecifics(attributes=attributes.nodes.get(node_short_name, None),
                                                 attribute_definitions=attribute_definitions))
                 for node_short_name in dbc_assert_type(node_tokens[2], list)]

    return nodes


def get_attribute_definitions_dict(definitions_tokens: list[MatchObject], defaults: DbcAttributeDefaults) -> OrderedDict[str, DbcAttributeDefinitionType]:
    result: OrderedDict[str, DbcAttributeDefinitionType] = OrderedDict()

    def convert_value(definition: DbcAttributeDefinitionType, value: DbcAttributeValue) -> DbcAttributeValue:
        if definition.type_name in ['INT', 'HEX']:
            value = to_int(value)
        elif definition.type_name == 'FLOAT':
            value = to_float(value)

        return value

    for _definition_tokens in definitions_tokens:
        definition_tokens = dbc_assert_type(_definition_tokens, list)
        kind_list = dbc_assert_type(definition_tokens[1], list)
        kind: str | None = kind_list[0] if len(kind_list) > 0 else None

        definition = DbcAttributeDefinition(name=dbc_assert_type(definition_tokens[2], str),
                                            kind=kind,
                                            type_name=dbc_assert_type(definition_tokens[3], str))
        values = dbc_assert_type(dbc_assert_type(definition_tokens[4], list)[0], list)

        if len(values) > 0:
            if definition.type_name == 'ENUM':
                definition.choices = dbc_assert_type(values, list)
            elif definition.type_name in ['INT', 'FLOAT', 'HEX']:
                if len(values) < 2:
                    bounds = ' '.join(str(value) for value in values)
                    raise ParseError(
                        f"Expected a minimum and a maximum for attribute "
                        f"'{definition.name}', but got '{bounds}'.")

                definition.minimum = typing.cast('int | float', convert_value(definition, typing.cast('DbcAttributeValue', values[0])))
                definition.maximum = typing.cast('int | float', convert_value(definition, typing.cast('DbcAttributeValue', values[1])))

        if definition.name in defaults:
            definition.default_value = convert_value(definition, defaults[definition.name])  # type: ignore[assignment]
        else:
            definition.default_value = None

        result[definition.name] = definition

    return result


def get_relation_definitions_dict(definitions_tokens: list[MatchObject], defaults: DbcAttributeDefaults) -> OrderedDict[str, DbcAttributeDefinitionType]:
    result: OrderedDict[str, DbcAttributeDefinitionType] = OrderedDict()

    def convert_value(definition: DbcAttributeDefinitionType, value: DbcAttributeValue) -> DbcAttributeValue:
        if definition.type_name in ['INT', 'HEX']:
            value = to_int(value)
        elif definition.type_name == 'FLOAT':
            value = to_float(value)

        return value

    for _definition_tokens in definitions_tokens:
        definition_tokens = dbc_assert_type(_definition_tokens, list)
        kind_list = dbc_assert_type(definition_tokens[1], list)
        kind: str | None = kind_list[0] if len(kind_list) > 0 else None

        definition = DbcAttributeDefinition(name=dbc_assert_type(definition_tokens[2], str),
                                            kind=kind,
                                            type_name=dbc_assert_type(definition_tokens[3], str))
        values = dbc_assert_type(definition_tokens[4], list)

        if len(values) > 0:
            if definition.type_name == 'ENUM':
                definition.choices = dbc_assert_type(values[0], list)
            elif definition.type_name in ['INT', 'FLOAT', 'HEX']:
                inner = dbc_assert_type(values[0], list)

                if len(inner) < 2:
                    bounds = ' '.join(str(value) for value in inner)
                    raise ParseError(
                        f"Expected a minimum and a maximum for relation "
                        f"attribute '{definition.name}', but got '{bounds}'.")

                definition.minimum = typing.cast('int | float', convert_value(definition, inner[0]))
                definition.maximum = typing.cast('int | float', convert_value(definition, inner[1]))

        if definition.name in defaults:
            definition.default_value = convert_value(definition, defaults[definition.name])  # type: ignore[assignment]
        else:
            definition.default_value = None

        result[definition.name] = definition

    return result


def update_signal_relation_attribute_names_after_load(messages: list[Message],
                                                      attributes: DbcAttributes,
                                                      relation_attributes: DbcRelationAttributes) -> None:
    for message in messages:
        frame_id = get_dbc_frame_id(message)

        signal_map = relation_attributes.node_signal_relations.get(frame_id)
        if signal_map is None:
            continue

        signal_attributes: OrderedDict[str, DbcAttributeMap] = attributes.signals.get(frame_id) or OrderedDict()
        short_to_signal_name: dict[str, str] = {}
        for signal_name, value in signal_attributes.items():
            if 'SystemSignalLongSymbol' in value:
                short_to_signal_name[signal_name] = str(value['SystemSignalLongSymbol'].value)

        updated_signal_map: OrderedDict[str, OrderedDict[str, DbcAttributeMap]] = OrderedDict()
        for signal_name, node_attrs in signal_map.items():
            new_signal_name = short_to_signal_name.get(signal_name, signal_name)
            updated_signal_map[new_signal_name] = node_attrs

        relation_attributes.node_signal_relations[frame_id] = updated_signal_map


def load_string(string: str, strict: bool = True,
                sort_signals: type_sort_signals = sort_signals_by_start_bit) -> InternalDatabase:
    """Parse given string.

    """

    try:
        tokens: DbcTokens = dbc_assert_type(DbcParser().parse(string), dict)
    except (TokenizeError, textparser.ParseError) as e:
        raise ParseError(str(e)) from e

    comments = _load_comments(tokens)
    attribute_definitions = _load_attribute_definitions(tokens)
    defaults = _load_attribute_definition_defaults(tokens)
    relation_definitions = _load_relation_attribute_definitions(tokens)
    relation_defaults = _load_relation_attribute_definition_defaults(tokens)
    attribute_definitions_dict = get_attribute_definitions_dict(attribute_definitions, defaults)
    attributes = _load_attributes(tokens, attribute_definitions_dict)
    relation_attribute_definitions = get_relation_definitions_dict(relation_definitions, relation_defaults)
    relation_attributes = _load_relation_attributes(tokens, relation_attribute_definitions, attributes)
    bus = _load_bus(attributes)
    value_tables = _load_value_tables(tokens)
    choices = _load_choices(tokens)
    message_senders = _load_message_senders(tokens, attributes)
    signal_types = _load_signal_types(tokens)
    signal_multiplexer_values = _load_signal_multiplexer_values(tokens)
    signal_groups = _load_signal_groups(tokens, attributes)
    messages = _load_messages(tokens,
                              comments,
                              attributes,
                              attribute_definitions_dict,
                              choices,
                              message_senders,
                              signal_types,
                              signal_multiplexer_values,
                              strict,
                              bus.name if bus else None,
                              signal_groups,
                              sort_signals)
    update_signal_relation_attribute_names_after_load(
        messages,
        attributes,
        relation_attributes)
    nodes = _load_nodes(tokens, comments, attributes, attribute_definitions_dict)
    version = _load_version(tokens)
    environment_variables = _load_environment_variables(tokens, comments, attributes, attribute_definitions_dict)
    dbc_specifics = DbcSpecifics(attributes=attributes.database or None,
                                 attribute_definitions=attribute_definitions_dict,
                                 environment_variables=environment_variables,
                                 value_tables=value_tables,
                                 relation_attributes=relation_attributes,
                                 relation_attribute_definitions=relation_attribute_definitions)

    return InternalDatabase(messages,
                            nodes or [],
                            [bus] if bus else [],
                            version,
                            dbc_specifics,
                            comment=comments.database)
