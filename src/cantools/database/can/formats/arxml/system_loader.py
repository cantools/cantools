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


def _element_text(node_elem: ElementTree.Element) -> str:
    if node_elem.text is None or not node_elem.text.strip():
        raise ParseError(f"Element '{node_elem.tag}' has no text content.")
    return node_elem.text


def _first_value_specification(
    parent_elem: ElementTree.Element, wrapper_tag: str | None = None,
) -> ElementTree.Element | None:
    """Match the first value element, skipping empty wrappers, comments and PIs."""
    wrappers = (parent_elem,) if wrapper_tag is None else parent_elem.findall(wrapper_tag)
    for wrapper_elem in wrappers:
        for child_elem in wrapper_elem:
            if isinstance(child_elem.tag, str):
                return child_elem
    return None


class _NsTagCache(dict[str, str]):
    """Cache mapping unprefixed XML tag names to namespace-qualified tags."""

    def __init__(self, ns_prefix: str) -> None:
        super().__init__()
        self._ns_prefix = ns_prefix

    def __missing__(self, tag_name: str) -> str:
        tag = f'{self._ns_prefix}{tag_name}'
        self[tag_name] = tag
        return tag


class _TagInfoCache(dict[str, tuple[str, str, bool]]):
    """Cache mapping ARXML path steps to ``(tag, ref_tag, is_nodeset)``."""

    def __init__(self, ns_prefix: str) -> None:
        super().__init__()
        self._ns_prefix = ns_prefix

    def __missing__(self, raw_tag: str) -> tuple[str, str, bool]:
        is_nodeset = '*' in raw_tag[:2]
        clean = raw_tag.lstrip('*&')
        info = (
            f'{self._ns_prefix}{clean}',
            f'{self._ns_prefix}{clean}-REF',
            is_nodeset,
        )
        self[raw_tag] = info
        return info


class SystemLoader:
    def __init__(self,
                 root_elem: ElementTree.Element,
                 strict: bool,
                 sort_signals: type_sort_signals = sort_signals_by_start_bit) -> None:
        self._root_elem = root_elem
        self._strict = strict
        self._sort_signals = sort_signals

        m = re.match(r'^\{(.*)\}AUTOSAR$', self._root_elem.tag)

        if not m:
            raise ParseError(f"No XML namespace specified or illegal root tag "
                             f"name '{self._root_elem.tag}'")

        xml_namespace = m.group(1)
        self.xml_namespace = xml_namespace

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

        # Per-loader caches to avoid repeating namespace tag formatting,
        # reparsing shared signal metadata, and rescanning messages per PDU.
        ns_prefix = f'{{{xml_namespace}}}'
        self._tag_cache = _TagInfoCache(ns_prefix)
        self._ns_tags = _NsTagCache(ns_prefix)
        self._sub_packages_tag = 'AR-PACKAGES' if self.autosar_version_newer(4) else 'SUB-PACKAGES'
        self._general_purpose_pdu_tags = frozenset(
            self._ns_tags[tag]
            for tag in (
                'N-PDU',
                'GENERAL-PURPOSE-PDU',
                'GENERAL-PURPOSE-I-PDU',
                'USER-DEFINED-I-PDU',
                'USER-DEFINED-PDU',
                'DCM-I-PDU',
            )
        )
        self._compu_method_cache: dict[
            ElementTree.Element, tuple[float | None, float | None, float, float, Choices | None]
        ] = {}
        self._base_type_cache: dict[ElementTree.Element, tuple[bool, bool]] = {}
        self._unit_cache: dict[ElementTree.Element, str | None] = {}
        self._pdu_path_to_messages: dict[str, tuple[Message, ...]] = {}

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

    def _get_sub_packages(self, package_elem: ElementTree.Element) -> ElementTree.Element | None:
        return package_elem.find(self._ns_tags[self._sub_packages_tag])

    def load(self) -> InternalDatabase:
        root_tag = 'AR-PACKAGES' if self.autosar_version_newer(4) else 'TOP-LEVEL-PACKAGES'
        root_packages_elem = self._root_elem.find(self._ns_tags[root_tag])

        if root_packages_elem is not None:
            try:
                buses = self._load_buses(root_packages_elem)
                nodes = self._load_nodes(root_packages_elem)
                messages = self._load_messages(root_packages_elem)
                self._build_pdu_message_index(messages)

                # the senders and receivers can only be loaded once all
                # messages are known...
                self._load_senders_and_receivers(root_packages_elem)

                # although there must only be one system globally, it can be
                # located within any package and the parameters which it
                # specifies affect a bunch of messages at once. we thus have
                # to load it separately...
                comment = self._load_system(root_packages_elem, messages)

                # the data IDs (for end-to-end protection)
                self._load_e2e_properties(root_packages_elem)
            finally:
                # Do not retain messages or parsed signal metadata between loads.
                self._compu_method_cache.clear()
                self._base_type_cache.clear()
                self._unit_cache.clear()
                self._pdu_path_to_messages.clear()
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

    def _load_buses(self, package_list_elem: ElementTree.Element) -> list[Bus]:
        """Recursively extract all buses of all CAN clusters of a list of
        AUTOSAR packages.

        @return The list of all buses contained in the given list of
                packages and their sub-packages
        """

        buses: list[Bus] = []

        for package_elem in package_list_elem:
            can_clusters = \
                self._get_arxml_children(package_elem,
                                         [
                                             'ELEMENTS',
                                             '*CAN-CLUSTER',
                                         ])

            # handle locally-specified clusters
            for can_cluster_elem in can_clusters:
                autosar_specifics = AutosarBusSpecifics()

                if self.autosar_version_newer(4):
                    name = self._require_text(can_cluster_elem, 'SHORT-NAME')
                    comments = self._load_comments(can_cluster_elem)
                    variants = \
                        self._get_arxml_children(can_cluster_elem,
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

                    variant_elem = variants[0]

                    # base signaling rate
                    baudrate = self._get_int(variant_elem, 'BAUDRATE')

                    # baudrate for the payload of CAN-FD frames. (None if
                    # this bus does not use CAN-FD.)
                    fd_baudrate = self._get_int(
                        variant_elem, 'CAN-FD-BAUDRATE'
                    )

                    buses.append(Bus(name=name,
                                     comment=comments,
                                     autosar_specifics=autosar_specifics,
                                     baudrate=baudrate,
                                     fd_baudrate=fd_baudrate))
                else: # AUTOSAR 3
                    name = self._require_text(can_cluster_elem, 'SHORT-NAME')
                    comments = self._load_comments(can_cluster_elem)

                    # base signaling rate
                    baudrate = self._get_int(can_cluster_elem, 'SPEED')

                    # AUTOSAR 3 does not seem to support CAN-FD
                    fd_baudrate = None

                    buses.append(Bus(name=name,
                                     comment=comments,
                                     autosar_specifics=autosar_specifics,
                                     baudrate=baudrate,
                                     fd_baudrate=fd_baudrate))

            # handle all sub-packages
            sub_package_list_elem = self._get_sub_packages(package_elem)
            if sub_package_list_elem is not None:
                buses.extend(self._load_buses(sub_package_list_elem))

        return buses

    def _load_senders_and_receivers(
        self,
        package_list_elem: ElementTree.Element,
    ) -> None:
        """Populate message senders and signal/message receivers across all
        packages using the prebuilt PDU-to-message index.
        """
        for package_elem in self._get_arxml_children(package_list_elem, '*AR-PACKAGE'):
            for ecu_instance_elem in self._get_arxml_children(package_elem,
                                                         [
                                                             'ELEMENTS',
                                                             '*ECU-INSTANCE'
                                                         ]):
                self._load_senders_receivers_of_ecu(ecu_instance_elem)

            self._load_senders_receivers_of_nm_pdus(package_elem)

            # handle sub-packages
            sub_package_list_elem = self._get_child(package_elem, self._sub_packages_tag)
            if sub_package_list_elem is not None:
                self._load_senders_and_receivers(sub_package_list_elem)

    def _build_pdu_message_index(self, msg_list: list[Message]) -> None:
        """Index messages by their ARXML PDU paths for O(1) lookup during
        sender/receiver, NM, and E2E resolution.

        Top-level messages are indexed before contained messages to preserve
        lookup order, duplicate PDU paths on a single message are deduplicated,
        and entries are stored as tuples so lookups cannot mutate the index.
        """
        index: dict[str, list[Message]] = {}
        for msg in msg_list:
            if msg.autosar is not None:
                for pdu_path in set(msg.autosar.pdu_paths):
                    index.setdefault(pdu_path, []).append(msg)

        for msg in msg_list:
            if msg.contained_messages is None:
                continue
            for contained in msg.contained_messages:
                if contained.autosar is not None:
                    for pdu_path in set(contained.autosar.pdu_paths):
                        index.setdefault(pdu_path, []).append(contained)

        self._pdu_path_to_messages = {
            pdu_path: tuple(msgs) for pdu_path, msgs in index.items()
        }

    def __get_messages_of_pdu(
        self,
        pdu_path: str | None,
    ) -> tuple[Message, ...]:
        """Return all indexed messages featuring ``pdu_path``.

        Requires ``_build_pdu_message_index()`` to have run first. Returns an
        empty tuple (and logs at INFO level) when the PDU is unreferenced.
        """
        if pdu_path is None:
            return ()

        pdu_messages = self._pdu_path_to_messages.get(pdu_path)

        if not pdu_messages:
            # hm: the data set seems to be inconsistent
            LOGGER.info(f'PDU "{pdu_path}" seems not to be '
                        f'featured by any message')
            return ()

        return pdu_messages

    def _load_senders_receivers_of_ecu(
        self,
        ecu_instance_elem: ElementTree.Element,
    ) -> None:
        """Attach an ECU as sender or receiver on all messages whose PDUs
        appear in its associated (or nested) PDU groups.
        """
        # get the name of the ECU. Note that in cantools, ECUs
        # are called 'nodes' for all intents and purposes...
        ecu_name = self._require_text(ecu_instance_elem, 'SHORT-NAME').strip()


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
            (group_elem, self._get_text(group_elem, 'COMMUNICATION-DIRECTION'))
            for group_elem in self._get_arxml_children(ecu_instance_elem, pdu_groups_spec)
        )
        # Track (group, direction) pairs rather than groups alone: this breaks
        # cycles while still revisiting a child group that was first seen
        # without a direction if a parent group later supplies one.
        visited: set[tuple[int, str | None]] = set()

        while pending:
            pdu_group_elem, comm_dir = pending.popleft()
            state = (id(pdu_group_elem), comm_dir)
            if state in visited:
                continue
            visited.add(state)

            # Enqueue nested PDU groups, inheriting the enclosing group's
            # direction when the child omits COMMUNICATION-DIRECTION.
            for child_elem in self._get_arxml_children(pdu_group_elem, contained_groups_spec):
                child_dir = self._get_text(child_elem, 'COMMUNICATION-DIRECTION') or comm_dir
                pending.append((child_elem, child_dir))

            # Skip PDU lookups when the group has no usable direction; its
            # children were already queued above in case they define their own.
            if comm_dir not in ('IN', 'OUT'):
                continue

            for pdu_elem in self._get_arxml_children(pdu_group_elem, pdu_spec):
                pdu_path = self._node_to_arxml_path.get(pdu_elem)
                pdu_messages = self.__get_messages_of_pdu(pdu_path)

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
        package_elem: ElementTree.Element,
    ) -> None:
        """Attach ECUs as senders or receivers of AUTOSAR 4 network management
        PDUs declared in ``NM-CONFIG`` elements of ``package``.
        """
        if not self.autosar_version_newer(4):
            # only AUTOSAR4 seems to support specifying senders and
            # receivers of network management PDUs...
            return

        for nm_cluster_elem in self._get_arxml_children(package_elem,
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
            for nm_node_elem in self._get_arxml_children(nm_cluster_elem, nm_node_spec):
                controller_ref_elem = self._get_child(
                    nm_node_elem, 'CONTROLLER-REF'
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
                ecu_elem = self._follow_arxml_reference(
                    base_elem=nm_node_elem,
                    arxml_path=ecu_ref,
                    dest_tag_name='ECU-INSTANCE')

                if ecu_elem is None:
                    continue

                ecu_name = self._require_text(ecu_elem, 'SHORT-NAME')

                # deal with receive PDUs
                for rx_pdu_elem in self._get_arxml_children(nm_node_elem,
                                                       [
                                                           'RX-NM-PDU-REFS',
                                                           '*&RX-NM-PDU'
                                                       ]):
                    pdu_path = self._node_to_arxml_path.get(rx_pdu_elem)
                    pdu_messages = self.__get_messages_of_pdu(pdu_path)

                    for pdu_message in pdu_messages:
                        pdu_message.message_receivers.add(ecu_name)
                        for signal in pdu_message.signals:
                            if ecu_name not in signal.receivers:
                                signal.receivers.append(ecu_name)

                # deal with transmit PDUs
                for tx_pdu_elem in self._get_arxml_children(nm_node_elem,
                                                       [
                                                           'TX-NM-PDU-REFS',
                                                           '*&TX-NM-PDU'
                                                       ]):
                    pdu_path = self._node_to_arxml_path.get(tx_pdu_elem)
                    pdu_messages = self.__get_messages_of_pdu(pdu_path)

                    for pdu_message in pdu_messages:
                        if ecu_name not in pdu_message.senders:
                            pdu_message.senders.append(ecu_name)

    def _load_system(
        self,
        package_list_elem: ElementTree.Element,
        messages: list[Message],
    ) -> Comments | None:
        """Internalize the information specified by the system.

        Note that, even though there might at most be a single system
        specified in the file, the package where this is done is not
        mandated, so we have to go through the whole package hierarchy
        for this.
        """

        for package_elem in package_list_elem:
            system_elem = self._get_child(package_elem,
                                     [
                                         'ELEMENTS',
                                         'SYSTEM'
                                     ])

            if system_elem is None:
                # handle sub-packages
                sub_package_list_elem = self._get_sub_packages(package_elem)
                if sub_package_list_elem is not None:
                    comment = self._load_system(sub_package_list_elem, messages)
                    if comment is not None:
                        return comment

                continue

            # set the byte order of all container messages
            container_header_byte_order_elem = \
                self._get_child(system_elem, 'CONTAINER-I-PDU-HEADER-BYTE-ORDER')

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
            return self._load_comments(system_elem)

        return None

    def _load_nodes(self, package_list_elem: ElementTree.Element) -> list[Node]:
        """Recursively extract all nodes (ECU-instances in AUTOSAR-speak) of
        all CAN clusters of a list of AUTOSAR packages.

        @return The list of all nodes contained in the given list of
                packages and their sub-packages
        """

        nodes: list[Node] = []

        for package_elem in package_list_elem:
            for ecu_elem in self._get_arxml_children(package_elem,
                                                [
                                                    'ELEMENTS',
                                                    '*ECU-INSTANCE',
                                                ]):
                name = self._require_text(ecu_elem, "SHORT-NAME")
                comments = self._load_comments(ecu_elem)
                autosar_specifics = AutosarNodeSpecifics()

                nodes.append(Node(name=name,
                                  comment=comments,
                                  autosar_specifics=autosar_specifics))

            # handle all sub-packages
            sub_package_list_elem = self._get_sub_packages(package_elem)
            if sub_package_list_elem is not None:
                nodes.extend(self._load_nodes(sub_package_list_elem))


        return nodes

    def _load_e2e_properties(
        self,
        package_list_elem: ElementTree.Element,
    ) -> None:
        """Internalize AUTOSAR end-to-end protection properties required for
        implementing end-to-end protection (CRCs) of messages.

        """

        for package_elem in package_list_elem:

            # specify DIDs via AUTOSAR E2Eprotection sets
            e2e_protections = \
                self._get_arxml_children(package_elem,
                                         [
                                             'ELEMENTS',
                                             '*END-TO-END-PROTECTION-SET',
                                             'END-TO-END-PROTECTIONS',
                                             '*END-TO-END-PROTECTION',
                                         ])

            for e2e_protection_elem in e2e_protections:
                profile_elem = self._get_child(e2e_protection_elem, 'END-TO-END-PROFILE')
                if profile_elem is None:
                    continue

                e2e_props = AutosarEnd2EndProperties()

                e2e_props.category = self._get_text(
                    profile_elem, 'CATEGORY'
                )

                data_id_elems = \
                    self._get_arxml_children(profile_elem,
                                             [
                                                 'DATA-IDS',
                                                 '*DATA-ID'
                                             ])
                data_ids: list[int] = []
                for data_id_elem in data_id_elems:
                    data_ids.append(parse_number_string(data_id_elem.text))
                e2e_props.data_ids = data_ids

                pdus = self._get_arxml_children(e2e_protection_elem,
                                [
                                    'END-TO-END-PROTECTION-I-SIGNAL-I-PDUS',
                                    '*END-TO-END-PROTECTION-I-SIGNAL-I-PDU',
                                    '&I-SIGNAL-I-PDU',
                                ])
                for pdu_elem in pdus:
                    pdu_path = self._node_to_arxml_path.get(pdu_elem)
                    pdu_messages = self.__get_messages_of_pdu(pdu_path)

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
            sub_package_list_elem = self._get_sub_packages(package_elem)
            if sub_package_list_elem is not None:
                self._load_e2e_properties(sub_package_list_elem)

    def _load_messages(
        self, package_list_elem: ElementTree.Element
    ) -> list[Message]:
        """Recursively extract all messages of all CAN clusters of a list of
        AUTOSAR packages.

        @return The list of all messages contained in the given list of
                packages and their sub-packages
        """
        messages: list[Message] = []

        for package_elem in package_list_elem.findall(self._ns_tags['AR-PACKAGE']):
            # deal with the messages of the current package
            messages.extend(self._load_package_messages(package_elem))

            # load all sub-packages
            sub_package_list_elem = self._get_sub_packages(package_elem)
            if sub_package_list_elem is not None:
                messages.extend(self._load_messages(sub_package_list_elem))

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
        for can_cluster_elem in can_clusters:
            bus_name = self._require_text(can_cluster_elem, 'SHORT-NAME')
            if self.autosar_version_newer(4):
                channels = self._get_arxml_children(
                    can_cluster_elem,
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
                    can_cluster_elem, ['PHYSICAL-CHANNELS', '*&PHYSICAL-CHANNEL']
                )
                # The extra S is intentional in the AUTOSAR 3.2 XSD.
                triggering_tag = 'FRAME-TRIGGERINGSS'

            for channel_elem in channels:
                channel_receivers = None
                for frame_elem in self._get_arxml_children(
                    channel_elem, [triggering_tag, '*CAN-FRAME-TRIGGERING']
                ):
                    ports, pdus, triggerings = self._get_frame_routes(frame_elem)
                    if triggerings is not None:
                        receivers = self._load_signal_receivers(triggerings)
                    else:
                        # Some extracts omit the links to the signal triggerings.
                        if channel_receivers is None:
                            channel_receivers = self._load_signal_receivers(
                                self._get_arxml_children(
                                    channel_elem, ['I-SIGNAL-TRIGGERINGS', '*I-SIGNAL-TRIGGERING']
                                )
                            )
                        receivers = channel_receivers
                    messages.append(self._load_message(bus_name, frame_elem, ports, pdus, receivers))

        return messages

    def _find_children(
        self, node_elem: ElementTree.Element, path: tuple[str, ...]
    ) -> list[ElementTree.Element]:
        """Return descendant elements matching a direct tag path without ElementPath."""
        ns_tags = self._ns_tags
        elems: list[ElementTree.Element] = [node_elem]
        for tag_name in path:
            ns_tag = ns_tags[tag_name]
            elems = [
                child_elem
                for parent_elem in elems
                for child_elem in parent_elem
                if child_elem.tag == ns_tag
            ]
            if not elems:
                return elems
        return elems

    def _optional_refs(
        self, node_elem: ElementTree.Element, path: tuple[str, ...]
    ) -> list[ElementTree.Element]:
        return self._resolve_refs(self._find_children(node_elem, path))

    def _resolve_refs(self, refs: list[ElementTree.Element]) -> list[ElementTree.Element]:
        """Skip unresolved routing references in partial system descriptions."""
        targets = []
        for ref_elem in refs:
            if not ref_elem.text or not ref_elem.text.strip():
                continue
            target_elem = self._follow_arxml_reference(
                ref_elem, ref_elem.text.strip(), ref_elem.get('DEST'), ref_elem.get('BASE')
            )
            if target_elem is not None:
                targets.append(target_elem)
        return targets

    def _get_frame_routes(
        self, frame_elem: ElementTree.Element
    ) -> tuple[list[ElementTree.Element], list[ElementTree.Element], list[ElementTree.Element] | None]:
        """Return ports, PDU triggerings and signal triggerings. Only absent links allow channel fallback."""
        if self.autosar_version_newer(4):
            pdu_path: tuple[str, ...] = (
                'PDU-TRIGGERINGS',
                'PDU-TRIGGERING-REF-CONDITIONAL',
                'PDU-TRIGGERING-REF',
            )
            signal_path: tuple[str, ...] = (
                'I-SIGNAL-TRIGGERINGS',
                'I-SIGNAL-TRIGGERING-REF-CONDITIONAL',
                'I-SIGNAL-TRIGGERING-REF',
            )
        else:
            pdu_path = ('I-PDU-TRIGGERING-REFS', 'I-PDU-TRIGGERING-REF')
            signal_path = ('I-SIGNAL-TRIGGERING-REFS', 'I-SIGNAL-TRIGGERING-REF')

        ports = self._optional_refs(frame_elem, ('FRAME-PORT-REFS', 'FRAME-PORT-REF'))
        pdu_refs = self._find_children(frame_elem, pdu_path)
        pdus = self._resolve_refs(pdu_refs)
        signal_refs = []
        for pdu_elem in pdus:
            ports.extend(self._optional_refs(pdu_elem, ('I-PDU-PORT-REFS', 'I-PDU-PORT-REF')))
            signal_refs.extend(self._find_children(pdu_elem, signal_path))
        if not signal_refs and len(pdus) == len(pdu_refs):
            return ports, pdus, None
        return ports, pdus, self._resolve_refs(signal_refs)

    def _load_signal_receivers(
        self, triggerings: list[ElementTree.Element]
    ) -> _SignalReceivers:
        receivers: _SignalReceivers = {}
        is_ar4 = self.autosar_version_newer(4)
        signal_ref_path = ('I-SIGNAL-REF',) if is_ar4 else ('SIGNAL-REF',)
        for triggering_elem in triggerings:
            signals = self._optional_refs(triggering_elem, signal_ref_path)
            if is_ar4:
                for group_elem in self._optional_refs(triggering_elem, ('I-SIGNAL-GROUP-REF',)):
                    signals.extend(self._optional_refs(group_elem, ('I-SIGNAL-REFS', 'I-SIGNAL-REF')))
            for port_elem in self._optional_refs(
                triggering_elem, ('I-SIGNAL-PORT-REFS', 'I-SIGNAL-PORT-REF')
            ):
                ecu = self._port_to_ecu_name.get(port_elem)
                if ecu is None or self._get_text(port_elem, 'COMMUNICATION-DIRECTION') != 'IN':
                    continue
                for signal_elem in signals:
                    names = receivers.setdefault(signal_elem, [])
                    if ecu not in names:
                        names.append(ecu)
        return receivers

    def _load_message(
        self,
        bus_name: str,
        can_frame_triggering_elem: ElementTree.Element,
        ports: list[ElementTree.Element],
        pdu_triggerings: list[ElementTree.Element],
        receivers: _SignalReceivers,
    ) -> Message:
        """Load given message and return a message object.
        """

        # Default values.
        senders: list[str] = []
        autosar_specifics = AutosarMessageSpecifics()

        can_frame_elem = self._get_can_frame(can_frame_triggering_elem)
        if can_frame_elem is None:
            raise ParseError('CAN frame triggering has no associated FRAME.')

        # Name, frame id, length, is_extended_frame and comment.
        name = self._load_message_name(can_frame_elem)
        frame_id = self._load_message_frame_id(can_frame_triggering_elem)
        length = self._load_message_length(can_frame_elem)
        mode = self._get_text(can_frame_triggering_elem, 'CAN-ADDRESSING-MODE')
        autosar_specifics._is_mixed_addressing = mode == 'MIXED'
        # Transmit MIXED frames as standard whenever the ID fits.
        is_extended_frame = mode == 'EXTENDED' or (mode == 'MIXED' and frame_id > 0x7ff)
        comments = self._load_comments(can_frame_elem)

        rx_behavior = self._get_text(can_frame_triggering_elem, 'CAN-FRAME-RX-BEHAVIOR')
        tx_behavior = self._get_text(can_frame_triggering_elem, 'CAN-FRAME-TX-BEHAVIOR')
        if tx_behavior is not None and rx_behavior not in (None, 'ANY', tx_behavior):
            LOGGER.warning(f'Frame "{name}" specifies different receive '
                           f'and send behavior. This is currently '
                           f'unsupported by cantools.')

        if tx_behavior is None and rx_behavior in (None, 'ANY'):
            is_fd = bool(self._get_int(can_frame_triggering_elem, 'CAN-FD-FRAME-SUPPORT'))
        else:
            is_fd = 'CAN-FD' in (rx_behavior, tx_behavior)

        frame_port_receivers: list[str] = []
        for port_elem in ports:
            ecu_name = self._port_to_ecu_name.get(port_elem)
            if ecu_name is None:
                continue
            comm_dir = self._get_text(port_elem, 'COMMUNICATION-DIRECTION')
            if comm_dir == 'OUT' and ecu_name not in senders:
                senders.append(ecu_name)
            elif comm_dir == 'IN' and ecu_name not in frame_port_receivers:
                frame_port_receivers.append(ecu_name)

        # Usually, a CAN message contains only a single PDU, but for
        # things like multiplexed and container messages, this is not
        # the case...
        pdu_elem = self._get_pdu(can_frame_elem)
        if pdu_elem is None:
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

        pdu_path = self._get_pdu_path(can_frame_elem)
        if pdu_path is not None:
            autosar_specifics._pdu_paths.append(pdu_path)

        data = self._load_pdu(pdu_elem, name, 1, receivers)
        cycle_time = data.cycle_time
        if cycle_time is None and not self.autosar_version_newer(4):
            for pdu_trig_elem in pdu_triggerings:
                refs = self._find_children(pdu_trig_elem, ('I-PDU-REF',))
                if refs and pdu_elem not in self._resolve_refs(refs):
                    continue
                cycle_time = self._load_cycle_time(pdu_trig_elem, 'TIMING-REQUIREMENT')
                if cycle_time is not None:
                    break
        autosar_specifics._pdu_paths.extend(data.child_paths)
        autosar_specifics._is_nm = (pdu_elem.tag == self._ns_tags['NM-PDU'])
        autosar_specifics._is_general_purpose = pdu_elem.tag in self._general_purpose_pdu_tags
        is_secured = (pdu_elem.tag == self._ns_tags['SECURED-I-PDU'])

        self._load_e2e_data_id_from_signal_group(pdu_elem, autosar_specifics)
        if is_secured:
            self._load_secured_properties(name, pdu_elem, data.signals, autosar_specifics)

        # the bit pattern used to fill in unused bits to avoid
        # undefined behaviour/information leaks
        unused_bit_pattern = self._get_int(
            pdu_elem, 'UNUSED-BIT-PATTERN'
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
        pdu_elem: ElementTree.Element,
        signals: list[Signal],
        autosar_specifics: AutosarMessageSpecifics,
    ) -> None:
        payload_pdu_elem = \
            self._require_child(pdu_elem, [ '&PAYLOAD', '&I-PDU' ])

        payload_length = self._require_int(payload_pdu_elem, 'LENGTH')

        if autosar_specifics.e2e is None:
            # use the data id from the signal group associated with
            # the payload PDU if the secured PDU does not define a
            # group with a data id...
            self._load_e2e_data_id_from_signal_group(payload_pdu_elem,
                                                     autosar_specifics)

        # data specifying the SecOC "footer" of a secured
        # frame. prefer active AUTOSAR references over inline
        # SECURE-COMMUNICATION-PROPS fields (removed in AUTOSAR
        # R26-11).
        auth_algo = (
            self._get_text(pdu_elem, ['&AUTHENTICATION-PROPS', 'AUTH-ALGORITHM'])
            or self._get_text(pdu_elem, ['SECURE-COMMUNICATION-PROPS', 'AUTH-ALGORITHM'])
            or self._get_text(pdu_elem, ['&AUTHENTICATION-PROPS', 'SHORT-NAME'])
        )

        fresh_algo = self._get_text(pdu_elem, [
            '&FRESHNESS-PROPS',
            'SHORT-NAME' ])

        data_id = self._get_int(pdu_elem, [
            'SECURE-COMMUNICATION-PROPS',
            'DATA-ID' ])

        auth_tx_len = self._get_int(pdu_elem, [
            '&AUTHENTICATION-PROPS',
            'AUTH-INFO-TX-LENGTH' ])
        if auth_tx_len is None:
            auth_tx_len = self._get_int(pdu_elem, [
                'SECURE-COMMUNICATION-PROPS',
                'AUTH-INFO-TX-LENGTH' ])

        fresh_len = self._get_int(pdu_elem, [
            '&FRESHNESS-PROPS',
            'FRESHNESS-VALUE-LENGTH' ])
        if fresh_len is None:
            fresh_len = self._get_int(pdu_elem, [
                'SECURE-COMMUNICATION-PROPS',
                'FRESHNESS-VALUE-LENGTH' ])

        fresh_tx_len = self._get_int(pdu_elem, [
            '&FRESHNESS-PROPS',
            'FRESHNESS-VALUE-TX-LENGTH' ])
        if fresh_tx_len is None:
            fresh_tx_len = self._get_int(pdu_elem, [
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
        pdu_elem: ElementTree.Element,
        frame_name: str,
        next_selector_idx: int,
        receivers: _SignalReceivers,
    ) -> _PduInfo:
        is_secured = pdu_elem.tag == self._ns_tags['SECURED-I-PDU']
        is_container = pdu_elem.tag == self._ns_tags['CONTAINER-I-PDU']
        is_multiplexed = pdu_elem.tag == self._ns_tags['MULTIPLEXED-I-PDU']

        if is_container:
            max_length = self._require_int(pdu_elem, 'LENGTH')

            header_type_elem = self._require_child(pdu_elem, 'HEADER-TYPE')

            if header_type_elem.text != 'SHORT-HEADER':
                LOGGER.warning(f'Only short headers are currently supported '
                               f'for container frames. Frame "{frame_name}" '
                               f'Uses "{header_type_elem.text}"!')
                return _PduInfo(
                    next_selector_idx=next_selector_idx,
                    length=max_length,
                    signals=[],
                    cycle_time=None,
                    child_paths=[],
                )

            # Newer AUTOSAR versions replace the list of triggering
            # references with per-triggering properties. Preserve the
            # legacy order when both are present.
            triggering_header_ids: dict[ElementTree.Element, int | None] = dict.fromkeys(
                self._get_arxml_children(
                    pdu_elem, ['CONTAINED-PDU-TRIGGERING-REFS', '*&CONTAINED-PDU-TRIGGERING']
                )
            )
            for contained_props_elem in self._get_arxml_children(
                pdu_elem,
                ['CONTAINED-I-PDU-TRIGGERING-PROPSS', '*CONTAINED-I-PDU-PROPS'],
            ):
                triggering_elem = self._get_child(
                    contained_props_elem, '&CONTAINED-PDU-TRIGGERING'
                )
                if triggering_elem is not None:
                    triggering_header_ids[triggering_elem] = self._get_int(
                        contained_props_elem, 'HEADER-ID-SHORT-HEADER'
                    )

            child_pdu_paths: list[str] = []
            contained_messages: list[Message] = []
            for contained_triggering_elem, header_id in triggering_header_ids.items():
                contained_pdu_elem = self._get_child(contained_triggering_elem, '&I-PDU')
                if contained_pdu_elem is None:
                    continue

                name = self._require_text(
                    contained_pdu_elem, 'SHORT-NAME'
                )

                length = self._require_int(
                    contained_pdu_elem, 'LENGTH'
                )

                if header_id is None:
                    header_id = self._require_int(
                        contained_pdu_elem,
                        ['CONTAINED-I-PDU-PROPS', 'HEADER-ID-SHORT-HEADER']
                    )

                comments = self._load_comments(contained_pdu_elem)

                # the bit pattern used to fill in unused bits to avoid
                # undefined behaviour/information leaks
                unused_bit_pattern = self._get_int(
                    contained_pdu_elem, 'UNUSED-BIT-PATTERN'
                )
                if unused_bit_pattern is None:
                    unused_bit_pattern = 0xff

                child = self._load_pdu(contained_pdu_elem, frame_name, next_selector_idx, receivers)
                next_selector_idx = child.next_selector_idx
                assert child.contained_messages is None, \
                    "Nested containers are not supported!"

                contained_pdu_path = self._node_to_arxml_path.get(contained_pdu_elem)
                if contained_pdu_path is not None:
                    child.child_paths.append(contained_pdu_path)
                child_pdu_paths.extend(child.child_paths)

                # create the autosar specifics of the contained_message
                contained_autosar_specifics = AutosarMessageSpecifics()
                contained_autosar_specifics._pdu_paths = child.child_paths
                is_secured = (contained_pdu_elem.tag == self._ns_tags['SECURED-I-PDU'])

                # load the data ID of the PDU via its associated
                # signal group (if it is specified this way)
                self._load_e2e_data_id_from_signal_group(
                    contained_pdu_elem,
                    contained_autosar_specifics)
                if is_secured:
                    self._load_secured_properties(name,
                                                  contained_pdu_elem,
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
            payload_pdu_elem = self._require_child(pdu_elem, ['&PAYLOAD', '&I-PDU'])
            payload = self._load_pdu(payload_pdu_elem, frame_name, next_selector_idx, receivers)
            payload_pdu_path = self._node_to_arxml_path.get(payload_pdu_elem)
            if payload_pdu_path is not None:
                payload.child_paths.append(payload_pdu_path)
            return payload

        # load all data associated with this PDU.
        child_pdu_paths = []

        byte_length = self._get_int(pdu_elem, 'LENGTH')
        cycle_time = self._load_cycle_time(pdu_elem)

        # ordinary non-multiplexed message
        signals = self._load_pdu_signals(pdu_elem, receivers)

        if is_multiplexed:
            # multiplexed signals
            mux = self._load_multiplexed_pdu(pdu_elem, frame_name, next_selector_idx, receivers)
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
        pdu_elem: ElementTree.Element,
        ar3_timing_tag: str = 'I-PDU-TIMING-SPECIFICATION',
    ) -> int | None:
        is_ar4 = self.autosar_version_newer(4)
        if is_ar4:
            timings = self._get_arxml_children(
                pdu_elem, ['I-PDU-TIMING-SPECIFICATIONS', '*I-PDU-TIMING']
            )
            period = 'TIME-PERIOD'
        else:
            timings = self._get_arxml_children(pdu_elem, ar3_timing_tag)
            period = 'REPEATING-TIME'

        # AUTOSAR 3 can specify cyclic timing directly, without a mode declaration.
        if is_ar4 or self._get_child(timings, 'CYCLIC-TIMING') is None:
            declarations = self._get_arxml_children(timings, 'TRANSMISSION-MODE-DECLARATION')
            # An event-only TRUE mode must not inherit the FALSE mode's period.
            timings = self._get_arxml_children(declarations, 'TRANSMISSION-MODE-TRUE-TIMING')
            if not timings:
                timings = self._get_arxml_children(declarations, 'TRANSMISSION-MODE-FALSE-TIMING')

        time_period_elem = self._get_child(timings, ['CYCLIC-TIMING', period, 'VALUE'])
        if time_period_elem is None:
            return None
        return int(parse_number_string(time_period_elem.text, True) * 1000)

    def _load_multiplexed_pdu(
        self,
        pdu_elem: ElementTree.Element,
        frame_name: str,
        next_selector_idx: int,
        receivers: _SignalReceivers,
    ) -> _PduInfo:
        child_pdu_paths: list[str] = []

        selector_pos, selector_byte_order = self._load_bit_layout(
            pdu_elem, 'SELECTOR-FIELD-START-POSITION', 'SELECTOR-FIELD-BYTE-ORDER'
        )

        selector_len = self._require_int(
            pdu_elem, 'SELECTOR-FIELD-LENGTH'
        )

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

        for dynalt_elem in self._get_arxml_children(pdu_elem, dynpart_spec):
            dynalt_selector_value = self._require_int(
                dynalt_elem, 'SELECTOR-FIELD-CODE'
            )
            dynalt_pdu_elem = self._require_child(dynalt_elem, '&I-PDU')
            dynalt_pdu_ref_elem = self._require_child(dynalt_elem, 'I-PDU-REF')
            dynalt_pdu_ref = \
                self._get_absolute_arxml_path(dynalt_elem,
                                              _element_text(dynalt_pdu_ref_elem),
                                              dynalt_pdu_ref_elem.attrib.get('BASE'))
            child_pdu_paths.append(dynalt_pdu_ref)

            alternative = self._load_pdu(dynalt_pdu_elem, frame_name, next_selector_idx, receivers)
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
                self._get_child(dynalt_elem, 'INITIAL-DYNAMIC-PART')
            is_initial = \
                bool(is_initial_elem is not None and is_initial_elem.text == 'true')
            if is_initial:
                assert selector_signal.raw_initial is None
                selector_signal.raw_initial = dynalt_selector_value

            # remove the selector signal from the dynamic part if it is
            # also defined there (AUTOSAR does not require repeating it in
            # every dynamic part alternative)
            dynalt_selector_signals = \
                [ x for x in dynalt_signals if x.start == selector_pos ]
            if len(dynalt_selector_signals) > 1:
                raise ParseError(
                    f"Multiple selector signals at start position {selector_pos} "
                    f"in multiplexed PDU '{frame_name}'."
                )
            if dynalt_selector_signals:
                dselsig = dynalt_selector_signals[0]
                if dselsig.length != selector_len:
                    raise ParseError(
                        f"Selector length mismatch in multiplexed PDU '{frame_name}': "
                        f"expected {selector_len}, got {dselsig.length}."
                    )

                if dselsig.choices is not None:
                    selector_signal_choices.update(dselsig.choices)

                if dselsig.raw_invalid is not None:
                    # TODO: this may lead to undefined behaviour if
                    # multiple PDU define the choices of their selector
                    # signals differently (who does this?)
                    selector_signal.raw_invalid = dselsig.raw_invalid

                dynalt_signals.remove(dselsig)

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

        for static_pdu_ref_elem in self._get_arxml_children(pdu_elem,
                                                       static_pdu_refs_spec):
            static_pdu_path = \
                self._get_absolute_arxml_path(pdu_elem,
                                              _element_text(static_pdu_ref_elem),
                                              static_pdu_ref_elem.attrib.get('BASE'))
            child_pdu_paths.append(static_pdu_path)

            static_pdu_elem = self._follow_arxml_reference(
                base_elem=pdu_elem,
                arxml_path=static_pdu_path,
                dest_tag_name=static_pdu_ref_elem.attrib.get('DEST'))
            if static_pdu_elem is None:
                raise ParseError(f"Dangling static PDU reference '{static_pdu_path}'.")

            static = self._load_pdu(static_pdu_elem, frame_name, next_selector_idx, receivers)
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
        self, pdu_elem: ElementTree.Element, receivers: _SignalReceivers
    ) -> list[Signal]:
        signals: list[Signal] = []

        if self.autosar_version_newer(4):
            # in AR4, "normal" PDUs use I-SIGNAL-TO-PDU-MAPPINGS whilst network
            # management PDUs use I-SIGNAL-TO-I-PDU-MAPPINGS
            i_signal_to_i_pdu_mappings = \
                self._get_arxml_children(pdu_elem,
                                         [
                                             'I-SIGNAL-TO-PDU-MAPPINGS',
                                             '*I-SIGNAL-TO-I-PDU-MAPPING'
                                         ])
            i_signal_to_i_pdu_mappings.extend(
                self._get_arxml_children(pdu_elem,
                                         [
                                             'I-SIGNAL-TO-I-PDU-MAPPINGS',
                                             '*I-SIGNAL-TO-I-PDU-MAPPING'
                                         ]))
        else:
            # in AR3, "normal" PDUs use SIGNAL-TO-PDU-MAPPINGS whilst network
            # management PDUs use I-SIGNAL-TO-I-PDU-MAPPINGS
            i_signal_to_i_pdu_mappings = \
                self._get_arxml_children(pdu_elem,
                                         [
                                             'SIGNAL-TO-PDU-MAPPINGS',
                                             '*I-SIGNAL-TO-I-PDU-MAPPING'
                                         ])

            i_signal_to_i_pdu_mappings.extend(
                self._get_arxml_children(pdu_elem,
                                         [
                                             'I-SIGNAL-TO-I-PDU-MAPPINGS',
                                             '*I-SIGNAL-TO-I-PDU-MAPPING'
                                         ]))

        for i_signal_to_i_pdu_mapping_elem in i_signal_to_i_pdu_mappings:
            signal = self._load_signal(i_signal_to_i_pdu_mapping_elem, receivers)

            if signal is not None:
                signals.append(signal)

        return signals

    def _load_message_name(self, can_frame_triggering_elem: ElementTree.Element) -> str:
        return self._require_text(can_frame_triggering_elem, 'SHORT-NAME')

    def _load_message_frame_id(self, can_frame_triggering_elem: ElementTree.Element) -> int:
        return self._require_int(can_frame_triggering_elem, 'IDENTIFIER')

    def _load_message_length(self, can_frame_elem: ElementTree.Element) -> int:
        return self._require_int(can_frame_elem, 'FRAME-LENGTH')

    def _load_comments(self, node_elem: ElementTree.Element) -> Comments | None:
        result: Comments = {}

        for l_2_elem in self._get_arxml_children(node_elem, ['DESC', '*L-2']):
            if l_2_elem.text is None:
                continue

            lang = l_2_elem.attrib.get('L')

            # remove leading and trailing white space from each line
            # of multi-line comments
            tmp = [ x.strip() for x in l_2_elem.text.split('\n') ]
            result[lang] = '\n'.join(tmp)

        if len(result) == 0:
            return None

        return result

    def _load_e2e_data_id_from_signal_group(
        self,
        pdu_elem: ElementTree.Element,
        autosar_specifics: AutosarMessageSpecifics,
    ) -> None:

        # the signal group associated with this message
        signal_groups = \
            self._get_arxml_children(pdu_elem,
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
        signal_group_elem = signal_groups[-1]

        trans_props_elem = self._get_child(signal_group_elem, [
                'TRANSFORMATION-I-SIGNAL-PROPSS',
                '*END-TO-END-TRANSFORMATION-I-SIGNAL-PROPS',
                'END-TO-END-TRANSFORMATION-I-SIGNAL-PROPS-VARIANTS',
                'END-TO-END-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL',
            ])

        if trans_props_elem is None:
            return

        profile_name_elem = self._get_child(trans_props_elem, [
            '&TRANSFORMER',
            'TRANSFORMATION-DESCRIPTIONS',
            '*END-TO-END-TRANSFORMATION-DESCRIPTION',
            'PROFILE-NAME',])

        category = None
        if profile_name_elem is not None:
            category = profile_name_elem.text

        did_elems = self._get_arxml_children(trans_props_elem, [
                'DATA-IDS',
                '*DATA-ID'])
        data_ids: list[int] = []
        for did_elem in did_elems:
            data_ids.append(parse_number_string(did_elem.text))

        e2e_props = AutosarEnd2EndProperties()
        e2e_props.category = category
        e2e_props.data_ids = data_ids
        e2e_props.payload_length = self._require_int(pdu_elem, 'LENGTH')
        autosar_specifics.e2e = e2e_props

    def _load_signal(
        self, i_signal_to_i_pdu_mapping_elem: ElementTree.Element, receivers: _SignalReceivers
    ) -> Signal | None:
        """Load given signal and return a signal object.

        """
        i_signal_elem = self._get_i_signal(i_signal_to_i_pdu_mapping_elem)

        if i_signal_elem is None:
            # No I-SIGNAL found, i.e. this i-signal-to-i-pdu-mapping is
            # probably a i-signal group. According to the XSD, I-SIGNAL and
            # I-SIGNAL-GROUP-REF are mutually exclusive...
            return None

        # Get the system signal XML node. This may also be a system signal
        # group, in which case we have to ignore it if the XSD is to be believed.
        # ARXML is great!
        system_signal_elem = self._get_child(i_signal_elem, '&SYSTEM-SIGNAL')

        if system_signal_elem is not None \
           and system_signal_elem.tag != self._ns_tags['SYSTEM-SIGNAL']:
            return None

        # Default values.
        raw_initial: int | float | None = None

        # Name, start position, length and byte order.
        name = self._load_signal_name(i_signal_elem)

        start_position, byte_order = self._load_bit_layout(
            i_signal_to_i_pdu_mapping_elem, 'START-POSITION', 'PACKING-BYTE-ORDER'
        )
        base_type_elem = self._get_sw_base_type(i_signal_elem, system_signal_elem)
        length = self._load_signal_length(i_signal_elem, system_signal_elem, base_type_elem)
        if length is None:
            raise ParseError(f"Signal '{name}' does not specify a length.")

        # Type.
        is_signed, is_float = self._load_signal_type(base_type_elem, system_signal_elem)

        metadata = self._load_system_signal(i_signal_elem, system_signal_elem)

        # loading initial values is way too complicated, so it is the
        # job of a separate method
        initial_string = self._load_arxml_init_value_string(i_signal_elem, system_signal_elem)

        if initial_string is not None:
            try:
                raw_initial = parse_number_string(initial_string, allow_float=is_float)
            except ParseError:
                LOGGER.warning(f'The initial value ("{initial_string}") of signal '
                               f'{name} does not represent a number')

        raw_invalid = self._load_arxml_invalid_value(i_signal_elem, system_signal_elem, is_float)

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
            receivers=receivers.get(i_signal_elem, []).copy(),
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

    def _load_signal_name(self, i_signal_elem: ElementTree.Element) -> str:
        return self._require_text(i_signal_elem, 'SHORT-NAME')

    def _load_bit_layout(
        self, element_elem: ElementTree.Element, position_tag: str, order_tag: str
    ) -> tuple[int, ByteOrder]:
        start = self._require_int(element_elem, position_tag)
        order = self._get_text(element_elem, order_tag)
        if order == 'OPAQUE':
            return convert_opaque_start_position(start), 'big_endian'
        elif order == 'MOST-SIGNIFICANT-BYTE-FIRST':
            return start, 'big_endian'
        else:
            return start, 'little_endian'

    def _load_signal_length(
        self,
        i_signal_elem: ElementTree.Element,
        system_signal_elem: ElementTree.Element | None,
        base_type_elem: ElementTree.Element | None,
    ) -> int | None:
        length = self._get_int(i_signal_elem, 'LENGTH')
        if length is None and not self.autosar_version_newer(4) and system_signal_elem is not None:
            length = self._get_int(system_signal_elem, 'LENGTH')
        if length is None and base_type_elem is not None:
            length = self._get_int(base_type_elem, 'BASE-TYPE-SIZE')
        return length

    def _load_arxml_init_value_string(
        self,
        i_signal_elem: ElementTree.Element | None,
        system_signal_elem: ElementTree.Element | None,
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
            if i_signal_elem is None:
                return None

            return self._load_arxml_init_value_string_helper(i_signal_elem)
        else:
            if system_signal_elem is None:
                return None

            return self._load_arxml_init_value_string_helper(system_signal_elem)

    def _load_arxml_invalid_value(
        self,
        i_signal_elem: ElementTree.Element,
        system_signal_elem: ElementTree.Element | None,
        is_float: bool,
    ) -> int | float | None:
        """Load the invalid value before scaling or resolving named choices."""
        invalid_val_elem = self._get_signal_property(
            i_signal_elem, system_signal_elem, ['INVALID-VALUE'], prefer_network=True
        )
        if invalid_val_elem is None:
            return None

        if self.autosar_version_newer(4):
            val_text = self._resolve_value_specification(
                _first_value_specification(invalid_val_elem),
                context='signal invalid value',
            )
            return None if val_text is None else parse_number_string(val_text, allow_float=is_float)

        literal_elem = self._get_child(invalid_val_elem, ['INTEGER-LITERAL', 'VALUE'])
        if literal_elem is not None:
            return parse_number_string(literal_elem.text)
        boolean = self._get_text(invalid_val_elem, ['BOOLEAN-LITERAL', 'VALUE'])
        return None if boolean is None else boolean.lower().strip() == 'true'

    def _load_arxml_init_value_string_helper(
        self, signal_elem: ElementTree.Element
    ) -> str | None:
        """Helper function for loading the initial value of a signal.

        This function avoids code duplication between loading the
        initial signal value from the ISignal and the
        SystemSignal. (The latter is only supported by AUTOSAR 3.)
        """
        is_ar4 = self.autosar_version_newer(4)
        if is_ar4:
            value_spec_elem = _first_value_specification(signal_elem, self._ns_tags['INIT-VALUE'])
        else:
            ref_elem = signal_elem.find(self._ns_tags['INIT-VALUE-REF'])
            if ref_elem is None:
                return None
            value_spec_elem = self._follow_arxml_reference(
                signal_elem, ref_elem.text, ref_elem.get('DEST'), ref_elem.get('BASE')
            )

        return self._resolve_value_specification(
            value_spec_elem,
            context='signal initial value',
        )

    def _resolve_value_specification(
        self,
        value_spec_elem: ElementTree.Element | None,
        *,
        context: str,
    ) -> str | None:
        is_ar4 = self.autosar_version_newer(4)
        const_value_tag = 'VALUE-SPEC' if is_ar4 else 'VALUE'
        const_ref_tag = self._ns_tags['CONSTANT-REFERENCE']
        visited: set[ElementTree.Element] = set()
        while value_spec_elem is not None and value_spec_elem.tag == const_ref_tag:
            if value_spec_elem in visited:
                raise ParseError(f'Circular CONSTANT-REFERENCE in {context}.')
            visited.add(value_spec_elem)
            constant_elem = self._get_child(value_spec_elem, '&CONSTANT')
            if constant_elem is None:
                return None
            value_spec_elem = _first_value_specification(constant_elem, self._ns_tags[const_value_tag])

        if value_spec_elem is None:
            return None
        if is_ar4 and value_spec_elem.tag != self._ns_tags['NUMERICAL-VALUE-SPECIFICATION']:
            return None
        return self._get_text(value_spec_elem, 'VALUE')

    def _load_signal_unit(
        self,
        i_signal_elem: ElementTree.Element,
        system_signal_elem: ElementTree.Element | None,
        compu_method_elem: ElementTree.Element | None,
    ) -> str | None:
        unit_elem = self._get_signal_property(i_signal_elem, system_signal_elem, ['&UNIT'])

        if unit_elem is None and compu_method_elem is not None:
            unit_elem = self._get_child(compu_method_elem, '&UNIT')

        return self._load_unit_name(unit_elem)

    def _load_unit_name(self, unit_elem: ElementTree.Element | None) -> str | None:
        if unit_elem is None:
            return None

        if unit_elem in self._unit_cache:
            return self._unit_cache[unit_elem]

        name = self._get_text(unit_elem, 'DISPLAY-NAME')
        if not name:
            names = {
                entry_elem.get('L'): ''.join(entry_elem.itertext()).strip()
                for entry_elem in self._get_arxml_children(unit_elem, ['LONG-NAME', '*L-4'])
            }
            name = names.get('FOR-ALL') or names.get('EN') or next(filter(None, names.values()), None)
        unit_text = None if name == 'NoUnit' else name
        self._unit_cache[unit_elem] = unit_text
        return unit_text

    def _load_choice(
        self,
        scale_elem: ElementTree.Element,
        vt_elem: ElementTree.Element,
        *,
        mixed: bool,
    ) -> NamedSignalValue | None:
        lower, upper = self._load_scale_limits(scale_elem)
        if mixed:
            # A single limit denotes a point in a mixed scale.
            if lower is None:
                lower = upper
            elif upper is None:
                upper = lower

        if lower is None or lower != upper:
            message = f'Invalid value specified for enumeration "{vt_elem.text}": [{lower}, {upper}]'
            if not mixed:
                raise ParseError(message)
            LOGGER.warning(message)
            return None
        if not isinstance(lower, int):
            LOGGER.warning('Ignoring non-integer enumeration value %s ("%s")', lower, vt_elem.text)
            return None
        if not vt_elem.text or not vt_elem.text.strip():
            LOGGER.warning('Ignoring enumeration value %s with empty label', lower)
            return None
        return NamedSignalValue(lower, vt_elem.text, self._load_comments(scale_elem))

    def _load_linear_scale(
        self, compu_scale_elem: ElementTree.Element, info: _SystemSignalInfo, category: str
    ) -> None:
        compu_rational_coeffs_elem = \
            self._get_child(compu_scale_elem, 'COMPU-RATIONAL-COEFFS')

        if compu_rational_coeffs_elem is None:
            if category == 'RAT_FUNC':
                LOGGER.warning('Missing RAT_FUNC coefficients; using raw values.')
                return
            factor = 1.0
            offset = 0.0
        else:
            numerators = self._load_coefficients(compu_rational_coeffs_elem, 'COMPU-NUMERATOR', 2)
            denominators = self._load_coefficients(compu_rational_coeffs_elem, 'COMPU-DENOMINATOR', 1)

            if category == 'RAT_FUNC' and (len(numerators) != 2 or len(denominators) != 1):
                LOGGER.warning('Non-linear RAT_FUNC conversion is not supported; using raw values.')
                return

            if len(numerators) != 2:
                raise ParseError(
                    f'Expected 2 numerator values for linear scaling, but '
                    f'got {len(numerators)}.')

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
        lower_limit, upper_limit = self._load_scale_limits(compu_scale_elem)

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

        info.minimum, info.maximum = self._scale_limits(lower_limit, upper_limit, factor, offset)
        info.factor = factor
        info.offset = offset

    @staticmethod
    def _scale_limits(
        lower: float | None, upper: float | None, factor: float, offset: float
    ) -> tuple[float | None, float | None]:
        if factor < 0:
            lower, upper = upper, lower
        return (None if lower is None else lower * factor + offset,
                None if upper is None else upper * factor + offset)

    def _load_coefficients(
        self, compu_rational_coeffs_elem: ElementTree.Element, location: str, expected: int
    ) -> list[int | float]:
        # some tools write an empty element for a coefficient without a value
        coeffs = [
            parse_number_string(v_elem.text, True)
            for v_elem in self._get_arxml_children(compu_rational_coeffs_elem, [location, '*V'])
            if v_elem.text and v_elem.text.strip()
        ]
        # Higher powers with zero coefficients do not change the polynomial.
        while len(coeffs) > expected and coeffs[-1] == 0:
            coeffs.pop()
        return coeffs

    def _load_scale_limits(
        self, compu_scale_elem: ElementTree.Element
    ) -> tuple[int | float | None, int | float | None]:
        # an empty element does not specify a limit
        lower_limit, upper_limit = (
            self._parse_scale_limit(text) if text and text.strip() else None
            for text in (self._get_text(compu_scale_elem, 'LOWER-LIMIT'),
                         self._get_text(compu_scale_elem, 'UPPER-LIMIT'))
        )

        return lower_limit, upper_limit

    @staticmethod
    def _parse_scale_limit(text: str | None) -> int | float:
        # keep "0.0" an integer: text table limits are raw enum values
        limit = parse_number_string(text, allow_float=True)

        if isinstance(limit, float) and limit.is_integer():
            return int(limit)

        return limit

    @staticmethod
    def _clone_choices(choices: Choices | None) -> Choices | None:
        """Return an isolated copy of a signal choices mapping.

        ``NamedSignalValue`` instances and their ``comments`` dicts are
        mutable, so signals sharing a cached ``COMPU-METHOD`` must each receive
        their own copy.
        """
        if choices is None:
            return None
        return OrderedDict(
            (
                k,
                NamedSignalValue(v.value, v.name, dict(v.comments))
                if isinstance(v, NamedSignalValue)
                else v,
            )
            for k, v in choices.items()
        )

    def _load_system_signal(
        self,
        i_signal_elem: ElementTree.Element,
        system_signal_elem: ElementTree.Element | None,
    ) -> _SystemSignalInfo:
        """Load conversion metadata, unit, and comments for a signal, reusing
        cached ``COMPU-METHOD`` results across signals.
        """
        compu_method_elem = self._get_signal_property(i_signal_elem, system_signal_elem, ['&COMPU-METHOD'])

        info = _SystemSignalInfo(
            unit=self._load_signal_unit(i_signal_elem, system_signal_elem, compu_method_elem),
            comments=(None if system_signal_elem is None
                      else self._load_comments(system_signal_elem)),
        )
        if compu_method_elem is not None:
            # Reuse parsed COMPU-METHOD metadata across signals. Storing
            # info.choices directly on miss avoids cloning unshared methods
            # (nothing mutates choices during load()); subsequent hits clone.
            cached_cm = self._compu_method_cache.get(compu_method_elem)
            if cached_cm is not None:
                info.minimum, info.maximum, info.factor, info.offset, cached_choices = cached_cm
                info.choices = self._clone_choices(cached_choices)
            else:
                self._load_compu_method(compu_method_elem, info)
                self._compu_method_cache[compu_method_elem] = (
                    info.minimum,
                    info.maximum,
                    info.factor,
                    info.offset,
                    info.choices,
                )

        if not self.autosar_version_newer(4) and (info.minimum is None or info.maximum is None or info.unit is None):
            constr_elem = self._get_signal_property(i_signal_elem, system_signal_elem, ['&DATA-CONSTR'])
            if constr_elem is not None:
                self._load_ar3_data_constr(constr_elem, info)
        return info

    def _load_compu_method(self, compu_method_elem: ElementTree.Element, info: _SystemSignalInfo) -> None:
        # Some tools omit the category. The mixed one covers both kinds of scales.
        category = self._get_text(compu_method_elem, 'CATEGORY') or 'SCALE_LINEAR_AND_TEXTTABLE'
        if category == 'IDENTICAL':
            return
        mixed = category == 'SCALE_LINEAR_AND_TEXTTABLE'
        if mixed or category == 'TEXTTABLE':
            info.choices = OrderedDict()
        elif category not in ('LINEAR', 'SCALE_LINEAR', 'RAT_FUNC'):
            LOGGER.debug('Compu method category %s is not yet implemented.', category)
            return

        linear_scale_elem = None
        for scale_elem in self._get_arxml_children(
            compu_method_elem, ['COMPU-INTERNAL-TO-PHYS', 'COMPU-SCALES', '*COMPU-SCALE']
        ):
            if info.choices is not None:
                vt_elem = (self._get_child(scale_elem, ['COMPU-CONST', 'VT']) if mixed
                           else self._require_child(scale_elem, ['COMPU-CONST', 'VT']))
                if vt_elem is not None:
                    choice = self._load_choice(scale_elem, vt_elem, mixed=mixed)
                    if choice is not None:
                        info.choices[choice.value] = choice
                    continue

            if linear_scale_elem is not None:
                if category in ('SCALE_LINEAR', 'RAT_FUNC'):
                    LOGGER.warning('Piecewise %s conversion is not supported; using raw values.', category)
                    return
                raise ParseError(f'Multiple linear scales are not supported for {category}.')
            linear_scale_elem = scale_elem

        if linear_scale_elem is not None:
            self._load_linear_scale(linear_scale_elem, info, category)
        if mixed and not info.choices:
            info.choices = None

    def _load_ar3_data_constr(
        self, constr_elem: ElementTree.Element, info: _SystemSignalInfo
    ) -> None:
        rules = self._get_arxml_children(constr_elem, ['DATA-CONSTR-RULES', '*DATA-CONSTR-RULE'])
        # Fill each missing bound independently, preferring physical limits.
        for tag in ('PHYS-CONSTRS', 'INTERNAL-CONSTRS'):
            for limits_elem in self._get_arxml_children(rules, tag):
                if tag == 'PHYS-CONSTRS' and info.unit is None:
                    info.unit = self._load_unit_name(self._get_child(limits_elem, '&UNIT'))
                if info.minimum is not None and info.maximum is not None:
                    continue
                lower, upper = self._load_scale_limits(limits_elem)
                if tag == 'INTERNAL-CONSTRS':
                    lower, upper = self._scale_limits(lower, upper, info.factor, info.offset)
                if info.minimum is None:
                    info.minimum = lower
                if info.maximum is None:
                    info.maximum = upper

    def _load_signal_type(
        self,
        base_type_elem: ElementTree.Element | None,
        system_signal_elem: ElementTree.Element | None,
    ) -> tuple[bool, bool]:
        if base_type_elem is not None:
            cached = self._base_type_cache.get(base_type_elem)
            if cached is not None:
                return cached
            encoding_elem = self._get_child(base_type_elem, 'BASE-TYPE-ENCODING')
            if encoding_elem is not None:
                encoding_text = (encoding_elem.text or '').strip()
                # As in AUTOSAR 4, approximate 1C and SM as two's complement.
                result = (encoding_text in ('2C', '1C', 'SM'), encoding_text == 'IEEE754')
                self._base_type_cache[base_type_elem] = result
                return result
            if self.autosar_version_newer(4):
                # Only cache missing BASE-TYPE-ENCODING for AUTOSAR 4;
                # AUTOSAR 3 falls back to the signal-specific DATA-TYPE below.
                self._base_type_cache[base_type_elem] = (False, False)
                return False, False

        if not self.autosar_version_newer(4) and system_signal_elem is not None:
            data_type_elem = self._get_child(system_signal_elem, '&DATA-TYPE')
            if data_type_elem is not None:
                if data_type_elem.tag == self._ns_tags['REAL-TYPE']:
                    return False, True
                if data_type_elem.tag == self._ns_tags['INTEGER-TYPE']:
                    lower = self._get_text(data_type_elem, 'LOWER-LIMIT')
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

        if base_elem not in self._node_to_arxml_path:
            self._populate_all_node_paths()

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
            test_elem = self._arxml_path_to_node.get(test_path)
            if test_elem is not None \
               and test_elem.tag != self._ns_tags['AR-PACKAGE']:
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
        result_elem = self._arxml_path_to_node.get(arxml_path)

        if (
            result_elem is not None
            and dest_tag_name is not None
            and result_elem.tag != self._ns_tags[dest_tag_name]
        ):
            # the reference could be resolved but it lead to a node of
            # unexpected kind
            return None

        return result_elem


    def _populate_all_node_paths(self) -> None:
        """Populate ``_node_to_arxml_path`` for unnamed XML elements on demand.

        ``_create_arxml_reference_dicts()`` only records named elements because
        most ARXML files use absolute references and ~90% of XML elements are
        unnamed. This fallback runs only when a relative reference originates
        from an unnamed element, reusing the already-indexed paths for named
        elements.
        """
        node_to_arxml_path = self._node_to_arxml_path
        stack: list[tuple[ElementTree.Element, str]] = [(self._root_elem, '')]
        while stack:
            node_elem, elem_path = stack.pop()
            named_path = node_to_arxml_path.get(node_elem)
            if named_path is not None:
                elem_path = named_path
            else:
                node_to_arxml_path[node_elem] = elem_path

            for child_elem in node_elem:
                if len(child_elem):
                    stack.append((child_elem, elem_path))
                else:
                    node_to_arxml_path[child_elem] = elem_path

    def _create_arxml_reference_dicts(self) -> None:
        """Index ARXML paths, package reference bases, and ECU ports in a
        single iterative pass over the XML tree.

        Uses an explicit stack (avoiding ElementPath ``.find()`` overhead and
        preventing a self-referencing closure cycle from retaining the
        ElementTree) and records only named elements in ``_node_to_arxml_path``
        unless relative references trigger ``_populate_all_node_paths()``.
        """
        node_to_arxml_path: dict[ElementTree.Element, str] = {}
        arxml_path_to_node: dict[str, ElementTree.Element] = {}
        package_default_refbase_path: dict[str, str] = {}
        # given a package name, produce a refbase label to ARXML path dictionary
        package_refbase_paths: dict[str, dict[str, str]] = {}
        port_to_ecu_name: dict[ElementTree.Element, str] = {}
        self._node_to_arxml_path = node_to_arxml_path
        self._arxml_path_to_node = arxml_path_to_node
        self._package_default_refbase_path = package_default_refbase_path
        self._package_refbase_paths = package_refbase_paths
        self._port_to_ecu_name = port_to_ecu_name

        ns_tags = self._ns_tags
        short_name_tag = ns_tags['SHORT-NAME']
        ar_package_tag = ns_tags['AR-PACKAGE']
        refbase_tag = ns_tags['REFERENCE-BASE']
        port_tags = {
            ns_tags['FRAME-PORT'],
            ns_tags['I-PDU-PORT'],
            ns_tags['I-SIGNAL-PORT'],
        }
        if not self.autosar_version_newer(4):
            port_tags.add(ns_tags['SIGNAL-PORT'])
        ecu_instance_tag = ns_tags['ECU-INSTANCE']
        leaf_tags = port_tags | {ar_package_tag, refbase_tag}
        # AUTOSAR subtrees that never contain packages, ports,
        # reference bases, or CAN-referenced elements.
        skip_tags = {
            ns_tags[tag]
            for tag in (
                'ADMIN-DATA',
                'DESC',
                'LONG-NAME',
                'INTRODUCTION',
                'SW-DATA-DEF-PROPS-VARIANTS',
                'NETWORK-REPRESENTATION-PROPS',
                'PHYSICAL-PROPS',
                'INIT-VALUE',
                'NUMERICAL-VALUE-SPECIFICATION',
                'FIBEX-ELEMENT-REF-CONDITIONAL',
                'I-SIGNAL-TRIGGERING-REF-CONDITIONAL',
                'I-SIGNAL-PORT-REFS',
                'COMPU-INTERNAL-TO-PHYS',
                'DATA-CONSTR-RULES',
            )
        }

        # Iterative traversal avoids recursion overhead and avoids a
        # self-referencing closure cycle that would keep the ElementTree alive
        # until cyclic GC runs.
        stack: list[tuple[ElementTree.Element, str, str, str | None]] = [
            (self._root_elem, '', '', None)
        ]

        while stack:
            node_elem, elem_path, cur_package_path, cur_ecu_name = stack.pop()

            # Check if a SHORT-NAME child is attached to the current element.
            # Per XSD it is the first child; fall back to scanning children.
            short_name: str | None = None
            if len(node_elem):
                if node_elem[0].tag == short_name_tag:
                    short_name = node_elem[0].text
                else:
                    for child_elem in node_elem:
                        if child_elem.tag == short_name_tag:
                            short_name = child_elem.text
                            break

            tag = node_elem.tag

            # elements without a usable name cannot be referenced
            if short_name is not None and short_name.strip():
                elem_path = f'{elem_path}/{short_name}'

                if elem_path in arxml_path_to_node:
                    raise ParseError(f"File contains multiple elements with "
                                     f"path '{elem_path}'")

                arxml_path_to_node[elem_path] = node_elem
                node_to_arxml_path[node_elem] = elem_path
            elif tag == ar_package_tag:
                raise ParseError(f"AR-PACKAGE without SHORT-NAME under "
                                 f"'{elem_path}'.")

            # if the current element is a package, update the ARXML
            # package path
            if tag == ar_package_tag:
                cur_package_path = elem_path
            elif tag == ecu_instance_tag:
                cur_ecu_name = (short_name or '').strip() or None
            elif tag in port_tags and cur_ecu_name is not None:
                port_to_ecu_name[node_elem] = cur_ecu_name
            elif tag == refbase_tag:
                # handle reference bases (for relative references)
                refbase_name = self._require_text(
                    node_elem, 'SHORT-LABEL').strip()
                refbase_path = self._require_text(
                    node_elem, 'PACKAGE-REF').strip()

                is_default = node_elem.findtext(ns_tags['IS-DEFAULT'], '').strip().lower() == 'true'

                current_default_refbase_path = \
                    package_default_refbase_path.get(cur_package_path)

                if is_default and current_default_refbase_path is not None:
                    raise ParseError(f'Multiple default reference bases bases '
                                     f'specified for package '
                                     f'"{cur_package_path}".')
                elif is_default:
                    package_default_refbase_path[cur_package_path] = \
                        refbase_path

                is_global = node_elem.findtext(ns_tags['IS-GLOBAL'], '').strip().lower() == 'true'

                if is_global:
                    raise NotImplementedError(f'Non-canonical relative references are '
                                              f'not yet supported.')

                # ensure that a dictionary for the refbases of the package exists
                if cur_package_path not in package_refbase_paths:
                    package_refbase_paths[cur_package_path] = {}
                elif refbase_name in package_refbase_paths[cur_package_path]:
                    raise ParseError(f'Package "{cur_package_path}" specifies '
                                     f'multiple reference bases named '
                                     f'"{refbase_name}".')
                package_refbase_paths[cur_package_path][refbase_name] = \
                    refbase_path

            # Push children in reverse so the stack pops in document order.
            # Leaf elements cannot have a SHORT-NAME and can be skipped unless
            # they still require validation (empty AR-PACKAGE / REFERENCE-BASE)
            # or ECU port mapping.
            for child_elem in reversed(node_elem):
                if (len(child_elem) and child_elem.tag not in skip_tags) or child_elem.tag in leaf_tags:
                    stack.append((child_elem, elem_path, cur_package_path, cur_ecu_name))

    def _resolve_ref_child(
        self,
        base_elem: ElementTree.Element,
        child_elem: ElementTree.Element,
        raw_tag: str,
    ) -> ElementTree.Element:
        """Follow a ``*-REF`` child element to its target node, raising
        ``ParseError`` if the reference is dangling or has an unexpected DEST.
        """
        resolved_elem = self._follow_arxml_reference(
            base_elem=base_elem,
            arxml_path=child_elem.text,
            dest_tag_name=child_elem.attrib.get('DEST'),
            refbase_name=child_elem.attrib.get('BASE'),
        )
        if resolved_elem is None:
            raise ParseError(
                f'Encountered dangling reference '
                f'{raw_tag.lstrip("*&")}-REF of type '
                f'"{child_elem.attrib.get("DEST")}": '
                f'{child_elem.text}'
            )
        return resolved_elem

    def _get_arxml_children(
        self,
        base_elem: _BaseElements,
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

        if base_elem is None:
            raise ParseError(
                'Cannot retrieve a child element of a non-existing node!')

        # make sure that the children_location is a list. for convenience we
        # also allow it to be a string. In this case we take it that a
        # direct child node needs to be found.
        if isinstance(children_location, str):
            children_location = [children_location]

        # make sure that the base elements are iterable. for
        # convenience we also allow it to be an individiual node.
        base_elems: list[ElementTree.Element] = (
            [base_elem]
            if isinstance(base_elem, ElementTree.Element)
            else base_elem
        )

        tag_cache = self._tag_cache

        for raw_tag in children_location:

            if not base_elems:
                return [] # the base elements left are the empty set...

            child_tag, ref_tag, is_nodeset = tag_cache[raw_tag]

            # traverse the specified path one level deeper
            result: list[ElementTree.Element] = []

            for cur_base_elem in base_elems:
                found_count = 0

                for child_elem in cur_base_elem:
                    actual_tag = child_elem.tag
                    if actual_tag == child_tag:
                        matched_elem = child_elem
                    elif actual_tag == ref_tag:
                        matched_elem = self._resolve_ref_child(cur_base_elem, child_elem, raw_tag)
                    else:
                        continue

                    found_count += 1
                    if not is_nodeset and found_count > 1:
                        raise ParseError(
                            f'Encountered a non-unique child node '
                            f'of type {raw_tag.lstrip("*&")} which ought to '
                            f'be unique'
                        )
                    result.append(matched_elem)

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
        child_elem = self._get_child(base_elem, child_location)
        if child_elem is None:
            raise ParseError(f'Missing required ARXML child {child_location}.')
        return child_elem

    def _get_text(
        self,
        base_elem: _BaseElements,
        child_location: str | list[str],
    ) -> str | None:
        child_elem = self._get_child(base_elem, child_location)
        return child_elem.text if child_elem is not None else None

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
        child_elem = self._get_child(base_elem, child_location)
        return parse_number_string(_element_text(child_elem)) if child_elem is not None else None

    def _require_int(
        self,
        base_elem: _BaseElements,
        child_location: str | list[str],
    ) -> int:
        return parse_number_string(
            self._require_text(base_elem, child_location)
        )

    def _get_can_frame(
        self, can_frame_triggering_elem: ElementTree.Element
    ) -> ElementTree.Element | None:
        return self._get_child(can_frame_triggering_elem, '&FRAME')

    def _get_i_signal(
        self, i_signal_to_i_pdu_mapping_elem: ElementTree.Element
    ) -> ElementTree.Element | None:
        if self.autosar_version_newer(4):
            return self._get_child(i_signal_to_i_pdu_mapping_elem, '&I-SIGNAL')
        else:
            return self._get_child(i_signal_to_i_pdu_mapping_elem, '&SIGNAL')

    def _get_pdu(
        self, can_frame_elem: ElementTree.Element
    ) -> ElementTree.Element | None:
        return self._get_child(can_frame_elem,
                               [
                                   'PDU-TO-FRAME-MAPPINGS',
                                   '*PDU-TO-FRAME-MAPPING',
                                   '&PDU'
                               ])

    def _get_pdu_path(self, can_frame_elem: ElementTree.Element) -> str | None:
        pdu_ref_elem = self._get_child(can_frame_elem,
                                  [
                                      'PDU-TO-FRAME-MAPPINGS',
                                      '*PDU-TO-FRAME-MAPPING',
                                      'PDU-REF'
                                  ])
        if pdu_ref_elem is not None:
            return self._get_absolute_arxml_path(pdu_ref_elem,
                                                 pdu_ref_elem.text,
                                                 pdu_ref_elem.attrib.get('BASE'))

        return None

    def _get_signal_property(
        self,
        i_signal_elem: ElementTree.Element,
        system_signal_elem: ElementTree.Element | None,
        location: list[str],
        *,
        prefer_network: bool = False,
    ) -> ElementTree.Element | None:
        """Get a data definition property of a signal.

        AUTOSAR 3 stores properties on the system signal's data type.
        In AUTOSAR 4 the property can be part of the physical representation of the
        system signal or of the network representation of the I-signal.
        If both specify it, the physical representation is used unless
        prefer_network is True.
        """
        if not self.autosar_version_newer(4):
            if system_signal_elem is None:
                return None
            return self._get_child(system_signal_elem, ['&DATA-TYPE', 'SW-DATA-DEF-PROPS', *location])

        network = (i_signal_elem, 'NETWORK-REPRESENTATION-PROPS')
        physical = (system_signal_elem, 'PHYSICAL-PROPS')
        for owner_elem, props in ((network, physical) if prefer_network else (physical, network)):
            if owner_elem is None:
                continue

            res_elem = self._get_child(owner_elem,
                                       [
                                           props,
                                           'SW-DATA-DEF-PROPS-VARIANTS',
                                           '*SW-DATA-DEF-PROPS-CONDITIONAL',
                                           *location
                                       ])
            if res_elem is not None:
                return res_elem

        return None

    def _get_sw_base_type(
        self,
        i_signal_elem: ElementTree.Element,
        system_signal_elem: ElementTree.Element | None,
    ) -> ElementTree.Element | None:
        if self.autosar_version_newer(4):
            # The physical data type need not match the wire representation.
            return self._get_signal_property(i_signal_elem, None, ['&BASE-TYPE'])

        base_type_elem = self._get_signal_property(
            i_signal_elem, system_signal_elem, ['&BASE-TYPE']
        )
        visited: set[ElementTree.Element] = set()
        while base_type_elem is not None:
            if base_type_elem in visited:
                raise ParseError('Circular BASE-TYPE-REF in signal data type.')
            visited.add(base_type_elem)
            target_elem = self._get_child(base_type_elem, '&BASE-TYPE')
            if target_elem is None:
                break
            base_type_elem = target_elem
        return base_type_elem
