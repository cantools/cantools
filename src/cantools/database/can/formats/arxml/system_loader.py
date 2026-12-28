# Load a CAN database in ARXML format.
import logging
import re
from collections import OrderedDict, deque
from copy import deepcopy
from dataclasses import dataclass
from xml.etree import ElementTree

from cantools.typechecking import ByteOrder, Choices, Comments

from ....conversion import BaseConversion, IdentityConversion
from ....errors import ParseError
from ....namedsignalvalue import NamedSignalValue
from ....utils import sort_signals_by_start_bit, type_sort_signals
from ...bus import Bus
from ...internal_database import InternalDatabase
from ...message import Message
from ...node import Node
from ...signal import Signal
from .bus_specifics import AutosarBusSpecifics
from .database_specifics import AutosarDatabaseSpecifics
from .end_to_end_properties import AutosarEnd2EndProperties
from .message_specifics import AutosarMessageSpecifics
from .node_specifics import AutosarNodeSpecifics
from .secoc_properties import AutosarSecOCProperties
from .utils import convert_opaque_start_position, parse_number_string

LOGGER = logging.getLogger(__name__)

_BaseElements = ElementTree.Element | list[ElementTree.Element] | None
_SignalReceivers = dict[ElementTree.Element, list[str]]


@dataclass(slots=True, kw_only=True)
class _PduInfo:
    """Data collected while recursively loading an ARXML PDU.

    Attributes:
        next_selector_idx: Next index for naming synthetic multiplexer
            selector signals.
        length: PDU length in bytes, or ``None`` if not specified on the PDU.
        signals: Signals extracted from the PDU.
        cycle_time: Cyclic transmission period in milliseconds, or ``None``.
        child_paths: ARXML paths of referenced child PDUs.
        contained_messages: Contained messages for a ``CONTAINER-I-PDU``, or
            ``None`` for non-container PDUs.
    """

    next_selector_idx: int
    length: int | None
    signals: list[Signal]
    cycle_time: int | None
    child_paths: list[str]
    contained_messages: list[Message] | None = None


@dataclass(slots=True, kw_only=True)
class _SystemSignalInfo:
    """Conversion and metadata extracted from an ARXML SYSTEM-SIGNAL.

    Attributes:
        minimum: Physical minimum value, or ``None`` if unspecified.
        maximum: Physical maximum value, or ``None`` if unspecified.
        factor: Linear scaling factor.
        offset: Linear scaling offset.
        choices: Value-to-name mapping from a text table, or ``None``.
        unit: Physical unit symbol, or ``None``.
        comments: Signal comments keyed by language, or ``None``.
    """

    minimum: float | None = None
    maximum: float | None = None
    factor: float = 1.0
    offset: float = 0.0
    choices: Choices | None = None
    unit: str | None = None
    comments: Comments | None = None


def _element_text(elem: ElementTree.Element) -> str:
    if elem.text is None or not elem.text.strip():
        raise ParseError(f"Element '{elem.tag}' has no text content.")
    return elem.text


class SystemLoader:
    def __init__(self,
                 root: ElementTree.Element,
                 strict: bool,
                 sort_signals: type_sort_signals = sort_signals_by_start_bit) -> None:
        self._root = root
        self._strict = strict
        self._sort_signals = sort_signals

        m = re.match(r'^\{(.*)\}AUTOSAR$', self._root.tag)

        if not m:
            raise ParseError(f"No XML namespace specified or illegal root tag "
                             f"name '{self._root.tag}'")

        xml_namespace = m.group(1)
        self.xml_namespace = xml_namespace
        self._xml_namespaces = { 'ns': xml_namespace }

        m = re.match(r'^http://autosar\.org/schema/r(4\.[0-9.]*)$',
                     xml_namespace)

        if m:
            # AUTOSAR 4: For some reason, all AR 4 revisions always
            # use "http://autosar.org/schema/r4.0" as their XML
            # namespace. To find out the exact revision used (i.e.,
            # 4.0, 4.1, 4.2, ...), the "xsi:schemaLocation" attribute
            # of the root tag needs to be examined. Since this is
            # pretty fragile (the used naming scheme has changed
            # during the AR4 journey and with the latest naming scheme
            # there seems to be no programmatic way to associate the
            # schemaLocation with the AR revision), we pretend to
            # always use AR 4.0...
            autosar_version_string = m.group(1)

        else:
            m = re.match(r'^http://autosar\.org/(3\.[0-9.]*)$', xml_namespace)

            if m:
                # AUTOSAR 3
                autosar_version_string = m.group(1)

            else:
                m = re.match(r'^http://autosar\.org/([0-9.]*)\.DAI\.[0-9]$',
                             xml_namespace)

                if m:
                    # Daimler (for some model ranges)
                    autosar_version_string = m.group(1)

                else:
                    raise ParseError(f"Unrecognized AUTOSAR XML namespace "
                                     f"'{xml_namespace}'")

        m = re.match(r'^([0-9]*)(\.[0-9]*)?(\.[0-9]*)?$',
                     autosar_version_string)

        if not m:
            raise ParseError(f"Could not parse AUTOSAR version "
                             f"'{autosar_version_string}'")

        self.autosar_version_major = \
            int(m.group(1))
        self.autosar_version_minor = \
            0 if m.group(2) is None else int(m.group(2)[1:])
        self.autosar_version_patch = \
            0 if m.group(3) is None else int(m.group(3)[1:])

        if self.autosar_version_major not in {4, 3}:
            raise NotImplementedError('This class only supports AUTOSAR '
                                      'versions 3 and 4')

        self._create_arxml_reference_dicts()

    def autosar_version_newer(
        self,
        major: int,
        minor: int | None = None,
        patch: int | None = None,
    ) -> bool:
        """Returns true iff the AUTOSAR version specified in the ARXML it at
        least as the version specified by the function parameters

        If a part of the specified version is 'None', it and the
        'lesser' parts of the version are not considered. Also, the
        major version number *must* be specified.
        """

        if self.autosar_version_major > major:
            return True
        elif self.autosar_version_major < major:
            return False

        # the major part of the queried version is identical to the
        # one used by the ARXML
        if minor is None:
            # don't care
            return True
        elif self.autosar_version_minor > minor:
            return True
        elif self.autosar_version_minor < minor:
            return False

        # the major and minor parts of the queried version are identical
        # to the one used by the ARXML
        if patch is None:
            # don't care
            return True
        elif self.autosar_version_patch > patch:
            return True
        elif self.autosar_version_patch < patch:
            return False

        # all parts of the queried version are identical to the one
        # actually used by the ARXML
        return True

    def load(self) -> InternalDatabase:
        if self.autosar_version_newer(4):
            root_packages = self._root.find("./ns:AR-PACKAGES",
                                            self._xml_namespaces)
        else:
            # AUTOSAR3 puts the top level packages beneath the
            # TOP-LEVEL-PACKAGES XML tag.
            root_packages = self._root.find("./ns:TOP-LEVEL-PACKAGES",
                                            self._xml_namespaces)

        if root_packages is not None:
            buses = self._load_buses(root_packages)
            nodes = self._load_nodes(root_packages)
            messages = self._load_messages(root_packages)

            # the senders and receivers can only be loaded once all
            # messages are known...
            self._load_senders_and_receivers(root_packages, messages)

            # although there must only be one system globally, it can be
            # located within any package and the parameters which it
            # specifies affect a bunch of messages at once. we thus have
            # to load it separately...
            comment = self._load_system(root_packages, messages)

            # the data IDs (for end-to-end protection)
            self._load_e2e_properties(root_packages, messages)
        else:
            buses = []
            nodes = []
            messages = []
            comment = None

        arxml_version = \
            f'{self.autosar_version_major}.' \
            f'{self.autosar_version_minor}.' \
            f'{self.autosar_version_patch}'

        autosar_specifics = \
            AutosarDatabaseSpecifics(arxml_version=arxml_version)

        return InternalDatabase(buses=buses,
                                nodes=nodes,
                                messages=messages,
                                version=None,
                                comment=comment,
                                autosar_specifics=autosar_specifics)

    def _load_buses(self, package_list: ElementTree.Element) -> list[Bus]:
        """Recursively extract all buses of all CAN clusters of a list of
        AUTOSAR packages.

        @return The list of all buses contained in the given list of
                packages and their sub-packages
        """

        buses: list[Bus] = []

        for package in package_list:
            can_clusters = \
                self._get_arxml_children(package,
                                         [
                                             'ELEMENTS',
                                             '*CAN-CLUSTER',
                                         ])

            # handle locally-specified clusters
            for can_cluster in can_clusters:
                autosar_specifics = AutosarBusSpecifics()

                if self.autosar_version_newer(4):
                    name = self._require_text(can_cluster, 'SHORT-NAME')
                    comments = self._load_comments(can_cluster)
                    variants = \
                        self._get_arxml_children(can_cluster,
                                                 [
                                                     'CAN-CLUSTER-VARIANTS',
                                                     '*CAN-CLUSTER-CONDITIONAL',
                                                 ])

                    if len(variants) == 0:
                        # WTH?
                        continue
                    elif len(variants) > 1:
                        LOGGER.warning(f'Multiple variants specified for CAN '
                                       f'cluster "{name}". Using first one.')

                    variant = variants[0]

                    # base signaling rate
                    baudrate = self._get_int(variant, 'BAUDRATE')

                    # baudrate for the payload of CAN-FD frames. (None if
                    # this bus does not use CAN-FD.)
                    fd_baudrate = self._get_int(
                        variant, 'CAN-FD-BAUDRATE'
                    )

                    buses.append(Bus(name=name,
                                     comment=comments,
                                     autosar_specifics=autosar_specifics,
                                     baudrate=baudrate,
                                     fd_baudrate=fd_baudrate))
                else: # AUTOSAR 3
                    name = self._require_text(can_cluster, 'SHORT-NAME')
                    comments = self._load_comments(can_cluster)

                    # base signaling rate
                    baudrate = self._get_int(can_cluster, 'SPEED')

                    # AUTOSAR 3 does not seem to support CAN-FD
                    fd_baudrate = None

                    buses.append(Bus(name=name,
                                     comment=comments,
                                     autosar_specifics=autosar_specifics,
                                     baudrate=baudrate,
                                     fd_baudrate=fd_baudrate))

            # handle all sub-packages
            if self.autosar_version_newer(4):
                sub_package_list = package.find('./ns:AR-PACKAGES',
                                                self._xml_namespaces)
            else:
                sub_package_list = package.find('./ns:SUB-PACKAGES',
                                                self._xml_namespaces)

            if sub_package_list is not None:
                buses.extend(self._load_buses(sub_package_list))

        return buses

    # deal with the senders of messages and the receivers of signals
    def _load_senders_and_receivers(
        self,
        package_list: ElementTree.Element,
        messages: list[Message],
    ) -> None:
        for package in self._get_arxml_children(package_list, '*AR-PACKAGE'):
            for ecu_instance in self._get_arxml_children(package,
                                                         [
                                                             'ELEMENTS',
                                                             '*ECU-INSTANCE'
                                                         ]):
                self._load_senders_receivers_of_ecu(ecu_instance, messages)

            self._load_senders_receivers_of_nm_pdus(package, messages)

            # handle sub-packages
            if self.autosar_version_newer(4):
                sub_package_list = self._get_child(package, 'AR-PACKAGES')
            else: # AUTOSAR 3
                sub_package_list = self._get_child(package, 'SUB-PACKAGES')

            if sub_package_list is not None:
                self._load_senders_and_receivers(sub_package_list, messages)

    # given a list of Message objects and an reference to a PDU by its absolute ARXML path,
    # return the subset of messages of the list which feature the specified PDU.
    def __get_messages_of_pdu(
        self,
        msg_list: list[Message],
        pdu_path: str | None,
    ) -> list[Message]:
        if pdu_path is None:
            return []

        pdu_messages = [
            x for x in msg_list
            if x.autosar is not None and pdu_path in x.autosar.pdu_paths
        ]

        # add all messages featured by container frames
        for message in msg_list:
            if message.contained_messages is None:
                continue

            pdu_messages.extend(
                [
                    x for x in message.contained_messages
                    if x.autosar is not None and pdu_path in x.autosar.pdu_paths
                ])

        if len(pdu_messages) < 1:
            # hm: the data set seems to be inconsistent
            LOGGER.info(f'PDU "{pdu_path}" seems not to be '
                        f'featured by any message')

        return pdu_messages

    def _load_senders_receivers_of_ecu(
        self,
        ecu_instance: ElementTree.Element,
        messages: list[Message],
    ) -> None:
        # get the name of the ECU. Note that in cantools, ECUs
        # are called 'nodes' for all intents and purposes...
        ecu_name = self._require_text(ecu_instance, 'SHORT-NAME').strip()


        ####
        # load senders and receivers of "normal" messages
        ####
        if self.autosar_version_newer(4):
            pdu_groups_spec = [
                'ASSOCIATED-COM-I-PDU-GROUP-REFS',
                '*&ASSOCIATED-COM-I-PDU-GROUP'
            ]
            contained_groups_spec = [
                'CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS',
                '*&CONTAINED-I-SIGNAL-I-PDU-GROUP'
            ]
            pdu_spec = [
                'I-SIGNAL-I-PDUS',
                '*I-SIGNAL-I-PDU-REF-CONDITIONAL',
                '&I-SIGNAL-I-PDU'
            ]
        else: # AUTOSAR 3
            pdu_groups_spec = [
                'ASSOCIATED-I-PDU-GROUP-REFS',
                '*&ASSOCIATED-I-PDU-GROUP'
            ]
            contained_groups_spec = [
                'CONTAINED-I-PDU-GROUPS-REFS',
                '*&CONTAINED-I-PDU-GROUPS'
            ]
            pdu_spec = [
                'I-PDU-REFS',
                '*&I-PDU'
            ]

        # Traverse the ECU's PDU groups breadth-first to support arbitrary
        # nesting via CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS / CONTAINED-I-PDU-GROUPS-REFS.
        pending: deque[tuple[ElementTree.Element, str | None]] = deque(
            (group, self._get_text(group, 'COMMUNICATION-DIRECTION'))
            for group in self._get_arxml_children(ecu_instance, pdu_groups_spec)
        )
        # Track (group, direction) pairs rather than groups alone: this breaks
        # cycles while still revisiting a child group that was first seen
        # without a direction if a parent group later supplies one.
        visited: set[tuple[int, str | None]] = set()

        while pending:
            pdu_group, comm_dir = pending.popleft()
            state = (id(pdu_group), comm_dir)
            if state in visited:
                continue
            visited.add(state)

            # Enqueue nested PDU groups, inheriting the enclosing group's
            # direction when the child omits COMMUNICATION-DIRECTION.
            for child in self._get_arxml_children(pdu_group, contained_groups_spec):
                child_dir = self._get_text(child, 'COMMUNICATION-DIRECTION') or comm_dir
                pending.append((child, child_dir))

            # Skip PDU lookups when the group has no usable direction; its
            # children were already queued above in case they define their own.
            if comm_dir not in ('IN', 'OUT'):
                continue

            for pdu in self._get_arxml_children(pdu_group, pdu_spec):
                pdu_path = self._node_to_arxml_path.get(pdu)
                pdu_messages = \
                    self.__get_messages_of_pdu(messages, pdu_path)

                if comm_dir == 'IN':
                    for pdu_message in pdu_messages:
                        pdu_message.message_receivers.add(ecu_name)
                        for signal in pdu_message.signals:
                            if ecu_name not in signal.receivers:
                                signal.receivers.append(ecu_name)
                else:
                    for pdu_message in pdu_messages:
                        if ecu_name not in pdu_message.senders:
                            pdu_message.senders.append(ecu_name)

    def _load_senders_receivers_of_nm_pdus(
        self,
        package: ElementTree.Element,
        messages: list[Message],
    ) -> None:
        ####
        # senders and receivers of network management messages
        ####

        if not self.autosar_version_newer(4):
            # only AUTOSAR4 seems to support specifying senders and
            # receivers of network management PDUs...
            return

        for nm_cluster in self._get_arxml_children(package,
                                                   [
                                                       'ELEMENTS',
                                                       '*NM-CONFIG',
                                                       'NM-CLUSTERS',
                                                       '*CAN-NM-CLUSTER',
                                                   ]):

            nm_node_spec = [
                'NM-NODES',
                '*CAN-NM-NODE'
            ]
            for nm_node in self._get_arxml_children(nm_cluster, nm_node_spec):
                controller_ref_elem = self._get_child(
                    nm_node, 'CONTROLLER-REF'
                )

                if controller_ref_elem is None:
                    continue

                controller_ref = _element_text(controller_ref_elem)

                # strip away the last element of the reference's path
                # to get the ECU instance corresponding to the network
                # controller. This approach is a bit hacky because it
                # may break down if reference bases are used. (which
                # seems to be very rarely.)
                ecu_ref = '/'.join(controller_ref.split('/')[:-1])
                ecu = self._follow_arxml_reference(
                    base_elem=nm_node,
                    arxml_path=ecu_ref,
                    dest_tag_name='ECU-INSTANCE')

                if ecu is None:
                    continue

                ecu_name = self._require_text(ecu, 'SHORT-NAME')

                # deal with receive PDUs
                for rx_pdu in self._get_arxml_children(nm_node,
                                                       [
                                                           'RX-NM-PDU-REFS',
                                                           '*&RX-NM-PDU'
                                                       ]):
                    pdu_path = self._node_to_arxml_path.get(rx_pdu)
                    pdu_messages = self.__get_messages_of_pdu(messages,
                                                              pdu_path)

                    for pdu_message in pdu_messages:
                        pdu_message.message_receivers.add(ecu_name)
                        for signal in pdu_message.signals:
                            if ecu_name not in signal.receivers:
                                signal.receivers.append(ecu_name)

                # deal with transmit PDUs
                for tx_pdu in self._get_arxml_children(nm_node,
                                                       [
                                                           'TX-NM-PDU-REFS',
                                                           '*&TX-NM-PDU'
                                                       ]):
                    pdu_path = self._node_to_arxml_path.get(tx_pdu)
                    pdu_messages = self.__get_messages_of_pdu(messages,
                                                              pdu_path)

                    for pdu_message in pdu_messages:
                        if ecu_name not in pdu_message.senders:
                            pdu_message.senders.append(ecu_name)

    def _load_system(
        self,
        package_list: ElementTree.Element,
        messages: list[Message],
    ) -> Comments | None:
        """Internalize the information specified by the system.

        Note that, even though there might at most be a single system
        specified in the file, the package where this is done is not
        mandated, so we have to go through the whole package hierarchy
        for this.
        """

        for package in package_list:
            system = self._get_child(package,
                                     [
                                         'ELEMENTS',
                                         'SYSTEM'
                                     ])

            if system is None:
                # handle sub-packages
                if self.autosar_version_newer(4):
                    sub_package_list = package.find('./ns:AR-PACKAGES',
                                                    self._xml_namespaces)

                else:
                    sub_package_list = package.find('./ns:SUB-PACKAGES',
                                                    self._xml_namespaces)

                if sub_package_list is not None:
                    comment = self._load_system(sub_package_list, messages)
                    if comment is not None:
                        return comment

                continue

            # set the byte order of all container messages
            container_header_byte_order_elem = \
                self._get_child(system, 'CONTAINER-I-PDU-HEADER-BYTE-ORDER')

            container_header_byte_order: ByteOrder
            if container_header_byte_order_elem is not None:
                if container_header_byte_order_elem.text == 'MOST-SIGNIFICANT-BYTE-LAST':
                    container_header_byte_order = 'little_endian'
                else:
                    container_header_byte_order = 'big_endian'
            else:
                container_header_byte_order = 'big_endian'

            for message in messages:
                if message.is_container:
                    message.header_byte_order = container_header_byte_order

            # the DESC of the system is the global database comment
            return self._load_comments(system)

        return None

    def _load_nodes(self, package_list: ElementTree.Element) -> list[Node]:
        """Recursively extract all nodes (ECU-instances in AUTOSAR-speak) of
        all CAN clusters of a list of AUTOSAR packages.

        @return The list of all nodes contained in the given list of
                packages and their sub-packages
        """

        nodes: list[Node] = []

        for package in package_list:
            for ecu in self._get_arxml_children(package,
                                                [
                                                    'ELEMENTS',
                                                    '*ECU-INSTANCE',
                                                ]):
                name = self._require_text(ecu, "SHORT-NAME")
                comments = self._load_comments(ecu)
                autosar_specifics = AutosarNodeSpecifics()

                nodes.append(Node(name=name,
                                  comment=comments,
                                  autosar_specifics=autosar_specifics))

            # handle all sub-packages
            if self.autosar_version_newer(4):
                sub_package_list = package.find('./ns:AR-PACKAGES',
                                                self._xml_namespaces)

            else:
                sub_package_list = package.find('./ns:SUB-PACKAGES',
                                                self._xml_namespaces)

            if sub_package_list is not None:
                nodes.extend(self._load_nodes(sub_package_list))


        return nodes

    def _load_e2e_properties(
        self,
        package_list: ElementTree.Element,
        messages: list[Message],
    ) -> None:
        """Internalize AUTOSAR end-to-end protection properties required for
        implementing end-to-end protection (CRCs) of messages.

        """

        for package in package_list:

            # specify DIDs via AUTOSAR E2Eprotection sets
            e2e_protections = \
                self._get_arxml_children(package,
                                         [
                                             'ELEMENTS',
                                             '*END-TO-END-PROTECTION-SET',
                                             'END-TO-END-PROTECTIONS',
                                             '*END-TO-END-PROTECTION',
                                         ])

            for e2e_protection in e2e_protections:
                profile = self._get_child(e2e_protection, 'END-TO-END-PROFILE')
                if profile is None:
                    continue

                e2e_props = AutosarEnd2EndProperties()

                e2e_props.category = self._get_text(
                    profile, 'CATEGORY'
                )

                data_id_elems = \
                    self._get_arxml_children(profile,
                                             [
                                                 'DATA-IDS',
                                                 '*DATA-ID'
                                             ])
                data_ids: list[int] = []
                for data_id_elem in data_id_elems:
                    data_ids.append(parse_number_string(data_id_elem.text))
                e2e_props.data_ids = data_ids

                pdus = self._get_arxml_children(e2e_protection,
                                [
                                    'END-TO-END-PROTECTION-I-SIGNAL-I-PDUS',
                                    '*END-TO-END-PROTECTION-I-SIGNAL-I-PDU',
                                    '&I-SIGNAL-I-PDU',
                                ])
                for pdu in pdus:
                    pdu_path = self._node_to_arxml_path.get(pdu)
                    pdu_messages = \
                        self.__get_messages_of_pdu(messages, pdu_path)

                    for message in pdu_messages:
                        if message.is_container or message.autosar is None:
                            # containers are never end-to-end protected,
                            # only the contained messages are
                            continue

                        pdu_e2e = deepcopy(e2e_props)
                        if (
                            message.autosar.secoc is not None
                            and message.autosar.secoc.payload_length is not None
                        ):
                            pdu_e2e.payload_length = \
                                message.autosar.secoc.payload_length
                        else:
                            pdu_e2e.payload_length = message.length

                        message.autosar.e2e = pdu_e2e

            # load all sub-packages
            if self.autosar_version_newer(4):
                sub_package_list = package.find('./ns:AR-PACKAGES',
                                            self._xml_namespaces)

            else:
                sub_package_list = package.find('./ns:SUB-PACKAGES',
                                                self._xml_namespaces)

            if sub_package_list is not None:
                self._load_e2e_properties(sub_package_list, messages)

    def _load_messages(
        self, package_list: ElementTree.Element
    ) -> list[Message]:
        """Recursively extract all messages of all CAN clusters of a list of
        AUTOSAR packages.

        @return The list of all messages contained in the given list of
                packages and their sub-packages
        """

        messages: list[Message] = []

        # load all messages of all packages in an list of XML package elements
        for package in package_list.iterfind('./ns:AR-PACKAGE',
                                             self._xml_namespaces):
            # deal with the messages of the current package
            messages.extend(self._load_package_messages(package))

            # load all sub-packages
            if self.autosar_version_newer(4):
                sub_package_list = package.find('./ns:AR-PACKAGES',
                                            self._xml_namespaces)

            else:
                sub_package_list = package.find('./ns:SUB-PACKAGES',
                                                self._xml_namespaces)

            if sub_package_list is not None:
                messages.extend(self._load_messages(sub_package_list))

        return messages

    def _load_package_messages(
        self, package_elem: ElementTree.Element
    ) -> list[Message]:
        """This code extracts the information about CAN clusters of an
        individual AR package
        """

        messages: list[Message] = []

        can_clusters = self._get_arxml_children(package_elem,
                                                [
                                                    'ELEMENTS',
                                                    '*CAN-CLUSTER',
                                                ])
        for can_cluster in can_clusters:
            bus_name = self._require_text(can_cluster, 'SHORT-NAME')
            if self.autosar_version_newer(4):
                channels = self._get_arxml_children(
                    can_cluster,
                    [
                        'CAN-CLUSTER-VARIANTS',
                        '*CAN-CLUSTER-CONDITIONAL',
                        'PHYSICAL-CHANNELS',
                        '*CAN-PHYSICAL-CHANNEL',
                    ]
                )
                triggering_tag = 'FRAME-TRIGGERINGS'

            # AUTOSAR 3
            else:
                channels = self._get_arxml_children(
                    can_cluster, ['PHYSICAL-CHANNELS', '*&PHYSICAL-CHANNEL']
                )
                # The extra S is intentional in the AUTOSAR 3.2 XSD.
                triggering_tag = 'FRAME-TRIGGERINGSS'

            for channel in channels:
                channel_receivers = None
                for frame in self._get_arxml_children(
                    channel, [triggering_tag, '*CAN-FRAME-TRIGGERING']
                ):
                    ports, pdus, triggerings = self._get_frame_routes(frame)
                    if triggerings is not None:
                        receivers = self._load_signal_receivers(triggerings)
                    else:
                        # Some extracts omit the links to the signal triggerings.
                        if channel_receivers is None:
                            channel_receivers = self._load_signal_receivers(
                                self._get_arxml_children(
                                    channel, ['I-SIGNAL-TRIGGERINGS', '*I-SIGNAL-TRIGGERING']
                                )
                            )
                        receivers = channel_receivers
                    messages.append(self._load_message(bus_name, frame, ports, pdus, receivers))

        return messages

    def _optional_refs(
        self, node: ElementTree.Element, path: str
    ) -> list[ElementTree.Element]:
        return self._resolve_refs(node.findall(path, self._xml_namespaces))

    def _resolve_refs(self, refs: list[ElementTree.Element]) -> list[ElementTree.Element]:
        """Skip unresolved routing references in partial system descriptions."""
        targets = []
        for ref in refs:
            if not ref.text or not ref.text.strip():
                continue
            target = self._follow_arxml_reference(
                ref, ref.text.strip(), ref.get('DEST'), ref.get('BASE')
            )
            if target is not None:
                targets.append(target)
        return targets

    def _get_frame_routes(
        self, frame: ElementTree.Element
    ) -> tuple[list[ElementTree.Element], list[ElementTree.Element], list[ElementTree.Element] | None]:
        """Return ports, PDU triggerings and signal triggerings. Only absent links allow channel fallback."""
        if self.autosar_version_newer(4):
            pdu_path = 'ns:PDU-TRIGGERINGS/ns:PDU-TRIGGERING-REF-CONDITIONAL/ns:PDU-TRIGGERING-REF'
            signal_path = ('ns:I-SIGNAL-TRIGGERINGS/ns:I-SIGNAL-TRIGGERING-REF-CONDITIONAL/'
                           'ns:I-SIGNAL-TRIGGERING-REF')
        else:
            pdu_path = 'ns:I-PDU-TRIGGERING-REFS/ns:I-PDU-TRIGGERING-REF'
            signal_path = 'ns:I-SIGNAL-TRIGGERING-REFS/ns:I-SIGNAL-TRIGGERING-REF'

        ports = self._optional_refs(frame, 'ns:FRAME-PORT-REFS/ns:FRAME-PORT-REF')
        pdu_refs = frame.findall(pdu_path, self._xml_namespaces)
        pdus = self._resolve_refs(pdu_refs)
        signal_refs = []
        for pdu in pdus:
            ports.extend(self._optional_refs(pdu, 'ns:I-PDU-PORT-REFS/ns:I-PDU-PORT-REF'))
            signal_refs.extend(pdu.findall(signal_path, self._xml_namespaces))
        if not signal_refs and len(pdus) == len(pdu_refs):
            return ports, pdus, None
        return ports, pdus, self._resolve_refs(signal_refs)

    def _load_signal_receivers(
        self, triggerings: list[ElementTree.Element]
    ) -> _SignalReceivers:
        receivers: _SignalReceivers = {}
        is_ar4 = self.autosar_version_newer(4)
        for triggering in triggerings:
            signals = self._optional_refs(
                triggering, 'ns:I-SIGNAL-REF' if is_ar4 else 'ns:SIGNAL-REF'
            )
            if is_ar4:
                for group in self._optional_refs(triggering, 'ns:I-SIGNAL-GROUP-REF'):
                    signals.extend(self._optional_refs(group, 'ns:I-SIGNAL-REFS/ns:I-SIGNAL-REF'))
            for port in self._optional_refs(
                triggering, 'ns:I-SIGNAL-PORT-REFS/ns:I-SIGNAL-PORT-REF'
            ):
                ecu = self._port_to_ecu_name.get(port)
                if ecu is None or self._get_text(port, 'COMMUNICATION-DIRECTION') != 'IN':
                    continue
                for signal in signals:
                    names = receivers.setdefault(signal, [])
                    if ecu not in names:
                        names.append(ecu)
        return receivers

    def _load_message(
        self,
        bus_name: str,
        can_frame_triggering: ElementTree.Element,
        ports: list[ElementTree.Element],
        pdu_triggerings: list[ElementTree.Element],
        receivers: _SignalReceivers,
    ) -> Message:
        """Load given message and return a message object.
        """

        # Default values.
        senders: list[str] = []
        autosar_specifics = AutosarMessageSpecifics()

        can_frame = self._get_can_frame(can_frame_triggering)
        if can_frame is None:
            raise ParseError('CAN frame triggering has no associated FRAME.')

        # Name, frame id, length, is_extended_frame and comment.
        name = self._load_message_name(can_frame)
        frame_id = self._load_message_frame_id(can_frame_triggering)
        length = self._load_message_length(can_frame)
        is_extended_frame = \
            self._load_message_is_extended_frame(can_frame_triggering)
        comments = self._load_comments(can_frame)

        rx_behavior = \
            self._get_child(can_frame_triggering, 'CAN-FRAME-RX-BEHAVIOR')
        tx_behavior = \
            self._get_child(can_frame_triggering, 'CAN-FRAME-TX-BEHAVIOR')
        if rx_behavior is not None and tx_behavior is not None and \
           rx_behavior.text != tx_behavior.text:
            LOGGER.warning(f'Frame "{name}" specifies different receive '
                           f'and send behavior. This is currently '
                           f'unsupported by cantools.')

        if rx_behavior is None and tx_behavior is None:
            is_fd = bool(self._get_int(can_frame_triggering, 'CAN-FD-FRAME-SUPPORT'))
        else:
            is_fd = (
                (rx_behavior is not None and rx_behavior.text == 'CAN-FD')
                or (tx_behavior is not None and tx_behavior.text == 'CAN-FD')
            )

        frame_port_receivers: list[str] = []
        for port in ports:
            ecu_name = self._port_to_ecu_name.get(port)
            if ecu_name is None:
                continue
            comm_dir = self._get_text(port, 'COMMUNICATION-DIRECTION')
            if comm_dir == 'OUT' and ecu_name not in senders:
                senders.append(ecu_name)
            elif comm_dir == 'IN' and ecu_name not in frame_port_receivers:
                frame_port_receivers.append(ecu_name)

        # Usually, a CAN message contains only a single PDU, but for
        # things like multiplexed and container messages, this is not
        # the case...
        pdu = self._get_pdu(can_frame)
        if pdu is None:
            return Message(bus_name=bus_name,
                           frame_id=frame_id,
                           is_extended_frame=is_extended_frame,
                           is_fd=is_fd,
                           name=name,
                           length=length,
                           senders=senders,
                           send_type=None,
                           cycle_time=None,
                           signals=[],
                           contained_messages=None,
                           unused_bit_pattern=0xff,
                           comment=None,
                           autosar_specifics=autosar_specifics,
                           strict=self._strict,
                           sort_signals=self._sort_signals)

        pdu_path = self._get_pdu_path(can_frame)
        if pdu_path is not None:
            autosar_specifics._pdu_paths.append(pdu_path)

        data = self._load_pdu(pdu, name, 1, receivers)
        cycle_time = data.cycle_time
        if cycle_time is None and not self.autosar_version_newer(4):
            for pdu_trig in pdu_triggerings:
                refs = pdu_trig.findall('ns:I-PDU-REF', self._xml_namespaces)
                if refs and pdu not in self._resolve_refs(refs):
                    continue
                cycle_time = self._load_cycle_time(pdu_trig, 'TIMING-REQUIREMENT')
                if cycle_time is not None:
                    break
        autosar_specifics._pdu_paths.extend(data.child_paths)
        autosar_specifics._is_nm = \
            (pdu.tag == f'{{{self.xml_namespace}}}NM-PDU')
        autosar_specifics._is_general_purpose = pdu.tag in {
            f'{{{self.xml_namespace}}}N-PDU',
            f'{{{self.xml_namespace}}}GENERAL-PURPOSE-PDU',
            f'{{{self.xml_namespace}}}GENERAL-PURPOSE-I-PDU',
            f'{{{self.xml_namespace}}}USER-DEFINED-I-PDU',
            f'{{{self.xml_namespace}}}USER-DEFINED-PDU',
            f'{{{self.xml_namespace}}}DCM-I-PDU',
        }
        is_secured = \
            (pdu.tag == f'{{{self.xml_namespace}}}SECURED-I-PDU')

        self._load_e2e_data_id_from_signal_group(pdu, autosar_specifics)
        if is_secured:
            self._load_secured_properties(name, pdu, data.signals, autosar_specifics)

        # the bit pattern used to fill in unused bits to avoid
        # undefined behaviour/information leaks
        unused_bit_pattern = self._get_int(
            pdu, 'UNUSED-BIT-PATTERN'
        )
        if unused_bit_pattern is None:
            unused_bit_pattern = 0xff

        if frame_port_receivers:
            all_signals = list(data.signals)
            if data.contained_messages:
                for contained in data.contained_messages:
                    all_signals.extend(contained.signals)
            for signal in all_signals:
                if not signal.receivers:
                    signal.receivers.extend(frame_port_receivers)

        return Message(bus_name=bus_name,
                       frame_id=frame_id,
                       is_extended_frame=is_extended_frame,
                       is_fd=is_fd,
                       name=name,
                       length=length,
                       senders=senders,
                       send_type=None,
                       cycle_time=cycle_time,
                       signals=data.signals,
                       contained_messages=data.contained_messages,
                       unused_bit_pattern=unused_bit_pattern,
                       comment=comments,
                       autosar_specifics=autosar_specifics,
                       strict=self._strict,
                       sort_signals=self._sort_signals)

    def _load_secured_properties(
        self,
        message_name: str,
        pdu: ElementTree.Element,
        signals: list[Signal],
        autosar_specifics: AutosarMessageSpecifics,
    ) -> None:
        payload_pdu = \
            self._require_child(pdu, [ '&PAYLOAD', '&I-PDU' ])

        payload_length = self._require_int(payload_pdu, 'LENGTH')

        if autosar_specifics.e2e is None:
            # use the data id from the signal group associated with
            # the payload PDU if the secured PDU does not define a
            # group with a data id...
            self._load_e2e_data_id_from_signal_group(payload_pdu,
                                                     autosar_specifics)

        # data specifying the SecOC "footer" of a secured
        # frame. prefer active AUTOSAR references over inline
        # SECURE-COMMUNICATION-PROPS fields (removed in AUTOSAR
        # R26-11).
        auth_algo = (
            self._get_text(pdu, ['&AUTHENTICATION-PROPS', 'AUTH-ALGORITHM'])
            or self._get_text(pdu, ['SECURE-COMMUNICATION-PROPS', 'AUTH-ALGORITHM'])
            or self._get_text(pdu, ['&AUTHENTICATION-PROPS', 'SHORT-NAME'])
        )

        fresh_algo = self._get_text(pdu, [
            '&FRESHNESS-PROPS',
            'SHORT-NAME' ])

        data_id = self._get_int(pdu, [
            'SECURE-COMMUNICATION-PROPS',
            'DATA-ID' ])

        auth_tx_len = self._get_int(pdu, [
            '&AUTHENTICATION-PROPS',
            'AUTH-INFO-TX-LENGTH' ])
        if auth_tx_len is None:
            auth_tx_len = self._get_int(pdu, [
                'SECURE-COMMUNICATION-PROPS',
                'AUTH-INFO-TX-LENGTH' ])

        fresh_len = self._get_int(pdu, [
            '&FRESHNESS-PROPS',
            'FRESHNESS-VALUE-LENGTH' ])
        if fresh_len is None:
            fresh_len = self._get_int(pdu, [
                'SECURE-COMMUNICATION-PROPS',
                'FRESHNESS-VALUE-LENGTH' ])

        fresh_tx_len = self._get_int(pdu, [
            '&FRESHNESS-PROPS',
            'FRESHNESS-VALUE-TX-LENGTH' ])
        if fresh_tx_len is None:
            fresh_tx_len = self._get_int(pdu, [
                'SECURE-COMMUNICATION-PROPS',
                'FRESHNESS-VALUE-TX-LENGTH' ])

        # add "pseudo signals" for the truncated freshness value and
        # the truncated authenticator
        if fresh_tx_len is not None and fresh_tx_len > 0:
            signals.append(Signal(name=f'{message_name}_Freshness',
                                  start=payload_length*8 + 7,
                                  length=fresh_tx_len,
                                  byte_order='big_endian',
                                  conversion=IdentityConversion(is_float=False),
                                  comment=\
                                  {'FOR-ALL':
                                   f'Truncated freshness value for '
                                   f"'{message_name}'"}))
        if auth_tx_len is not None and auth_tx_len > 0:
            # FRESHNESS-VALUE-TX-LENGTH is optional (absent = 0, AUTOSAR TPS SystemTemplate)
            fresh_bits = fresh_tx_len or 0
            n0 = payload_length*8 + (fresh_bits//8)*8 + (7-fresh_bits%8)
            signals.append(Signal(name=f'{message_name}_Authenticator',
                                  start=n0,
                                  length=auth_tx_len,
                                  byte_order='big_endian',
                                  conversion=IdentityConversion(is_float=False),
                                  comment=\
                                  { 'FOR-ALL':
                                    f'Truncated authenticator value for '
                                    f"'{message_name}'"}))

        # note that the length of the authenificator is implicit:
        # e.g., for an MD5 based message authencation code, it would
        # be 128 bits long which algorithm is used is highly
        # manufacturer specific and determined via the authenticator
        # name.
        autosar_specifics._secoc = \
            AutosarSecOCProperties(
                auth_algorithm_name=auth_algo,
                freshness_algorithm_name=fresh_algo,
                payload_length=payload_length,
                data_id=data_id,
                freshness_bit_length=fresh_len,
                freshness_tx_bit_length=fresh_tx_len,
                auth_tx_bit_length=auth_tx_len)


    def _load_pdu(
        self,
        pdu: ElementTree.Element,
        frame_name: str,
        next_selector_idx: int,
        receivers: _SignalReceivers,
    ) -> _PduInfo:
        is_secured = pdu.tag == f'{{{self.xml_namespace}}}SECURED-I-PDU'
        is_container = pdu.tag == f'{{{self.xml_namespace}}}CONTAINER-I-PDU'
        is_multiplexed = pdu.tag == f'{{{self.xml_namespace}}}MULTIPLEXED-I-PDU'

        if is_container:
            max_length = self._require_int(pdu, 'LENGTH')

            header_type = self._require_child(pdu, 'HEADER-TYPE')

            if header_type.text != 'SHORT-HEADER':
                LOGGER.warning(f'Only short headers are currently supported '
                               f'for container frames. Frame "{frame_name}" '
                               f'Uses "{header_type.text}"!')
                return _PduInfo(
                    next_selector_idx=next_selector_idx,
                    length=max_length,
                    signals=[],
                    cycle_time=None,
                    child_paths=[],
                )

            contained_pdus = \
                self._get_arxml_children(pdu,
                                         [
                                             'CONTAINED-PDU-TRIGGERING-REFS',
                                             '*&CONTAINED-PDU-TRIGGERING',
                                             '&I-PDU'
                                         ])
            child_pdu_paths: list[str] = []
            contained_messages: list[Message] = []
            for contained_pdu in contained_pdus:
                name = self._require_text(
                    contained_pdu, 'SHORT-NAME'
                )

                length = self._require_int(
                    contained_pdu, 'LENGTH'
                )

                header_id = self._require_int(
                    contained_pdu,
                    [
                        'CONTAINED-I-PDU-PROPS',
                        'HEADER-ID-SHORT-HEADER'
                    ]
                )

                comments = self._load_comments(contained_pdu)

                # the bit pattern used to fill in unused bits to avoid
                # undefined behaviour/information leaks
                unused_bit_pattern = self._get_int(
                    contained_pdu, 'UNUSED-BIT-PATTERN'
                )
                if unused_bit_pattern is None:
                    unused_bit_pattern = 0xff

                child = self._load_pdu(contained_pdu, frame_name, next_selector_idx, receivers)
                next_selector_idx = child.next_selector_idx
                assert child.contained_messages is None, \
                    "Nested containers are not supported!"

                child.child_paths.append(self._node_to_arxml_path[contained_pdu])
                child_pdu_paths.extend(child.child_paths)

                # create the autosar specifics of the contained_message
                contained_autosar_specifics = AutosarMessageSpecifics()
                contained_autosar_specifics._pdu_paths = child.child_paths
                is_secured = \
                    (contained_pdu.tag ==
                     f'{{{self.xml_namespace}}}SECURED-I-PDU')

                # load the data ID of the PDU via its associated
                # signal group (if it is specified this way)
                self._load_e2e_data_id_from_signal_group(
                    contained_pdu,
                    contained_autosar_specifics)
                if is_secured:
                    self._load_secured_properties(name,
                                                  contained_pdu,
                                                  child.signals,
                                                  contained_autosar_specifics)

                contained_message = \
                    Message(header_id=header_id,
                            # work-around the hard-coded assumption
                            # that a message must always exhibit a
                            # frame ID
                            frame_id=1,
                            name=name,
                            length=length,
                            cycle_time=child.cycle_time,
                            signals=child.signals,
                            unused_bit_pattern=unused_bit_pattern,
                            comment=comments,
                            autosar_specifics=contained_autosar_specifics,
                            sort_signals=self._sort_signals)

                contained_messages.append(contained_message)

            return _PduInfo(
                next_selector_idx=next_selector_idx,
                length=max_length,
                signals=[],
                cycle_time=None,
                child_paths=child_pdu_paths,
                contained_messages=contained_messages,
            )

        elif is_secured:
            # secured PDUs reference a payload PDU and some
            # authentication and freshness properties. Currently, we
            # ignore everything except for the payload.
            payload_pdu = self._require_child(pdu, ['&PAYLOAD', '&I-PDU'])
            payload = self._load_pdu(payload_pdu, frame_name, next_selector_idx, receivers)
            payload.child_paths.append(self._node_to_arxml_path[payload_pdu])
            return payload

        # load all data associated with this PDU.
        child_pdu_paths = []

        byte_length = self._get_int(pdu, 'LENGTH')
        cycle_time = self._load_cycle_time(pdu)

        # ordinary non-multiplexed message
        signals = self._load_pdu_signals(pdu, receivers)

        if is_multiplexed:
            # multiplexed signals
            mux = self._load_multiplexed_pdu(pdu, frame_name, next_selector_idx, receivers)
            mux.length = byte_length
            mux.signals = signals + mux.signals
            return mux

        return _PduInfo(
            next_selector_idx=next_selector_idx,
            length=byte_length,
            signals=signals,
            cycle_time=cycle_time,
            child_paths=child_pdu_paths,
        )

    def _load_cycle_time(
        self,
        pdu: ElementTree.Element,
        ar3_timing_tag: str = 'I-PDU-TIMING-SPECIFICATION',
    ) -> int | None:
        is_ar4 = self.autosar_version_newer(4)
        if is_ar4:
            timings = self._get_arxml_children(
                pdu, ['I-PDU-TIMING-SPECIFICATIONS', '*I-PDU-TIMING']
            )
            period = 'TIME-PERIOD'
        else:
            timings = self._get_arxml_children(pdu, ar3_timing_tag)
            period = 'REPEATING-TIME'

        # AUTOSAR 3 can specify cyclic timing directly, without a mode declaration.
        if is_ar4 or self._get_child(timings, 'CYCLIC-TIMING') is None:
            declarations = self._get_arxml_children(timings, 'TRANSMISSION-MODE-DECLARATION')
            # An event-only TRUE mode must not inherit the FALSE mode's period.
            timings = self._get_arxml_children(declarations, 'TRANSMISSION-MODE-TRUE-TIMING')
            if not timings:
                timings = self._get_arxml_children(declarations, 'TRANSMISSION-MODE-FALSE-TIMING')

        time_period = self._get_child(timings, ['CYCLIC-TIMING', period, 'VALUE'])
        if time_period is None:
            return None
        return int(parse_number_string(time_period.text, True) * 1000)

    def _load_multiplexed_pdu(
        self,
        pdu: ElementTree.Element,
        frame_name: str,
        next_selector_idx: int,
        receivers: _SignalReceivers,
    ) -> _PduInfo:
        child_pdu_paths: list[str] = []

        selector_pos = self._require_int(
            pdu, 'SELECTOR-FIELD-START-POSITION'
        )

        selector_len = self._require_int(
            pdu, 'SELECTOR-FIELD-LENGTH'
        )

        selector_byte_order_elem = \
            self._get_child(pdu, 'SELECTOR-FIELD-BYTE-ORDER')
        selector_byte_order: ByteOrder
        if selector_byte_order_elem is not None:
            if selector_byte_order_elem.text == 'MOST-SIGNIFICANT-BYTE-FIRST':
                selector_byte_order = 'big_endian'
            else:
                assert selector_byte_order_elem.text == 'MOST-SIGNIFICANT-BYTE-LAST'
                selector_byte_order = 'little_endian'
        else:
            selector_byte_order = 'little_endian'

        selector_signal = Signal(
            name=f'{frame_name}_selector{next_selector_idx}',
            start=selector_pos,
            length=selector_len,
            byte_order=selector_byte_order,
            conversion=IdentityConversion(is_float=False),
            is_multiplexer=True,
        )
        next_selector_idx += 1

        signals = [ selector_signal ]

        if self.autosar_version_newer(4):
            dynpart_spec = [
                'DYNAMIC-PARTS',
                '*DYNAMIC-PART',
                'DYNAMIC-PART-ALTERNATIVES',
                '*DYNAMIC-PART-ALTERNATIVE',
            ]
        else:
            dynpart_spec = [
                'DYNAMIC-PART',
                'DYNAMIC-PART-ALTERNATIVES',
                '*DYNAMIC-PART-ALTERNATIVE',
            ]

        selector_signal_choices: Choices = OrderedDict()

        # the cycle time of the message
        cycle_time: int | None = None

        for dynalt in self._get_arxml_children(pdu, dynpart_spec):
            dynalt_selector_value = self._require_int(
                dynalt, 'SELECTOR-FIELD-CODE'
            )
            dynalt_pdu = self._require_child(dynalt, '&I-PDU')
            dynalt_pdu_ref_elem = self._require_child(dynalt, 'I-PDU-REF')
            dynalt_pdu_ref = \
                self._get_absolute_arxml_path(dynalt,
                                              _element_text(dynalt_pdu_ref_elem),
                                              dynalt_pdu_ref_elem.attrib.get('BASE'))
            child_pdu_paths.append(dynalt_pdu_ref)

            alternative = self._load_pdu(dynalt_pdu, frame_name, next_selector_idx, receivers)
            next_selector_idx = alternative.next_selector_idx
            dynalt_signals = alternative.signals
            dynalt_cycle_time = alternative.cycle_time
            child_pdu_paths.extend(alternative.child_paths)

            # cantools does not a concept for the cycle time of
            # individual PDUs, but only one for whole messages. We
            # thus use the minimum cycle time of any dynamic part
            # alternative as the cycle time of the multiplexed message
            if dynalt_cycle_time is not None:
                if cycle_time is not None:
                    cycle_time = min(cycle_time, dynalt_cycle_time)
                else:
                    cycle_time = dynalt_cycle_time

            is_initial_elem = \
                self._get_child(dynalt, 'INITIAL-DYNAMIC-PART')
            is_initial = \
                bool(is_initial_elem is not None and is_initial_elem.text == 'true')
            if is_initial:
                assert selector_signal.raw_initial is None
                selector_signal.raw_initial = dynalt_selector_value

            # remove the selector signal from the dynamic part (because it
            # logically is in the static part, despite the fact that AUTOSAR
            # includes it in every dynamic part)
            dynalt_selector_signals = \
                [ x for x in dynalt_signals if x.start == selector_pos ]
            assert len(dynalt_selector_signals) == 1
            dselsig = dynalt_selector_signals[0]
            assert dselsig.start == selector_pos
            assert dselsig.length == selector_len

            if dynalt_selector_signals[0].choices is not None:
                selector_signal_choices.update(dynalt_selector_signals[0].choices)

            if dynalt_selector_signals[0].raw_invalid is not None:
                # TODO: this may lead to undefined behaviour if
                # multiple PDU define the choices of their selector
                # signals differently (who does this?)
                selector_signal.raw_invalid = dynalt_selector_signals[0].raw_invalid

            dynalt_signals.remove(dynalt_selector_signals[0])

            # copy the non-selector signals into the list of signals
            # for the PDU. TODO: It would be nicer if the hierarchic
            # structure of the message could be preserved, but this
            # would require a major change in the database format.
            for sig in dynalt_signals:
                # if a given signal is not already under the wings of
                # a sub-multiplexer signal, we claim it for ourselves
                if sig.multiplexer_signal is None:
                    sig.multiplexer_signal = selector_signal.name
                    sig.multiplexer_ids = [ dynalt_selector_value ]

            signals.extend(dynalt_signals)

            # TODO: the cycle time of the multiplexers can be
            # specified independently of that of the message. how should
            # this be handled?

        if selector_signal_choices:
            selector_signal.conversion = BaseConversion.factory(
                scale=1,
                offset=0,
                choices=selector_signal_choices,
                is_float=False,
            )

        if selector_signal.raw_initial is not None:
            selector_signal.initial = selector_signal.raw_to_scaled(selector_signal.raw_initial)

        if selector_signal.raw_invalid is not None:
            selector_signal.invalid = selector_signal.raw_to_scaled(selector_signal.raw_invalid)

        # the static part of the multiplexed PDU
        if self.autosar_version_newer(4):
            static_pdu_refs_spec = [
                'STATIC-PARTS',
                '*STATIC-PART',
                'I-PDU-REF',
            ]
        else:
            static_pdu_refs_spec = [
                'STATIC-PART',
                'I-PDU-REF',
            ]

        for static_pdu_ref in self._get_arxml_children(pdu,
                                                       static_pdu_refs_spec):
            static_pdu_path = \
                self._get_absolute_arxml_path(pdu,
                                              _element_text(static_pdu_ref),
                                              static_pdu_ref.attrib.get('BASE'))
            child_pdu_paths.append(static_pdu_path)

            static_pdu = self._follow_arxml_reference(
                base_elem=pdu,
                arxml_path=static_pdu_path,
                dest_tag_name=static_pdu_ref.attrib.get('DEST'))
            if static_pdu is None:
                raise ParseError(f"Dangling static PDU reference '{static_pdu_path}'.")

            static = self._load_pdu(static_pdu, frame_name, next_selector_idx, receivers)
            next_selector_idx = static.next_selector_idx
            child_pdu_paths.extend(static.child_paths)
            signals.extend(static.signals)

        return _PduInfo(
            next_selector_idx=next_selector_idx,
            length=None,
            signals=signals,
            cycle_time=cycle_time,
            child_paths=child_pdu_paths,
        )

    def _load_pdu_signals(
        self, pdu: ElementTree.Element, receivers: _SignalReceivers
    ) -> list[Signal]:
        signals: list[Signal] = []

        if self.autosar_version_newer(4):
            # in AR4, "normal" PDUs use I-SIGNAL-TO-PDU-MAPPINGS whilst network
            # management PDUs use I-SIGNAL-TO-I-PDU-MAPPINGS
            i_signal_to_i_pdu_mappings = \
                self._get_arxml_children(pdu,
                                         [
                                             'I-SIGNAL-TO-PDU-MAPPINGS',
                                             '*I-SIGNAL-TO-I-PDU-MAPPING'
                                         ])
            i_signal_to_i_pdu_mappings.extend(
                self._get_arxml_children(pdu,
                                         [
                                             'I-SIGNAL-TO-I-PDU-MAPPINGS',
                                             '*I-SIGNAL-TO-I-PDU-MAPPING'
                                         ]))
        else:
            # in AR3, "normal" PDUs use SIGNAL-TO-PDU-MAPPINGS whilst network
            # management PDUs use I-SIGNAL-TO-I-PDU-MAPPINGS
            i_signal_to_i_pdu_mappings = \
                self._get_arxml_children(pdu,
                                         [
                                             'SIGNAL-TO-PDU-MAPPINGS',
                                             '*I-SIGNAL-TO-I-PDU-MAPPING'
                                         ])

            i_signal_to_i_pdu_mappings.extend(
                self._get_arxml_children(pdu,
                                         [
                                             'I-SIGNAL-TO-I-PDU-MAPPINGS',
                                             '*I-SIGNAL-TO-I-PDU-MAPPING'
                                         ]))

        for i_signal_to_i_pdu_mapping in i_signal_to_i_pdu_mappings:
            signal = self._load_signal(i_signal_to_i_pdu_mapping, receivers)

            if signal is not None:
                signals.append(signal)

        return signals

    def _load_message_name(self, can_frame_triggering: ElementTree.Element) -> str:
        return self._require_text(can_frame_triggering, 'SHORT-NAME')

    def _load_message_frame_id(self, can_frame_triggering: ElementTree.Element) -> int:
        return self._require_int(can_frame_triggering, 'IDENTIFIER')

    def _load_message_length(self, can_frame: ElementTree.Element) -> int:
        return self._require_int(can_frame, 'FRAME-LENGTH')

    def _load_message_is_extended_frame(
        self, can_frame_triggering: ElementTree.Element
    ) -> bool:
        can_addressing_mode = \
            self._get_child(can_frame_triggering, 'CAN-ADDRESSING-MODE')

        return False if can_addressing_mode is None \
                     else can_addressing_mode.text == 'EXTENDED'

    def _load_comments(self, node: ElementTree.Element) -> Comments | None:
        result: Comments = {}

        for l_2 in self._get_arxml_children(node, ['DESC', '*L-2']):
            if l_2.text is None:
                continue

            lang = l_2.attrib.get('L')

            # remove leading and trailing white space from each line
            # of multi-line comments
            tmp = [ x.strip() for x in l_2.text.split('\n') ]
            result[lang] = '\n'.join(tmp)

        if len(result) == 0:
            return None

        return result

    def _load_e2e_data_id_from_signal_group(
        self,
        pdu: ElementTree.Element,
        autosar_specifics: AutosarMessageSpecifics,
    ) -> None:

        # the signal group associated with this message
        signal_groups = \
            self._get_arxml_children(pdu,
                                     [
                                         'I-SIGNAL-TO-PDU-MAPPINGS',
                                         '*I-SIGNAL-TO-I-PDU-MAPPING',
                                         '&I-SIGNAL-GROUP',
                                     ])

        if len(signal_groups) == 0:
            return
        elif len(signal_groups) > 1:
            #raise ValueError(f'Multiple signal groups specified for '
            #                 f'pdu "{pdu_name}"')
            pass
        signal_group = signal_groups[-1]

        trans_props = self._get_child(signal_group, [
                'TRANSFORMATION-I-SIGNAL-PROPSS',
                '*END-TO-END-TRANSFORMATION-I-SIGNAL-PROPS',
                'END-TO-END-TRANSFORMATION-I-SIGNAL-PROPS-VARIANTS',
                'END-TO-END-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL',
            ])

        if trans_props is None:
            return

        profile_name_elem = self._get_child(trans_props, [
            '&TRANSFORMER',
            'TRANSFORMATION-DESCRIPTIONS',
            '*END-TO-END-TRANSFORMATION-DESCRIPTION',
            'PROFILE-NAME',])

        category = None
        if profile_name_elem is not None:
            category = profile_name_elem.text

        did_elems = self._get_arxml_children(trans_props, [
                'DATA-IDS',
                '*DATA-ID'])
        data_ids: list[int] = []
        for did_elem in did_elems:
            data_ids.append(parse_number_string(did_elem.text))

        e2e_props = AutosarEnd2EndProperties()
        e2e_props.category = category
        e2e_props.data_ids = data_ids
        e2e_props.payload_length = self._require_int(pdu, 'LENGTH')
        autosar_specifics.e2e = e2e_props

    def _load_signal(
        self, i_signal_to_i_pdu_mapping: ElementTree.Element, receivers: _SignalReceivers
    ) -> Signal | None:
        """Load given signal and return a signal object.

        """
        i_signal = self._get_i_signal(i_signal_to_i_pdu_mapping)

        if i_signal is None:
            # No I-SIGNAL found, i.e. this i-signal-to-i-pdu-mapping is
            # probably a i-signal group. According to the XSD, I-SIGNAL and
            # I-SIGNAL-GROUP-REF are mutually exclusive...
            return None

        # Get the system signal XML node. This may also be a system signal
        # group, in which case we have to ignore it if the XSD is to be believed.
        # ARXML is great!
        system_signal = self._get_child(i_signal, '&SYSTEM-SIGNAL')

        if system_signal is not None \
           and system_signal.tag != f'{{{self.xml_namespace}}}SYSTEM-SIGNAL':
            return None

        # Default values.
        raw_initial: int | float | None = None

        # Name, start position, length and byte order.
        name = self._load_signal_name(i_signal)

        start_position = \
            self._load_signal_start_position(i_signal_to_i_pdu_mapping)
        length = self._load_signal_length(i_signal, system_signal)
        if length is None:
            raise ParseError(f"Signal '{name}' does not specify a length.")
        byte_order = self._load_signal_byte_order(i_signal_to_i_pdu_mapping)

        # Type.
        is_signed, is_float = self._load_signal_type(i_signal, system_signal)

        metadata = self._load_system_signal(i_signal, system_signal)

        # loading initial values is way too complicated, so it is the
        # job of a separate method
        initial_string = self._load_arxml_init_value_string(i_signal, system_signal)
        if initial_string is not None:
            try:
                raw_initial = parse_number_string(initial_string, allow_float=is_float)
            except ParseError:
                LOGGER.warning(f'The initial value ("{initial_string}") of signal '
                               f'{name} does not represent a number')

        raw_invalid = self._load_arxml_invalid_int_value(i_signal, system_signal)

        conversion = BaseConversion.factory(
            scale=metadata.factor,
            offset=metadata.offset,
            choices=metadata.choices,
            is_float=is_float,
        )

        signal = Signal(
            name=name,
            start=start_position,
            length=length,
            receivers=receivers.get(i_signal, []).copy(),
            byte_order=byte_order,
            is_signed=is_signed,
            conversion=conversion,
            raw_initial=raw_initial,
            raw_invalid=raw_invalid,
            minimum=metadata.minimum,
            maximum=metadata.maximum,
            unit=metadata.unit,
            comment=metadata.comments,
        )
        return signal

    def _load_signal_name(self, i_signal: ElementTree.Element) -> str:
        return self._require_text(i_signal, 'SHORT-NAME')

    def _load_signal_start_position(
        self, i_signal_to_i_pdu_mapping: ElementTree.Element
    ) -> int:
        start_position = \
            self._require_int(i_signal_to_i_pdu_mapping, 'START-POSITION')

        if self._get_text(i_signal_to_i_pdu_mapping,
                          'PACKING-BYTE-ORDER') == 'OPAQUE':
            return convert_opaque_start_position(start_position)

        return start_position

    def _load_signal_length(
        self,
        i_signal: ElementTree.Element,
        system_signal: ElementTree.Element | None,
    ) -> int | None:
        i_signal_length = self._get_child(i_signal, 'LENGTH')

        if i_signal_length is not None:
            return parse_number_string(i_signal_length.text)

        if not self.autosar_version_newer(4) and system_signal is not None:
            # AUTOSAR3 supports specifying the signal length via the
            # system signal. (AR4 does not.)
            system_signal_length = \
                self._get_child(system_signal, 'LENGTH')

            if system_signal_length is not None:
                # get the length from the system signal.
                return parse_number_string(system_signal_length.text)

        return None # error?!

    def _load_arxml_init_value_string(
        self,
        i_signal: ElementTree.Element | None,
        system_signal: ElementTree.Element | None,
    ) -> str | None:
        """"Load the initial value of a signal

        Supported mechanisms are references to constants and direct
        specification of the value. Note that this method returns a
        string which must be converted into the signal's data type by
        the calling code.
        """

        # AUTOSAR3 specifies the signal's initial value via
        # the system signal via the i-signal...
        if self.autosar_version_newer(4):
            if i_signal is None:
                return None

            return self._load_arxml_init_value_string_helper(i_signal)
        else:
            if system_signal is None:
                return None

            return self._load_arxml_init_value_string_helper(system_signal)

    def _load_arxml_invalid_int_value(
        self,
        i_signal: ElementTree.Element,
        system_signal: ElementTree.Element | None,
    ) -> int | None:
        """Load a signal's internal value which indicates that it is not valid

        i.e., this returns the value which is transferred over the bus
        before scaling and resolving the named choices. We currently
        only support boolean and integer literals, any other value
        specification will be ignored.
        """

        if self.autosar_version_newer(4):
            invalid_val = \
                self._get_child(i_signal,
                                [
                                    'NETWORK-REPRESENTATION-PROPS',
                                    'SW-DATA-DEF-PROPS-VARIANTS',
                                    '*SW-DATA-DEF-PROPS-CONDITIONAL',
                                    'INVALID-VALUE',
                                    'NUMERICAL-VALUE-SPECIFICATION',
                                    'VALUE',
                                ])

            if invalid_val is None:
                return None

            return parse_number_string(invalid_val.text)

        else:
            if system_signal is None:
                return None

            invalid_val = self._get_signal_property(i_signal, system_signal, ['INVALID-VALUE'])

            if invalid_val is None:
                return None

            literal = self._get_child(invalid_val,
                                      [
                                          'INTEGER-LITERAL',
                                          'VALUE',
                                      ])
            if literal is not None:
                return parse_number_string(literal.text)

            literal = self._get_child(invalid_val,
                                      [
                                          'BOOLEAN-LITERAL',
                                          'VALUE',
                                      ])
            if literal is not None and literal.text is not None:
                return literal.text.lower().strip() == 'true'

            return None

    def _load_arxml_init_value_string_helper(
        self, signal_elem: ElementTree.Element
    ) -> str | None:
        """"Helper function for loading thge initial value of a signal

        This function avoids code duplication between loading the
        initial signal value from the ISignal and the
        SystemSignal. (The latter is only supported by AUTOSAR 3.)
        """
        if self.autosar_version_newer(4):
            value_elem = \
                self._get_child(signal_elem,
                                [
                                   'INIT-VALUE',
                                   'NUMERICAL-VALUE-SPECIFICATION',
                                   'VALUE'
                                ])

            if value_elem is not None:
                # initial value is specified directly.
                return value_elem.text

            value_elem = \
                self._get_child(signal_elem,
                                [
                                   'INIT-VALUE',
                                   'CONSTANT-REFERENCE',
                                   '&CONSTANT',
                                   'VALUE-SPEC',
                                   'NUMERICAL-VALUE-SPECIFICATION',
                                   'VALUE'
                                ])

            if value_elem is not None:
                # initial value is specified via a reference to a constant.
                return value_elem.text

            # no initial value specified or specified in a way which we
            # don't recognize
            return None

        else:
            # AUTOSAR3: AR3 seems to specify initial values by means
            # of INIT-VALUE-REF elements. Unfortunately, these are not
            # standard references so we have to go down a separate
            # code path...
            ref_elem = signal_elem.find(f'./ns:INIT-VALUE-REF',
                                        self._xml_namespaces)

            if ref_elem is None:
                # no initial value found here
                return None

            literal_spec = \
                self._follow_arxml_reference(
                    base_elem=signal_elem,
                    arxml_path=ref_elem.text,
                    dest_tag_name=ref_elem.attrib.get('DEST'),
                    refbase_name=ref_elem.attrib.get('BASE'))
            if literal_spec is None:
                # dangling reference...
                return None

            if literal_spec.tag == f'{{{self.xml_namespace}}}CONSTANT-REFERENCE':
                const_spec = self._get_child(literal_spec, '&CONSTANT')
                if const_spec is None:
                    return None
                value_wrapper = self._get_child(const_spec, 'VALUE')
                if value_wrapper is None:
                    return None
                for literal_tag in ('INTEGER-LITERAL', 'REAL-LITERAL', 'BOOLEAN-LITERAL'):
                    literal_value = self._get_child(value_wrapper, [literal_tag, 'VALUE'])
                    if literal_value is not None:
                        return literal_value.text
                return None

            literal_value = \
                literal_spec.find(f'./ns:VALUE', self._xml_namespaces)
            return None if literal_value is None else literal_value.text

    def _load_signal_byte_order(
        self, i_signal_to_i_pdu_mapping: ElementTree.Element
    ) -> ByteOrder:
        packing_byte_order = \
            self._get_child(i_signal_to_i_pdu_mapping, 'PACKING-BYTE-ORDER')

        if packing_byte_order is not None \
           and packing_byte_order.text in ('MOST-SIGNIFICANT-BYTE-FIRST', 'OPAQUE'):
            return 'big_endian'
        else:
            return 'little_endian'

    def _load_signal_unit(
        self,
        i_signal: ElementTree.Element,
        system_signal: ElementTree.Element | None,
        compu_method: ElementTree.Element | None,
    ) -> str | None:
        res = self._get_signal_property(i_signal, system_signal, ['&UNIT', 'DISPLAY-NAME'])

        if res is None and compu_method is not None:
            # try to go via the compu_method
            res = self._get_child(compu_method,
                                  [
                                      '&UNIT',
                                      'DISPLAY-NAME'
                                  ])

        ignorelist = ( 'NoUnit', )

        if res is None or res.text in ignorelist:
            return None
        return res.text

    def _load_choice(
        self,
        scale: ElementTree.Element,
        vt: ElementTree.Element,
        *,
        mixed: bool,
    ) -> NamedSignalValue | None:
        lower, upper = self._load_scale_limits(scale)
        if mixed:
            # A single limit denotes a point in a mixed scale.
            if lower is None:
                lower = upper
            elif upper is None:
                upper = lower

        if lower is None or lower != upper:
            message = f'Invalid value specified for enumeration "{vt.text}": [{lower}, {upper}]'
            if not mixed:
                raise ParseError(message)
            LOGGER.warning(message)
            return None
        if not isinstance(lower, int):
            LOGGER.warning('Ignoring non-integer enumeration value %s ("%s")', lower, vt.text)
            return None
        if not vt.text or not vt.text.strip():
            LOGGER.warning('Ignoring enumeration value %s with empty label', lower)
            return None
        return NamedSignalValue(lower, vt.text, self._load_comments(scale))

    def _load_linear_scale(
        self, compu_scale: ElementTree.Element
    ) -> tuple[float | None, float | None, float, float]:
        # load the scaling factor an offset
        compu_rational_coeffs = \
            self._get_child(compu_scale, 'COMPU-RATIONAL-COEFFS')

        if compu_rational_coeffs is None:
            factor = 1.0
            offset = 0.0
        else:
            numerators = self._load_coefficients(compu_rational_coeffs,
                                                 'COMPU-NUMERATOR')

            if len(numerators) != 2:
                raise ParseError(
                    f'Expected 2 numerator values for linear scaling, but '
                    f'got {len(numerators)}.')

            denominators = self._load_coefficients(compu_rational_coeffs,
                                                   'COMPU-DENOMINATOR')

            if len(denominators) != 1:
                raise ParseError(
                    f'Expected 1 denominator value for linear scaling, but '
                    f'got {len(denominators)}.')

            denominator = denominators[0]

            if denominator == 0:
                raise ParseError(
                    'The denominator of a linear scaling must not be zero.')

            factor = numerators[1] / denominator
            offset = numerators[0] / denominator

        # load the domain interval of the scale
        lower_limit, upper_limit = self._load_scale_limits(compu_scale)

        # sanity checks
        if lower_limit is not None and \
             upper_limit is not None and \
             lower_limit > upper_limit:
            LOGGER.warning(f'An valid interval should be provided for '
                           f'the domain of scaled signals.')
            lower_limit = None
            upper_limit = None

        if factor <= 0.0:
            LOGGER.warning(f'Signal scaling is currently only '
                           f'supported for positive scaling '
                           f'factors. Expect spurious '
                           f'results!')

        minimum, maximum = self._scale_limits(lower_limit, upper_limit, factor, offset)
        return minimum, maximum, factor, offset

    @staticmethod
    def _scale_limits(
        lower: float | None, upper: float | None, factor: float, offset: float
    ) -> tuple[float | None, float | None]:
        if factor < 0:
            lower, upper = upper, lower
        return (None if lower is None else lower * factor + offset,
                None if upper is None else upper * factor + offset)

    def _load_coefficients(
        self, compu_rational_coeffs: ElementTree.Element, location: str
    ) -> list[int | float]:
        # some tools write an empty element for a coefficient without a value
        return [
            parse_number_string(v.text, True)
            for v in self._get_arxml_children(compu_rational_coeffs, [location, '*V'])
            if v.text and v.text.strip()
        ]

    def _load_scale_limits(
        self, compu_scale: ElementTree.Element
    ) -> tuple[int | float | None, int | float | None]:
        # an empty element does not specify a limit
        lower_limit, upper_limit = (
            self._parse_scale_limit(text) if text and text.strip() else None
            for text in (self._get_text(compu_scale, 'LOWER-LIMIT'),
                         self._get_text(compu_scale, 'UPPER-LIMIT'))
        )

        return lower_limit, upper_limit

    @staticmethod
    def _parse_scale_limit(text: str | None) -> int | float:
        # keep "0.0" an integer: text table limits are raw enum values
        limit = parse_number_string(text, allow_float=True)

        if isinstance(limit, float) and limit.is_integer():
            return int(limit)

        return limit

    def _load_system_signal(
        self,
        i_signal: ElementTree.Element,
        system_signal: ElementTree.Element | None,
    ) -> _SystemSignalInfo:
        compu_method = self._get_signal_property(i_signal, system_signal, ['&COMPU-METHOD'])

        info = _SystemSignalInfo(
            unit=self._load_signal_unit(i_signal, system_signal, compu_method),
            comments=(None if system_signal is None
                      else self._load_comments(system_signal)),
        )
        if compu_method is not None:
            self._load_compu_method(compu_method, info)

        if not self.autosar_version_newer(4) and (info.minimum is None or info.maximum is None):
            constr = self._get_signal_property(i_signal, system_signal, ['&DATA-CONSTR'])
            if constr is not None:
                self._load_ar3_data_constr(constr, info)
        return info

    def _load_compu_method(self, compu_method: ElementTree.Element, info: _SystemSignalInfo) -> None:
        # Some tools omit the category. The mixed one covers both kinds of scales.
        category = self._get_text(compu_method, 'CATEGORY') or 'SCALE_LINEAR_AND_TEXTTABLE'
        if category not in ('LINEAR', 'TEXTTABLE', 'SCALE_LINEAR_AND_TEXTTABLE'):
            LOGGER.debug('Compu method category %s is not yet implemented.', category)
            return

        mixed = category == 'SCALE_LINEAR_AND_TEXTTABLE'
        if category != 'LINEAR':
            info.choices = OrderedDict()
        linear_scale = None
        for scale in self._get_arxml_children(
            compu_method, ['COMPU-INTERNAL-TO-PHYS', 'COMPU-SCALES', '*COMPU-SCALE']
        ):
            if info.choices is not None:
                vt = (self._get_child(scale, ['COMPU-CONST', 'VT']) if mixed
                      else self._require_child(scale, ['COMPU-CONST', 'VT']))
                if vt is not None:
                    choice = self._load_choice(scale, vt, mixed=mixed)
                    if choice is not None:
                        info.choices[choice.value] = choice
                    continue

            if linear_scale is not None:
                raise ParseError(f'Multiple linear scales are not supported for {category}.')
            linear_scale = scale

        if linear_scale is not None:
            info.minimum, info.maximum, info.factor, info.offset = self._load_linear_scale(linear_scale)
        if mixed and not info.choices:
            info.choices = None

    def _load_ar3_data_constr(
        self, constr: ElementTree.Element, info: _SystemSignalInfo
    ) -> None:
        rules = self._get_arxml_children(constr, ['DATA-CONSTR-RULES', '*DATA-CONSTR-RULE'])
        # Fill each missing bound independently, preferring physical limits.
        for tag in ('PHYS-CONSTRS', 'INTERNAL-CONSTRS'):
            for limits in self._get_arxml_children(rules, tag):
                if info.minimum is not None and info.maximum is not None:
                    continue
                lower, upper = self._load_scale_limits(limits)
                if tag == 'INTERNAL-CONSTRS':
                    lower, upper = self._scale_limits(lower, upper, info.factor, info.offset)
                if info.minimum is None:
                    info.minimum = lower
                if info.maximum is None:
                    info.maximum = upper

    def _load_signal_type(
        self,
        i_signal: ElementTree.Element,
        system_signal: ElementTree.Element | None,
    ) -> tuple[bool, bool]:
        is_ar4 = self.autosar_version_newer(4)
        # In AUTOSAR 4 only the network representation determines the wire type.
        base_type = self._get_signal_property(i_signal, None if is_ar4 else system_signal, ['&BASE-TYPE'])
        if not is_ar4:
            visited = set()
            while base_type is not None:
                if base_type in visited:
                    raise ParseError('Circular BASE-TYPE-REF in signal data type.')
                visited.add(base_type)
                target = self._get_child(base_type, '&BASE-TYPE')
                if target is None:
                    break
                base_type = target

        if base_type is not None:
            encoding = self._get_child(base_type, 'BASE-TYPE-ENCODING')
            if encoding is not None:
                encoding_text = (encoding.text or '').strip()
                # As in AUTOSAR 4, approximate 1C and SM as two's complement.
                return encoding_text in ('2C', '1C', 'SM'), encoding_text == 'IEEE754'
            if is_ar4:
                name = self._get_text(base_type, 'SHORT-NAME')
                raise ParseError(f'BASE-TYPE-ENCODING in base type "{name}" does not exist.')

        if not is_ar4 and system_signal is not None:
            data_type = self._get_child(system_signal, '&DATA-TYPE')
            if data_type is not None:
                if data_type.tag == f'{{{self.xml_namespace}}}REAL-TYPE':
                    return False, True
                if data_type.tag == f'{{{self.xml_namespace}}}INTEGER-TYPE':
                    lower = self._get_text(data_type, 'LOWER-LIMIT')
                    if lower and lower.strip():
                        return parse_number_string(lower, allow_float=True) < 0, False

        return False, False

    def _get_absolute_arxml_path(
        self,
        base_elem: ElementTree.Element,
        arxml_path: str | None,
        refbase_name: str | None = None,
    ) -> str:
        """Return the absolute ARXML path of a reference

        Relative ARXML paths are converted into absolute ones.
        """

        if not arxml_path or not arxml_path.strip():
            raise ParseError(f"Encountered empty reference in '{base_elem.tag}'.")

        if arxml_path.startswith('/'):
            # path is already absolute
            return arxml_path

        base_path = self._node_to_arxml_path[base_elem]
        base_path_atoms = base_path.split("/")

        # Find the absolute path specified by the applicable
        # reference base. The spec says the matching reference
        # base for the "closest" package should be used, so we
        # traverse the ARXML path of the base element in reverse
        # to find the first package with a matching reference
        # base.
        refbase_path = None
        for i in range(len(base_path_atoms), 0, -1):
            test_path = '/'.join(base_path_atoms[0:i])
            test_node = self._arxml_path_to_node.get(test_path)
            if test_node is not None \
               and test_node.tag  != f'{{{self.xml_namespace}}}AR-PACKAGE':
                # the referenced XML node does not represent a
                # package
                continue

            if refbase_name is None:
                # the caller did not specify a BASE attribute,
                # i.e., we ought to use the closest default
                # reference base
                refbase_path = \
                    self._package_default_refbase_path.get(test_path)
                if refbase_path is None:
                    # bad luck: this package does not specify a
                    # default reference base
                    continue
                else:
                    break

            # the caller specifies a BASE attribute
            refbase_path = \
                self._package_refbase_paths.get(test_path, {}) \
                                           .get(refbase_name)
            if refbase_path is None:
                # bad luck: this package does not specify a
                # reference base with the specified name
                continue
            else:
                break

        if refbase_path is None:
            raise ParseError(f"Unknown reference base '{refbase_name}' "
                             f"for relative ARXML reference '{arxml_path}'")

        return f'{refbase_path}/{arxml_path}'

    def _follow_arxml_reference(
        self,
        base_elem: ElementTree.Element,
        arxml_path: str | None,
        dest_tag_name: str | None = None,
        refbase_name: str | None = None,
    ) -> ElementTree.Element | None:
        """Resolve an ARXML reference

        It returns the ElementTree node which corresponds to the given
        path through the ARXML package structure. If no such node
        exists, a None object is returned.
        """

        arxml_path = self._get_absolute_arxml_path(base_elem,
                                                   arxml_path,
                                                   refbase_name)


        # resolve the absolute reference: This is simple because we
        # have a path -> XML node dictionary!
        result = self._arxml_path_to_node.get(arxml_path)

        if result is not None \
           and dest_tag_name is not None \
           and result.tag != f'{{{self.xml_namespace}}}{dest_tag_name}':
            # the reference could be resolved but it lead to a node of
            # unexpected kind
            return None

        return result


    def _create_arxml_reference_dicts(self) -> None:
        self._node_to_arxml_path: dict[ElementTree.Element, str] = {}
        self._arxml_path_to_node: dict[str, ElementTree.Element] = {}
        self._package_default_refbase_path: dict[str, str] = {}
        # given a package name, produce a refbase label to ARXML path dictionary
        self._package_refbase_paths: dict[str, dict[str, str]] = {}
        self._port_to_ecu_name: dict[ElementTree.Element, str] = {}

        port_tags = {
            f'{{{self.xml_namespace}}}FRAME-PORT',
            f'{{{self.xml_namespace}}}I-SIGNAL-PORT',
            f'{{{self.xml_namespace}}}I-PDU-PORT',
        }
        if not self.autosar_version_newer(4):
            port_tags.add(f'{{{self.xml_namespace}}}SIGNAL-PORT')
        ecu_instance_tag = f'{{{self.xml_namespace}}}ECU-INSTANCE'

        def add_sub_references(
            elem: ElementTree.Element,
            elem_path: str,
            cur_package_path: str = "",
            cur_ecu_name: str | None = None,
        ) -> None:
            """Recursively add all ARXML references contained within an XML
            element to the dictionaries to handle ARXML references"""

            # check if a short name has been attached to the current
            # element. If yes update the ARXML path for this element
            # and its children
            short_name_elem = elem.find('ns:SHORT-NAME', self._xml_namespaces)
            short_name = \
                short_name_elem.text if short_name_elem is not None else None

            # elements without a usable name cannot be referenced
            if short_name is not None and short_name.strip():
                elem_path = f'{elem_path}/{short_name}'

                if elem_path in self._arxml_path_to_node:
                    raise ParseError(f"File contains multiple elements with "
                                     f"path '{elem_path}'")

                self._arxml_path_to_node[elem_path] = elem
            elif elem.tag == f'{{{self.xml_namespace}}}AR-PACKAGE':
                raise ParseError(f"AR-PACKAGE without SHORT-NAME under "
                                 f"'{elem_path}'.")

            # register the ARXML path name of the current element
            self._node_to_arxml_path[elem] = elem_path

            # if the current element is a package, update the ARXML
            # package path
            if elem.tag == f'{{{self.xml_namespace}}}AR-PACKAGE':
                cur_package_path = elem_path

            if elem.tag == ecu_instance_tag:
                cur_ecu_name = (short_name or '').strip() or None
            elif elem.tag in port_tags and cur_ecu_name is not None:
                self._port_to_ecu_name[elem] = cur_ecu_name

            # handle reference bases (for relative references)
            if elem.tag == f'{{{self.xml_namespace}}}REFERENCE-BASE':
                refbase_name = self._require_text(
                    elem, 'SHORT-LABEL').strip()
                refbase_path = self._require_text(
                    elem, 'PACKAGE-REF').strip()

                is_default_elem = elem.find('./ns:IS-DEFAULT', self._xml_namespaces)
                is_default = (
                    is_default_elem is not None
                    and is_default_elem.text is not None
                    and is_default_elem.text.strip().lower() == "true"
                )

                current_default_refbase_path = \
                    self._package_default_refbase_path.get(cur_package_path)

                if is_default and current_default_refbase_path is not None:
                    raise ParseError(f'Multiple default reference bases bases '
                                     f'specified for package '
                                     f'"{cur_package_path}".')
                elif is_default:
                    self._package_default_refbase_path[cur_package_path] = \
                        refbase_path

                is_global_elem = elem.find('./ns:IS-GLOBAL', self._xml_namespaces)
                is_global = (
                    is_global_elem is not None
                    and is_global_elem.text is not None
                    and is_global_elem.text.strip().lower() == "true"
                )

                if is_global:
                    raise NotImplementedError(f'Non-canonical relative references are '
                                              f'not yet supported.')

                # ensure that a dictionary for the refbases of the package exists
                if cur_package_path not in self._package_refbase_paths:
                    self._package_refbase_paths[cur_package_path] = {}
                elif refbase_name in \
                     self._package_refbase_paths[cur_package_path]:
                    raise ParseError(f'Package "{cur_package_path}" specifies '
                                     f'multiple reference bases named '
                                     f'"{refbase_name}".')
                self._package_refbase_paths[cur_package_path][refbase_name] = \
                    refbase_path

            # iterate over all children and add all references contained therein
            for child in elem:
                add_sub_references(child, elem_path, cur_package_path, cur_ecu_name)

        self._arxml_path_to_node = {}
        add_sub_references(self._root, '')

    def _get_arxml_children(
        self,
        base_elems: _BaseElements,
        children_location: str | list[str],
    ) -> list[ElementTree.Element]:
        """Locate a set of ElementTree child nodes at a given location.

        This is a method that retrieves a list of ElementTree nodes
        that match a given ARXML location. An ARXML location is a list
        of strings that specify the nesting order of the XML tag
        names. Each step accepts both direct children and references
        named '{child_tag_name}-REF'. The optional '&' prefix documents
        expected references but is not required for compatibility with
        older paths. The '*' prefix allows multiple matches per parent.

        Example:

        .. code:: text

          # Return all CAN frames referenced by frame triggerings in any
          # physical channel of a CAN cluster
          loader._get_arxml_children(can_cluster,
                                     [
                                         'CAN-CLUSTER-VARIANTS',
                                         '*CAN-CLUSTER-CONDITIONAL',
                                         'PHYSICAL-CHANNELS',
                                         '*CAN-PHYSICAL-CHANNEL',
                                         'FRAME-TRIGGERINGS',
                                         '*CAN-FRAME-TRIGGERING',
                                         '&FRAME'
                                     ])

        """

        if base_elems is None:
            raise ParseError(
                'Cannot retrieve a child element of a non-existing node!')

        # make sure that the children_location is a list. for convenience we
        # also allow it to be a string. In this case we take it that a
        # direct child node needs to be found.
        if isinstance(children_location, str):
            children_location = [ children_location ]

        # make sure that the base elements are iterable. for
        # convenience we also allow it to be an individiual node.
        if isinstance(base_elems, ElementTree.Element):
            base_elems = [base_elems]

        for child_tag_name in children_location:

            if len(base_elems) == 0:
                return [] # the base elements left are the empty set...

            # handle the set and reference specifiers of the current
            # sub-location
            is_nodeset = '*' in child_tag_name[:2]
            child_tag_name = child_tag_name.lstrip('*&')

            # traverse the specified path one level deeper
            result: list[ElementTree.Element] = []

            for base_elem in base_elems:
                local_result: list[ElementTree.Element] = []

                for child_elem in base_elem:
                    ctt = f'{{{self.xml_namespace}}}{child_tag_name}'
                    cttr = f'{{{self.xml_namespace}}}{child_tag_name}-REF'

                    if child_elem.tag == ctt:
                        local_result.append(child_elem)
                    elif child_elem.tag == cttr:
                        tmp = self._follow_arxml_reference(
                            base_elem=base_elem,
                            arxml_path=child_elem.text,
                            dest_tag_name=child_elem.attrib.get('DEST'),
                            refbase_name=child_elem.attrib.get('BASE'))

                        if tmp is None:
                            raise ParseError(f'Encountered dangling reference '
                                             f'{child_tag_name}-REF of type '
                                             f'"{child_elem.attrib.get("DEST")}": '
                                             f'{child_elem.text}')

                        local_result.append(tmp)

                if not is_nodeset and len(local_result) > 1:
                    raise ParseError(f'Encountered a a non-unique child node '
                                     f'of type {child_tag_name} which ought to '
                                     f'be unique')

                result.extend(local_result)

            base_elems = result

        return base_elems

    def _get_child(
        self,
        base_elem: _BaseElements,
        child_location: str | list[str],
    ) -> ElementTree.Element | None:
        """This method does the same as get_arxml_children, but it assumes
        that the location yields at most a single node.

        It returns None if no match was found and it raises ParseError
        if multiple nodes match the location, i.e., the returned
        object can be used directly if the corresponding node is
        assumed to be present.
        """
        tmp: list[ElementTree.Element] = self._get_arxml_children(base_elem, child_location)

        if len(tmp) == 0:
            return None
        elif len(tmp) == 1:
            return tmp[0]
        else:
            raise ParseError(f'{child_location} does not resolve into a '
                             f'unique node')

    def _require_child(
        self,
        base_elem: _BaseElements,
        child_location: str | list[str],
    ) -> ElementTree.Element:
        child = self._get_child(base_elem, child_location)
        if child is None:
            raise ParseError(f'Missing required ARXML child {child_location}.')
        return child

    def _get_text(
        self,
        base_elem: _BaseElements,
        child_location: str | list[str],
    ) -> str | None:
        child = self._get_child(base_elem, child_location)
        return child.text if child is not None else None

    def _require_text(
        self,
        base_elem: _BaseElements,
        child_location: str | list[str],
    ) -> str:
        return _element_text(
            self._require_child(base_elem, child_location)
        )

    def _get_int(
        self,
        base_elem: _BaseElements,
        child_location: str | list[str],
    ) -> int | None:
        child = self._get_child(base_elem, child_location)
        return parse_number_string(_element_text(child)) if child is not None else None

    def _require_int(
        self,
        base_elem: _BaseElements,
        child_location: str | list[str],
    ) -> int:
        return parse_number_string(
            self._require_text(base_elem, child_location)
        )

    def _get_can_frame(
        self, can_frame_triggering: ElementTree.Element
    ) -> ElementTree.Element | None:
        return self._get_child(can_frame_triggering, '&FRAME')

    def _get_i_signal(
        self, i_signal_to_i_pdu_mapping: ElementTree.Element
    ) -> ElementTree.Element | None:
        if self.autosar_version_newer(4):
            return self._get_child(i_signal_to_i_pdu_mapping, '&I-SIGNAL')
        else:
            return self._get_child(i_signal_to_i_pdu_mapping, '&SIGNAL')

    def _get_pdu(
        self, can_frame: ElementTree.Element
    ) -> ElementTree.Element | None:
        return self._get_child(can_frame,
                               [
                                   'PDU-TO-FRAME-MAPPINGS',
                                   '*PDU-TO-FRAME-MAPPING',
                                   '&PDU'
                               ])

    def _get_pdu_path(self, can_frame: ElementTree.Element) -> str | None:
        pdu_ref = self._get_child(can_frame,
                                  [
                                      'PDU-TO-FRAME-MAPPINGS',
                                      '*PDU-TO-FRAME-MAPPING',
                                      'PDU-REF'
                                  ])
        if pdu_ref is not None:
            return self._get_absolute_arxml_path(pdu_ref,
                                                 pdu_ref.text,
                                                 pdu_ref.attrib.get('BASE'))

        return None

    def _get_signal_property(
        self,
        i_signal: ElementTree.Element,
        system_signal: ElementTree.Element | None,
        location: list[str],
    ) -> ElementTree.Element | None:
        """Get a data definition property of a signal.

        AUTOSAR 3 stores properties on the system signal's data type.
        In AUTOSAR 4 the property can be part of the physical representation of the
        system signal or of the network representation of the I-signal.
        If both specify it, the physical representation is used.
        """
        if not self.autosar_version_newer(4):
            if system_signal is None:
                return None
            return self._get_child(system_signal, ['&DATA-TYPE', 'SW-DATA-DEF-PROPS', *location])

        for elem, props in ((system_signal, 'PHYSICAL-PROPS'),
                            (i_signal, 'NETWORK-REPRESENTATION-PROPS')):
            if elem is None:
                continue

            res = self._get_child(elem,
                                  [
                                      props,
                                      'SW-DATA-DEF-PROPS-VARIANTS',
                                      '*SW-DATA-DEF-PROPS-CONDITIONAL',
                                      *location
                                  ])
            if res is not None:
                return res

        return None

