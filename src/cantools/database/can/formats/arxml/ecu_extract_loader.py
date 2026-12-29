# Load an ECU extract CAN database from an ARXML formatted file.
import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING
from xml.etree import ElementTree

from ....conversion import BaseConversion
from ....errors import ParseError
from ....utils import sort_signals_by_start_bit, type_sort_signals
from ...internal_database import InternalDatabase
from ...message import Message
from ...signal import Signal
from ..utils import parse_int
from .utils import convert_opaque_start_position

if TYPE_CHECKING:
    from cantools.typechecking import ByteOrder

    from ...bus import Bus


def make_xpath(location: list[str]) -> str:
    """Convenience function to traverse the XML element tree more easily

    (This function is only used by the EcuExtractLoader.)"""
    return './ns:' + '/ns:'.join(location)


def _find_text(element: ElementTree.Element, xpath: str) -> str:
    found = element.find(xpath, NAMESPACES)
    if found is None or found.text is None or not found.text.strip():
        raise ParseError(f'Missing required element {xpath}.')
    return found.text


LOGGER = logging.getLogger(__name__)

# The ARXML XML namespace for the EcuExtractLoader
NAMESPACE = 'http://autosar.org/schema/r4.0'
NAMESPACES = {'ns': NAMESPACE}

ECUC_VALUE_COLLECTION_XPATH = make_xpath([
    'AR-PACKAGES',
    'AR-PACKAGE',
    'ELEMENTS',
    'ECUC-VALUE-COLLECTION'
])
ECUC_MODULE_CONFIGURATION_VALUES_REF_XPATH = make_xpath([
    'ECUC-VALUES',
    'ECUC-MODULE-CONFIGURATION-VALUES-REF-CONDITIONAL',
    'ECUC-MODULE-CONFIGURATION-VALUES-REF'
])
ECUC_REFERENCE_VALUE_XPATH = make_xpath([
    'REFERENCE-VALUES',
    'ECUC-REFERENCE-VALUE'
])
DEFINITION_REF_XPATH = make_xpath(['DEFINITION-REF'])
VALUE_XPATH = make_xpath(['VALUE'])
VALUE_REF_XPATH = make_xpath(['VALUE-REF'])
SHORT_NAME_XPATH = make_xpath(['SHORT-NAME'])
PARAMETER_VALUES_XPATH = make_xpath(['PARAMETER-VALUES'])
REFERENCE_VALUES_XPATH = make_xpath([
    'REFERENCE-VALUES'
])

class EcuExtractLoader:

    def __init__(self,
                 root: ElementTree.Element,
                 strict: bool,
                 sort_signals: type_sort_signals = sort_signals_by_start_bit) -> None:
        self.root = root
        self.strict = strict
        self.sort_signals = sort_signals

    def load(self) -> InternalDatabase:
        buses: list[Bus] = []
        messages: list[Message] = []
        version = None

        ecuc_value_collection = self.root.find(ECUC_VALUE_COLLECTION_XPATH,
                                               NAMESPACES)
        if ecuc_value_collection is None:
            raise ParseError('Could not find ECUC-VALUE-COLLECTION.')

        values_refs = ecuc_value_collection.iterfind(
            ECUC_MODULE_CONFIGURATION_VALUES_REF_XPATH,
            NAMESPACES)
        com_xpaths = [
            value_ref.text
            for value_ref in values_refs
            if value_ref.text is not None and value_ref.text.endswith('/Com')
        ]

        if len(com_xpaths) != 1:
            raise ParseError(
                f'Expected 1 /Com, but got {len(com_xpaths)}.')

        com_config = self.find_com_config(com_xpaths[0] + '/ComConfig')

        if com_config is None:
            raise ParseError(f'Could not find ComConfig for {com_xpaths[0]}.')

        for ecuc_container_value in com_config:
            definition_ref = _find_text(ecuc_container_value, DEFINITION_REF_XPATH)

            if not definition_ref.endswith('ComIPdu'):
                continue

            message = self.load_message(ecuc_container_value)

            if message is not None:
                messages.append(message)

        return InternalDatabase(messages,
                                [],
                                buses,
                                version)

    def load_message(self, com_i_pdu: ElementTree.Element) -> Message | None:
        # Default values.
        interval = None
        senders: list[str] = []
        comments = None

        # Name, frame id, length and is_extended_frame.
        name = _find_text(com_i_pdu, SHORT_NAME_XPATH)
        direction = None

        for _, value in self.iter_parameter_values(com_i_pdu, 'ComIPduDirection'):
            direction = value
            break

        com_pdu_id_ref = None

        for _, value in self.iter_reference_values(com_i_pdu, 'ComPduIdRef'):
            com_pdu_id_ref = value
            break

        if com_pdu_id_ref is None:
            raise ParseError('No ComPduIdRef reference found.')

        if direction == 'SEND':
            frame_id, length, is_extended_frame, is_fd = self.load_message_tx(
                com_pdu_id_ref)
        elif direction == 'RECEIVE':
            frame_id, length, is_extended_frame, is_fd = self.load_message_rx(
                com_pdu_id_ref)
        else:
            raise NotImplementedError(
                f'Direction {direction} not supported.')

        if frame_id is None:
            LOGGER.warning('No frame id found for message %s.', name)

            return None

        if is_extended_frame is None:
            LOGGER.warning('No frame type found for message %s.', name)

            return None

        if length is None:
            LOGGER.warning('No length found for message %s.', name)

            return None

        # ToDo: interval, senders, comments

        # Find all signals in this message.
        signals: list[Signal] = []
        values = com_i_pdu.iterfind(ECUC_REFERENCE_VALUE_XPATH,
                                    NAMESPACES)

        for value_elem in values:
            definition_ref = _find_text(value_elem, DEFINITION_REF_XPATH)
            if not definition_ref.endswith('ComIPduSignalRef'):
                continue

            value_ref_text = _find_text(value_elem, VALUE_REF_XPATH)
            signal = self.load_signal(value_ref_text)

            if signal is not None:
                signals.append(signal)

        return Message(frame_id=frame_id,
                       is_extended_frame=is_extended_frame,
                       is_fd=is_fd,
                       name=name,
                       length=length,
                       senders=senders,
                       send_type=None,
                       cycle_time=interval,
                       signals=signals,
                       comment=comments,
                       bus_name=None,
                       strict=self.strict,
                       sort_signals=self.sort_signals)

    def load_message_tx(
        self, com_pdu_id_ref: str
    ) -> tuple[int | None, int | None, bool | None, bool]:
        return self.load_message_rx_tx(com_pdu_id_ref,
                                       'CanIfTxPduCanId',
                                       'CanIfTxPduDlc',
                                       'CanIfTxPduCanIdType')

    def load_message_rx(
        self, com_pdu_id_ref: str
    ) -> tuple[int | None, int | None, bool | None, bool]:
        return self.load_message_rx_tx(com_pdu_id_ref,
                                       'CanIfRxPduCanId',
                                       'CanIfRxPduDlc',
                                       'CanIfRxPduCanIdType')

    def load_message_rx_tx(
        self,
        com_pdu_id_ref: str,
        parameter_can_id: str,
        parameter_dlc: str,
        parameter_can_id_type: str,
    ) -> tuple[int | None, int | None, bool | None, bool]:
        can_if_tx_pdu_cfg = self.find_can_if_rx_tx_pdu_cfg(com_pdu_id_ref)
        frame_id = None
        length = None
        is_extended_frame = None
        is_fd = False

        if can_if_tx_pdu_cfg is not None:
            for parameter, value in self.iter_parameter_values(
                    can_if_tx_pdu_cfg, parameter_can_id, parameter_dlc, parameter_can_id_type):
                if parameter == parameter_can_id:
                    frame_id = parse_int(value, f"parameter '{parameter}'")
                elif parameter == parameter_dlc:
                    length = parse_int(value, f"parameter '{parameter}'")
                elif parameter == parameter_can_id_type:
                    is_extended_frame = value in (
                        'EXTENDED_CAN',
                        'EXTENDED_FD_CAN',
                        'EXTENDED_NO_FD_CAN',
                    )
                    is_fd = value in ('STANDARD_FD_CAN', 'EXTENDED_FD_CAN')

        return frame_id, length, is_extended_frame, is_fd

    def load_signal(self, xpath: str) -> Signal | None:
        ecuc_container_value = self.find_value(xpath)
        if ecuc_container_value is None:
            return None

        name = _find_text(ecuc_container_value, SHORT_NAME_XPATH)

        # Default values.
        is_signed = False
        is_float = False
        minimum = None
        maximum = None
        factor = 1.0
        offset = 0.0
        unit = None
        choices = None
        comments = None
        receivers: list[str] = []

        # Bit position, length, byte order, is_signed and is_float.
        bit_position = None
        length = None
        byte_order: ByteOrder | None = None
        is_opaque = False

        for parameter, value in self.iter_parameter_values(
                ecuc_container_value, 'ComBitPosition', 'ComBitSize',
                'ComSignalEndianness', 'ComSignalType'):
            if parameter == 'ComBitPosition':
                bit_position = parse_int(value, f"parameter '{parameter}'")
            elif parameter == 'ComBitSize':
                length = parse_int(value, f"parameter '{parameter}'")
            elif parameter == 'ComSignalEndianness':
                endianness = value.lower()
                if endianness == 'little_endian':
                    byte_order = 'little_endian'
                else:
                    # OPAQUE byte arrays cannot be represented. Lay
                    # them out as big endian.
                    if endianness != 'big_endian':
                        LOGGER.warning("Treating endianness '%s' of signal "
                                       "%s as big endian.", value, name)
                    byte_order = 'big_endian'
                    is_opaque = endianness == 'opaque'
            elif parameter == 'ComSignalType':
                if value in ['SINT8', 'SINT16', 'SINT32', 'SINT64']:
                    is_signed = True
                elif value in ['FLOAT32', 'FLOAT64']:
                    is_float = True

        if bit_position is None:
            LOGGER.warning('No bit position found for signal %s.',name)

            return None

        if length is None:
            LOGGER.warning('No bit size found for signal %s.', name)

            return None

        if byte_order is None:
            LOGGER.warning('No endianness found for signal %s.', name)

            return None

        if is_opaque:
            bit_position = convert_opaque_start_position(bit_position)

        # ToDo: minimum, maximum, factor, offset, unit, choices,
        #       comments and receivers.

        conversion = BaseConversion.factory(
            scale=factor,
            offset=offset,
            choices=choices,
            is_float=is_float,
        )

        return Signal(name=name,
                      start=bit_position,
                      length=length,
                      receivers=receivers,
                      byte_order=byte_order,
                      is_signed=is_signed,
                      conversion=conversion,
                      minimum=minimum,
                      maximum=maximum,
                      unit=unit,
                      comment=comments,
                      )

    def find_com_config(self, xpath: str) -> ElementTree.Element | None:
        return self.root.find(make_xpath([
            "AR-PACKAGES",
            "AR-PACKAGE/[ns:SHORT-NAME='{}']".format(xpath.split('/')[1]),
            "ELEMENTS",
            "ECUC-MODULE-CONFIGURATION-VALUES/[ns:SHORT-NAME='Com']",
            "CONTAINERS",
            "ECUC-CONTAINER-VALUE/[ns:SHORT-NAME='ComConfig']",
            "SUB-CONTAINERS"
        ]),
                              NAMESPACES)

    def find_value(self, xpath: str) -> ElementTree.Element | None:
        return self.root.find(make_xpath([
            "AR-PACKAGES",
            "AR-PACKAGE/[ns:SHORT-NAME='{}']".format(xpath.split('/')[1]),
            "ELEMENTS",
            "ECUC-MODULE-CONFIGURATION-VALUES/[ns:SHORT-NAME='Com']",
            "CONTAINERS",
            "ECUC-CONTAINER-VALUE/[ns:SHORT-NAME='ComConfig']",
            "SUB-CONTAINERS",
            "ECUC-CONTAINER-VALUE/[ns:SHORT-NAME='{}']".format(xpath.rsplit('/', maxsplit=1)[-1])
        ]),
                              NAMESPACES)

    def find_can_if_rx_tx_pdu_cfg(
        self, com_pdu_id_ref: str
    ) -> ElementTree.Element | None:
        messages = self.root.iterfind(
            make_xpath([
                "AR-PACKAGES",
                "AR-PACKAGE/[ns:SHORT-NAME='{}']".format(
                    com_pdu_id_ref.split('/')[1]),
                "ELEMENTS",
                "ECUC-MODULE-CONFIGURATION-VALUES/[ns:SHORT-NAME='CanIf']",
                'CONTAINERS',
                "ECUC-CONTAINER-VALUE/[ns:SHORT-NAME='CanIfInitCfg']",
                'SUB-CONTAINERS',
                'ECUC-CONTAINER-VALUE'
            ]),
            NAMESPACES)

        for message in messages:
            definition_ref = _find_text(message, DEFINITION_REF_XPATH)

            if definition_ref.endswith('CanIfTxPduCfg'):
                expected_reference = 'CanIfTxPduRef'
            elif definition_ref.endswith('CanIfRxPduCfg'):
                expected_reference = 'CanIfRxPduRef'
            else:
                continue

            for _, value in self.iter_reference_values(message, expected_reference):
                if value == com_pdu_id_ref:
                    return message

        return None

    def iter_parameter_values(
        self, param_conf_container: ElementTree.Element, *names: str
    ) -> Iterator[tuple[str, str]]:
        parameters = param_conf_container.find(PARAMETER_VALUES_XPATH,
                                               NAMESPACES)

        if parameters is None:
            raise ParseError('PARAMETER-VALUES does not exist.')

        for parameter in parameters:
            definition_ref = _find_text(parameter, DEFINITION_REF_XPATH)
            name = definition_ref.split('/')[-1]

            if not names or name in names:
                yield name, _find_text(parameter, VALUE_XPATH)

    def iter_reference_values(
        self, param_conf_container: ElementTree.Element, *names: str
    ) -> Iterator[tuple[str, str]]:
        references = param_conf_container.find(REFERENCE_VALUES_XPATH,
                                               NAMESPACES)

        if references is None:
            raise ParseError('REFERENCE-VALUES does not exist.')

        for reference in references:
            definition_ref = _find_text(reference, DEFINITION_REF_XPATH)
            name = definition_ref.split('/')[-1]

            if not names or name in names:
                yield name, _find_text(reference, VALUE_REF_XPATH)
