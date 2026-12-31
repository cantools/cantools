# Load and dump a CAN database in KCD format.

import logging
from collections import defaultdict
from xml.etree import ElementTree
from xml.etree.ElementTree import Element, SubElement

from ...conversion import BaseConversion
from ...errors import ParseError
from ...namedsignalvalue import NamedSignalValue
from ...utils import (
    SORT_SIGNALS_DEFAULT,
    sort_signals_by_start_bit,
    start_bit,
    type_sort_signals,
)
from ..bus import Bus
from ..internal_database import InternalDatabase
from ..message import Message
from ..node import Node
from ..signal import Signal
from .utils import merge_repeated_signals, num, parse_int

LOGGER = logging.getLogger(__name__)

# The KCD XML namespace.
NAMESPACE = 'http://kayak.2codeornot2code.org/1.0'
NAMESPACES = {'ns': NAMESPACE}

ROOT_TAG = f'{{{NAMESPACE}}}NetworkDefinition'

# The bus for messages which do not belong to one.
DEFAULT_BUS_NAME = 'Bus'

# The baudrate of a bus without a baudrate attribute.
DEFAULT_BAUDRATE = 500000


def _xml_token(value):
    return value.strip(' \t\r\n')


def _start_bit(offset, byte_order):
    if byte_order == 'big_endian':
        return (8 * (offset // 8) + (7 - (offset % 8)))
    else:
        return offset


def _load_node_refs(element, nodes):
    """Return the names of the nodes which given element refers to.

    """

    names = []

    for node_ref in element.iterfind('ns:NodeRef', NAMESPACES):
        node_id = _xml_token(_attribute(node_ref, 'id'))

        for node in nodes:
            if _xml_token(node['id']) == node_id:
                names.append(node['name'])
                break
        else:
            # Some files refer to nodes which they do not declare.
            LOGGER.warning("Ignoring the reference to the unknown node id '%s'.",
                           node_id)

    return names


def _where(element):
    tag = element.tag.rsplit('}', 1)[-1]
    name = element.get('name')

    if name is None:
        return f"element '{tag}'"

    return f"{tag} '{name}'"


def _attribute(element, key):
    try:
        return element.attrib[key]
    except KeyError:
        raise ParseError(
            f"Missing attribute '{key}' of {_where(element)}.") from None


def _parse_int_attribute(element, key, value=None, base=10):
    if value is None:
        value = _attribute(element, key)

    return parse_int(value, f"attribute '{key}' of {_where(element)}", base)


def _load_signal_element(signal, nodes):
    """Load given signal element and return a signal object.

    """

    # Default values.
    name = None
    offset = None
    length = 1
    byte_order = 'little_endian'
    is_signed = False
    is_float = False
    minimum = None
    maximum = None
    slope = 1
    intercept = 0
    unit = None
    labels = None
    notes = None
    receivers = []

    # Signal XML attributes.
    for key, value in signal.attrib.items():
        if key == 'name':
            name = value
        elif key == 'offset':
            offset = _parse_int_attribute(signal, key, value)
        elif key == 'length':
            length = _parse_int_attribute(signal, key, value)
        elif key == 'endianess':
            byte_order = f'{_xml_token(value)}_endian'
        else:
            LOGGER.debug("Ignoring unsupported signal attribute '%s'.", key)

    if offset is None:
        raise ParseError(f"Missing attribute 'offset' of {_where(signal)}.")

    # Value XML element.
    value = signal.find('ns:Value', NAMESPACES)

    if value is not None:
        for key, _value in value.attrib.items():
            if key == 'min':
                minimum = num(_value)
            elif key == 'max':
                maximum = num(_value)
            elif key == 'slope':
                slope = num(_value)
            elif key == 'intercept':
                intercept = num(_value)
            elif key == 'unit':
                unit = _value
            elif key == 'type':
                value_type = _xml_token(_value)
                is_signed = (value_type == 'signed')
                is_float = (value_type in ['single', 'double'])
            else:
                LOGGER.debug("Ignoring unsupported signal value attribute '%s'.",
                             key)

    # Notes. A Notes element may contain more than just a leading text
    # node (e.g. line breaks), so gather all of its text instead of only
    # the part before the first child element.
    notes_element = signal.find('ns:Notes', NAMESPACES)

    if notes_element is not None:
        notes = ''.join(notes_element.itertext())

    # Label set XML element.
    label_set = signal.find('ns:LabelSet', NAMESPACES)

    if label_set is not None:
        labels = {}

        for label in label_set.iterfind('ns:Label', NAMESPACES):
            label_value = _parse_int_attribute(label, 'value')
            label_name = _attribute(label, 'name')
            labels[label_value] = NamedSignalValue(label_value, label_name)

        # TODO: Label groups.

    # Receivers.
    consumer = signal.find('ns:Consumer', NAMESPACES)

    if consumer is not None:
        receivers = _load_node_refs(consumer, nodes)

    conversion = BaseConversion.factory(
        scale=slope,
        offset=intercept,
        choices=labels,
        is_float=is_float,
    )

    return Signal(name=name,
                  start=_start_bit(offset, byte_order),
                  length=length,
                  receivers=receivers,
                  byte_order=byte_order,
                  is_signed=is_signed,
                  conversion=conversion,
                  minimum=minimum,
                  maximum=maximum,
                  unit=unit,
                  comment=notes,
                  )


def _load_multiplex_element(mux, nodes):
    """Load given multiplex elements and its signals and return list of signals.

    """

    mux_signal = _load_signal_element(mux, nodes)
    mux_signal.is_multiplexer = True
    signals = []

    for mux_group in mux.iterfind('ns:MuxGroup', NAMESPACES):
        multiplexer_id = _parse_int_attribute(mux_group, 'count')

        for signal_element in mux_group.iterfind('ns:Signal', NAMESPACES):
            signal = _load_signal_element(signal_element, nodes)
            signal.multiplexer_ids = [multiplexer_id]
            signal.multiplexer_signal = mux_signal.name
            signals.append(signal)

    return [mux_signal, *merge_repeated_signals(signals)]


def _load_message_element(message, bus_name, nodes, strict, sort_signals):
    """Load given message element and return a message object.

    """

    # Default values.
    name = None
    frame_id = None
    is_extended_frame = False
    is_fd = False
    notes = None
    length = 'auto'
    interval = None
    senders = []

    # Message XML attributes.
    for key, value in message.attrib.items():
        if key == 'name':
            name = value
        elif key == 'id':
            frame_id = _parse_int_attribute(message, key, value, base=0)
        elif key == 'format':
            is_extended_frame = (_xml_token(value) == 'extended')
        elif key == 'fd':
            # An xs:boolean: 'true' and '1' are true.
            is_fd = _xml_token(value) in ('true', '1')
        elif key == 'length':
            length = _xml_token(value)  # 'auto' needs additional processing after knowing all signals
        elif key == 'interval':
            interval = _parse_int_attribute(message, key, value)
        else:
            LOGGER.debug("Ignoring unsupported message attribute '%s'.", key)
            # TODO: triggered, count, remote

    if frame_id is None:
        raise ParseError(f"Missing attribute 'id' of {_where(message)}.")

    # Comment. See the note in _load_signal_element about why all of the
    # text is gathered rather than just the leading text node.
    notes_element = message.find('ns:Notes', NAMESPACES)

    if notes_element is not None:
        notes = ''.join(notes_element.itertext())

    # Senders.
    producer = message.find('ns:Producer', NAMESPACES)

    if producer is not None:
        senders = _load_node_refs(producer, nodes)

    # Find all signals in this message.
    signals = []

    for mux in message.iterfind('ns:Multiplex', NAMESPACES):
        signals += _load_multiplex_element(mux, nodes)

    for signal in message.iterfind('ns:Signal', NAMESPACES):
        signals.append(_load_signal_element(signal, nodes))

    if length == 'auto':
        if signals:
            last_bit = max(start_bit(signal) + signal.length
                           for signal in signals)
            length = (last_bit + 7) // 8
        else:
            length = 0
    else:
        length = _parse_int_attribute(message, 'length', length)

    return Message(frame_id=frame_id,
                   is_extended_frame=is_extended_frame,
                   is_fd=is_fd,
                   name=name,
                   length=length,
                   unused_bit_pattern=0xff,
                   senders=senders,
                   send_type=None,
                   cycle_time=interval,
                   signals=signals,
                   comment=notes,
                   bus_name=bus_name,
                   strict=strict,
                   sort_signals=sort_signals)


def _indent_xml(element, indent, level=0):
    i = "\n" + level * indent

    if len(element):
        if not element.text or not element.text.strip():
            element.text = i + indent

        if not element.tail or not element.tail.strip():
            element.tail = i

        for child in element:
            _indent_xml(child, indent, level + 1)

        if not child.tail or not child.tail.strip():
            child.tail = i
    elif level and (not element.tail or not element.tail.strip()):
        element.tail = i


def _dump_notes(parent, comment):
    notes = SubElement(parent, 'Notes')
    notes.text = comment


def _dump_signal(signal, node_refs, signal_element, fallback_receivers=()):
    signal_element.set('name', signal.name)

    offset = _start_bit(signal.start, signal.byte_order)
    signal_element.set('offset', str(offset))

    # Length.
    if signal.length != 1:
        signal_element.set('length', str(signal.length))

    # Byte order.
    if signal.byte_order != 'little_endian':
        signal_element.set('endianess', signal.byte_order[:-7])

    # Comment.
    if signal.comment is not None:
        _dump_notes(signal_element, signal.comment)

    # Receivers.
    receivers = signal.receivers or fallback_receivers
    if receivers:
        consumer = SubElement(signal_element, 'Consumer')

        for receiver in receivers:
            SubElement(consumer,
                       'NodeRef',
                       id=str(node_refs[receiver]))

    # Value.
    value = Element('Value')

    if signal.minimum is not None:
        value.set('min', str(signal.minimum))

    if signal.maximum is not None:
        value.set('max', str(signal.maximum))

    if signal.scale != 1:
        value.set('slope', str(signal.scale))

    if signal.offset != 0:
        value.set('intercept', str(signal.offset))

    if signal.unit is not None:
        value.set('unit', signal.unit)

    if signal.is_float:
        if signal.length == 32:
            type_name = 'single'
        else:
            type_name = 'double'
    elif signal.is_signed:
        type_name = 'signed'
    else:
        type_name = None

    if type_name is not None:
        value.set('type', type_name)

    if value.attrib:
        signal_element.append(value)

    # Label set.
    if signal.choices:
        label_set = SubElement(signal_element, 'LabelSet')

        for value, name in signal.choices.items():
            SubElement(label_set, 'Label', name=str(name), value=str(value))


def _dump_mux_group(multiplexer_id,
                    multiplexed_signals,
                    node_refs,
                    parent,
                    fallback_receivers=()):
    mux_group = SubElement(parent,
                           'MuxGroup',
                           count=str(multiplexer_id))

    for signal in multiplexed_signals:
        _dump_signal(signal,
                     node_refs,
                     SubElement(mux_group, 'Signal'),
                     fallback_receivers)

def _dump_mux_groups(multiplexer_name, signals, node_refs, parent, fallback_receivers=()):
    signals_per_count = defaultdict(list)

    for signal in signals:
        if signal.multiplexer_signal != multiplexer_name:
            continue

        for multiplexer_id in signal.multiplexer_ids:
            signals_per_count[multiplexer_id].append(signal)

    for multiplexer_id, multiplexed_signals in signals_per_count.items():
        _dump_mux_group(multiplexer_id,
                        multiplexed_signals,
                        node_refs,
                        parent,
                        fallback_receivers)


def _dump_message(message, bus, node_refs, sort_signals):
    frame_id = f'0x{message.frame_id:03X}'
    message_element = SubElement(bus,
                                 'Message',
                                 id=frame_id,
                                 name=message.name,
                                 length=str(message.length))

    if message.cycle_time is not None:
        message_element.set('interval', str(message.cycle_time))

    if message.is_extended_frame:
        message_element.set('format', 'extended')

    if message.is_fd:
        message_element.set('fd', 'true')

    # Comment.
    if message.comment is not None:
        _dump_notes(message_element, message.comment)

    # Senders.
    if message.senders:
        producer = SubElement(message_element, 'Producer')

        for sender in message.senders:
            SubElement(producer,
                       'NodeRef',
                       id=str(node_refs[sender]))

    # Signals.
    if sort_signals:
        signals = sort_signals(message.signals)
    else:
        signals = message.signals

    fallback_receivers = sorted(message.message_receivers)
    for signal in signals:
        if signal.is_multiplexer:
            signal_element = SubElement(message_element, 'Multiplex')
            _dump_signal(signal,
                         node_refs,
                         signal_element,
                         fallback_receivers)
            _dump_mux_groups(signal.name,
                             signals,
                             node_refs,
                             signal_element,
                             fallback_receivers)
        elif signal.multiplexer_ids is None:
            _dump_signal(signal,
                         node_refs,
                         SubElement(message_element, 'Signal'),
                         fallback_receivers)


def _dump_nodes(nodes, messages, node_refs, parent):
    # Senders and receivers need not be in the node list (a SYM file
    # has none), but KCD refers to nodes by id, so declare them too.
    # Both are lists, so the node ids follow the order in the database
    # and do not change from run to run.
    declared = [node.name for node in nodes]
    undeclared = []

    for message in messages:
        fallback_receivers = sorted(message.message_receivers)
        for name in [*message.senders,
                     *(receiver
                       for signal in message.signals
                       for receiver in (signal.receivers or fallback_receivers))]:
            if name not in declared and name not in undeclared:
                undeclared.append(name)

    for node_id, name in enumerate(declared + undeclared, 1):
        SubElement(parent, 'Node', id=str(node_id), name=name)
        node_refs[name] = node_id


def _dump_buses(buses, messages, parent):
    # KCD needs a named bus around every message, but e.g. DBC files
    # have messages without one.
    baudrates = {bus.name: bus.baudrate for bus in buses}

    for message in messages:
        baudrates.setdefault(message.bus_name or DEFAULT_BUS_NAME, None)

    if not baudrates:
        baudrates[DEFAULT_BUS_NAME] = None

    bus_elements = {}

    for name, baudrate in baudrates.items():
        bus_elements[name] = SubElement(parent, 'Bus', name=name)

        if baudrate not in (None, DEFAULT_BAUDRATE):
            bus_elements[name].set('baudrate', str(baudrate))

    return bus_elements


def _dump_messages(messages, buses, node_refs, parent, sort_signals):
    bus_elements = _dump_buses(buses, messages, parent)

    # A MuxGroup contains plain signals only, so a multiplexer which is
    # itself multiplexed would load back as overlapping signals.
    for message in messages:
        for signal in message.signals:
            if signal.is_multiplexer and signal.multiplexer_ids is not None:
                raise ValueError(f"Signal '{signal.name}' in message '{message.name}' is a "
                                 "multiplexed multiplexer, which cannot be written to KCD.")

    for message in messages:
        _dump_message(message,
                      bus_elements[message.bus_name or DEFAULT_BUS_NAME],
                      node_refs,
                      sort_signals)


def dump_string(database: InternalDatabase, *, sort_signals:type_sort_signals=SORT_SIGNALS_DEFAULT) -> str:
    """Format given database in KCD file format.

    """
    if sort_signals == SORT_SIGNALS_DEFAULT:
        sort_signals = None

    node_refs: dict[str, int] = {}

    attrib = {
        'xmlns:xsi': 'http://www.w3.org/2001/XMLSchema-instance',
        'xmlns': 'http://kayak.2codeornot2code.org/1.0',
        'xsi:noNamespaceSchemaLocation': 'Definition.xsd'
    }
    network_definition = Element('NetworkDefinition', attrib)

    document = SubElement(network_definition, 'Document', version=database.version or '')
    if isinstance(database.comment, str):
        document.text = database.comment
    _dump_nodes(database.nodes, database.messages, node_refs, network_definition)
    _dump_messages(database.messages,
                   database.buses,
                   node_refs,
                   network_definition,
                   sort_signals)

    _indent_xml(network_definition, '  ')

    # XML readers normalize literal carriage returns in text to line feeds.
    return ElementTree.tostring(network_definition, encoding='unicode').replace('\r', '&#13;')


def load_string(string:str, strict:bool=True, sort_signals:type_sort_signals=sort_signals_by_start_bit) -> InternalDatabase:
    """Parse given KCD format string.

    """

    try:
        root = ElementTree.fromstring(string)
    except ElementTree.ParseError as e:
        raise ParseError(str(e)) from e

    # Should be replaced with a validation using the XSD file.
    if root.tag != ROOT_TAG:
        raise ParseError(f'Expected root element tag {ROOT_TAG}, but got {root.tag}.')

    nodes = [
        {'id': _attribute(node, 'id'), 'name': _attribute(node, 'name')}
        for node in root.iterfind('./ns:Node', NAMESPACES)
    ]
    buses = []
    messages = []

    document = root.find('ns:Document', NAMESPACES)
    version = document.get('version') if document is not None else None
    comment = document.text if document is not None else None
    if comment is not None and not comment.strip(' \t\r\n'):
        comment = None

    for bus in root.iterfind('ns:Bus', NAMESPACES):
        bus_name = _attribute(bus, 'name')
        bus_baudrate = _parse_int_attribute(bus,
                                            'baudrate',
                                            bus.get('baudrate', str(DEFAULT_BAUDRATE)))
        buses.append(Bus(bus_name, baudrate=bus_baudrate))

        for message in bus.iterfind('ns:Message', NAMESPACES):
            messages.append(_load_message_element(message,
                                                  bus_name,
                                                  nodes,
                                                  strict,
                                                  sort_signals))

    return InternalDatabase(messages,
                            [
                                Node(name=node['name'], comment=None)
                                for node in nodes
                            ],
                            buses,
                            version,
                            comment=comment)
