__all__ = ["AutosarBusSpecifics", "AutosarDatabaseSpecifics",
           "AutosarEnd2EndProperties", "AutosarMessageSpecifics",
           "AutosarNodeSpecifics", "AutosarSecOCProperties", "load_string"]

import gc
import re
from xml.etree import ElementTree

from cantools.database.can.internal_database import InternalDatabase

from ....errors import ParseError
from ....utils import sort_signals_by_start_bit, type_sort_signals
from .bus_specifics import AutosarBusSpecifics
from .database_specifics import AutosarDatabaseSpecifics
from .ecu_extract_loader import EcuExtractLoader
from .end_to_end_properties import AutosarEnd2EndProperties
from .message_specifics import AutosarMessageSpecifics
from .node_specifics import AutosarNodeSpecifics
from .secoc_properties import AutosarSecOCProperties
from .system_loader import SystemLoader


def is_ecu_extract(root_elem: ElementTree.Element) -> bool:
    """Given the root object of an ARXML file's ElementTree,
    determine if the file represents an ECU extract.

    If it is not, it probably represents a system. Be aware that
    currently loading ECU extracts is only supported for AUTOSAR 4.
    """

    ecuc_value_collection_xpath = \
        './ns:AR-PACKAGES' + \
        '/ns:AR-PACKAGE' + \
        '/ns:ELEMENTS' + \
        '/ns:ECUC-VALUE-COLLECTION'

    namespaces = { 'ns': 'http://autosar.org/schema/r4.0' }

    ecuc_value_collection_elem = \
        root_elem.find(ecuc_value_collection_xpath, namespaces)

    return ecuc_value_collection_elem is not None

def load_string(string:str,
                strict:bool=True,
                sort_signals:type_sort_signals=sort_signals_by_start_bit) \
            -> InternalDatabase:
    """Parse given ARXML format string.

    """

    gc_was_enabled = gc.isenabled()
    if gc_was_enabled:
        gc.disable()

    root_elem: ElementTree.Element | None = None
    try:
        try:
            root_elem = ElementTree.fromstring(string)
        except ElementTree.ParseError as e:
            raise ParseError(str(e)) from e

        m = re.match(r'{(.*)}AUTOSAR', root_elem.tag)
        if not m:
            raise ParseError(f"No XML namespace specified or illegal root tag name '{root_elem.tag}'")
        xml_namespace = m.group(1)

        # Should be replaced with a validation using the XSD file.
        recognized_namespace = False
        if re.match(r'http://autosar.org/schema/r(4.*)', xml_namespace) \
           or re.match(r'http://autosar.org/(3.*)', xml_namespace) \
           or re.match(r'http://autosar.org/(.*)\.DAI\.[0-9]', xml_namespace):
            recognized_namespace = True

        if not recognized_namespace:
            raise ParseError(f"Unrecognized XML namespace '{xml_namespace}'")

        if is_ecu_extract(root_elem):
            expected_root = f'{{{xml_namespace}}}AUTOSAR'
            if root_elem.tag != expected_root:
                raise ParseError(f'Expected root element tag {expected_root}, '
                                 f'but got {root_elem.tag}.')

            return EcuExtractLoader(root_elem, strict, sort_signals).load()
        else:
            return SystemLoader(root_elem, strict, sort_signals).load()
    finally:
        # Release the acyclic ElementTree before re-enabling GC to avoid
        # scanning hundreds of thousands of short-lived Element objects.
        del root_elem
        if gc_was_enabled:
            gc.enable()
