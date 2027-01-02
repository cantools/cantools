
import decimal
import logging
import math
import os
import pickle
import re
import shutil
import subprocess
import sys
import tempfile
import timeit
import unittest.mock
import warnings
from collections import OrderedDict, namedtuple
from contextlib import chdir
from copy import deepcopy
from io import StringIO
from itertools import product
from pathlib import Path
from xml.etree import ElementTree

import bitstruct  # type: ignore[import-untyped, unused-ignore]
import pytest
from parameterized import parameterized  # type: ignore

import cantools.autosar
import cantools.database
from cantools.database import Message, Signal
from cantools.database.can.formats import arxml, dbc, kcd, sym
from cantools.database.can.formats.arxml.message_specifics import (
    AutosarMessageSpecifics,
)
from cantools.database.can.formats.arxml.system_loader import SystemLoader
from cantools.database.can.formats.dbc import dbc_loader
from cantools.database.can.formats.dbc.dbc_writer import LongNamesConverter
from cantools.database.conversion import BaseConversion
from cantools.database.diagnostics.formats import cdd
from cantools.database.errors import (
    DecodeError,
    EncodeError,
    Error,
    ParseError,
    UnsupportedDatabaseFormatError,
)
from cantools.database.namedsignalvalue import NamedSignalValue
from cantools.database.utils import (
    _compile_bitstruct,
    sort_choices_by_value,
    sort_signals_by_name,
)


class CanToolsDatabaseTest(unittest.TestCase):

    maxDiff = None

    cache_dir = '__cache_dir'

    def assertEqualChoicesDictHelper_(self, have, expect):
        if have.keys() != expect.keys():
            raise AssertionError(f'keys differ: {have} != {expect}')

        for key in have:
            self.assertEqual(str(have[key]), str(expect[key]))

    def assertEqualChoicesDict(self, have, expect):
        if have.keys() != expect.keys():
            raise AssertionError(f'keys differ: {have.keys()} != {expect.keys()}')

        for key in have:
            self.assertEqualChoicesDictHelper_(have[key], expect[key])

    def assert_dbc_dump(self, db, filename):
        actual_str = db.as_dbc_string()
        dumped_db = cantools.database.load_string(actual_str)

        with open(filename, 'rb') as fin:
            expected_str = fin.read().decode('cp1252')
            expected_db = cantools.database.load_string(expected_str)

        diff = "\n".join(map(str, expected_db._differences(dumped_db)))
        self.assertTrue(len(diff) == 0, diff)

    def tearDown(self):
        if os.path.exists(self.cache_dir):
            shutil.rmtree(self.cache_dir)


    def test_vehicle(self):
        filename = 'tests/files/dbc/vehicle.dbc'
        db = cantools.database.load_file(filename)
        self.assertEqual(len(db.nodes), 1)
        self.assertEqual(db.nodes[0].name, 'UnusedNode')
        self.assertEqual(len(db.messages), 217)
        self.assertEqual(db.messages[216].protocol, None)
        self.assertEqual(db.messages[216].name, 'RT_SB_Gyro_Rates')
        self.assertEqual(db.messages[216].frame_id, 155872546)
        self.assertEqual(db.messages[216].senders, [])
        self.assertEqual(str(db.messages[0]),
                         "message('RT_SB_INS_Vel_Body_Axes', 0x9588322, True, 8, None)")
        self.assertEqual(repr(db.messages[0].signals[0]),
                         "signal('Validity_INS_Vel_Forwards', 0, 1, 'little_endian', "
                         "False, 0, 1, 0, 0, 1, 'None', False, None, None, None, {None: 'Valid when "
                         "bit is set, invalid when bit is clear.'})")
        self.assertEqual(db.messages[0].signals[0].initial, 0)
        self.assertEqual(db.messages[0].signals[0].receivers, [])
        self.assertEqual(db.messages[0].cycle_time, None)
        self.assertEqual(db.messages[0].send_type, None)
        self.assertEqual(repr(db.nodes[0]), "node('UnusedNode', None)")
        i = 0

        for message in db.messages:
            for signal in message.signals:
                if signal.choices is not None:
                    i += 1

        self.assertEqual(i, 15)
        self.assert_dbc_dump(db, filename)

    def test_dbc_signal_initial_value(self):
        filename = 'tests/files/dbc/vehicle.dbc'
        db = cantools.database.load_file(filename)

        message = db.get_message_by_name('RT_IMU06_Accel')

        signal = message.get_signal_by_name('Validity_Accel_Longitudinal')
        self.assertEqual(signal.initial, None)
        self.assertEqual(
            repr(signal),
            "signal('Validity_Accel_Longitudinal', 0, 1, 'little_endian', False, "
            "None, 1, 0, None, None, 'None', False, None, None, None, {None: 'Valid when bit is "
            "set, invalid when bit is clear.'})")

        signal = message.get_signal_by_name('Validity_Accel_Lateral')
        self.assertEqual(signal.raw_initial, 1)
        self.assertEqual(signal.initial, 1)

        signal = message.get_signal_by_name('Validity_Accel_Vertical')
        self.assertEqual(signal.raw_initial, 0)
        self.assertEqual(signal.initial, 0)

        signal = message.get_signal_by_name('Accuracy_Accel')
        self.assertEqual(signal.raw_initial, 127)
        self.assertEqual(signal.initial, 127)

        signal = message.get_signal_by_name('Accel_Longitudinal')
        self.assertEqual(signal.raw_initial, 32767)
        self.assertEqual(signal.initial, 32.767)
        self.assertEqual(
            repr(signal),
            "signal('Accel_Longitudinal', 16, 16, 'little_endian', True, 32767, "
            "0.001, 0, -65, 65, 'g', False, None, None, None, {None: 'Longitudinal "
            "acceleration.  This is positive when the vehicle accelerates in a "
            "forwards direction.'})")

        signal = message.get_signal_by_name('Accel_Lateral')
        self.assertEqual(signal.raw_initial, -30000)
        self.assertEqual(signal.initial, -30.0)

        signal = message.get_signal_by_name('Accel_Vertical')
        self.assertEqual(signal.raw_initial, 16120)
        self.assertEqual(signal.initial, 16.120)

        # GenSigStartValue is INT in vehicle.dbc, so no float literal
        self.assertIn('BA_ "GenSigStartValue" SG_ 2303355937 Accuracy_Accel 127;',
                      db.as_dbc_string())

    def test_dbc_gensigstartval_from_raw_initial(self):
        sig = Signal(name='s', start=0, length=8, raw_initial=47)
        msg = Message(frame_id=0x42, name='m', length=8, signals=[sig])
        expected_db = cantools.database.Database(messages=[msg])

        # without a definition in the database, the FLOAT fallback is used
        self.assertIn('BA_ "GenSigStartValue" SG_ 66 s 47.0;',
                      expected_db.as_dbc_string())

        actual_db = cantools.database.Database()
        actual_db.add_dbc_string(expected_db.as_dbc_string())

        self.assertEqual(
            actual_db.get_message_by_name('m').get_signal_by_name('s').raw_initial,
            sig.raw_initial)

    def test_dbc_dump_spn(self):
        sig = Signal(name='s', start=0, length=8, spn=190)
        msg = Message(frame_id=0x42, name='m', length=8, signals=[sig])
        expected_db = cantools.database.Database(messages=[msg])

        actual_db = cantools.database.Database()
        actual_db.add_dbc_string(expected_db.as_dbc_string())

        self.assertEqual(
            actual_db.get_message_by_name('m').get_signal_by_name('s').spn,
            sig.spn)

        # changed SPNs of a loaded database are dumped as well
        db = cantools.database.load_file('tests/files/dbc/j1939.dbc')
        db.messages[0].signals[0].spn = 1234
        db.messages[1].signals[0].spn = 4321
        db = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(db.messages[0].signals[0].spn, 1234)
        self.assertEqual(db.messages[1].signals[0].spn, 4321)


    def test_dbc_vframeformat_without_default(self):
        # VFrameFormat is defined but has no BA_DEF_DEF_ default, and the
        # message does not set it. The frame format must fall back to None
        # instead of raising UnboundLocalError.
        dbc = '''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 8 Node
 SG_ S : 0|8@1+ (1,0) [0|255] "" Node
BA_DEF_ BO_ "VFrameFormat" ENUM "StandardCAN","ExtendedCAN","J1939PG";
'''
        db = cantools.database.load_string(dbc, database_format='dbc')
        self.assertFalse(db.messages[0].is_fd)

    def test_motohawk(self):
        filename = 'tests/files/dbc/motohawk.dbc'

        with open(filename) as fin:
            db = cantools.database.load(fin)

        self.assertEqual(db.buses, [])
        self.assertEqual(len(db.nodes), 2)
        self.assertEqual(db.nodes[0].name, 'PCM1')
        self.assertEqual(db.nodes[1].name, 'FOO')
        self.assertEqual(len(db.messages), 1)
        self.assertEqual(db.messages[0].bus_name, None)
        self.assertEqual(len(db.messages[0].signals[2].receivers), 2)
        self.assertEqual(db.messages[0].signals[2].receivers[0], 'PCM1')
        self.assertEqual(db.messages[0].signals[2].receivers[1], 'FOO')
        self.assertEqual(db.messages[0].signals[1].receivers, [])

        self.assert_dbc_dump(db, filename)

    def test_emc32(self):
        db = cantools.database.Database()

        with open('tests/files/dbc/emc32.dbc') as fin:
            db.add_dbc(fin)

        self.assertEqual(len(db.nodes), 1)
        self.assertEqual(db.nodes[0].name, 'EMV_Statusmeldungen')
        self.assertEqual(len(db.messages), 1)
        self.assertEqual(db.messages[0].signals[0].name, 'EMV_Aktion_Status_3')
        self.assertEqual(len(db.messages[0].signals[0].receivers), 1)
        self.assertEqual(db.messages[0].signals[1].name, 'EMV_Aktion_Status_4')
        self.assertEqual(len(db.messages[0].signals[1].receivers), 0)

        self.assertEqual(len(db.dbc.environment_variables), 17)
        env_var_1 = db.dbc.environment_variables['EMC_Azimuth']
        self.assertEqual(env_var_1.name, 'EMC_Azimuth')
        self.assertEqual(env_var_1.env_type, 1)
        self.assertEqual(env_var_1.minimum, -180)
        self.assertEqual(env_var_1.maximum, 400)
        self.assertEqual(env_var_1.unit, 'deg')
        self.assertEqual(env_var_1.initial_value, 0)
        self.assertEqual(env_var_1.env_id, 12)
        self.assertEqual(env_var_1.access_type, 'DUMMY_NODE_VECTOR0')
        self.assertEqual(env_var_1.access_node, 'Vector__XXX')
        self.assertEqual(env_var_1.comment, 'Elevation Head')
        self.assertEqual(
            repr(env_var_1),
            "environment_variable('EMC_Azimuth', 1, -180, 400, 'deg', 0, 12,"
            " 'DUMMY_NODE_VECTOR0', 'Vector__XXX', 'Elevation Head')")

        env_var_2 = db.dbc.environment_variables['EMC_TrdPower']
        self.assertEqual(env_var_2.name, 'EMC_TrdPower')
        self.assertEqual(env_var_2.comment, None)
        #
        # Test setters
        env_var_2.env_type = 1
        env_var_2.minimum = -180
        env_var_2.maximum = 400
        env_var_2.unit = 'deg'
        env_var_2.initial_value = 0
        env_var_2.env_id = 12
        env_var_2.access_type = 'DUMMY_NODE_VECTOR0'
        env_var_2.access_nodes = ['Vector__XXX']
        env_var_2.comment = 'Elevation Head'
        self.assertEqual(env_var_2.env_type, 1)
        self.assertEqual(env_var_2.minimum, -180)
        self.assertEqual(env_var_2.maximum, 400)
        self.assertEqual(env_var_2.unit, 'deg')
        self.assertEqual(env_var_2.initial_value, 0)
        self.assertEqual(env_var_2.env_id, 12)
        self.assertEqual(env_var_2.access_type, 'DUMMY_NODE_VECTOR0')
        self.assertEqual(env_var_2.access_node, 'Vector__XXX')
        self.assertEqual(env_var_2.comment, 'Elevation Head')
        self.assertEqual(
            repr(env_var_2),
            "environment_variable('EMC_TrdPower', 1, -180, 400, 'deg', 0, 12,"
            " 'DUMMY_NODE_VECTOR0', 'Vector__XXX', 'Elevation Head')")

    def test_environment_variable_multiple_access_nodes(self):
        filename = 'tests/files/dbc/environment_variable_multiple_access_nodes.dbc'
        db = cantools.database.load_file(filename)

        single = db.dbc.environment_variables['SingleNode']
        self.assertEqual(single.access_nodes, ['NodeA'])

        # A single node is not lossy, so it does not warn.
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            self.assertEqual(single.access_node, 'NodeA')

        multiple = db.dbc.environment_variables['MultipleNodes']
        self.assertEqual(multiple.access_nodes, ['NodeA', 'NodeB', 'NodeC'])

        # The singular attribute is lossy here, so it warns.
        with self.assertWarns(UserWarning):
            self.assertEqual(multiple.access_node, 'NodeA')

        # The access nodes survive a dump/load round trip.
        dumped_db = cantools.database.load_string(db.as_dbc_string())
        self.assertEqual(
            dumped_db.dbc.environment_variables['MultipleNodes'].access_nodes,
            ['NodeA', 'NodeB', 'NodeC'])

        # The singular setter is deprecated but still works.
        with self.assertWarns(DeprecationWarning):
            multiple.access_node = 'NodeB'
        self.assertEqual(multiple.access_nodes, ['NodeB'])

    def test_foobar(self):
        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/foobar.dbc')

        self.assertEqual(len(db.nodes), 4)
        self.assertEqual(db.version, '2.0')
        self.assertEqual(
            repr(db),
            "version('2.0')\n"
            "\n"
            "node('FOO', None)\n"
            "node('BAR', 'fam \"1\"')\n"
            "node('FIE', None)\n"
            "node('FUM', None)\n"
            "\n"
            "message('Foo', 0x12330, True, 8, {None: 'Foo.'})\n"
            "  signal('Foo', 0, 12, 'big_endian', True, None, 0.01, "
            "250, 229.53, 270.47, 'degK', False, None, None, None, None)\n"
            "  signal('Bar', 24, 32, 'big_endian', True, None, 0.1, "
            "0, 0, 5, 'm', False, None, None, None, {None: 'Bar.'})\n"
            "\n"
            "message('Fum', 0x12331, True, 5, None)\n"
            "  signal('Fum', 0, 12, 'little_endian', True, None, 1, 0, 0, 10, "
            "'None', False, None, None, None, None)\n"
            "  signal('Fam', 12, 12, 'little_endian', True, None, 1, 0, "
            "0, 8, 'None', False, None, {1: \'Enabled\', 0: \'Disabled\'}, None, None)\n"
            "\n"
            "message('Bar', 0x12332, True, 4, None)\n"
            "  signal('Binary32', 0, 32, 'little_endian', True, None, 1, 0, None, "
            "None, 'None', False, None, None, None, None)\n"
            "\n"
            "message('CanFd', 0x12333, True, 64, None)\n"
            "  signal('Fie', 0, 64, 'little_endian', False, None, 1, 0, None, None, "
            "'None', False, None, None, None, None)\n"
            "  signal('Fas', 64, 64, 'little_endian', False, None, 1, 0, None, None, "
            "'None', False, None, None, None, None)\n"
            "\n"
            "message('FOOBAR', 0x30c, False, 8, None)\n"
            "  signal('ACC_02_CRC', 0, 12, 'little_endian', True, None, 1, 0, 0, 1, "
            "'None', False, None, None, None, None)\n")

        self.assertEqual(len(db.buses), 1)
        self.assertEqual(db.buses[0].name, 'TheBusName')
        self.assertEqual(db.buses[0].comment, None)
        self.assertEqual(db.buses[0].baudrate, 125000)

        message = db.get_message_by_frame_id(0x12331)
        self.assertEqual(message.name, 'Fum')
        self.assertEqual(message.bus_name, 'TheBusName')
        self.assertEqual(message.senders, ['FOO'])
        self.assertEqual(message.signals[0].is_float, False)

        message = db.get_message_by_frame_id(0x12332)
        self.assertEqual(message.name, 'Bar')
        self.assertEqual(message.bus_name, 'TheBusName')
        self.assertEqual(message.senders, ['FOO', 'BAR'])
        self.assertEqual(message.signals[0].receivers, ['FUM'])
        self.assertEqual(message.signals[0].is_float, True)
        self.assertEqual(message.signals[0].length, 32)

        message = db.get_message_by_frame_id(0x12333)
        self.assertEqual(message.name, 'CanFd')
        self.assertEqual(message.bus_name, 'TheBusName')
        self.assertEqual(message.senders, ['FOO'])
        self.assertEqual(message.signals[0].receivers, ['FUM'])
        self.assertEqual(message.signals[0].is_float, False)
        self.assertEqual(message.signals[0].length, 64)

    def test_environment_variable_data(self):
        filename = 'tests/files/dbc/environment_variable_data.dbc'
        db = cantools.database.load_file(filename)

        data = db.dbc.environment_variables['DataEnvVar']
        self.assertEqual(data.data_size, 10)

        plain = db.dbc.environment_variables['PlainEnvVar']
        self.assertEqual(plain.data_size, None)

        # The entry survives a dump/load round trip.
        dumped = db.as_dbc_string()
        self.assertIn('ENVVAR_DATA_ DataEnvVar: 10;', dumped)

        dumped_db = cantools.database.load_string(dumped)
        self.assertEqual(
            dumped_db.dbc.environment_variables['DataEnvVar'].data_size, 10)
        self.assertEqual(
            dumped_db.dbc.environment_variables['PlainEnvVar'].data_size, None)

    def test_environment_variable_choices(self):
        long_name = 'EnvVarWithANameOfMoreThan32Characters'
        db = cantools.database.load_string(
            'BU_: Node0\n'
            'BO_ 1 Message0: 8 Node0\n'
            ' SG_ Switch : 0|8@1+ (1,0) [0|0] "" Node0\n'
            'EV_ Switch: 0 [0|2] "" 0 1 DUMMY_NODE_VECTOR0 Node0;\n'
            'EV_ LongEnvVar: 0 [0|1] "" 0 2 DUMMY_NODE_VECTOR0 Node0;\n'
            'EV_ PlainEnvVar: 0 [0|1] "" 0 3 DUMMY_NODE_VECTOR0 Node0;\n'
            'BA_DEF_ EV_ "SystemEnvVarLongSymbol" STRING ;\n'
            'BA_DEF_DEF_ "SystemEnvVarLongSymbol" "";\n'
            f'BA_ "SystemEnvVarLongSymbol" EV_ LongEnvVar "{long_name}";\n'
            'VAL_ Switch 2 "The \\"high\\" beam" 0 "Off" -1 "Error" ;\n'
            'VAL_ LongEnvVar 1 "On" 0 "Off" ;\n'
            'VAL_ PlainEnvVar ;\n'
            'VAL_ UnknownEnvVar 0 "Zero" ;\n'
            'VAL_ 1 Switch 0 "Released" ;\n',
            'dbc')

        def choices(database):
            return {
                name: None if envvar.choices is None else [
                    (value, str(text)) for value, text in envvar.choices.items()]
                for name, envvar in database.dbc.environment_variables.items()
            }

        expected = {
            'Switch': [(2, 'The "high" beam'), (0, 'Off'), (-1, 'Error')],
            long_name: [(1, 'On'), (0, 'Off')],
            'PlainEnvVar': None
        }
        self.assertEqual(choices(db), expected)
        self.assertEqual(db.messages[0].signals[0].choices, {0: 'Released'})

        # The choices survive a dump/load round trip.
        dumped_db = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(choices(dumped_db), expected)
        self.assertEqual(dumped_db.messages[0].signals[0].choices, {0: 'Released'})

        # They are sorted like the choices of signals.
        dumped = db.as_dbc_string(sort_choices=sort_choices_by_value)
        self.assertIn('VAL_ Switch -1 "Error" 0 "Off" 2 "The \\"high\\" beam" ;', dumped)

    def test_dbc_load_bus_float_baudrate(self):
        db = cantools.database.load_string(
            'VERSION "1.0"\n'
            'BA_DEF_ "Baudrate" FLOAT 0 1000000;\n'
            'BA_ "Baudrate" 500000.0;\n')

        self.assertEqual(len(db.buses), 1)
        self.assertEqual(db.buses[0].baudrate, 500000)

    def test_dbc_load_bus_fd_baudrate(self):
        db = cantools.database.load_file('tests/files/dbc/bus_fd_baudrate.dbc')

        self.assertEqual(len(db.buses), 1)
        bus = db.buses[0]
        self.assertEqual(bus.name, 'FdBus')
        self.assertEqual(bus.baudrate, 500000)
        self.assertEqual(bus.fd_baudrate, 2000000)

    def test_dbc_load_bus_fd_baudrate_alias(self):
        # Compatibility alias used by some tools instead of Vector's name.
        db = cantools.database.load_file(
            'tests/files/dbc/bus_fd_baudrate_alias.dbc')

        self.assertEqual(len(db.buses), 1)
        bus = db.buses[0]
        self.assertEqual(bus.name, 'FdAliasBus')
        self.assertEqual(bus.baudrate, 250000)
        self.assertEqual(bus.fd_baudrate, 4000000)

        dumped = db.as_dbc_string()
        self.assertIn('BA_ "BaudrateCANFD" 4000000;', dumped)
        self.assertNotIn('BA_ "BaudrateFD"', dumped)

        reloaded = cantools.database.load_string(dumped, database_format='dbc')
        self.assertEqual(reloaded.buses[0].baudrate, 250000)
        self.assertEqual(reloaded.buses[0].fd_baudrate, 4000000)

    def test_arxml_to_dbc_preserves_fd_baudrate(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')
        self.assertEqual(db.buses[0].baudrate, 500000)
        self.assertEqual(db.buses[0].fd_baudrate, 2000000)

        dumped = db.as_dbc_string()
        self.assertIn('BA_ "Baudrate" 500000;', dumped)
        self.assertIn('BA_ "BaudrateCANFD" 2000000;', dumped)

        reloaded = cantools.database.load_string(dumped, database_format='dbc')
        self.assertEqual(reloaded.buses[0].baudrate, 500000)
        self.assertEqual(reloaded.buses[0].fd_baudrate, 2000000)

    def test_dbc_dump_file_preserves_fd_baudrate(self):
        filename_dump = 'bus_fd_baudrate_dump.dbc'
        db = cantools.database.load_file('tests/files/dbc/bus_fd_baudrate.dbc')
        cantools.database.dump_file(db, filename_dump)

        try:
            reloaded = cantools.database.load_file(filename_dump)
            self.assertEqual(reloaded.buses[0].baudrate, 500000)
            self.assertEqual(reloaded.buses[0].fd_baudrate, 2000000)
        finally:
            os.remove(filename_dump)

    def test_foobar_encode_decode(self):
        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/foobar.dbc')

        messages = [
            (
                'Foo',
                {'Foo': 250, 'Bar': 0.0},
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
            ),
            (
                'Fum',
                {'Fum': 9, 'Fam': 5},
                b'\x09\x50\x00\x00\x00'
            ),
            (
                'Bar',
                {'Binary32': 1.0},
                b'\x00\x00\x80\x3f'
            ),
            (
                'CanFd',
                {'Fie': 0x123456789abcdef, 'Fas': 0xdeadbeefdeadbeef},
                (b'\xef\xcd\xab\x89\x67\x45\x23\x01'
                b'\xef\xbe\xad\xde\xef\xbe\xad\xde'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00')
            )
        ]

        for name, decoded_message, encoded_message in messages:
            encoded = db.encode_message(name, decoded_message)
            self.assertEqual(encoded, encoded_message)
            decoded = db.decode_message(name, encoded)
            self.assertEqual(decoded, decoded_message)

    def test_foobar_encode_decode_frame_ids(self):
        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/foobar.dbc')

        messages = [
            (
                0x12330,
                {'Foo': 250, 'Bar': 0.0},
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
            ),
            (
                0x12331,
                {'Fum': 9, 'Fam': 5},
                b'\x09\x50\x00\x00\x00'
            ),
            (
                0x12332,
                {'Binary32': 1.0},
                b'\x00\x00\x80\x3f'
            ),
            (
                0x12333,
                {'Fie': 0x123456789abcdef, 'Fas': 0xdeadbeefdeadbeef},
                (b'\xef\xcd\xab\x89\x67\x45\x23\x01'
                b'\xef\xbe\xad\xde\xef\xbe\xad\xde'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00'
                b'\x00\x00\x00\x00\x00\x00\x00\x00')
            )
        ]

        for frame_id, decoded_message, encoded_message in messages:
            encoded = db.encode_message(frame_id, decoded_message)
            self.assertEqual(encoded, encoded_message)
            decoded = db.decode_message(frame_id, encoded)
            self.assertEqual(decoded, decoded_message)

    def test_foobar_decode_masked_frame_id(self):
        db = cantools.database.Database(frame_id_mask=0xff)
        db.add_dbc_file('tests/files/dbc/foobar.dbc')

        frame_ids = [
            0x12331,
            0xfff31,
            0x00031
        ]

        for frame_id in frame_ids:
            db.get_message_by_frame_id(frame_id, force_extended_id=True)

    def test_j1939_encode_decode_masked_frame_id(self):
        db = cantools.database.load_file('tests/files/dbc/j1939.dbc',
                                         frame_id_mask=0xffff00)
        message = db.messages[0]
        # Same PGN, different source address.
        frame_id = message.frame_id | 0xff
        self.assertIs(db.get_message_by_frame_id(frame_id), message)

        data = db.encode_message(frame_id, {s.name: 0 for s in message.signals})
        self.assertEqual(db.decode_message(frame_id, data),
                         {s.name: 0 for s in message.signals})

    def test_dbc_dump_val_table(self):
        filename = 'tests/files/dbc/val_table.dbc'
        db = cantools.database.load_file(filename)

        self.assertEqual(
            db.dbc.value_tables,
            {
                'Table3': {16: '16', 0: '0', 2: '2', 7: '7'},
                'Table2': {},
                'Table1': {0: 'Zero', 1: 'One'}
            })
        self.assert_dbc_dump(db, filename)

    def test_dbc_load_empty_choice(self):
        filename = 'tests/files/dbc/empty_choice.dbc'
        db = cantools.database.load_file(filename)

        message = db.get_message_by_frame_id(10)
        self.assertEqual(message.signals[0].name, 'non_empty_choice')
        self.assertEqual(message.signals[0].choices,
                         {254: 'Error', 255: 'Not available'})
        self.assertEqual(message.signals[1].name, 'empty_choice')
        self.assertEqual(message.signals[1].choices, None)
        self.assertEqual(message.signals[2].name, 'no_choice')
        self.assertEqual(message.signals[2].choices, None)

    def test_dbc_load_choices(self):
        filename = 'tests/files/dbc/choices.dbc'
        db = cantools.database.load_file(filename)
        msg = db.messages[0]
        sig = msg.signals[0]

        self.assertEqual(sig.choices[0].value, 0)
        self.assertEqual(sig.choices[0].name, 'With space')

    def test_dbc_load_choices_issue_with_name(self):
        filename = 'tests/files/dbc/choices_issue_with_name.dbc'

        db = cantools.database.load_file(filename, prune_choices=False)
        msg = db.messages[0]
        sig = msg.signals[0]

        self.assertEqual(sig.choices[0].value, 0)
        self.assertEqual(sig.choices[0].name, 'SignalWithChoices_CmdRespErr')
        self.assertEqual(sig.choices[1].value, 1)
        self.assertEqual(sig.choices[1].name, 'SignalWithChoices_CmdRespOK')

        db = cantools.database.load_file(filename, prune_choices=True)
        msg = db.messages[0]
        sig = msg.signals[0]

        self.assertEqual(sig.choices[0].value, 0)
        self.assertEqual(sig.choices[0].name, 'CmdRespErr')
        self.assertEqual(sig.choices[1].value, 1)
        self.assertEqual(sig.choices[1].name, 'CmdRespOK')

        # make sure that the default for pruning signal choices is False
        db = cantools.database.load_file(filename)
        msg = db.messages[0]
        sig = msg.signals[0]

        self.assertEqual(sig.choices[0].value, 0)
        self.assertEqual(sig.choices[0].name, 'SignalWithChoices_CmdRespErr')
        self.assertEqual(sig.choices[1].value, 1)
        self.assertEqual(sig.choices[1].name, 'SignalWithChoices_CmdRespOK')



    def test_padding_bit_order(self):
        """Encode and decode signals with reversed bit order.

        """

        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/padding_bit_order.dbc')

        # Message 0.
        msg0_frame_id = 1

        decoded_message = {
            'B': 1,      # should set byte[0]bit[7]=1
            'A': 0x2c9,  # should set byte[0]bit[1]=1 and byte[1]=c9
            'D': 0,      # should set byte[5]bit[7]=0
            'C': 0x2c9   # should set byte[4]bit[1]=1 and byte [5]=c9
        }
        encoded_message = b'\x82\xc9\x00\x00\x02\xc9\x00\x00'

        encoded = db.encode_message(msg0_frame_id, decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(msg0_frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

        # Message 1.
        msg1_frame_id = 2

        decoded_message = {
            'E': 1,      # should set byte[0]bit[0]=1
            'F': 0x2c9,  # should set byte[0]bit[7:1]=92 and byte[1]=05
            'G': 0,      # should set byte[4]bit[0]=0
            'H': 0x2c9   # should set byte[4]bit[7:1]=92 and byte[5]=05
        }
        encoded_message = b'\x93\x05\x00\x00\x92\x05\x00\x00'

        encoded = db.encode_message(msg1_frame_id, decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(msg1_frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

        # Message 2.
        msg2_frame_id = 3

        decoded_message = {
            'I': 1,  # should set byte[0]bit[3:0]=1
            'J': 2,  # should set byte[0]bit[7:4]=2
            'K': 3   # should set byte[1]bit[3:0]=3
        }
        encoded_message = b'\x21\x03\x00\x00\x00\x00\x00\x00'

        encoded = db.encode_message(msg2_frame_id, decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(msg2_frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

        # Message 3.
        msg3_frame_id = 4

        decoded_message = {
            'L': 0x0123456789abcdef
        }
        encoded_message = b'\x01\x23\x45\x67\x89\xab\xcd\xef'

        encoded = db.encode_message(msg3_frame_id, decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(msg3_frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

        # Message 4.
        msg4_frame_id = 5

        decoded_message = {
            'M': 0x0123456789abcdef
        }
        encoded_message = b'\xef\xcd\xab\x89\x67\x45\x23\x01'

        encoded = db.encode_message(msg4_frame_id, decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(msg4_frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

    def test_motohawk_encode_decode(self):
        """Encode and decode the signals in a ExampleMessage frame.

        """

        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/motohawk.dbc')

        example_message_name = 'ExampleMessage'
        example_message_frame_id = 496

        # Encode and decode with non-enumerated values. Temperature
        # 229.53 is encoded as a negative value.
        datas = [
            (
                {
                    'Temperature': 250.55,
                    'AverageRadius': 3.2,
                    'Enable': 1
                },
                b'\xc0\x06\xe0\x00\x00\x00\x00\x00'
            ),
            (
                {
                    'Temperature': 229.53,
                    'AverageRadius': 0,
                    'Enable': 0
                },
                b'\x01\x00\x20\x00\x00\x00\x00\x00'
            )
        ]

        for decoded_message, encoded_message in datas:
            encoded = db.encode_message(example_message_frame_id,
                                        decoded_message)
            self.assertEqual(encoded, encoded_message)
            decoded = db.decode_message(example_message_frame_id,
                                        encoded,
                                        decode_choices=False)
            self.assertEqual(decoded, decoded_message)

            # check that encode(decode(encode(decoded))) == encode(decoded)
            encoded2 = db.encode_message(example_message_frame_id, decoded)
            self.assertEqual(encoded2, encoded)

        # Make sure that the decoded message dictionary does not
        # contain any unknown entries
        decoded_message = datas[0][0]
        decoded_message["UnspecifiedSignal"] = "pointless"
        with self.assertRaises(cantools.database.EncodeError):
            db.encode_message(example_message_frame_id,
                              decoded_message)

        # make sure that we don't get this error if we use non-strict
        # encoding
        db.encode_message(example_message_frame_id,
                          decoded_message,
                          strict=False)
        # Encode with enumerated values.
        decoded_message = {
            'Temperature': 250.55,
            'AverageRadius': 3.2,
            'Enable': 'Enabled'
        }
        encoded_message = b'\xc0\x06\xe0\x00\x00\x00\x00\x00'

        # By frame id.
        encoded = db.encode_message(example_message_frame_id, decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(example_message_frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

        # check that encode(decode(data)) == data
        encoded2 = db.encode_message(example_message_frame_id, decoded)
        self.assertEqual(encoded2, encoded)

        # By name.
        encoded = db.encode_message(example_message_name, decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(example_message_name, encoded)
        self.assertEqual(decoded, decoded_message)

        # make sure that unknown signals are not accepted in
        # strict mode
        filename = 'tests/files/dbc/multiplex_choices.dbc'
        db = cantools.database.load_file(filename)

        decoded_message = {
            # the following signals are required by MULTIPLEXOR_8
            'Multiplexor': 'MULTIPLEXOR_8',
            'BIT_J': 0,
            'BIT_C': 0,
            'BIT_G': 0,
            'BIT_L': 0,

            # BIT_A is only featured by MULTIPLEXOR_24
            'BIT_A': 0,
        }

        with self.assertRaises(cantools.database.EncodeError):
            db.encode_message("Message2",
                              decoded_message)

    def test_encode_invalid_choice(self):
        """Test that strings which are not in the value table of a signal
        raise an EncodeError.

        """

        db = cantools.database.load_file('tests/files/dbc/motohawk.dbc')
        data = {'Temperature': 250.1, 'AverageRadius': 3.2, 'Enable': 'Enabled'}

        # AverageRadius does not have a value table.
        for name, value in [('Enable', 'Enabeld'), ('AverageRadius', 'fast')]:
            with self.subTest(signal=name):
                with self.assertRaises(cantools.database.EncodeError) as cm:
                    db.encode_message('ExampleMessage', {**data, name: value})

                self.assertEqual(
                    str(cm.exception),
                    f'Invalid value specified for signal "{name}": "{value}"')

    def test_motohawk_decode_truncated(self):
        """Decoding truncated frames.

        """

        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/motohawk.dbc')

        msgname = 'ExampleMessage'
        with self.assertRaises(cantools.database.DecodeError):
            db.decode_message(msgname, b'\x00\xff')

        decoded = db.decode_message(msgname, b'\x00\x11', allow_truncated=True)
        self.assertEqual(decoded, {'AverageRadius': 0.0, 'Enable': 'Disabled'})

        msg = db.get_message_by_name(msgname)
        with self.assertRaises(cantools.database.DecodeError):
            msg.decode(b'\x00\xff')

        decoded = msg.decode(b'\x00\xff', allow_truncated=True)
        self.assertEqual(decoded, {'AverageRadius': 0.0, 'Enable': 'Disabled'})

    def test_decode_truncated_multiplexed(self):
        db = cantools.database.load_file('tests/files/dbc/multiplex.dbc')
        msg = db.get_message_by_name('Message1')

        encoded = bytes.fromhex('60008c35c3000000')
        decoded_full = msg.decode(encoded)

        # the last byte of the message does not encode any signals,
        # but the specified frame length must still be observed!
        with self.assertRaises(cantools.database.DecodeError):
            msg.decode(encoded[:-1])

        # partial message without omitted signals
        self.assertEqual(msg.decode(encoded[:-1], allow_truncated=True),
                         decoded_full)

        # partial message with omitted signals
        self.assertEqual(msg.decode(encoded[:-4], allow_truncated=True),
                         {
                             'Multiplexor': 24,
                             'BIT_J': 1,
                             'BIT_C': 1,
                             'BIT_G': 1,
                             'BIT_L': 1,
                             'BIT_A': 1,
                             'BIT_K': 1,
                             'BIT_E': 1
                         })

        # partial message with omitted multiplexor signal
        self.assertEqual(msg.decode(b'', allow_truncated=True), {})

    def test_big_endian_no_decode_choices(self):
        """Decode a big endian signal with `decode_choices` set to False.

        """

        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/motohawk.dbc')

        decoded_message = {
            'Temperature': 250.55,
            'AverageRadius': 3.2,
            'Enable': 1
        }
        encoded_message = b'\xc0\x06\xe0\x00\x00\x00\x00\x00'

        decoded = db.decode_message(496,
                                    encoded_message,
                                    decode_choices=False)
        self.assertEqual(decoded, decoded_message)

    def test_little_endian_no_decode_choices(self):
        """Decode a little endian signal with `decode_choices` set to False.

        """

        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/socialledge.dbc')

        decoded_message = {
            'DRIVER_HEARTBEAT_cmd': 1
        }
        encoded_message = b'\x01\x00\x00\x00\x00\x00\x00\x00'

        decoded = db.decode_message(100,
                                    encoded_message,
                                    decode_choices=False)
        self.assertEqual(decoded, decoded_message)

        decoded_message = {
            'DRIVER_HEARTBEAT_cmd': 'DRIVER_HEARTBEAT_cmd_SYNC'
        }

        decoded = db.decode_message(100,
                                    encoded_message)
        self.assertEqual(decoded, decoded_message)

    def test_encode_large_scaled_integer(self):
        signal = Signal('Counter', 0, 64, conversion=BaseConversion.factory(scale=3))
        message = Message(1, 'Count', 8, [signal])
        raw = 2**60 + 1
        encoded = message.encode({'Counter': raw * 3 + 1})
        self.assertEqual(encoded, raw.to_bytes(8, 'little'))
        self.assertEqual(message.decode(encoded), {'Counter': raw * 3})

    def test_encode_strict_large_integer_bounds(self):
        db = cantools.database.load_file('tests/files/dbc/exact_integers.dbc')
        counter = db.get_message_by_name('Counter')  # Count: [0, 2**64 - 2]
        self.assertEqual(
            counter.encode({'Count': 2**64 - 2}, strict=True),
            (2**64 - 2).to_bytes(8, 'little'))
        with self.assertRaises(cantools.database.EncodeError):
            counter.encode({'Count': 2**64 - 1}, strict=True)
        with self.assertRaisesRegex(cantools.database.EncodeError,
                                    'smaller than or equal to'):
            counter.encode({'Count': float(2**64 - 1)}, strict=True)

        cases = [
            # (is_signed, minimum, maximum, valid, too_low, too_high)
            (False, 0, 2**53 + 1, 2**53 + 1, None, None),
            (False, 2**64 - 2, 2**64 - 1, 2**64 - 2, None, None),
            (False, 2**53 + 1, 2**53 + 2, 2**53 + 1, float(2**53), None),
            (True, -(2**63) + 10, 2**63 - 10, -(2**63) + 10, -(2**63), 2**63 - 1),
        ]
        for is_signed, minimum, maximum, valid, too_low, too_high in cases:
            with self.subTest(minimum=minimum, maximum=maximum):
                signal = Signal('S', 0, 64, is_signed=is_signed,
                                minimum=minimum, maximum=maximum)
                message = Message(1, 'M', 8, [signal])
                message.encode({'S': valid}, strict=True)
                if too_low is not None:
                    with self.assertRaises(cantools.database.EncodeError):
                        message.encode({'S': too_low}, strict=True)
                if too_high is not None:
                    with self.assertRaises(cantools.database.EncodeError):
                        message.encode({'S': too_high}, strict=True)

        # Unscaled raw value whose scaled value falls just below a large bound.
        linear = Message(1, 'M', 8, [
            Signal('S', 0, 64, minimum=2**53 + 1, maximum=2**53 + 2,
                   conversion=BaseConversion.factory(scale=2)),
        ])
        with self.assertRaises(cantools.database.EncodeError):
            linear.encode({'S': 2**52}, scaling=False, strict=True)

        # Large scale where tolerance >= 1 still avoids rounding the bound.
        wide_scale = Message(1, 'M', 8, [
            Signal('S', 0, 64, minimum=0, maximum=2**53,
                   conversion=BaseConversion.factory(scale=3_000_000)),
        ])
        with self.assertRaises(cantools.database.EncodeError):
            wide_scale.encode({'S': 2**53 + 4}, strict=True)

        # Non-integer float tolerance still applies against integer bounds.
        scaled = Message(1, 'M', 8, [
            Signal('S', 0, 8, minimum=0, maximum=1,
                   conversion=BaseConversion.factory(scale=0.1)),
        ])
        self.assertEqual(scaled.encode({'S': 1.00000005}, strict=True),
                         b'\x0a\x00\x00\x00\x00\x00\x00\x00')
        with self.assertRaises(cantools.database.EncodeError):
            scaled.encode({'S': 1.0000002}, strict=True)

    def test_encode_decode_no_scaling(self):
        """Encode and decode a message without scaling the signal values.

        """

        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/motohawk.dbc')

        decoded_message = {
            'Temperature': 55,
            'AverageRadius': 32,
            'Enable': 'Enabled'
        }
        encoded_message = b'\xc0\x06\xe0\x00\x00\x00\x00\x00'

        encoded = db.encode_message(496,
                                    decoded_message,
                                    scaling=False)
        self.assertEqual(encoded, encoded_message)

        decoded = db.decode_message(496,
                                    encoded,
                                    scaling=False)
        self.assertEqual(decoded, decoded_message)

    def test_dbc_dump_one_sided_signal_range(self):
        """DBC has no one-sided range. The missing bound must come from the
        raw value range, not be written as 0.

        """

        db = cantools.database.load_file('tests/files/kcd/signal_range.kcd')
        db = cantools.database.load_string(db.as_dbc_string(), 'dbc')

        signal = db.get_message_by_name('Message2').signals[0]
        self.assertEqual((signal.minimum, signal.maximum), (1, 255))
        signal = db.get_message_by_name('Message3').signals[0]
        self.assertEqual((signal.minimum, signal.maximum), (0, 2))
        db.encode_message('Message2', {'Signal1': 100}, strict=True)

    def test_encode_signal_strict(self):
        """Test signal out of range errors.

        """

        db = cantools.database.load_file('tests/files/kcd/signal_range.kcd')

        # Values in range.
        datas = [
            ('Message2', 3),
            ('Message3', 0)
        ]

        for message_name, signal_value in datas:
            db.encode_message(message_name, {'Signal1': signal_value})

        # Values out of range.
        datas = [
            (
                'Message1',
                0,
                ('Expected signal "Signal1" value greater than or equal to 1 in '
                'message "Message1", but got 0.')
            ),
            (
                'Message1',
                3,
                ('Expected signal "Signal1" value smaller than or equal to 2 in '
                'message "Message1", but got 3.')
            ),
            (
                'Message2',
                0,
                ('Expected signal "Signal1" value greater than or equal to 1 in '
                'message "Message2", but got 0.')
            ),
            (
                'Message3',
                3,
                ('Expected signal "Signal1" value smaller than or equal to 2 in '
                'message "Message3", but got 3.')
            ),
            (
                'Message4',
                1.9,
                ('Expected signal "Signal1" value greater than or equal to 2 in '
                'message "Message4", but got 1.9.')
            ),
            (
                'Message4',
                8.1,
                ('Expected signal "Signal1" value smaller than or equal to 8 in '
                'message "Message4", but got 8.1.')
            )
        ]

        for message_name, signal_value, error_message in datas:
            with self.assertRaises(cantools.database.EncodeError) as cm:
                db.encode_message(message_name, {'Signal1': signal_value})

            self.assertEqual(str(cm.exception), error_message)

        # Values out of range, but range checks disabled.
        datas = [
            ('Message1', 0),
            ('Message1', 3)
        ]

        for message_name, signal_value in datas:
            db.encode_message(message_name,
                              {'Signal1': signal_value},
                              strict=False)

        # Missing value.
        with self.assertRaises(cantools.database.EncodeError) as cm:
            db.encode_message('Message1', {'Foo': 1})

        self.assertEqual(
            str(cm.exception),
            'The signal "Signal1" is required for encoding.')

        # Missing value, but checks disabled.
        with self.assertRaises(KeyError):
            db.encode_message('Message1', {'Foo': 1}, strict=False)

    def test_assert_signals_encodable_skips_unneeded_conversions(self):
        scaled = Signal(
            'Scaled',
            0,
            8,
            conversion=BaseConversion.factory(scale=2, offset=10),
            minimum=20,
            maximum=60,
        )
        no_range = Signal(
            'NoRange',
            8,
            8,
            conversion=BaseConversion.factory(scale=2, offset=3),
        )
        enum_no_range = Signal(
            'EnumNoRange',
            16,
            8,
            conversion=BaseConversion.factory(choices={0: 'Off', 1: 'On'}),
        )
        enum_bounded = Signal(
            'EnumBounded',
            24,
            8,
            conversion=BaseConversion.factory(choices={0: 'Off', 1: 'On'}),
            minimum=10,
            maximum=20,
        )
        message = Message(1, 'Msg', 4, [scaled, no_range, enum_no_range, enum_bounded])

        with (
            unittest.mock.patch.object(
                scaled.conversion,
                'numeric_scaled_to_raw',
                wraps=scaled.conversion.numeric_scaled_to_raw,
            ) as bounded_scaled_to_raw,
            unittest.mock.patch.object(
                no_range.conversion,
                'numeric_scaled_to_raw',
                wraps=no_range.conversion.numeric_scaled_to_raw,
            ) as no_range_scaled_to_raw,
            unittest.mock.patch.object(
                enum_no_range.conversion,
                'numeric_scaled_to_raw',
                wraps=enum_no_range.conversion.numeric_scaled_to_raw,
            ) as enum_scaled_to_raw,
            unittest.mock.patch.object(
                enum_bounded.conversion,
                'numeric_scaled_to_raw',
                wraps=enum_bounded.conversion.numeric_scaled_to_raw,
            ) as bounded_enum_scaled_to_raw,
        ):
            message.assert_signals_encodable(
                {'Scaled': 30, 'NoRange': 5, 'EnumNoRange': 1, 'EnumBounded': 1},
                scaling=True,
            )
            bounded_scaled_to_raw.assert_not_called()
            no_range_scaled_to_raw.assert_not_called()
            enum_scaled_to_raw.assert_not_called()
            bounded_enum_scaled_to_raw.assert_called_once_with(1)

        with (
            unittest.mock.patch.object(
                scaled.conversion,
                'raw_to_scaled',
                wraps=scaled.conversion.raw_to_scaled,
            ) as bounded_raw_to_scaled,
            unittest.mock.patch.object(
                no_range.conversion,
                'raw_to_scaled',
                wraps=no_range.conversion.raw_to_scaled,
            ) as no_range_raw_to_scaled,
            unittest.mock.patch.object(
                enum_no_range.conversion,
                'raw_to_scaled',
                wraps=enum_no_range.conversion.raw_to_scaled,
            ) as enum_raw_to_scaled,
            unittest.mock.patch.object(
                enum_bounded.conversion,
                'raw_to_scaled',
                wraps=enum_bounded.conversion.raw_to_scaled,
            ) as bounded_enum_raw_to_scaled,
        ):
            message.assert_signals_encodable(
                {'Scaled': 10, 'NoRange': 5, 'EnumNoRange': 1, 'EnumBounded': 1},
                scaling=False,
            )
            bounded_raw_to_scaled.assert_called_once()
            no_range_raw_to_scaled.assert_not_called()
            enum_raw_to_scaled.assert_not_called()
            bounded_enum_raw_to_scaled.assert_not_called()

    def test_assert_signals_encodable_rejects_non_finite_values(self):
        conversions = [
            (
                'Unbounded',
                Signal(
                    'Unbounded',
                    0,
                    8,
                    conversion=BaseConversion.factory(scale=2, offset=3),
                ),
            ),
            (
                'Bounded',
                Signal(
                    'Bounded',
                    0,
                    8,
                    conversion=BaseConversion.factory(scale=2, offset=3),
                    minimum=20,
                    maximum=60,
                ),
            ),
        ]

        for name, signal in conversions:
            message = Message(1, 'Msg', 1, [signal])

            for value in (math.nan, math.inf, -math.inf):
                for scaling in (True, False):
                    with self.subTest(name=name, value=value, scaling=scaling):
                        with self.assertRaises(EncodeError) as cm:
                            message.assert_signals_encodable(
                                {name: value},
                                scaling=scaling,
                            )

                        self.assertEqual(
                            str(cm.exception),
                            f"Unable to encode signal '{name}' with value {value}, "
                            f"as it does not fit into 8 bits.",
                        )

    def test_assert_signals_encodable_accepts_non_finite_float_values(self):
        signal = Signal(
            'Float',
            0,
            32,
            conversion=BaseConversion.factory(is_float=True),
        )
        message = Message(1, 'Msg', 4, [signal])

        for value in (math.nan, math.inf, -math.inf):
            for scaling in (True, False):
                with self.subTest(value=value, scaling=scaling):
                    message.assert_signals_encodable(
                        {'Float': value},
                        scaling=scaling,
                    )

    def test_assert_container_encodable_rejects_non_finite_values(self):
        contained = Message(
            1,
            'Contained',
            1,
            [Signal('Value', 0, 8)],
            header_id=1,
        )
        container = Message(
            2,
            'Container',
            8,
            [],
            contained_messages=[contained],
        )

        for value in (math.nan, math.inf, -math.inf):
            for scaling in (True, False):
                with self.subTest(value=value, scaling=scaling):
                    with self.assertRaises(EncodeError) as cm:
                        container.assert_container_encodable(
                            [(contained, {'Value': value})],
                            scaling=scaling,
                        )

                    self.assertEqual(
                        str(cm.exception),
                        f"Unable to encode signal 'Value' with value {value}, "
                        f"as it does not fit into 8 bits.",
                    )

    def test_assert_signals_encodable_rejects_unknown_signals(self):
        signal = Signal('Known', 0, 8)
        message = Message(1, 'Msg', 1, [signal])

        with self.assertRaises(EncodeError) as cm:
            message.assert_signals_encodable(
                {'Known': 1, 'Unknown': 2},
                scaling=True,
            )

        self.assertEqual(
            str(cm.exception),
            'The following signals were specified but are not required to '
            "encode the message:{'Unknown'}",
        )

    def test_encode_unsupported_value_type(self):
        dbc = '''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 8 Node
 SG_ Sig : 0|8@1+ ({factor},0) [0|255] "" Node
'''
        signal_name = 'Sig'

        for factor in [1, 0.5]:
            db = cantools.database.load_string(dbc.format(factor=factor),
                                               database_format='dbc')
            message = db.messages[0]

            for value in [decimal.Decimal(1), [1]]:
                for strict, scaling in product((True, False), repeat=2):
                    with self.subTest(factor=factor,
                                      value=value,
                                      strict=strict,
                                      scaling=scaling):
                        with self.assertRaises(
                                cantools.database.EncodeError) as cm:
                            message.encode({signal_name: value},
                                           strict=strict,
                                           scaling=scaling)

                        self.assertEqual(
                            str(cm.exception),
                            f"Unable to encode signal '{signal_name}' "
                            f"with type '{value.__class__.__name__}'.")

    def test_encode_value_that_does_not_fit(self):
        """Test that a value which does not fit into its signal raises an
        EncodeError with the name of the signal, with both implementations
        of bitstruct.

        """

        def conversion(scale=1, choices=None, is_float=False):
            return BaseConversion.factory(scale, 0, choices, is_float)

        unsigned = (256, -1, 2 ** 70, math.nan, math.inf, -math.inf)
        datas = [
            ({'length': 8}, unsigned),
            ({'length': 8, 'conversion': conversion(scale=0.5)}, unsigned),
            ({'length': 8, 'conversion': conversion(choices={0: 'Off'})}, unsigned),
            ({'length': 8, 'is_signed': True}, (128, -129, 2 ** 70, math.nan)),
            ({'length': 16, 'conversion': conversion(is_float=True)}, (1e6, -1e6)),
        ]

        for compile_bitstruct in (_compile_bitstruct, bitstruct.compile):
            with unittest.mock.patch('cantools.database.utils._compile_bitstruct',
                                     compile_bitstruct):
                messages = [
                    (Message(1, 'Msg', 3, [Signal('Good', 16, 8), Signal('Bad', 0, **kwargs)]),
                     values)
                    for kwargs, values in datas
                ]

            for message, values in messages:
                for value, strict, scaling in product(values, (True, False), (True, False)):
                    with self.subTest(signal=message.signals[0], value=value,
                                      strict=strict, scaling=scaling):
                        with self.assertRaises(EncodeError) as cm:
                            message.encode({'Good': 1, 'Bad': value},
                                           strict=strict,
                                           scaling=scaling)

                        self.assertEqual(
                            str(cm.exception),
                            f"Unable to encode signal 'Bad' with value {value}, "
                            f"as it does not fit into {message.signals[0].length} bits.")

    def test_encode_zero_scale_signal(self):
        """A signal with a zero scale cannot be encoded with scaling, and
        the EncodeError must name the zero scale as the reason instead of
        claiming the value does not fit.

        """

        message = Message(1, 'Msg', 1, [
            Signal('Bad', 0, 8,
                   conversion=BaseConversion.factory(0, 10, None, False))
        ])

        for strict in (True, False):
            with self.subTest(strict=strict):
                with self.assertRaises(EncodeError) as cm:
                    message.encode({'Bad': 10}, strict=strict)

                self.assertEqual(
                    str(cm.exception),
                    "Unable to encode signal 'Bad' because its scale is zero.")

        with self.assertRaises(EncodeError) as cm:
            message.assert_signals_encodable({'Bad': 10}, scaling=True)

        self.assertEqual(
            str(cm.exception),
            "Unable to encode signal 'Bad' because its scale is zero.")

        # Without scaling the raw value is encoded as-is.
        self.assertEqual(message.encode({'Bad': 1}, scaling=False), b'\x01')

        # Bounds without choices must not skip the zero-scale check:
        # an in-range value still cannot be encoded with scaling.
        bounded_message = Message(1, 'Msg', 1, [
            Signal('Bad', 0, 8, minimum=0, maximum=20,
                   conversion=BaseConversion.factory(0, 10, None, False))
        ])

        with self.assertRaises(EncodeError) as cm:
            bounded_message.assert_signals_encodable({'Bad': 10}, scaling=True)

        self.assertEqual(
            str(cm.exception),
            "Unable to encode signal 'Bad' because its scale is zero.")

        with self.assertRaises(EncodeError):
            bounded_message.encode({'Bad': 10})

    def test_encode_zero_scale_mux_and_choices(self):
        mux_message = Message(1, 'Msg', 2, [
            Signal('Mux', 0, 8, is_multiplexer=True,
                   conversion=BaseConversion.factory(0, 0, None, False)),
            Signal('Payload', 8, 8, multiplexer_ids=[1],
                   multiplexer_signal='Mux')
        ])

        with self.assertRaises(EncodeError) as cm:
            mux_message.encode({'Mux': 1, 'Payload': 1})

        self.assertEqual(
            str(cm.exception),
            "Unable to encode signal 'Mux' because its scale is zero.")

        # A named choice is a raw value and does not go through the
        # scaled conversion, so it still encodes; an out-of-range choice
        # is a bit-width error, not a zero-scale one.
        choice_message = Message(1, 'Msg', 1, [
            Signal('Sig', 0, 4,
                   conversion=BaseConversion.factory(
                       0, 0, {1: 'On', 999: 'OutOfRange'}, False))
        ])

        self.assertEqual(choice_message.encode({'Sig': 'On'}), b'\x01')

        with self.assertRaises(EncodeError) as cm:
            choice_message.encode({'Sig': 'OutOfRange'})

        self.assertEqual(
            str(cm.exception),
            "Unable to encode signal 'Sig' with value OutOfRange, "
            "as it does not fit into 4 bits.")

    def test_encode_value_that_does_not_fit_next_to_a_wide_signal(self):
        """Test that the signal is named if the message has a signal of more
        than 64 bits. Such a message is packed by the pure Python
        implementation of bitstruct, which rejects floats that the C one
        turns into infinity.

        """

        message = Message(1, 'Msg', 16, [
            Signal('Bad', 0, 32, conversion=BaseConversion.factory(1, 0, None, True)),
            Signal('Wide', 40, 72)
        ])

        with self.assertRaises(EncodeError) as cm:
            message.encode({'Bad': 1e39, 'Wide': 1}, strict=False)

        self.assertEqual(
            str(cm.exception),
            "Unable to encode signal 'Bad' with value 1e+39, "
            "as it does not fit into 32 bits.")

    def test_encode_mux_value_that_does_not_fit(self):
        message = Message(1, 'Msg', 2, [
            Signal('Mux', 0, 8, is_multiplexer=True),
            Signal('Payload', 8, 8, multiplexer_ids=[1], multiplexer_signal='Mux')
        ])

        for value, strict, scaling in product((math.nan, math.inf),
                                              (True, False),
                                              (True, False)):
            with self.subTest(value=value, strict=strict, scaling=scaling):
                with self.assertRaises(EncodeError) as cm:
                    message.encode({'Mux': value, 'Payload': 1},
                                   strict=strict,
                                   scaling=scaling)

                self.assertEqual(
                    str(cm.exception),
                    f"Unable to encode signal 'Mux' with value {value}, "
                    f"as it does not fit into 8 bits.")

    def test_encode_unsupported_mux_value_type(self):
        dbc = '''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 2 Node
 SG_ Mux M : 0|8@1+ (1,0) [0|255] "" Node
 SG_ Payload m1 : 8|8@1+ (1,0) [0|255] "" Node
'''
        db = cantools.database.load_string(dbc, database_format='dbc')
        message = db.messages[0]

        for strict, scaling in product((True, False), repeat=2):
            with self.subTest(strict=strict, scaling=scaling):
                with self.assertRaises(cantools.database.EncodeError) as cm:
                    message.encode({'Mux': [1], 'Payload': 42},
                                   strict=strict,
                                   scaling=scaling)

                self.assertEqual(str(cm.exception),
                                 "Unable to encode signal 'Mux' with type 'list'.")

    @parameterized.expand(
        [
            ("Error", True,  b'\x0f\xff'),
            ("Error", False,  b'\x0f\xff'),
            ("Init", True, b'\x0f\xfe'),
            ("Init", False, b'\x0f\xfe'),
            (4070.00, True, b'\x0b\xb8'),
            (4069.99, True, None),  # scaled value < minimum
            (4059.06, True, b'\x0f\xfe'),  # scaled value corresponds to enum value "Init"
            (4059.05, True, b'\x0f\xff'),  # scaled value corresponds to enum value "Error"
            (3000, False, b'\x0b\xb8'),
            (3001, False, None),  # raw value < minimum
            (4100, True, b'\x00\x00'),
            (4100.01, True, None),  # scaled value > maximum
            (4095, True, b'\x01\xf4'),
            (4095, False, b'\x0f\xff'),
            (4094, True, b'\x02\x58'),
            (4094, False, b'\x0f\xfe'),
            (0, False, b'\x00\x00'),
            (-1, False, None),  # raw value outside unsigned 12bit range
            (4096, False, None),  # raw value outside unsigned 12bit range
        ]
    )
    def test_encode_signal_strict_negative_scaling(self, value, scaling, expected_result):
        """Test encoding of a signal with negative scaling (=-0.01),
        a value range from 4070-4100 and a value table."""
        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/issue_636_negative_scaling.dbc')
        msg = db.get_message_by_name("ExampleMessage")

        data = {"Temperature": value}

        try:
            _result = msg.encode(data=data, scaling=scaling, strict=True)
            self.assertEqual(expected_result, _result)
        except cantools.database.EncodeError:
            if expected_result is not None:
                raise

    def test_encode_decode_no_scaling_no_decode_choices(self):
        """Encode and decode a message without scaling the signal values, not
        decoding choices.

        """

        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/motohawk.dbc')

        decoded_message = {
            'Temperature': 3,
            'AverageRadius': 2,
            'Enable': 1
        }
        encoded_message = b'\x84\x00\x60\x00\x00\x00\x00\x00'

        encoded = db.encode_message(496,
                                    decoded_message,
                                    scaling=False)
        self.assertEqual(encoded, encoded_message)

        decoded = db.decode_message(496,
                                    encoded,
                                    decode_choices=False,
                                    scaling=False)
        self.assertEqual(decoded, decoded_message)

    def test_socialledge(self):
        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/socialledge.dbc')

        # Verify nodes.
        self.assertEqual(len(db.nodes), 5)
        self.assertEqual(db.nodes[0].name, 'DBG')
        self.assertEqual(db.nodes[0].comment, None)
        self.assertEqual(db.nodes[1].name, 'DRIVER')
        self.assertEqual(db.nodes[1].comment,
                         '// The driver controller driving the car //')
        self.assertEqual(db.nodes[2].name, 'IO')
        self.assertEqual(db.nodes[2].comment, None)
        self.assertEqual(db.nodes[3].name, 'MOTOR')
        self.assertEqual(db.nodes[3].comment,
                         'The motor controller of the car')
        self.assertEqual(db.nodes[4].name, 'SENSOR')
        self.assertEqual(db.nodes[4].comment,
                         'The sensor controller of the car')

        # Verify messages and their signals.
        self.assertEqual(len(db.messages), 5)
        self.assertEqual(db.messages[0].name, 'DRIVER_HEARTBEAT')
        self.assertEqual(db.messages[0].comment,
                         'Sync message used to synchronize the controllers')
        self.assertEqual(db.messages[0].signals[0].choices[0],
                         'DRIVER_HEARTBEAT_cmd_NOOP')
        self.assertEqual(db.messages[0].signals[0].choices[1],
                         'DRIVER_HEARTBEAT_cmd_SYNC')
        self.assertEqual(db.messages[0].signals[0].choices[2],
                         'DRIVER_HEARTBEAT_cmd_REBOOT')
        self.assertEqual(db.messages[1].name, 'IO_DEBUG')
        self.assertEqual(db.messages[2].name, 'MOTOR_CMD')
        self.assertEqual(db.messages[3].name, 'MOTOR_STATUS')
        self.assertEqual(db.messages[4].name, 'SENSOR_SONARS')

        sensor_sonars = db.messages[-1]

        self.assertFalse(db.messages[0].is_multiplexed())
        self.assertTrue(sensor_sonars.is_multiplexed())
        self.assertEqual(sensor_sonars.signals[-1].name, 'SENSOR_SONARS_no_filt_rear')
        self.assertEqual(sensor_sonars.signals[-1].multiplexer_ids, [1])
        self.assertEqual(sensor_sonars.signals[2].name, 'SENSOR_SONARS_left')
        self.assertEqual(sensor_sonars.signals[2].multiplexer_ids, [0])
        self.assertEqual(sensor_sonars.signals[0].name, 'SENSOR_SONARS_mux')
        self.assertEqual(sensor_sonars.signals[0].is_multiplexer, True)

        sensor_sonars.assert_signals_encodable({
            'SENSOR_SONARS_mux': 0,
            'SENSOR_SONARS_err_count': 1,
            'SENSOR_SONARS_left': 2,
            'SENSOR_SONARS_middle': 3,
            'SENSOR_SONARS_right': 4,
            'SENSOR_SONARS_rear': 5,
            #'foo':'bar',
        }, scaling=True)

        with self.assertRaises(cantools.database.EncodeError):
            sensor_sonars.assert_signals_encodable(123, scaling=True)

        self.assertEqual(sensor_sonars.signal_tree,
                         [
                             {
                                 'SENSOR_SONARS_mux': {
                                     0: [
                                         'SENSOR_SONARS_left',
                                         'SENSOR_SONARS_middle',
                                         'SENSOR_SONARS_right',
                                         'SENSOR_SONARS_rear'
                                     ],
                                     1: [
                                         'SENSOR_SONARS_no_filt_left',
                                         'SENSOR_SONARS_no_filt_middle',
                                         'SENSOR_SONARS_no_filt_right',
                                         'SENSOR_SONARS_no_filt_rear'
                                     ]
                                 }
                             },
                             'SENSOR_SONARS_err_count'
                         ])

        self.assertEqual(db.version, '')

    def test_socialledge_encode_decode_mux_0(self):
        """Encode and decode the signals in a SENSOR_SONARS frame with mux 0.

        """

        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/socialledge.dbc')

        frame_id = 200

        decoded_message = {
            'SENSOR_SONARS_mux': 0,
            'SENSOR_SONARS_err_count': 1,
            'SENSOR_SONARS_left': 2,
            'SENSOR_SONARS_middle': 3,
            'SENSOR_SONARS_right': 4,
            'SENSOR_SONARS_rear': 5
        }
        encoded_message = b'\x10\x00\x14\xe0\x01( \x03'

        encoded = db.encode_message(frame_id, decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

    def test_socialledge_encode_decode_mux_1(self):
        """Encode and decode the signals in a SENSOR_SONARS frame with mux 1.

        """

        db = cantools.database.Database()
        db.add_dbc_file('tests/files/dbc/socialledge.dbc')

        frame_id = 200

        decoded_message = {
            'SENSOR_SONARS_mux': 1,
            'SENSOR_SONARS_err_count': 2,
            'SENSOR_SONARS_no_filt_left': 3,
            'SENSOR_SONARS_no_filt_middle': 4,
            'SENSOR_SONARS_no_filt_right': 5,
            'SENSOR_SONARS_no_filt_rear': 6
        }
        encoded_message = b'!\x00\x1e\x80\x022\xc0\x03'

        encoded = db.encode_message(frame_id, decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

    def test_encode_decode_containers(self):
        """Encode and decode container messages

        """

        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')

        db_msg = db.get_message_by_name('OneToContainThemAll')

        orig_msg = [
            (
                'message1',
                {
                    'message1_SeqCounter': 123,
                    'message1_CRC': 456,
                    'signal6': 'zero',
                    'signal1': 5.2,
                    'signal5': 3.1415
                }
            ),
        ]

        encoded = db_msg.encode(orig_msg)
        encoded2 = db.encode_message(db_msg.frame_id, orig_msg)
        encoded3 = db.encode_message(db_msg.name, orig_msg)

        self.assertEqual(encoded, b'\n\x0b\x0c\t{\x00\xc8\x01\x04V\x0eI@')
        self.assertEqual(encoded, encoded2)
        self.assertEqual(encoded, encoded3)

        # make sure that we do not accept signal name -> value
        # dictionaries when encoding container frames
        with self.assertRaises(ValueError):
            db.encode_message(db_msg.frame_id,
                              {'signal': 'value'},
                              strict=False)
        with self.assertRaises(ValueError):
            db_msg.encode({'signal': 'value'},
                          strict=False)

        # cannot decode a container without explicitly specifying that
        # containers ought to be decoded
        with self.assertRaises(cantools.database.DecodeError):
            decoded = db_msg.decode(encoded)
        with self.assertRaises(cantools.database.DecodeError):
            decoded = db.decode_message(db_msg.frame_id, encoded)

        decoded = db_msg.decode(encoded, decode_containers=True)
        decoded2 = db.decode_message(db_msg.frame_id,
                                     encoded,
                                     decode_containers=True)
        decoded3 = db.decode_message(db_msg.name,
                                     encoded,
                                     decode_containers=True)

        self.assertEqual(decoded[0][0].name, orig_msg[0][0])
        self.assertEqual(str(decoded[0][1]['signal6']),
                         orig_msg[0][1]['signal6'])
        self.assertEqual(decoded[0][1]['signal1'], 5)
        self.assertAlmostEqual(decoded[0][1]['signal5'], 3.1415)

        self.assertEqual(decoded, decoded2)
        self.assertEqual(decoded, decoded3)

        # make sure that we won't let ourselves disturb by trailing
        # garbage. A header ID of 0 means that the rest is padding.
        for padding in (b'\x00' * 4, b'\x00' * 11, b'\x00\x00\x00\xff\xaa'):
            decoded2 = db.decode_message(db_msg.frame_id,
                                         encoded + padding,
                                         decode_containers=True)
            self.assertEqual(decoded2, decoded)

        # specify a contained message as raw data
        orig_msg.append( (0xddeeff, b'\xa0\xa1\xa2\xa3\xa4') )
        encoded = db_msg.encode(orig_msg)
        self.assertEqual(encoded,
                         b'\n\x0b\x0c\t{\x00\xc8\x01\x04V\x0e'
                         b'I@\xdd\xee\xff\x05\xa0\xa1\xa2\xa3\xa4')


        decoded = db_msg.decode(encoded, decode_containers=True)
        self.assertEqual(decoded[0], decoded2[0])
        self.assertEqual(decoded[1], (0xddeeff, b'\xa0\xa1\xa2\xa3\xa4') )

        # specify a contained message using its name but the payload
        # as raw bytes
        orig_msg[-1] = ('message1', b'\xa0\xa1\xa2\xa3\xa4')
        with self.assertRaises(cantools.database.EncodeError):
            # fail if the raw payload's length is unequal to the size
            # specified of the contained message
            encoded2 = db_msg.encode(orig_msg)

        # succeed if the sizes match
        orig_msg[-1] = ('message1', b'\xa0\xa1\xa2\xa3\xa4\xa5\xa6\xa7\xa8')
        encoded2 = db_msg.encode(orig_msg)

        self.assertEqual(encoded2,
                         b'\n\x0b\x0c\t{\x00\xc8\x01\x04V\x0eI@\n\x0b\x0c\t'
                         b'\xa0\xa1\xa2\xa3\xa4\xa5\xa6\xa7\xa8')

    def test_encode_decode_containers_little_endian_header(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')
        db_msg = db.get_message_by_name('OneToContainThemAll')
        # CONTAINER-I-PDU-HEADER-BYTE-ORDER is MOST-SIGNIFICANT-BYTE-LAST
        db_msg.header_byte_order = 'little_endian'

        orig_msg = [
            (
                'message1',
                {
                    'message1_SeqCounter': 123,
                    'message1_CRC': 456,
                    'signal6': 'zero',
                    'signal1': 5.2,
                    'signal5': 3.1415
                }
            ),
            (0xddeeff, b'\xa0\xa1'),
        ]

        encoded = db_msg.encode(orig_msg)
        self.assertEqual(encoded,
                         b'\x0c\x0b\x0a\t{\x00\xc8\x01\x04V\x0eI@'
                         b'\xff\xee\xdd\x02\xa0\xa1')

        unpacked = db_msg.unpack_container(encoded)
        self.assertEqual(unpacked[0][0].name, 'message1')
        self.assertEqual(unpacked[1], (0xddeeff, b'\xa0\xa1'))

        decoded = db_msg.decode(encoded, decode_containers=True)
        self.assertEqual(decoded[0][0].name, 'message1')
        self.assertEqual(decoded[0][1]['message1_SeqCounter'], 123)
        self.assertEqual(decoded[0][1]['message1_CRC'], 456)

    def test_gather_signals(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')

        db_msg = db.get_message_by_name('MultiplexedMessage')

        global_signal_dict = {
            'MultiplexedStatic': 4,
            'MultiplexedMessage_selector1': 'SELECT_HELLO',
            'OneToContainThemAll_selector1': 'SELECT_WORLD',
            'Hello': 5,
            'World2': 1,
            'World1': 0,
            'MultiplexedStatic2': 123,
            'signal6' : 'zero',
            'signal1': 15,
            'signal5': 3.141529,

            'message1_SeqCounter': 123,
            'message1_CRC': 456,
        }

        msg_signal_dict = db_msg.gather_signals(global_signal_dict)

        self.assertEqual(list(msg_signal_dict),
                         ['MultiplexedStatic',
                          'MultiplexedMessage_selector1',
                          'MultiplexedStatic2',
                          'Hello'])

        # a missing signal should raise an exception
        del global_signal_dict['Hello']
        with self.assertRaises(cantools.database.EncodeError):
            msg_signal_dict = db_msg.gather_signals(global_signal_dict)

        global_signal_dict['MultiplexedMessage_selector1'] = 'SELECT_non_existant'
        with self.assertRaises(cantools.database.EncodeError):
            msg_signal_dict = db_msg.gather_signals(global_signal_dict)

        global_signal_dict['MultiplexedMessage_selector1'] = 'SELECT_WORLD'
        msg_signal_dict = db_msg.gather_signals(global_signal_dict)
        self.assertEqual(list(msg_signal_dict),
                         ['MultiplexedStatic',
                          'MultiplexedMessage_selector1',
                          'MultiplexedStatic2',
                          'World2',
                          'World1',
                          ])

        # test the gather method for container messages
        cmsg = db.get_message_by_name('OneToContainThemAll')

        cmplexer = cmsg.get_contained_message_by_name('multiplexed_message')
        ccontent = cmsg.gather_container([0xa0b0c, 'message1', cmplexer],
                                         global_signal_dict)

        cnames = [ x[0].name for x in ccontent ]
        self.assertEqual(cnames,
                         ['message1', 'message1', 'multiplexed_message'])
        csignals = [ list(x[1]) for x in ccontent ]
        self.assertEqual(csignals,
                         [['message1_SeqCounter', 'message1_CRC', 'signal6',
                           'signal1', 'signal5'],
                          ['message1_SeqCounter', 'message1_CRC', 'signal6',
                           'signal1', 'signal5'],
                          ['MultiplexedStatic',
                           'OneToContainThemAll_selector1',
                           'MultiplexedStatic2',
                           'World2',
                           'World1']
                          ])

        # unknown contained message
        with self.assertRaises(cantools.database.EncodeError):
            cmsg.gather_container([0x00733d], global_signal_dict)

        # make sure that what we've collected is encodable as a
        # container
        ccontent[0] = (0xa0b0c, ccontent[0][1])
        ccontent[1] = ('message1', ccontent[1][1])
        ccontent.append((0x010203, b'\x00\x11\x22'))
        cmsg.assert_container_encodable(ccontent, scaling=True)

        # dictionary as input type is not encodable for containers
        with self.assertRaises(cantools.database.EncodeError):
            cmsg.assert_container_encodable(msg_signal_dict, scaling=True)

        # normal messages don't support assert_container_encodable()
        with self.assertRaises(cantools.database.EncodeError):
            db_msg.assert_container_encodable(ccontent, scaling=True)

        # container messages don't support assert_signals_encodable()
        with self.assertRaises(cantools.database.EncodeError):
            cmsg.assert_signals_encodable(msg_signal_dict, scaling=True)

        # make sure that the content specification for containers
        # cannot be used for normal messages
        with self.assertRaises(cantools.database.EncodeError):
            cmsg.assert_signals_encodable(ccontent, scaling=True)

        # make sure that container messages messages cannot be
        # nested
        ccontent.append((cmsg, b'\x00\x11\x22'))
        with self.assertRaises(cantools.database.EncodeError):
            cmsg.assert_container_encodable(ccontent, scaling=True)
        del ccontent[-1]

        # make sure that messages without a header id cannot be contained
        db_msg.header_id = None
        ccontent = [ (db_msg, b'') ]
        with self.assertRaises(cantools.database.EncodeError):
            cmsg.assert_container_encodable(ccontent, scaling=True)

        # make sure that if payload is specified as raw data must
        # exhibit the correct length
        ccontent = [ ('message1', b'\x00\x11\x22\x33\x44\x55\x66\x77\x88') ]
        cmsg.assert_container_encodable(ccontent, scaling=True)
        ccontent = [ ('message1', b'\x00\x11\x22\x33\x44') ]
        with self.assertRaises(cantools.database.EncodeError):
            cmsg.assert_container_encodable(ccontent, scaling=True)

    def test_get_message_by_frame_id_and_name(self):
        with open('tests/files/dbc/motohawk.dbc') as fin:
            db = cantools.database.load(fin)

        message = db.get_message_by_name('ExampleMessage')
        self.assertEqual(message.name, 'ExampleMessage')

        message = db.get_message_by_frame_id(496)
        self.assertEqual(message.frame_id, 496)

    def test_get_signal_by_name(self):
        db = cantools.database.load_file('tests/files/dbc/foobar.dbc')

        message = db.get_message_by_name('Foo')

        signal = message.get_signal_by_name('Foo')
        self.assertEqual(signal.name, 'Foo')

        signal = message.get_signal_by_name('Bar')
        self.assertEqual(signal.name, 'Bar')

        with self.assertRaises(KeyError) as cm:
            message.get_signal_by_name('Fum')

        self.assertEqual(str(cm.exception), "'Fum'")

    def test_cp1252_dbc(self):
        db = cantools.database.load_file('tests/files/dbc/cp1252.dbc')

        self.assertEqual(
            db.nodes[0].comment,
            bytearray([
                v for v in range(256)
                if v not in [34, 129, 141, 143, 144, 157]
            ])[32:].decode('cp1252'))

    def test_the_homer(self):
        db = cantools.database.load_file('tests/files/kcd/the_homer.kcd')

        self.assertEqual(db.version, '1.23')
        self.assertEqual(len(db.nodes), 18)
        self.assertEqual(db.nodes[0].name, 'Motor ACME')
        self.assertEqual(db.nodes[1].name, 'Motor alternative supplier')
        self.assertEqual(len(db.buses), 3)
        self.assertEqual(db.buses[0].name, 'Motor')
        self.assertEqual(db.buses[1].name, 'Instrumentation')
        self.assertEqual(db.buses[2].name, 'Comfort')
        self.assertEqual(db.buses[0].comment, None)
        self.assertEqual(db.buses[0].baudrate, 500000)
        self.assertEqual(db.buses[1].baudrate, 125000)

        self.assertEqual(len(db.messages), 33)
        self.assertEqual(db.messages[0].frame_id, 0xa)
        self.assertEqual(db.messages[0].is_extended_frame, False)
        self.assertEqual(db.messages[0].is_fd, False)
        self.assertEqual(db.messages[0].name, 'Airbag')
        self.assertEqual(db.messages[0].length, 3)
        self.assertEqual(db.messages[0].senders, ['Brake ACME'])
        self.assertEqual(len(db.messages[0].signals), 8)
        self.assertEqual(db.messages[0].comment, None)
        self.assertEqual(db.messages[0].send_type, None)
        self.assertEqual(db.messages[0].cycle_time, None)
        self.assertEqual(db.messages[0].bus_name, 'Motor')

        self.assertEqual(db.messages[1].frame_id, 0x0B2)
        self.assertEqual(db.messages[1].name, 'ABS')
        self.assertEqual(db.messages[1].cycle_time, 100)
        self.assertEqual(db.messages[1].senders,
                         ['Brake ACME', 'Brake alternative supplier'])

        self.assertEqual(db.messages[3].frame_id, 0x400)
        self.assertEqual(db.messages[3].name, 'Emission')
        self.assertEqual(db.messages[3].length, 5)
        self.assertEqual(db.messages[3].senders, [])

        self.assertEqual(db.messages[-1].bus_name, 'Comfort')

        seat_configuration = db.messages[0].signals[-1]

        self.assertEqual(seat_configuration.name, 'SeatConfiguration')
        self.assertEqual(seat_configuration.start, 16)
        self.assertEqual(seat_configuration.length, 8)
        self.assertEqual(seat_configuration.receivers, [])
        self.assertEqual(seat_configuration.byte_order, 'little_endian')
        self.assertEqual(seat_configuration.is_signed, False)
        self.assertEqual(seat_configuration.is_float, False)
        self.assertEqual(seat_configuration.scale, 1)
        self.assertEqual(seat_configuration.offset, 0)
        self.assertEqual(seat_configuration.minimum, None)
        self.assertEqual(seat_configuration.maximum, None)
        self.assertEqual(seat_configuration.unit, None)
        self.assertEqual(seat_configuration.choices, None)
        self.assertEqual(seat_configuration.comment, None)

        tank_temperature = db.messages[10].signals[1]

        self.assertEqual(tank_temperature.name, 'TankTemperature')
        self.assertEqual(tank_temperature.start, 16)
        self.assertEqual(tank_temperature.length, 16)
        self.assertEqual(tank_temperature.receivers, [])
        self.assertEqual(tank_temperature.byte_order, 'little_endian')
        self.assertEqual(tank_temperature.is_signed, True)
        self.assertEqual(tank_temperature.is_float, False)
        self.assertEqual(tank_temperature.scale, 1)
        self.assertEqual(tank_temperature.offset, 0)
        self.assertEqual(tank_temperature.minimum, None)
        self.assertEqual(tank_temperature.maximum, None)
        self.assertEqual(tank_temperature.unit, 'Cel')
        self.assertEqual(tank_temperature.choices, None)
        self.assertEqual(tank_temperature.comment, None)

        info_0 = db.messages[1].signals[0]

        self.assertEqual(info_0.name, 'Info0')
        self.assertEqual(info_0.start, 0)
        self.assertEqual(info_0.length, 8)
        self.assertEqual(info_0.receivers, [])
        self.assertEqual(info_0.byte_order, 'little_endian')
        self.assertEqual(info_0.is_signed, False)
        self.assertEqual(info_0.is_float, False)
        self.assertEqual(info_0.is_multiplexer, False)
        self.assertEqual(info_0.multiplexer_ids, [0])
        self.assertEqual(info_0.multiplexer_signal, 'ABS_InfoMux')

        info_2 = db.messages[1].signals[1]

        self.assertEqual(info_2.name, 'Info2')
        self.assertEqual(info_2.start, 0)
        self.assertEqual(info_2.length, 8)
        self.assertEqual(info_2.receivers, [])
        self.assertEqual(info_2.byte_order, 'little_endian')
        self.assertEqual(info_2.is_signed, False)
        self.assertEqual(info_2.is_float, False)
        self.assertEqual(info_2.is_multiplexer, False)
        self.assertEqual(info_2.multiplexer_ids, [1])
        self.assertEqual(info_2.multiplexer_signal, 'ABS_InfoMux')

        info_4 = db.messages[1].signals[2]

        self.assertEqual(info_4.name, 'Info4')
        self.assertEqual(info_4.start, 0)
        self.assertEqual(info_4.length, 8)
        self.assertEqual(info_4.receivers, [])
        self.assertEqual(info_4.byte_order, 'little_endian')
        self.assertEqual(info_4.is_signed, False)
        self.assertEqual(info_4.is_float, False)
        self.assertEqual(info_4.is_multiplexer, False)
        self.assertEqual(info_4.multiplexer_ids, [2])
        self.assertEqual(info_4.multiplexer_signal, 'ABS_InfoMux')

        info_6 = db.messages[1].signals[3]

        self.assertEqual(info_6.name, 'Info6')
        self.assertEqual(info_6.start, 0)
        self.assertEqual(info_6.length, 8)
        self.assertEqual(info_6.receivers, [])
        self.assertEqual(info_6.byte_order, 'little_endian')
        self.assertEqual(info_6.is_signed, False)
        self.assertEqual(info_6.is_float, False)
        self.assertEqual(info_6.is_multiplexer, False)
        self.assertEqual(info_6.multiplexer_ids, [3])
        self.assertEqual(info_6.multiplexer_signal, 'ABS_InfoMux')

        abs_info_mux = db.messages[1].signals[8]
        self.assertEqual(abs_info_mux.name, 'ABS_InfoMux')
        self.assertEqual(abs_info_mux.start, 16)
        self.assertEqual(abs_info_mux.length, 2)
        self.assertEqual(abs_info_mux.receivers, [])
        self.assertEqual(abs_info_mux.byte_order, 'little_endian')
        self.assertEqual(abs_info_mux.is_signed, False)
        self.assertEqual(abs_info_mux.is_float, False)
        self.assertEqual(abs_info_mux.is_multiplexer, True)
        self.assertEqual(abs_info_mux.multiplexer_ids, None)
        self.assertEqual(abs_info_mux.multiplexer_signal, None)

        outside_temp = db.messages[1].signals[9]

        self.assertEqual(outside_temp.name, 'OutsideTemp')
        self.assertEqual(outside_temp.start, 18)
        self.assertEqual(outside_temp.length, 12)
        self.assertEqual(outside_temp.receivers, ['BodyComputer'])
        self.assertEqual(outside_temp.byte_order, 'little_endian')
        self.assertEqual(outside_temp.is_signed, False)
        self.assertEqual(outside_temp.is_float, False)
        self.assertEqual(outside_temp.scale, 0.05)
        self.assertEqual(outside_temp.offset, -40)
        self.assertEqual(outside_temp.minimum, 0)
        self.assertEqual(outside_temp.maximum, 100)
        self.assertEqual(outside_temp.unit, 'Cel')
        self.assertEqual(outside_temp.choices, {0: 'init'})
        self.assertEqual(outside_temp.comment, 'Outside temperature.')

        speed_km = db.messages[1].signals[10]

        self.assertEqual(speed_km.name, 'SpeedKm')
        self.assertEqual(speed_km.start, 30)
        self.assertEqual(speed_km.length, 24)
        self.assertEqual(speed_km.receivers, ['BodyComputer'])
        self.assertEqual(speed_km.byte_order, 'little_endian')
        self.assertEqual(speed_km.is_signed, False)
        self.assertEqual(speed_km.is_float, False)
        self.assertEqual(speed_km.scale, 0.2)
        self.assertEqual(speed_km.offset, 0)
        self.assertEqual(speed_km.minimum, None)
        self.assertEqual(speed_km.maximum, None)
        self.assertEqual(speed_km.unit, 'km/h')
        self.assertEqual(speed_km.choices, {16777215: 'invalid'})
        self.assertEqual(speed_km.comment,
                         'Middle speed of front wheels in kilometers per hour.')

        self.assertEqual(db.messages[1].signal_tree,
                         [
                             {
                                 'ABS_InfoMux': {
                                     0: ['Info0', 'Info1'],
                                     1: ['Info2', 'Info3'],
                                     2: ['Info4', 'Info5'],
                                     3: ['Info6', 'Info7']
                                 }
                             },
                             'OutsideTemp',
                             'SpeedKm',
                             'Handbrake'
        ])

        ambient_lux = db.messages[24].signals[0]

        self.assertEqual(ambient_lux.name, 'AmbientLux')
        self.assertEqual(ambient_lux.start, 0)
        self.assertEqual(ambient_lux.length, 64)
        self.assertEqual(ambient_lux.receivers, [])
        self.assertEqual(ambient_lux.byte_order, 'little_endian')
        self.assertEqual(ambient_lux.is_signed, False)
        self.assertEqual(ambient_lux.is_float, True)
        self.assertEqual(ambient_lux.scale, 1)
        self.assertEqual(ambient_lux.offset, 0)
        self.assertEqual(ambient_lux.minimum, None)
        self.assertEqual(ambient_lux.maximum, None)
        self.assertEqual(ambient_lux.unit, 'Lux')
        self.assertEqual(ambient_lux.choices, None)
        self.assertEqual(ambient_lux.comment, None)

        windshield_humidity = db.messages[25].signals[0]

        self.assertEqual(windshield_humidity.name, 'Windshield')
        self.assertEqual(windshield_humidity.start, 0)
        self.assertEqual(windshield_humidity.length, 32)
        self.assertEqual(windshield_humidity.receivers, [])
        self.assertEqual(windshield_humidity.byte_order, 'little_endian')
        self.assertEqual(windshield_humidity.is_signed, False)
        self.assertEqual(windshield_humidity.is_float, True)
        self.assertEqual(windshield_humidity.scale, 1)
        self.assertEqual(windshield_humidity.offset, 0)
        self.assertEqual(windshield_humidity.minimum, None)
        self.assertEqual(windshield_humidity.maximum, None)
        self.assertEqual(windshield_humidity.unit, '% RH')
        self.assertEqual(windshield_humidity.choices, None)
        self.assertEqual(windshield_humidity.comment, None)

        wheel_angle = db.messages[4].signals[1]

        self.assertEqual(wheel_angle.name, 'WheelAngle')
        self.assertEqual(wheel_angle.start, 1)
        self.assertEqual(wheel_angle.length, 14)
        self.assertEqual(wheel_angle.receivers, [])
        self.assertEqual(wheel_angle.byte_order, 'little_endian')
        self.assertEqual(wheel_angle.is_signed, False)
        self.assertEqual(wheel_angle.is_float, False)
        self.assertEqual(wheel_angle.scale, 0.1)
        self.assertEqual(wheel_angle.offset, -800)
        self.assertEqual(wheel_angle.minimum, None)
        self.assertEqual(wheel_angle.maximum, None)
        self.assertEqual(wheel_angle.unit, 'deg')
        self.assertEqual(wheel_angle.choices,
                         {
                             0: 'left',
                             8000: 'straight',
                             16000: 'right',
                             16382: 'init',
                             16383: 'sensor '
                         })
        self.assertEqual(wheel_angle.comment, None)

        big_endian_a = db.get_message_by_name('BigEndian').signals[0]

        self.assertEqual(big_endian_a.name, 'A')
        self.assertEqual(big_endian_a.start, 7)
        self.assertEqual(big_endian_a.length, 17)
        self.assertEqual(big_endian_a.receivers, [])
        self.assertEqual(big_endian_a.byte_order, 'big_endian')
        self.assertEqual(big_endian_a.is_signed, False)
        self.assertEqual(big_endian_a.is_float, False)
        self.assertEqual(big_endian_a.scale, 1)
        self.assertEqual(big_endian_a.offset, 0)
        self.assertEqual(big_endian_a.minimum, None)
        self.assertEqual(big_endian_a.maximum, None)
        self.assertEqual(big_endian_a.unit, None)
        self.assertEqual(big_endian_a.choices, None)
        self.assertEqual(big_endian_a.comment, None)

        message = db.get_message_by_name('LittleEndianAuto')
        self.assertEqual(message.length, 1)

        message = db.get_message_by_name('BigEndianAuto')
        self.assertEqual(message.length, 1)

        message = db.get_message_by_name('LittleBigEndianAuto')
        self.assertEqual(message.length, 1)

    def test_the_homer_encode_length(self):
        db = cantools.database.Database()
        db.add_kcd_file('tests/files/kcd/the_homer.kcd')

        frame_id = 0x400
        decoded_message = {
            'MIL': 0,
            'Enginespeed': 127,
            'NoxSensor': 127,
        }
        encoded_message = b'\xfe\x00\xfe\x00\x00'

        encoded = db.encode_message(frame_id, decoded_message)
        self.assertEqual(len(encoded), 5)
        self.assertEqual(encoded, encoded_message)

    def test_the_homer_float(self):
        db = cantools.database.Database()
        db.add_kcd_file('tests/files/kcd/the_homer.kcd')

        # Message 1 (binary64).
        frame_id = 0x732

        decoded_message = {'AmbientLux': math.pi}
        encoded_message = b'\x18\x2d\x44\x54\xfb\x21\x09\x40'

        encoded = db.encode_message(frame_id, decoded_message)
        self.assertEqual(len(encoded), 8)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

        # Message 2 (binary32).
        frame_id = 0x745

        decoded_message = {'Windshield': 3.1415927410125732}
        encoded_message = b'\xdb\x0f\x49\x40'

        encoded = db.encode_message(frame_id, decoded_message)
        self.assertEqual(len(encoded), 4)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message(frame_id, encoded)
        self.assertEqual(decoded, decoded_message)

    def test_the_homer_encode_decode_choices(self):
        db = cantools.database.load_file('tests/files/kcd/the_homer.kcd')

        messages = [
            ({'EngagedGear': 'disengaged'}, b'\x00\x00'),
            ({'EngagedGear': '1'}, b'\x00\x10'),
            ({'EngagedGear': '2'}, b'\x00\x20'),
            ({'EngagedGear': '3'}, b'\x00\x30'),
            ({'EngagedGear': '4'}, b'\x00\x40'),
            ({'EngagedGear': '5'}, b'\x00\x50'),
            ({'EngagedGear': '6'}, b'\x00\x60'),
            ({'EngagedGear': 7}, b'\x00\x70'),
            ({'EngagedGear': 8}, b'\x00\x80'),
            ({'EngagedGear': 9}, b'\x00\x90'),
            ({'EngagedGear': 'reverse'}, b'\x00\xa0'),
            ({'EngagedGear': 'Unspecific error'}, b'\x00\xf0')
        ]

        for decoded_message, encoded_message in messages:
            encoded = db.encode_message('Gear', decoded_message)
            self.assertEqual(encoded, encoded_message)
            decoded = db.decode_message('Gear', encoded)
            self.assertEqual(decoded, decoded_message)

    def test_the_homer_encode_decode_choice_scaling(self):
        """Verify a label/enum matches the raw value, and is not affected by
        scaling.

        """

        db = cantools.database.load_file('tests/files/kcd/the_homer.kcd')

        messages = [
            (0x700, {'EnumTest': 'one'}, b'\x80\x00\x00\x00\x00\x00\x00\x00'),
            (0x700, {'EnumTest': 'two'}, b'\xff\x00\x00\x00\x00\x00\x00\x00'),
            (0x701, {'EnumTestFloat': 'one'}, b'\x00\x00\x00\x43\x00\x00\x00\x00'),
            (0x701, {'EnumTestFloat': 'two'}, b'\x00\x00\x7f\x43\x00\x00\x00\x00'),

            # Verify encode/decode using int/float to verify scaling
            # still works.
            (0x700, {'EnumTest': 4}, b'\x02\x00\x00\x00\x00\x00\x00\x00'),
            (0x701, {'EnumTestFloat': 4}, b'\x00\x00\x00\x40\x00\x00\x00\x00'),
            (0x700, {'EnumTest': 4.0}, b'\x02\x00\x00\x00\x00\x00\x00\x00'),
            (0x701, {'EnumTestFloat': 4.0}, b'\x00\x00\x00\x40\x00\x00\x00\x00')
        ]

        for message_id, decoded_message, encoded_message in messages:
            encoded = db.encode_message(message_id, decoded_message)
            self.assertEqual(encoded, encoded_message)
            decoded = db.decode_message(message_id, encoded)
            self.assertEqual(decoded, decoded_message)

    def test_the_homer_encode_decode_big_endian(self):
        db = cantools.database.load_file('tests/files/kcd/the_homer.kcd')

        decoded_message = {
            'A': 0x140fa,
            'B': 1,
            'C': 18
        }
        encoded_message = b'\xa0\x7d\x64'

        encoded = db.encode_message('BigEndian', decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = db.decode_message('BigEndian', encoded)
        self.assertEqual(decoded, decoded_message)

    def test_the_homer_encode_decode_signed(self):
        db = cantools.database.load_file('tests/files/kcd/the_homer.kcd')

        datas = [
            (
                {
                    'TankLevel': 0,
                    'TankTemperature': -32768,
                    'FillingStatus': 0
                },
                b'\x00\x00\x00\x80\x00'
            ),
            (
                {
                    'TankLevel': 65535,
                    'TankTemperature': 32767,
                    'FillingStatus': 15
                },
                b'\xff\xff\xff\x7f\x0f'
            )
        ]

        for decoded_message, encoded_message in datas:
            encoded = db.encode_message('TankController', decoded_message)
            self.assertEqual(encoded, encoded_message)
            decoded = db.decode_message('TankController', encoded)
            self.assertEqual(decoded, decoded_message)

    def test_empty_kcd(self):
        db = cantools.database.load_file('tests/files/kcd/empty.kcd')

        self.assertEqual(db.version, None)
        self.assertEqual(db.nodes, [])

    def test_kcd_document_comment(self):
        db = cantools.database.load_file('tests/files/kcd/tester.kcd')
        self.assertEqual(db.comment, '\n    Simulator.\n  ')
        self.assertEqual(db.version, '1.0')

        db.comment = 'Vehicle A & B\r\nRevision <2>'
        output = db.as_kcd_string()
        document = ElementTree.fromstring(output).find('{*}Document')
        self.assertEqual(document.text, db.comment)
        self.assertEqual(document.get('version'), '1.0')
        self.assertEqual(cantools.database.load_string(output, 'kcd').comment,
                         db.comment)

    def test_kcd_blank_document_preserves_existing_comment(self):
        db = cantools.database.Database(comment='Original')
        db.add_kcd_file('tests/files/kcd/signal_range.kcd')
        self.assertEqual(db.comment, 'Original')
        db.add_kcd_string('<NetworkDefinition xmlns="http://kayak.2codeornot2code.org/1.0">'
                          '<Document>&#160;</Document></NetworkDefinition>')
        self.assertEqual(db.comment, '\xa0')

    def test_auto_message_length_kcd(self):
        db = cantools.database.load_file(
            'tests/files/kcd/auto_message_length.kcd')

        self.assertEqual(db.messages[0].length, 8)

    def test_kcd_attribute_whitespace(self):
        db = cantools.database.load_string(
            '<NetworkDefinition xmlns="http://kayak.2codeornot2code.org/1.0">'
            '  <Bus name="Bus">'
            '    <Message id="0x1" name=" Msg " format=" extended&#x9;"'
            '             fd="&#xD;true " length=" auto ">'
            '      <Signal name="Temp" offset="0" length="16" endianess=" big&#xA;">'
            '        <Value type=" signed " unit=" degC "/>'
            '      </Signal>'
            '      <Signal name="Speed" offset="16" length="32">'
            '        <Value type="single&#x9;"/>'
            '      </Signal>'
            '    </Message>'
            '  </Bus>'
            '</NetworkDefinition>', 'kcd')

        message = db.get_message_by_name(' Msg ')
        self.assertTrue(message.is_extended_frame)
        self.assertTrue(message.is_fd)
        self.assertEqual(message.length, 6)
        self.assertEqual(message.decode(bytes.fromhex('ff fe 00 00 80 3f')),
                         {'Temp': -2, 'Speed': 1.0})
        self.assertEqual(message.get_signal_by_name('Temp').unit, ' degC ')

    def test_kcd_fd_message(self):
        """The fd attribute of a KCD message marks it as a CAN FD
        message.

        """

        db = cantools.database.load_string(
            '<NetworkDefinition '
            'xmlns="http://kayak.2codeornot2code.org/1.0">'
            '  <Bus name="Bus1">'
            '    <Message id="0x1" name="Fd" length="64" fd="true"/>'
            '    <Message id="0x2" name="FdOne" length="12" fd="1"/>'
            '    <Message id="0x3" name="NotFd" length="8" fd="false"/>'
            '    <Message id="0x4" name="Classic" length="8"/>'
            '  </Bus>'
            '</NetworkDefinition>',
            database_format='kcd')

        self.assertEqual({message.name: message.is_fd
                          for message in db.messages},
                         {
                             'Fd': True,
                             'FdOne': True,
                             'NotFd': False,
                             'Classic': False
                         })

    def test_invalid_kcd(self):
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_string('<WrongRootElement/>',
                                    database_format='kcd')

        self.assertEqual(
            str(cm.exception),
            'KCD: "Expected root element tag '
            '{http://kayak.2codeornot2code.org/1.0}NetworkDefinition, but '
            'got WrongRootElement."')

    def test_kcd_unknown_node_ref(self):
        # A Producer/Consumer NodeRef whose id is not declared by any
        # Node element must not become a None sender/receiver, which
        # later breaks dumping. The reference is left out instead.
        with self.assertLogs('cantools', 'WARNING') as logs:
            db = cantools.database.load_string(
                '<NetworkDefinition '
                'xmlns="http://kayak.2codeornot2code.org/1.0">'
                '  <Node id="1" name="Node1"/>'
                '  <Bus name="Bus1">'
                '    <Message id="1" name="Message1" length="8">'
                '      <Producer><NodeRef id="99"/><NodeRef id="1"/></Producer>'
                '      <Signal name="Signal1" offset="0" length="8">'
                '        <Consumer><NodeRef id="98"/></Consumer>'
                '      </Signal>'
                '    </Message>'
                '  </Bus>'
                '</NetworkDefinition>',
                database_format='kcd')

        self.assertEqual(db.messages[0].senders, ['Node1'])
        self.assertEqual(db.messages[0].signals[0].receivers, [])
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            ["Ignoring the reference to the unknown node id '99'.",
             "Ignoring the reference to the unknown node id '98'."])
        self.assertNotIn('99', db.as_kcd_string())

        # Whitespace around a declared id still resolves to that node.
        db = cantools.database.load_string(
            '<NetworkDefinition '
            'xmlns="http://kayak.2codeornot2code.org/1.0">'
            '  <Node id=" 1 " name="Node1"/>'
            '  <Bus name="Bus1">'
            '    <Message id="1" name="Message1" length="8">'
            '      <Producer><NodeRef id="1"/></Producer>'
            '    </Message>'
            '  </Bus>'
            '</NetworkDefinition>',
            database_format='kcd')
        self.assertEqual(db.messages[0].senders, ['Node1'])

    def test_multiline_notes_kcd(self):
        # A Notes element may hold more than a single text node. Make sure
        # the whole note ends up in the comment instead of only the text
        # before the first child element.
        db = cantools.database.load_string(
            '<NetworkDefinition '
            'xmlns="http://kayak.2codeornot2code.org/1.0">'
            '  <Node id="1" name="Node1"/>'
            '  <Bus name="Bus1">'
            '    <Message id="1" name="Message1">'
            '      <Notes>First line<br/>Second line</Notes>'
            '      <Producer><NodeRef id="1"/></Producer>'
            '      <Signal name="Signal1" offset="0" length="8">'
            '        <Notes>Alpha<br/>Beta</Notes>'
            '      </Signal>'
            '    </Message>'
            '  </Bus>'
            '</NetworkDefinition>',
            database_format='kcd')

        message = db.messages[0]
        self.assertEqual(message.comment, 'First lineSecond line')
        self.assertEqual(message.signals[0].comment, 'AlphaBeta')

    def test_kcd_signal_in_several_mux_groups(self):
        """A signal listed with the same definition in the MuxGroup of
        each of its multiplexer ids is loaded as one signal with all of
        these ids.

        """

        def load(mux_groups):
            return cantools.database.load_string(
                '<NetworkDefinition '
                'xmlns="http://kayak.2codeornot2code.org/1.0">'
                '  <Bus name="Bus1">'
                '    <Message id="1" name="Message1" length="8">'
                '      <Multiplex name="Mux" offset="0" length="8">'
                + mux_groups +
                '      </Multiplex>'
                '    </Message>'
                '  </Bus>'
                '</NetworkDefinition>',
                database_format='kcd',
                strict=False).messages[0]

        def ids(message, name):
            return [signal.multiplexer_ids
                    for signal in message.signals
                    if signal.name == name]

        # Same definition, written out and with KCD's defaults.
        message = load(
            '<MuxGroup count="1"><Signal name="X" offset="8"/></MuxGroup>'
            '<MuxGroup count="2"><Signal name="Y" offset="16"/></MuxGroup>'
            '<MuxGroup count="3">'
            '  <Signal name="X" offset="8" length="1" endianess="little">'
            '    <Value type="unsigned" slope="1" intercept="0"/>'
            '  </Signal>'
            '</MuxGroup>')
        self.assertEqual(ids(message, 'X'), [[1, 3]])
        self.assertEqual(ids(message, 'Y'), [[2]])
        self.assertEqual(message.signal_tree,
                         [{'Mux': {1: ['X'], 2: ['Y'], 3: ['X']}}])
        self.assertEqual(message.decode(b'\x03\x01' + 6 * b'\x00'),
                         {'Mux': 3, 'X': 1})

        # Different definitions stay separate signals.
        message = load(
            '<MuxGroup count="1"><Signal name="X" offset="8"/></MuxGroup>'
            '<MuxGroup count="2"><Signal name="X" offset="16"/></MuxGroup>')
        self.assertEqual(ids(message, 'X'), [[1], [2]])

        # So do all listings of a name if only some of them are equal.
        message = load(
            '<MuxGroup count="1"><Signal name="X" offset="8"/></MuxGroup>'
            '<MuxGroup count="2">'
            '  <Signal name="X" offset="8"><Value slope="2"/></Signal>'
            '</MuxGroup>'
            '<MuxGroup count="3"><Signal name="X" offset="8"/></MuxGroup>')
        self.assertEqual(ids(message, 'X'), [[1], [2], [3]])

        # And a name listed twice under the same id.
        message = load(
            '<MuxGroup count="1">'
            '  <Signal name="X" offset="8"/>'
            '  <Signal name="X" offset="8"/>'
            '</MuxGroup>')
        self.assertEqual(ids(message, 'X'), [[1], [1]])

        db = cantools.database.load_file('tests/files/kcd/the_homer.kcd')
        message = db.get_message_by_name('Radio')
        self.assertEqual(ids(message, 'StationId7'), [[6, 7]])

    def test_jopp_5_0_sym(self):
        db = cantools.database.Database()

        with self.assertRaises(ParseError) as cm:
            db.add_sym_file('tests/files/sym/jopp-5.0.sym')

        self.assertEqual(str(cm.exception), 'Only SYM version 6.0 is supported.')

    def test_add_sym_file_default_encoding(self):
        filename = 'tests/files/sym/special-chars-6.0.sym'
        db = cantools.database.Database()
        db.add_sym_file(filename)

        self.assertEqual(db.as_sym_string(),
                         cantools.database.load_file(filename).as_sym_string())
        self.assertNotIn('\N{REPLACEMENT CHARACTER}', db.as_sym_string())

    def internal_test_jopp_6_0_sym(self, test_sym_string):
        db = cantools.database.Database()
        db.add_sym_file('tests/files/sym/jopp-6.0.sym')
        if test_sym_string:
            db = cantools.database.load_string(db.as_sym_string())

        self.assertEqual(len(db.messages), 7)
        self.assertEqual(len(db.messages[0].signals), 0)

        # Message1.
        message_1 = db.messages[3]
        self.assertEqual(message_1.frame_id, 0)
        self.assertEqual(message_1.is_extended_frame, False)
        self.assertEqual(message_1.is_fd, False)
        self.assertEqual(message_1.name, 'Message1')
        self.assertEqual(message_1.length, 8)
        self.assertSequenceEqual(message_1.senders, ['ECU', 'Peripherals'])
        self.assertEqual(message_1.send_type, None)
        self.assertEqual(message_1.cycle_time, 30)
        self.assertEqual(len(message_1.signals), 2)
        self.assertEqual(message_1.comment, 'apa')
        self.assertEqual(message_1.bus_name, None)

        signal_1 = message_1.signals[0]
        self.assertEqual(signal_1.name, 'Signal1')
        self.assertEqual(signal_1.start, 0)
        self.assertEqual(signal_1.length, 11)
        self.assertEqual(signal_1.receivers, [])
        self.assertEqual(signal_1.byte_order, 'little_endian')
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, 255)
        self.assertEqual(signal_1.unit, 'A')
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comment, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)
        self.assertEqual(signal_1.spn, 1234)

        signal_2 = message_1.signals[1]
        self.assertEqual(signal_2.name, 'Signal2')
        self.assertEqual(signal_2.start, 32)
        self.assertEqual(signal_2.length, 32)
        self.assertEqual(signal_2.receivers, [])
        self.assertEqual(signal_2.byte_order, 'little_endian')
        self.assertEqual(signal_2.is_signed, False)
        self.assertEqual(signal_2.is_float, True)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, 48)
        self.assertEqual(signal_2.minimum, 16)
        self.assertEqual(signal_2.maximum, 130)
        self.assertEqual(signal_2.unit, 'V')
        self.assertEqual(signal_2.choices, None)
        self.assertEqual(signal_2.comment, 'bbb')
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)
        self.assertEqual(signal_2.spn, None)

        # Message2.
        message_2 = db.messages[1]
        self.assertEqual(message_2.frame_id, 0x22)
        self.assertEqual(message_2.is_extended_frame, True)
        self.assertEqual(message_2.is_fd, False)
        self.assertEqual(message_2.name, 'Message2')
        self.assertEqual(message_2.length, 8)
        self.assertSequenceEqual(message_2.senders, ['Peripherals'])
        self.assertEqual(message_2.send_type, None)
        self.assertEqual(message_2.cycle_time, None)
        self.assertEqual(len(message_2.signals), 1)
        self.assertEqual(message_2.comment, None)
        self.assertEqual(message_2.bus_name, None)
        self.assertEqual(message_2.is_multiplexed(), False)

        signal_3 = message_2.signals[0]
        self.assertEqual(signal_3.name, 'Signal3')
        self.assertEqual(signal_3.start, 5)
        self.assertEqual(signal_3.length, 11)
        self.assertEqual(signal_3.receivers, [])
        self.assertEqual(signal_3.byte_order, 'big_endian')
        self.assertEqual(signal_3.is_signed, True)
        self.assertEqual(signal_3.is_float, False)
        self.assertEqual(signal_3.scale, 1)
        self.assertEqual(signal_3.offset, 0)
        self.assertEqual(signal_3.minimum, 0)
        self.assertEqual(signal_3.maximum, 1)
        self.assertEqual(signal_3.unit, None)
        self.assertEqual(signal_3.choices, {0: 'foo', 1: 'bar'})
        self.assertEqual(signal_3.comment, None)
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)
        self.assertEqual(signal_3.spn, None)

        # Symbol2.
        signal_4 = db.messages[5].signals[0]
        self.assertEqual(signal_4.name, 'Signal4')
        self.assertEqual(signal_4.start, 0)
        self.assertEqual(signal_4.length, 64)
        self.assertEqual(signal_4.receivers, [])
        self.assertEqual(signal_4.byte_order, 'little_endian')
        self.assertEqual(signal_4.is_signed, False)
        self.assertEqual(signal_4.is_float, True)
        self.assertEqual(signal_4.scale, 6)
        self.assertEqual(signal_4.offset, 5)
        self.assertEqual(signal_4.minimum, -1.7e+308)
        self.assertEqual(signal_4.maximum, 1.7e+308)
        self.assertEqual(signal_4.unit, '*UU')
        self.assertEqual(signal_4.choices, None)
        self.assertEqual(signal_4.comment, None)
        self.assertEqual(signal_4.is_multiplexer, False)
        self.assertEqual(signal_4.multiplexer_ids, None)
        self.assertEqual(signal_4.spn, None)

        # Symbol3.
        symbol_3 = db.messages[6]
        self.assertEqual(symbol_3.frame_id, 0x33)
        self.assertEqual(symbol_3.length, 8)
        self.assertEqual(symbol_3.is_multiplexed(), True)
        self.assertEqual(len(symbol_3.signals), 4)
        self.assertSequenceEqual(symbol_3.senders, ['ECU', 'Peripherals'])
        multiplexer = symbol_3.signals[0]
        self.assertEqual(multiplexer.name, 'Multiplexer1')
        self.assertEqual(multiplexer.start, 0)
        self.assertEqual(multiplexer.length, 3)
        self.assertEqual(multiplexer.is_multiplexer, True)
        self.assertEqual(multiplexer.multiplexer_ids, None)
        signal_1 = symbol_3.signals[1]
        self.assertEqual(signal_1.name, 'Signal1')
        self.assertEqual(signal_1.start, 3)
        self.assertEqual(signal_1.length, 11)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, [0])
        signal_2 = symbol_3.signals[2]
        self.assertEqual(signal_2.name, 'Signal2')
        self.assertEqual(signal_2.start, 6)
        self.assertEqual(signal_2.length, 32)
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, [1])
        signal_3 = symbol_3.signals[3]
        self.assertEqual(signal_3.name, 'Signal3')
        self.assertEqual(signal_3.start, 14)
        self.assertEqual(signal_3.length, 11)
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, [2])

        # Message3.
        message_3 = db.messages[4]
        self.assertEqual(message_3.frame_id, 0xA)
        self.assertEqual(message_3.length, 8)
        signal_3 = message_3.signals[0]
        self.assertEqual(signal_3.name, 'Signal3')
        self.assertEqual(signal_3.start, 7)
        self.assertEqual(signal_3.length, 11)
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)

        # Encode and decode.
        frame_id = 0x009
        encoded = db.encode_message(frame_id, {})
        self.assertEqual(len(encoded), 8)
        self.assertEqual(encoded, 8 * b'\x00')
        decoded = db.decode_message(frame_id, encoded)
        self.assertEqual(decoded, {})

        frame_id = 0x022
        encoded = db.encode_message(frame_id, {'Signal3': 'bar'}, force_extended_id=True)
        self.assertEqual(len(encoded), 8)
        self.assertEqual(encoded, b'\x00\x08\x00\x00\x00\x00\x00\x00')
        decoded = db.decode_message(frame_id, encoded, force_extended_id=True)
        self.assertEqual(decoded['Signal3'], 'bar')

    def test_jopp_6_0_sym(self):
        self.internal_test_jopp_6_0_sym(False)

    def test_jopp_6_0_sym_re_read(self):
        self.internal_test_jopp_6_0_sym(True)

    def test_multiline_enum_sym_parsing(self):
        db = cantools.database.load_file('tests/files/sym/test_multiline_enum.sym')
        cantools.database.dump_file(db, 'tests/files/sym/test_multiline_enum_dump.sym')
        db_reloaded = cantools.database.load_file('tests/files/sym/test_multiline_enum_dump.sym')

        self.assertTrue(db.is_similar(db_reloaded, include_format_specifics=False))
        os.remove('tests/files/sym/test_multiline_enum_dump.sym')

    def test_empty_6_0_sym(self):
        db = cantools.database.load_file('tests/files/sym/empty-6.0.sym')

        self.assertEqual(db.version, '6.0')
        self.assertEqual(len(db.messages), 0)

    def test_send_6_0_sym(self):
        db = cantools.database.load_file('tests/files/sym/send-6.0.sym')

        self.assertEqual(db.version, '6.0')
        self.assertEqual(len(db.messages), 1)
        self.assertEqual(db.messages[0].name, 'Symbol1')

    def test_receive_6_0_sym(self):
        db = cantools.database.load_file('tests/files/sym/receive-6.0.sym')

        self.assertEqual(db.version, '6.0')
        self.assertEqual(len(db.messages), 1)
        self.assertEqual(db.messages[0].name, 'Symbol1')

    def test_sendreceive_6_0_sym(self):
        db = cantools.database.load_file('tests/files/sym/sendreceive-6.0.sym')

        self.assertEqual(db.version, '6.0')
        self.assertEqual(len(db.messages), 1)
        self.assertEqual(db.messages[0].name, 'Symbol1')

    def test_as_sym_string_empty_database(self):
        # as_sym_string() on a database with no messages must not crash
        # (regression: _dump_signals checked an unbound loop variable).
        db = cantools.database.Database(messages=[])

        sym = db.as_sym_string()
        self.assertIn('FormatVersion', sym)
        # ... and round-trips back to an empty database.
        reloaded = cantools.database.load_string(sym, 'sym')
        self.assertEqual(len(reloaded.messages), 0)

    def test_as_sym_string_last_message_without_signals(self):
        # When the last message has no signals, the {SIGNALS} block defining
        # the earlier messages' signals must still be written; otherwise the
        # emitted SYM references signals it never defines and cannot be re-read
        # (regression: the guard used the loop variable, not the accumulator).
        speed = Signal(name='Speed', start=0, length=8)
        with_signals = Message(frame_id=0x100, name='HasSignals',
                               length=8, signals=[speed])
        without_signals = Message(frame_id=0x101, name='NoSignals',
                                  length=8, signals=[])
        db = cantools.database.Database(
            messages=[with_signals, without_signals])

        sym = db.as_sym_string()
        self.assertIn('{SIGNALS}', sym)

        reloaded = cantools.database.load_string(sym, 'sym')
        by_name = {m.name: [s.name for s in m.signals]
                   for m in reloaded.messages}
        self.assertEqual(by_name['HasSignals'], ['Speed'])
        self.assertEqual(by_name['NoSignals'], [])

    def test_as_sym_string_multiline_comments(self):
        # A SYM comment runs to the end of its line. Line breaks in a
        # message or signal comment must not end it early; the text after
        # the break would be read as SYM syntax and the file not load.
        signal = Signal(name='Speed', start=0, length=8,
                        comment='line one\nline two\r\nline three\rend')
        message = Message(frame_id=0x100, name='Msg', length=8,
                          signals=[signal], comment='first\nsecond')
        db = cantools.database.Database(messages=[message])

        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        reloaded_message = reloaded.get_message_by_name('Msg')
        self.assertEqual(reloaded_message.comment, 'first second')
        self.assertEqual(reloaded_message.get_signal_by_name('Speed').comment,
                         'line one line two line three end')

    def test_as_sym_string_quotes_in_unit_and_choices(self):
        # The loader reads \" in a quoted string as a quote, so quotes in
        # a unit or a choice have to be escaped or the file does not load.
        choices = {0: '5" screen', 1: 'say "hi"'}
        signal = Signal(name='Size', start=0, length=8, unit='"',
                        conversion=BaseConversion.factory(choices=choices))
        message = Message(frame_id=0x100, name='Msg', length=8,
                          signals=[signal])
        db = cantools.database.Database(messages=[message])

        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        reloaded_signal = reloaded.get_message_by_name('Msg').get_signal_by_name('Size')
        self.assertEqual(reloaded_signal.unit, '"')
        self.assertEqual({number: str(name)
                          for number, name in reloaded_signal.choices.items()},
                         choices)

    def test_as_sym_string_quotes_in_names(self):
        # Different definitions of the same signal exercise both Sig and Var.
        sym = r'''FormatVersion=6.0 // Do not edit this line!
Title="Roundtrip"
{SIGNALS}
Sig="Wheel\"R" unsigned 8
{SENDRECEIVE}
["Axle\"R"]
ID=100h
Len=1
Sig="Wheel\"R" 0
["Status"]
ID=101h
Len=2
Mux="Mode\"R" 0,8 1h
Var="Wheel\"R" signed 8,8
'''
        db = cantools.database.load_string(sym, 'sym')
        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        self.assertEqual(reloaded.get_message_by_name('Axle"R').decode(b'\xfc'),
                         {'Wheel"R': 252})
        self.assertEqual(reloaded.get_message_by_name('Status').decode(b'\x01\xfc'),
                         {'Mode"R': 1, 'Wheel"R': -4})

    def test_as_sym_string_quotes_in_signal_name_with_choices(self):
        # The generated enum names would collide after replacing quotes.
        signals = [
            Signal(name='"Door"', start=0, length=8,
                   conversion=BaseConversion.factory(choices={1: 'Open'})),
            Signal(name='_Door_', start=8, length=8,
                   conversion=BaseConversion.factory(choices={1: 'Locked'})),
        ]
        message = Message(frame_id=0x100, name='Msg', length=2, signals=signals)
        db = cantools.database.Database(messages=[message])

        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        decoded = reloaded.get_message_by_name('Msg').decode(b'\x01\x01')
        self.assertEqual(str(decoded['"Door"']), 'Open')
        self.assertEqual(str(decoded['_Door_']), 'Locked')

    def test_as_sym_enum_identifiers(self):
        signals = [
            Signal(name=name, start=8 * i, length=8,
                   conversion=BaseConversion.factory(choices={1: choice}))
            for i, (name, choice) in enumerate([('Gear-State', 'Park'),
                                                ('Gear_State', 'Drive'),
                                                ('12V', 'On'),
                                                ('Door(FL)', 'Open'),
                                                ('Gear.State', 'Reverse')])
        ]
        message = Message(frame_id=0x100, name='Msg', length=5, signals=signals)
        db = cantools.database.Database(messages=[message])

        sym = db.as_sym_string()
        self.assertIn('Enum=Gear_StateE3(', sym)
        reloaded = cantools.database.load_string(sym, 'sym')
        decoded = reloaded.decode_message(0x100, b'\x01' * 5)
        self.assertEqual({key: str(value) for key, value in decoded.items()},
                         {'Gear-State': 'Park', 'Gear_State': 'Drive',
                          '12V': 'On', 'Door(FL)': 'Open',
                          'Gear.State': 'Reverse'})

    def test_as_sym_string_dbc_multiline_comment(self):
        db = cantools.database.load_file('tests/files/dbc/abs.dbc')

        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        diag_fl = reloaded.get_message_by_name(
            'BREMSE_53').get_signal_by_name('Diag_FL')
        self.assertEqual(
            diag_fl.comment,
            'Value to show faults related to the wheel speed sensor.  '
            '0 - Signal ok, 1 - Wiring related fault, 2 - Signal related fault')

    def test_as_sym_string_multiplexer_comment(self):
        # The multiplexer signal is written on the Mux line only, so its
        # comment must be written there too.
        db = cantools.database.load_file('tests/files/dbc/multiplex.dbc')
        sym = db.as_sym_string()
        self.assertIn('Mux="Multiplexor" 2,6 8h'
                      ' // Defines data content for response messages.\n',
                      sym)

        reloaded = cantools.database.load_string(sym, 'sym')
        multiplexor = reloaded.get_message_by_name(
            'Message1').get_signal_by_name('Multiplexor')
        self.assertEqual(multiplexor.comment,
                         'Defines data content for response messages.')

        db = cantools.database.load_file(
            'tests/files/sym/comments_hex_and_motorola.sym')
        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        sig1 = reloaded.get_message_by_name('Msg1').get_signal_by_name('sig1')
        self.assertEqual(sig1.comment, 'a comment')

    def test_as_sym_string_hex_multiplexer_ids(self):
        # Keep the writer's digit prefix for compatibility with other readers
        # that require it, including after the sign of a negative mux id.
        mux_ids = [0, 9, 10, 15, 16, 159, 160, 255, 256, 4095, -1, -10]
        signals = [Signal(name='Mux', start=0, length=16,
                          is_multiplexer=True)]
        signals += [Signal(name=f'Sig{mux_id}', start=16, length=8,
                           multiplexer_ids=[mux_id],
                           multiplexer_signal='Mux')
                    for mux_id in mux_ids]
        message = Message(frame_id=0x100, name='Msg', length=8,
                          signals=signals)
        db = cantools.database.Database(messages=[message])

        sym = db.as_sym_string()
        self.assertCountEqual(re.findall(r'^Mux=.* (\S+) $', sym, re.MULTILINE),
                              ['0h', '9h', '0Ah', '0Fh', '10h', '9Fh', '0A0h',
                               '0FFh', '100h', '0FFFh', '-1h', '-0Ah'])

        reloaded = cantools.database.load_string(sym, 'sym')
        reloaded_message = reloaded.get_message_by_name('Msg')
        for mux_id in mux_ids:
            signal = reloaded_message.get_signal_by_name(f'Sig{mux_id}')
            self.assertEqual(signal.multiplexer_ids, [mux_id])

    def test_as_sym_string_dbc_hex_multiplexer_ids(self):
        db = cantools.database.load_file('tests/files/dbc/msxii_system_can.dbc')

        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        for message in db.messages:
            reloaded_message = reloaded.get_message_by_name(message.name)
            for signal in message.signals:
                reloaded_signal = reloaded_message.get_signal_by_name(signal.name)
                self.assertEqual(reloaded_signal.multiplexer_ids,
                                 signal.multiplexer_ids)

    def test_as_sym_string_several_multiplexers(self):
        for filename, message_name, count in [
                ('issue_184_extended_mux_independent_multiplexors.dbc',
                 'ext_MUX_indep_multiplexors', 2),
                ('issue_184_extended_mux_cascaded.dbc',
                 'ext_MUX_cascaded', 2),
                ('multiplex_2.dbc', 'Extended', 3),
        ]:
            with self.subTest(filename=filename):
                db = cantools.database.load_file(f'tests/files/dbc/{filename}')

                with self.assertRaises(ValueError) as context:
                    db.as_sym_string()

                self.assertEqual(
                    str(context.exception),
                    f"Message '{message_name}' has {count} multiplexer "
                    "signals, but only one can be written to SYM.")

    def test_as_sym_string_float16(self):
        db = cantools.database.load_file('tests/files/dbc/floating_point_16.dbc')

        with self.assertRaises(ValueError) as context:
            db.as_sym_string()

        self.assertEqual(
            str(context.exception),
            "Signal 'Signal1' in message 'Message1' is a 16 bits floating point "
            "signal, which cannot be written to SYM.")

    def test_as_sym_string_unconditional_signal_in_muxed_message(self):
        # SYM cannot represent an unconditional signal alongside a
        # multiplexer; it is repeated in every Mux= block and loads
        # back as conditional. Writing still works (that is the
        # standard PCAN representation), but it must warn instead of
        # silently changing the meaning.
        def db_with(plain_kwargs):
            return cantools.database.Database(messages=[Message(
                frame_id=0x10, name='M', length=3, strict=False,
                signals=[
                    Signal(name='mux', start=0, length=8,
                           is_multiplexer=True),
                    Signal(name='s1', start=8, length=8,
                           multiplexer_signal='mux', multiplexer_ids=[1]),
                    Signal(name='s2', start=8, length=8,
                           multiplexer_signal='mux', multiplexer_ids=[2]),
                    Signal(name='plain', start=16, length=8,
                           **plain_kwargs),
                ])])

        db = db_with({})
        with self.assertLogs('cantools', 'WARNING') as logs:
            sym_string = db.as_sym_string()
        self.assertEqual(len(logs.output), 1)
        self.assertIn('plain', logs.output[0])
        self.assertIn("'M'", logs.output[0])
        # The export itself is unchanged and still loads.
        reloaded = cantools.database.load_string(sym_string, 'sym')
        self.assertEqual(reloaded.messages[0].name, 'M')

        # A signal conditional on every written id is representable
        # as-is and does not warn.
        db = db_with({'multiplexer_signal': 'mux',
                      'multiplexer_ids': [1, 2]})
        with self.assertNoLogs('cantools', 'WARNING'):
            db.as_sym_string()

    def test_as_sym_string_floats(self):
        # Floats of 32 and 64 bits are still written.
        db = cantools.database.load_file('tests/files/dbc/floating_point.dbc')
        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')

        for frame_id, data in [
                (1024, b'\x75\x93\x18\x04\x56\x2e\x60\xc0'),
                (1025, b'\x00\x80\x01\x43\x24\xb2\x96\x49'),
        ]:
            self.assertEqual(reloaded.decode_message(frame_id, data),
                             db.decode_message(frame_id, data))

    def test_as_sym_string_multiple_multiplexer_values(self):
        # One multiplexer with a signal under several ids is still written.
        db = cantools.database.load_file(
            'tests/files/dbc/issue_184_extended_mux_multiple_values.dbc')
        message = db.messages[0]

        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        reloaded_message = reloaded.get_message_by_name(message.name)

        for mux in range(6):
            data = bytes([mux, 0x11, 0x22, 0x33, 0, 0, 0, 0])
            self.assertEqual(reloaded_message.decode(data),
                             message.decode(data))

    def test_as_sym_string_multiplexed_frame_id_range(self):
        # Only the first section of a multiplexed message has an ID line,
        # so the end of the frame id range belongs there too.
        for frame_type, first, last in [('Standard', '100h', '102h'),
                                        ('Extended', '00000100h', '00000102h')]:
            with self.subTest(frame_type=frame_type):
                db = cantools.database.load_string(
                    'FormatVersion=6.0 // Do not edit this line!\n'
                    'Title="Range"\n'
                    '{SIGNALS}\n'
                    'Sig=A unsigned 8\n'
                    'Sig=B unsigned 8\n'
                    '{SEND}\n'
                    '[Msg]\n'
                    f'ID={first}-{last}\n'
                    f'Type={frame_type}\n'
                    'Len=2\n'
                    'Mux=Mux0 0,8 0\n'
                    'Sig=A 8\n'
                    '[Msg]\n'
                    'Len=2\n'
                    'Mux=Mux1 0,8 1\n'
                    'Sig=B 8\n',
                    'sym')

                sym = db.as_sym_string()
                self.assertEqual(re.findall(r'.*-.*h.*', sym),
                                 [f'ID={first}-{last}'])

                reloaded = cantools.database.load_string(sym, 'sym')
                self.assertEqual(
                    [message.frame_id for message in reloaded.messages],
                    [0x100, 0x101, 0x102])

                for message in reloaded.messages:
                    self.assertEqual(message.is_extended_frame,
                                     frame_type == 'Extended')
                    self.assertEqual(message.decode(b'\x00\x05'),
                                     {'Mux0': 0, 'A': 5})
                    self.assertEqual(message.decode(b'\x01\x06'),
                                     {'Mux0': 1, 'B': 6})

    def test_as_sym_string_same_name_different_messages(self):
        # Messages sharing a name are written as one frame id range,
        # which loads back as copies of the first message. That must
        # only happen when they really are copies; differing messages
        # keep their own definition instead of being silently replaced
        # by the first one.
        def message(frame_id, signal_name, length=1, cycle_time=None):
            return Message(frame_id=frame_id, name='Same', length=length,
                           signals=[Signal(name=signal_name, start=0,
                                           length=8)],
                           cycle_time=cycle_time)

        for messages in [
                [message(0x10, 'A'), message(0x11, 'B')],
                [message(0x10, 'A'), message(0x11, 'A', length=2)],
                [message(0x10, 'A', cycle_time=100),
                 message(0x11, 'A', cycle_time=200)],
                [message(0x10, 'A'), message(0x12, 'A')],
        ]:
            db = cantools.database.Database(messages=messages)
            reloaded = cantools.database.load_string(db.as_sym_string(),
                                                     'sym')
            self.assertEqual(
                [(m.frame_id, m.length, m.cycle_time,
                  [signal.name for signal in m.signals])
                 for m in reloaded.messages],
                [(m.frame_id, m.length, m.cycle_time,
                  [signal.name for signal in m.signals])
                 for m in messages])

        # Identical messages with consecutive ids still use a range.
        db = cantools.database.Database(
            messages=[message(0x10, 'A'), message(0x11, 'A')])
        self.assertIn('ID=010h-011h', db.as_sym_string())

        # Differing senders, extended frame and FD also stay separate.
        for kwargs in [{'senders': ['ECU']},
                       {'is_extended_frame': True},
                       {'is_fd': True}]:
            messages = [Message(frame_id=0x10, name='Same', length=1,
                                signals=[Signal(name='A', start=0, length=8)]),
                        Message(frame_id=0x11, name='Same', length=1,
                                signals=[Signal(name='A', start=0, length=8)],
                                **kwargs)]
            db = cantools.database.Database(messages=messages)
            reloaded = cantools.database.load_string(db.as_sym_string(),
                                                     'sym')
            self.assertEqual(
                sorted((m.frame_id, m.senders, m.is_extended_frame, m.is_fd)
                       for m in reloaded.messages),
                [(0x10, ['ECU', 'Peripherals'], False, False),
                 (0x11,
                  kwargs.get('senders', ['ECU', 'Peripherals']),
                  kwargs.get('is_extended_frame', False),
                  kwargs.get('is_fd', False))])

        # Custom senders both land in {SENDRECEIVE}, so identical
        # messages with different custom senders still use a range.
        db = cantools.database.Database(messages=[
            Message(frame_id=0x10, name='Same', length=1, senders=['NodeA'],
                    signals=[Signal(name='A', start=0, length=8)]),
            Message(frame_id=0x11, name='Same', length=1, senders=['NodeB'],
                    signals=[Signal(name='A', start=0, length=8)])])
        self.assertIn('ID=010h-011h', db.as_sym_string())

    def test_as_sym_string_same_name_multiplexed_messages(self):
        # A multiplexed message is written as several same-named
        # sections, the branches without an ID. A same-named section
        # with an ID is a separate message and must not be merged
        # into the multiplexed one (or raise) on load.
        def multiplexed(frame_id, signal_name):
            return Message(
                frame_id=frame_id, name='Same', length=2,
                signals=[
                    Signal(name='Mux', start=0, length=8,
                           is_multiplexer=True),
                    Signal(name=signal_name, start=8, length=8,
                           multiplexer_ids=[0], multiplexer_signal='Mux'),
                    Signal(name='B', start=8, length=8,
                           multiplexer_ids=[1], multiplexer_signal='Mux')])

        plain = Message(frame_id=0x11, name='Same', length=1,
                        signals=[Signal(name='C', start=0, length=8)])

        for messages in [[multiplexed(0x10, 'A'), plain],
                         [multiplexed(0x10, 'A'), multiplexed(0x11, 'D')],
                         [multiplexed(0x10, 'A'), multiplexed(0x12, 'A')]]:
            db = cantools.database.Database(messages=messages)
            reloaded = cantools.database.load_string(db.as_sym_string(),
                                                     'sym')
            self.assertEqual(
                [(m.frame_id, [signal.name for signal in m.signals])
                 for m in reloaded.messages],
                [(m.frame_id, [signal.name for signal in m.signals])
                 for m in messages])

    def test_as_sym_string_same_signal_name_in_several_messages(self):
        # {SIGNALS} holds one definition per name. Signals that share a
        # name but not a definition must keep their own, not the first one.
        def speed(**kwargs):
            return Signal(name='Speed', start=8, length=8, **kwargs)

        messages = [
            Message(frame_id=0x100, name='Plain', length=8,
                    signals=[speed()]),
            Message(frame_id=0x101, name='SamePlain', length=8,
                    signals=[speed()]),
            Message(frame_id=0x102, name='Scaled', length=8,
                    signals=[speed(conversion=BaseConversion.factory(
                        scale=0.5, offset=-10), minimum=-10, maximum=117.5,
                        unit='km/h', comment='scaled speed', spn=84)]),
            Message(frame_id=0x103, name='Short', length=8,
                    signals=[Signal(name='Speed', start=20, length=4,
                                    is_signed=True)]),
            Message(frame_id=0x104, name='BigEndian', length=8,
                    signals=[Signal(name='Speed', start=15, length=16,
                                    byte_order='big_endian')]),
            Message(frame_id=0x105, name='Choices', length=8,
                    signals=[speed(conversion=BaseConversion.factory(
                        scale=1, offset=0, choices={0: 'Off', 1: 'On'}))]),
            Message(frame_id=0x106, name='OtherChoices', length=8,
                    signals=[speed(conversion=BaseConversion.factory(
                        scale=1, offset=0, choices={0: 'Stop', 1: 'Go'}))]),
            Message(frame_id=0x107, name='SameChoices', length=8,
                    signals=[speed(conversion=BaseConversion.factory(
                        scale=1, offset=0, choices={0: 'Off', 1: 'On'}))]),
        ]
        db = cantools.database.Database(messages=messages)

        sym = db.as_sym_string()
        self.assertEqual(sym.count('Sig="Speed" unsigned 8'), 1)
        self.assertEqual(sym.count('Enum='), 2)

        reloaded = cantools.database.load_string(sym, 'sym')
        for message in messages:
            with self.subTest(message=message.name):
                signal = message.get_signal_by_name('Speed')
                reloaded_signal = reloaded.get_message_by_name(
                    message.name).get_signal_by_name('Speed')

                for attribute in ['start', 'length', 'byte_order', 'is_signed',
                                  'scale', 'offset', 'minimum', 'maximum',
                                  'unit', 'comment', 'spn', 'choices']:
                    self.assertEqual(getattr(reloaded_signal, attribute),
                                     getattr(signal, attribute), attribute)

    def test_as_sym_string_kcd_same_signal_name_in_several_messages(self):
        db = cantools.database.load_file('tests/files/kcd/signal_range.kcd')

        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        for message in db.messages:
            signal = message.get_signal_by_name('Signal1')
            reloaded_signal = reloaded.get_message_by_name(
                message.name).get_signal_by_name('Signal1')
            self.assertEqual(
                (reloaded_signal.scale, reloaded_signal.offset,
                 reloaded_signal.minimum, reloaded_signal.maximum),
                (signal.scale, signal.offset, signal.minimum, signal.maximum))

    def test_as_sym_string_long_signal_names_in_one_message(self):
        # Both signal names are longer than 32 characters and only differ
        # after that, so cutting them to 32 gives the same name.
        db = cantools.database.load_file('tests/files/dbc/issue_784.dbc')

        reloaded = cantools.database.load_string(db.as_sym_string(), 'sym')
        message = reloaded.get_message_by_name(
            'Message_1_12345678901234567890123456789012')
        self.assertEqual(
            [(signal.name, signal.start) for signal in message.signals],
            [('signal_1_12345678901234567890123', 0),
             ('signal_1_123456789012345678901_2', 8)])

    def test_signal_types_6_0_sym(self):
        db = cantools.database.load_file('tests/files/sym/signal-types-6.0.sym')

        self.assertEqual(db.version, '6.0')
        self.assertEqual(len(db.messages), 1)
        self.assertEqual(len(db.messages[0].signals), 8)

        signal_0 = db.messages[0].signals[0]
        self.assertEqual(signal_0.name, 'Bit')
        self.assertEqual(signal_0.start, 0)
        self.assertEqual(signal_0.length, 1)
        self.assertEqual(signal_0.receivers, [])
        self.assertEqual(signal_0.byte_order, 'little_endian')
        self.assertEqual(signal_0.is_signed, False)
        self.assertEqual(signal_0.is_float, False)
        self.assertEqual(signal_0.scale, 1)
        self.assertEqual(signal_0.offset, 0)
        self.assertEqual(signal_0.minimum, 0)
        self.assertEqual(signal_0.maximum, 1)
        self.assertEqual(signal_0.unit, None)
        self.assertEqual(signal_0.choices, None)
        self.assertEqual(signal_0.comment, None)
        self.assertEqual(signal_0.is_multiplexer, False)
        self.assertEqual(signal_0.multiplexer_ids, None)

        signal_1 = db.messages[0].signals[1]
        self.assertEqual(signal_1.name, 'Char')
        self.assertEqual(signal_1.start, 1)
        self.assertEqual(signal_1.length, 8)
        self.assertEqual(signal_1.receivers, [])
        self.assertEqual(signal_1.byte_order, 'little_endian')
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comment, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        signal_2 = db.messages[0].signals[2]
        self.assertEqual(signal_2.name, 'Enum')
        self.assertEqual(signal_2.start, 9)
        self.assertEqual(signal_2.length, 4)
        self.assertEqual(signal_2.receivers, [])
        self.assertEqual(signal_2.byte_order, 'little_endian')
        self.assertEqual(signal_2.is_signed, False)
        self.assertEqual(signal_2.is_float, False)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, 0)
        self.assertEqual(signal_2.minimum, None)
        self.assertEqual(signal_2.maximum, None)
        self.assertEqual(signal_2.unit, None)
        self.assertEqual(signal_2.choices, {})
        self.assertEqual(signal_2.comment, None)
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

        signal_3 = db.messages[0].signals[3]
        self.assertEqual(signal_3.name, 'Signed')
        self.assertEqual(signal_3.start, 13)
        self.assertEqual(signal_3.length, 3)
        self.assertEqual(signal_3.receivers, [])
        self.assertEqual(signal_3.byte_order, 'little_endian')
        self.assertEqual(signal_3.is_signed, True)
        self.assertEqual(signal_3.is_float, False)
        self.assertEqual(signal_3.scale, 1)
        self.assertEqual(signal_3.offset, 0)
        self.assertEqual(signal_3.minimum, None)
        self.assertEqual(signal_3.maximum, None)
        self.assertEqual(signal_3.unit, None)
        self.assertEqual(signal_3.choices, None)
        self.assertEqual(signal_3.comment, None)
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)

        signal_4 = db.messages[0].signals[4]
        self.assertEqual(signal_4.name, 'String')
        self.assertEqual(signal_4.start, 16)
        self.assertEqual(signal_4.length, 16)
        self.assertEqual(signal_4.receivers, [])
        self.assertEqual(signal_4.byte_order, 'little_endian')
        self.assertEqual(signal_4.is_signed, False)
        self.assertEqual(signal_4.is_float, False)
        self.assertEqual(signal_4.scale, 1)
        self.assertEqual(signal_4.offset, 0)
        self.assertEqual(signal_4.minimum, None)
        self.assertEqual(signal_4.maximum, None)
        self.assertEqual(signal_4.unit, None)
        self.assertEqual(signal_4.choices, None)
        self.assertEqual(signal_4.comment, None)
        self.assertEqual(signal_4.is_multiplexer, False)
        self.assertEqual(signal_4.multiplexer_ids, None)

        signal_5 = db.messages[0].signals[5]
        self.assertEqual(signal_5.name, 'Raw')
        self.assertEqual(signal_5.start, 32)
        self.assertEqual(signal_5.length, 16)
        self.assertEqual(signal_5.receivers, [])
        self.assertEqual(signal_5.byte_order, 'little_endian')
        self.assertEqual(signal_5.is_signed, False)
        self.assertEqual(signal_5.is_float, False)
        self.assertEqual(signal_5.scale, 1)
        self.assertEqual(signal_5.offset, 0)
        self.assertEqual(signal_5.minimum, None)
        self.assertEqual(signal_5.maximum, None)
        self.assertEqual(signal_5.unit, None)
        self.assertEqual(signal_5.choices, None)
        self.assertEqual(signal_5.comment, None)
        self.assertEqual(signal_5.is_multiplexer, False)
        self.assertEqual(signal_5.multiplexer_ids, None)

        signal_6 = db.messages[0].signals[6]
        self.assertEqual(signal_6.name, 'Unsigned')
        self.assertEqual(signal_6.start, 48)
        self.assertEqual(signal_6.length, 2)
        self.assertEqual(signal_6.receivers, [])
        self.assertEqual(signal_6.byte_order, 'little_endian')
        self.assertEqual(signal_6.is_signed, False)
        self.assertEqual(signal_6.is_float, False)
        self.assertEqual(signal_6.scale, 1)
        self.assertEqual(signal_6.offset, 0)
        self.assertEqual(signal_6.minimum, None)
        self.assertEqual(signal_6.maximum, None)
        self.assertEqual(signal_6.unit, None)
        self.assertEqual(signal_6.choices, None)
        self.assertEqual(signal_6.comment, None)
        self.assertEqual(signal_6.is_multiplexer, False)
        self.assertEqual(signal_6.multiplexer_ids, None)

        signal_7 = db.messages[0].signals[7]
        self.assertEqual(signal_7.name, 'Enum2')
        self.assertEqual(signal_7.start, 50)
        self.assertEqual(signal_7.length, 3)
        self.assertEqual(signal_7.receivers, [])
        self.assertEqual(signal_7.byte_order, 'little_endian')
        self.assertEqual(signal_7.is_signed, False)
        self.assertEqual(signal_7.is_float, False)
        self.assertEqual(signal_7.scale, 1)
        self.assertEqual(signal_7.offset, 0)
        self.assertEqual(signal_7.minimum, None)
        self.assertEqual(signal_7.maximum, None)
        self.assertEqual(signal_7.unit, None)
        self.assertEqual(signal_7.choices, None)
        self.assertEqual(signal_7.comment, None)
        self.assertEqual(signal_7.is_multiplexer, False)
        self.assertEqual(signal_7.multiplexer_ids, None)

    def test_variables_color_enum_6_0_sym(self):
        db = cantools.database.load_file(
            'tests/files/sym/variables-color-enum-6.0.sym')

        self.assertEqual(db.version, '6.0')
        self.assertEqual(len(db.messages), 1)

        signal_0 = db.messages[0].signals[0]
        self.assertEqual(signal_0.name, 'Enum')
        self.assertEqual(signal_0.start, 5)
        self.assertEqual(signal_0.length, 8)
        self.assertEqual(signal_0.receivers, [])
        self.assertEqual(signal_0.byte_order, 'big_endian')
        self.assertEqual(signal_0.is_signed, False)
        self.assertEqual(signal_0.is_float, False)
        self.assertEqual(signal_0.scale, 1)
        self.assertEqual(signal_0.offset, 0)
        self.assertEqual(signal_0.minimum, None)
        self.assertEqual(signal_0.maximum, None)
        self.assertEqual(signal_0.unit, None)
        self.assertEqual(signal_0.choices, {0: 'Foo'})
        self.assertEqual(signal_0.comment, None)
        self.assertEqual(signal_0.is_multiplexer, False)
        self.assertEqual(signal_0.multiplexer_ids, None)

        signal_1 = db.messages[0].signals[1]
        self.assertEqual(signal_1.name, 'Variable2')
        self.assertEqual(signal_1.start, 11)
        self.assertEqual(signal_1.length, 10)
        self.assertEqual(signal_1.receivers, [])
        self.assertEqual(signal_1.byte_order, 'big_endian')
        self.assertEqual(signal_1.is_signed, True)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, {0: 'Foo'})
        self.assertEqual(signal_1.comment, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        signal_2 = db.messages[0].signals[2]
        self.assertEqual(signal_2.name, 'Variable1')
        self.assertEqual(signal_2.start, 12)
        self.assertEqual(signal_2.length, 1)
        self.assertEqual(signal_2.receivers, [])
        self.assertEqual(signal_2.byte_order, 'little_endian')
        self.assertEqual(signal_2.is_signed, False)
        self.assertEqual(signal_2.is_float, False)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, 0)
        self.assertEqual(signal_2.minimum, None)
        self.assertEqual(signal_2.maximum, None)
        self.assertEqual(signal_2.unit, None)
        self.assertEqual(signal_2.choices, {})
        self.assertEqual(signal_2.comment, None)
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

        signal_3 = db.messages[0].signals[3]
        self.assertEqual(signal_3.name, 'Color')
        self.assertEqual(signal_3.start, 17)
        self.assertEqual(signal_3.length, 32)
        self.assertEqual(signal_3.receivers, [])
        self.assertEqual(signal_3.byte_order, 'big_endian')
        self.assertEqual(signal_3.is_signed, False)
        self.assertEqual(signal_3.is_float, True)
        self.assertEqual(signal_3.scale, 1)
        self.assertEqual(signal_3.offset, 2)
        self.assertEqual(signal_3.minimum, None)
        self.assertEqual(signal_3.maximum, None)
        self.assertEqual(signal_3.unit, 'A')
        self.assertEqual(signal_3.choices, None)
        self.assertEqual(signal_3.comment, None)
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)

    def test_empty_enum_6_0_sym(self):
        db = cantools.database.load_file('tests/files/sym/empty-enum-6.0.sym')

        self.assertEqual(db.version, '6.0')
        self.assertEqual(len(db.messages), 1)

        signal_0 = db.messages[0].signals[0]
        self.assertEqual(signal_0.name, 'Signal1')
        self.assertEqual(signal_0.choices, {})

    def test_special_chars_6_0_sym(self):
        db = cantools.database.load_file('tests/files/sym/special-chars-6.0.sym')

        self.assertEqual(db.version, '6.0')
        self.assertEqual(len(db.messages), 1)

        message = db.messages[0]
        self.assertEqual(message.frame_id, 1)
        self.assertEqual(message.is_extended_frame, False)
        self.assertEqual(message.is_fd, False)
        self.assertEqual(message.name, 'A/=*')
        self.assertEqual(message.length, 8)
        self.assertSequenceEqual(message.senders, ['ECU', 'Peripherals'])
        self.assertEqual(message.send_type, None)
        self.assertEqual(message.cycle_time, 5)
        self.assertEqual(len(message.signals), 6)
        self.assertEqual(message.comment, 'dd')
        self.assertEqual(message.bus_name, None)
        self.assertEqual(message.is_multiplexed(), False)

        signal_0 = message.signals[0]
        self.assertEqual(signal_0.name, 'A B')
        self.assertEqual(signal_0.start, 0)
        self.assertEqual(signal_0.length, 8)
        self.assertEqual(signal_0.receivers, [])
        self.assertEqual(signal_0.byte_order, 'little_endian')
        self.assertEqual(signal_0.is_signed, False)
        self.assertEqual(signal_0.is_float, False)
        self.assertEqual(signal_0.scale, 1)
        self.assertEqual(signal_0.offset, 0)
        self.assertEqual(signal_0.minimum, None)
        self.assertEqual(signal_0.maximum, None)
        self.assertEqual(signal_0.unit, 'A B')
        self.assertEqual(signal_0.choices, None)
        self.assertEqual(signal_0.comment, 'A B')
        self.assertEqual(signal_0.is_multiplexer, False)
        self.assertEqual(signal_0.multiplexer_ids, None)

        signal_1 = message.signals[1]
        self.assertEqual(signal_1.name, 'S/')
        self.assertEqual(signal_1.start, 15)
        self.assertEqual(signal_1.length, 8)
        self.assertEqual(signal_1.receivers, [])
        self.assertEqual(signal_1.byte_order, 'big_endian')
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, '/')
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comment, '/')
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        signal_2 = message.signals[2]
        self.assertEqual(signal_2.name, 'S=')
        self.assertEqual(signal_2.start, 23)
        self.assertEqual(signal_2.length, 8)
        self.assertEqual(signal_2.receivers, [])
        self.assertEqual(signal_2.byte_order, 'big_endian')
        self.assertEqual(signal_2.is_signed, False)
        self.assertEqual(signal_2.is_float, False)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, -55)
        self.assertEqual(signal_2.minimum, None)
        self.assertEqual(signal_2.maximum, None)
        self.assertEqual(signal_2.unit, '=')
        self.assertEqual(signal_2.choices, None)
        self.assertEqual(signal_2.comment, '=')
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

        signal_3 = message.signals[3]
        self.assertEqual(signal_3.name, 'S{SEND}')
        self.assertEqual(signal_3.start, 24)
        self.assertEqual(signal_3.length, 8)
        self.assertEqual(signal_3.receivers, [])
        self.assertEqual(signal_3.byte_order, 'little_endian')
        self.assertEqual(signal_3.is_signed, False)
        self.assertEqual(signal_3.is_float, False)
        self.assertEqual(signal_3.scale, 1)
        self.assertEqual(signal_3.offset, 0)
        self.assertEqual(signal_3.minimum, None)
        self.assertEqual(signal_3.maximum, None)
        self.assertEqual(signal_3.unit, '{SEND}')
        self.assertEqual(signal_3.choices, None)
        self.assertEqual(signal_3.comment, ']')
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)

        signal_4 = message.signals[4]
        self.assertEqual(signal_4.name, 'a/b')
        self.assertEqual(signal_4.start, 32)
        self.assertEqual(signal_4.length, 8)
        self.assertEqual(signal_4.receivers, [])
        self.assertEqual(signal_4.byte_order, 'little_endian')
        self.assertEqual(signal_4.is_signed, False)
        self.assertEqual(signal_4.is_float, False)
        self.assertEqual(signal_4.scale, 1)
        self.assertEqual(signal_4.offset, 0)
        self.assertEqual(signal_4.minimum, None)
        self.assertEqual(signal_4.maximum, None)
        self.assertEqual(signal_4.unit, '][')
        self.assertEqual(signal_4.choices, None)
        self.assertEqual(signal_4.comment, 'ö')

        self.assertEqual(signal_4.is_multiplexer, False)
        self.assertEqual(signal_4.multiplexer_ids, None)

        signal_5 = message.signals[5]
        self.assertEqual(signal_5.name, 'Variable1')
        self.assertEqual(signal_5.start, 40)
        self.assertEqual(signal_5.length, 1)
        self.assertEqual(signal_5.receivers, [])
        self.assertEqual(signal_5.byte_order, 'little_endian')
        self.assertEqual(signal_5.is_signed, False)
        self.assertEqual(signal_5.is_float, False)
        self.assertEqual(signal_5.scale, 1)
        self.assertEqual(signal_5.offset, 0)
        self.assertEqual(signal_5.minimum, 0)
        self.assertEqual(signal_5.maximum, 1)
        self.assertEqual(signal_5.unit, 'm/s')
        self.assertEqual(signal_5.choices, None)
        self.assertEqual(signal_5.comment, 'comment')
        self.assertEqual(signal_5.is_multiplexer, False)
        self.assertEqual(signal_5.multiplexer_ids, None)

    def test_sym_comment_on_last_line_without_newline(self):
        db = cantools.database.load_string(
            'FormatVersion=6.0 // Do not edit this line!\n'
            '{SENDRECEIVE}\n'
            '[Msg]\n'
            'ID=100h\n'
            'Len=8\n'
            '// End of file',
            database_format='sym')

        self.assertEqual(db.get_message_by_name('Msg').length, 8)

    def test_sym_comments_in_header_and_message_blocks(self):
        db = cantools.database.load_string(
            'FormatVersion=6.0 // Do not edit this line!\n'
            'Title="Comments" // header title\n'
            '// before the first section\n'
            '{ENUMS}\n'
            '{SIGNALS}\n'
            'Sig=a unsigned 8\n'
            'Sig=b unsigned 8\n'
            '{SENDRECEIVE}\n'
            '[Plain] // message name\n'
            'ID=100h\n'
            'Type=Standard // frame type\n'
            'Len=1// length\n'
            'CycleTime=100 // milliseconds\n'
            '//Sig=b 0\n'
            'Sig=a 0 // signal reference\n'
            '[Multiplexed]\n'
            'ID=101h // message comment\n'
            'Len=2\n'
            'Mux=selector 0,8 1 // multiplexer comment\n'
            '// Mux=ignored 0,8 7\n'
            'Sig=a 8\n'
            '// ID=102h Len=8 between branches\n'
            '[Multiplexed]\n'
            'Len=3\n'
            'Mux=selector 0,8 2\n'
            'Sig=b 16\n',
            database_format='sym')

        plain, multiplexed = db.messages
        self.assertEqual((plain.name, plain.comment, plain.length, plain.cycle_time),
                         ('Plain', None, 1, 100))
        self.assertEqual([(sig.name, sig.comment, sig.multiplexer_ids) for sig in plain.signals],
                         [('a', None, None)])
        self.assertEqual((multiplexed.name, multiplexed.comment, multiplexed.length),
                         ('Multiplexed', 'message comment', 3))
        self.assertEqual(
            [(sig.name, sig.comment, sig.multiplexer_ids) for sig in multiplexed.signals],
            [('selector', 'multiplexer comment', None), ('a', None, [1]), ('b', None, [2])])

    def test_sym_comments_inside_enums(self):
        db = cantools.database.load_string(
            'FormatVersion=6.0 // Do not edit this line!\n'
            '{ENUMS}\n'
            'Enum=E(0="a", // first\n'
            '  1="b" // second\n'
            ')\n'
            'Enum=F( // after the opening parenthesis\n'
            '  2="c" // before the comma\n'
            '  , // after the comma\n'
            '  // another comment\n'
            '  3="d") // after the closing parenthesis\n'
            'Enum=Empty( // no values\n'
            ')\n'
            '{SENDRECEIVE}\n'
            '[Msg]\n'
            'ID=100h\n'
            'Len=3\n'
            'Var=e unsigned 0,8 /e:E\n'
            'Var=f unsigned 8,8 /e:F\n'
            'Var=empty unsigned 16,8 /e:Empty\n',
            database_format='sym')

        e, f, empty = db.get_message_by_name('Msg').signals
        self.assertEqual(e.choices, {0: 'a', 1: 'b'})
        self.assertEqual(f.choices, {2: 'c', 3: 'd'})
        self.assertEqual(empty.choices, {})

    def test_add_bad_sym_string(self):
        db = cantools.database.Database()

        with self.assertRaises(ParseError) as cm:
            db.add_sym_string('FormatVersion=6.0\n'
                              'Foo="Jopp"')

        self.assertEqual(
            str(cm.exception),
            'Invalid syntax at line 2, column 1: ">>!<<Foo="Jopp""')

    def test_multiplexed_variables_sym(self):
        db = cantools.database.Database()
        db.add_sym_file('tests/files/sym/multiplexed_variables.sym')
        message = db.get_message_by_name('TestAlert')
        self.assertEqual(message.signal_tree,
                         [
                             {
                                 'FSM': {
                                     1: [
                                         'alert1', 'alert2', 'alert3'
                                     ],
                                     2: [
                                         'alert4', 'alert5', 'alert6'
                                     ]
                                 }
                             }
                         ])

    def test_multiplexed_sections_with_different_lengths_sym(self):
        db = cantools.database.load_string(
            'FormatVersion=6.0 // Do not edit this line!\n'
            'Title="Multiplexed sections with different lengths"\n'
            '\n'
            '{SENDRECEIVE}\n'
            '\n'
            '[TestAlert]\n'
            'ID=700h\n'
            'Len=4\n'
            'Mux=FSM 0,8 1\n'
            'Var=alert1 unsigned 8,1\n'
            '\n'
            '[TestAlert]\n'
            'Len=8\n'
            'Mux=TestMuxFloat 0,8 2\n'
            'Var=value float 8,32\n'
            '\n'
            '[TestAlert]\n'
            'Mux=TestMuxFloat 0,8 3\n'
            'Var=alert2 unsigned 8,1\n',
            database_format='sym')

        message = db.get_message_by_name('TestAlert')
        self.assertEqual(message.length, 8)

        data = message.encode({'FSM': 2, 'value': 1.5})
        self.assertEqual(len(data), 8)
        self.assertEqual(message.decode(data), {'FSM': 2, 'value': 1.5})

        reloaded = cantools.database.load_string(db.as_sym_string(),
                                                 database_format='sym')
        self.assertEqual(reloaded.get_message_by_name('TestAlert').length, 8)

    def test_type_parameter_overrides_is_extended_sym(self):
        db = cantools.database.Database()
        db.add_sym_file('tests/files/sym/type-extended-cycle-dash-p.sym')
        message = db.get_message_by_name('CAN-Tx Query')
        self.assertTrue(message.is_extended_frame)
        self.assertEqual(message.is_fd, False)
        encoded_msg = message.encode({'Switch Outputs': 984, 'Switch Ch 02': 1, 'Switch Ch 01': 1}).hex()
        # Ensure proper endianness
        self.assertEqual(encoded_msg[:4], '03d8')

    def test_fd_types_sym(self):
        db = cantools.database.load_file('tests/files/sym/fd-types.sym')

        for reloaded in (False, True):
            if reloaded:
                db = cantools.database.load_string(db.as_sym_string(),
                                                   database_format='sym')

            message = db.get_message_by_name('FdStandard')
            self.assertFalse(message.is_extended_frame)
            self.assertTrue(message.is_fd)
            self.assertEqual(message.length, 64)

            message = db.get_message_by_name('FdExtended')
            self.assertTrue(message.is_extended_frame)
            self.assertTrue(message.is_fd)
            self.assertEqual(message.length, 16)

            message = db.get_message_by_name('Classic')
            self.assertFalse(message.is_extended_frame)
            self.assertFalse(message.is_fd)

    def test_comments_hex_and_motorola_sym(self):
        db = cantools.database.load_file('tests/files/sym/comments_hex_and_motorola.sym')
        self.assertEqual(len(db.messages), 2)

        msg1 = db.get_message_by_name('Msg1')
        self.assertEqual(msg1.frame_id, 0x620)
        self.assertEqual(msg1.length, 2)
        self.assertEqual(len(msg1.signals), 3)
        self.assertEqual(msg1.comment, None)

        sig1 = msg1.get_signal_by_name('sig1')
        self.assertEqual(sig1.start, 7)
        self.assertEqual(sig1.length, 8)
        self.assertEqual(sig1.receivers, [])
        self.assertEqual(sig1.byte_order, 'big_endian')
        self.assertEqual(sig1.is_signed, False)
        self.assertEqual(sig1.is_float, False)
        self.assertEqual(sig1.scale, 1)
        self.assertEqual(sig1.offset, 0)
        self.assertEqual(sig1.minimum, None)
        self.assertEqual(sig1.maximum, None)
        self.assertEqual(sig1.unit, None)
        self.assertEqual(sig1.choices, None)
        self.assertEqual(sig1.comment, 'a comment')
        self.assertEqual(sig1.is_multiplexer, True)
        self.assertEqual(sig1.multiplexer_ids, None)
        self.assertEqual(sig1.multiplexer_signal, None)

        sig12 = msg1.get_signal_by_name('sig12')
        self.assertEqual(sig12.start, 15)
        self.assertEqual(sig12.length, 8)
        self.assertEqual(sig12.receivers, [])
        self.assertEqual(sig12.byte_order, 'big_endian')
        self.assertEqual(sig12.is_signed, False)
        self.assertEqual(sig12.is_float, False)
        self.assertEqual(sig12.scale, 1)
        self.assertEqual(sig12.offset, 0)
        self.assertEqual(sig12.minimum, None)
        self.assertEqual(sig12.maximum, 1)
        self.assertEqual(sig12.unit, None)
        self.assertEqual(sig12.choices, None)
        self.assertEqual(sig12.comment, 'another comment for sig1=1')
        self.assertEqual(sig12.is_multiplexer, False)
        self.assertEqual(sig12.multiplexer_ids, [1])
        self.assertEqual(sig12.multiplexer_signal, 'sig1')

        sig22 = msg1.get_signal_by_name('sig22')
        self.assertEqual(sig22.start, 15)
        self.assertEqual(sig22.length, 8)
        self.assertEqual(sig22.receivers, [])
        self.assertEqual(sig22.byte_order, 'big_endian')
        self.assertEqual(sig22.is_signed, False)
        self.assertEqual(sig22.is_float, False)
        self.assertEqual(sig22.scale, 1)
        self.assertEqual(sig22.offset, 0)
        self.assertEqual(sig22.minimum, None)
        self.assertEqual(sig22.maximum, 1)
        self.assertEqual(sig22.unit, None)
        self.assertEqual(sig22.choices, None)
        self.assertEqual(sig22.comment, 'another comment for sig1=2')
        self.assertEqual(sig22.is_multiplexer, False)
        self.assertEqual(sig22.multiplexer_ids, [2])
        self.assertEqual(sig22.multiplexer_signal, 'sig1')

        msg2 = db.get_message_by_name('Msg2')
        self.assertEqual(msg2.frame_id, 0x555)
        self.assertEqual(msg2.length, 8)
        self.assertEqual(len(msg2.signals), 8)
        self.assertEqual(msg2.comment, 'test')

        for i in range(8):
            sig = msg2.signals[i]
            self.assertEqual(sig.name, f'Test{i}')
            self.assertEqual(sig.start, i*8 + 7)
            self.assertEqual(sig.length, 8)
            self.assertEqual(sig.receivers, [])
            self.assertEqual(sig.byte_order, 'big_endian')
            self.assertEqual(sig.is_signed, False)
            self.assertEqual(sig.is_float, False)
            self.assertEqual(sig.scale, 1)
            self.assertEqual(sig.offset, 0)
            self.assertEqual(sig.minimum, None)
            self.assertEqual(sig.maximum, None)
            self.assertEqual(sig.unit, None)
            if i != 7:
                self.assertEqual(sig.choices, None)
            self.assertEqual(sig.comment, None)
            self.assertEqual(sig.is_multiplexer, False)
            self.assertEqual(sig.multiplexer_ids, None)
            self.assertEqual(sig.multiplexer_signal, None)

        expected_choices = [(1, 'A'), (2, 'B'), (3, 'C'), (4, 'D')]
        for choice, expected_choice in zip(msg2.signals[7].choices.items(), expected_choices, strict=True):
            self.assertEqual(choice, expected_choice)

    def test_big_endian(self):
        db = cantools.database.load_file('tests/files/sym/big-endian.sym')
        self.assertEqual(len(db.messages), 1)

        msg1 = db.get_message_by_name('Msg1')
        self.assertEqual(msg1.frame_id, 0x1)
        self.assertEqual(msg1.length, 8)
        self.assertEqual(len(msg1.signals), 6)
        self.assertEqual(msg1.comment, None)

        m1h = msg1.get_signal_by_name('m1h')
        self.assertEqual(m1h.byte_order, 'big_endian')
        self.assertEqual(m1h.start, 7)
        self.assertEqual(m1h.length, 1)
        self.assertEqual(m1h.receivers, [])
        self.assertEqual(m1h.is_signed, False)
        self.assertEqual(m1h.is_float, False)
        self.assertEqual(m1h.scale, 1)
        self.assertEqual(m1h.offset, 0)
        self.assertEqual(m1h.minimum, None)
        self.assertEqual(m1h.maximum, None)
        self.assertEqual(m1h.unit, None)
        self.assertEqual(m1h.choices, None)
        self.assertEqual(m1h.comment, None)
        self.assertEqual(m1h.is_multiplexer, False)
        self.assertEqual(m1h.multiplexer_ids, None)
        self.assertEqual(m1h.multiplexer_signal, None)

        m1d = msg1.get_signal_by_name('m1d')
        self.assertEqual(m1d.byte_order, 'big_endian')
        self.assertEqual(m1d.start, 6)
        self.assertEqual(m1d.length, 1)
        self.assertEqual(m1d.receivers, [])
        self.assertEqual(m1d.is_signed, False)
        self.assertEqual(m1d.is_float, False)
        self.assertEqual(m1d.scale, 1)
        self.assertEqual(m1d.offset, 0)
        self.assertEqual(m1d.minimum, None)
        self.assertEqual(m1d.maximum, None)
        self.assertEqual(m1d.unit, None)
        self.assertEqual(m1d.choices, None)
        self.assertEqual(m1d.comment, None)
        self.assertEqual(m1d.is_multiplexer, False)
        self.assertEqual(m1d.multiplexer_ids, None)
        self.assertEqual(m1d.multiplexer_signal, None)

        m12d = msg1.get_signal_by_name('m12d')
        self.assertEqual(m12d.byte_order, 'big_endian')
        self.assertEqual(m12d.start, 5)
        self.assertEqual(m12d.length, 12)
        self.assertEqual(m12d.receivers, [])
        self.assertEqual(m12d.is_signed, False)
        self.assertEqual(m12d.is_float, False)
        self.assertEqual(m12d.scale, 1)
        self.assertEqual(m12d.offset, 0)
        self.assertEqual(m12d.minimum, None)
        self.assertEqual(m12d.maximum, 1)
        self.assertEqual(m12d.unit, None)
        self.assertEqual(m12d.choices, None)
        self.assertEqual(m12d.comment, None)
        self.assertEqual(m12d.is_multiplexer, False)
        self.assertEqual(m12d.multiplexer_ids, None)
        self.assertEqual(m12d.multiplexer_signal, None)

        m7d = msg1.get_signal_by_name('m7d')
        self.assertEqual(m7d.byte_order, 'big_endian')
        self.assertEqual(m7d.start, 9)
        self.assertEqual(m7d.length, 7)
        self.assertEqual(m7d.receivers, [])
        self.assertEqual(m7d.is_signed, False)
        self.assertEqual(m7d.is_float, False)
        self.assertEqual(m7d.scale, 1)
        self.assertEqual(m7d.offset, 0)
        self.assertEqual(m7d.minimum, None)
        self.assertEqual(m7d.maximum, 1)
        self.assertEqual(m7d.unit, None)
        self.assertEqual(m7d.choices, None)
        self.assertEqual(m7d.comment, None)
        self.assertEqual(m7d.is_multiplexer, False)
        self.assertEqual(m7d.multiplexer_ids, None)
        self.assertEqual(m7d.multiplexer_signal, None)

        m42d = msg1.get_signal_by_name('m42d')
        self.assertEqual(m42d.byte_order, 'big_endian')
        self.assertEqual(m42d.start, 18)
        self.assertEqual(m42d.length, 42)
        self.assertEqual(m42d.receivers, [])
        self.assertEqual(m42d.is_signed, False)
        self.assertEqual(m42d.is_float, False)
        self.assertEqual(m42d.scale, 1)
        self.assertEqual(m42d.offset, 0)
        self.assertEqual(m42d.minimum, None)
        self.assertEqual(m42d.maximum, 1)
        self.assertEqual(m42d.unit, None)
        self.assertEqual(m42d.choices, None)
        self.assertEqual(m42d.comment, None)
        self.assertEqual(m42d.is_multiplexer, False)
        self.assertEqual(m42d.multiplexer_ids, None)
        self.assertEqual(m42d.multiplexer_signal, None)

        i1h = msg1.get_signal_by_name('i1h')
        self.assertEqual(i1h.byte_order, 'little_endian')
        self.assertEqual(i1h.start, 56)
        self.assertEqual(i1h.length, 1)
        self.assertEqual(i1h.receivers, [])
        self.assertEqual(i1h.is_signed, False)
        self.assertEqual(i1h.is_float, False)
        self.assertEqual(i1h.scale, 1)
        self.assertEqual(i1h.offset, 0)
        self.assertEqual(i1h.minimum, None)
        self.assertEqual(i1h.maximum, None)
        self.assertEqual(i1h.unit, None)
        self.assertEqual(i1h.choices, None)
        self.assertEqual(i1h.comment, None)
        self.assertEqual(i1h.is_multiplexer, False)
        self.assertEqual(i1h.multiplexer_ids, None)
        self.assertEqual(i1h.multiplexer_signal, None)


    def test_load_bad_format(self):
        with self.assertRaises(UnsupportedDatabaseFormatError):
            cantools.database.load(StringIO(''))

    def test_load_string_warns_about_an_unrelated_error(self):
        """An error unrelated to the format is reported with its traceback."""
        duplicate_message_dbc = (
            'VERSION ""\n'
            '\n'
            'BU_: ECU\n'
            '\n'
            'BO_ 256 Msg: 8 ECU\n'
            ' SG_ Sig1 : 0|8@1+ (1,0) [0|0] "" ECU\n'
            '\n'
            'BO_ 256 Msg: 8 ECU\n'
            ' SG_ Sig2 : 8|8@1+ (1,0) [0|0] "" ECU\n'
        )

        # emit() raises OSError on the duplicate-message warning the loader logs
        class FailingHandler(logging.Handler):
            def emit(self, record):
                raise OSError(5, 'Input/output error')

        logger = logging.getLogger('cantools')
        handler = FailingHandler()
        logger.addHandler(handler)
        propagate = logger.propagate
        logger.propagate = False

        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                with self.assertRaises(UnsupportedDatabaseFormatError):
                    cantools.database.load_string(duplicate_message_dbc,
                                                  strict=False)
        finally:
            logger.removeHandler(handler)
            logger.propagate = propagate

        reported = [str(w.message) for w in caught
                    if 'does not say whether' in str(w.message)]
        self.assertEqual(len(reported), 1)
        self.assertIn('probing for dbc raised OSError', reported[0])
        self.assertIn('github.com/cantools/cantools/issues', reported[0])
        self.assertIn('Input/output error', reported[0])

    def test_load_string_does_not_warn_about_a_format_error(self):
        """A string which is simply not a database warns about nothing."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            with self.assertRaises(UnsupportedDatabaseFormatError):
                cantools.database.load_string('not a database at all')

        self.assertEqual([w for w in caught
                          if 'does not say whether' in str(w.message)], [])

    def test_load_string_still_reports_a_bad_format(self):
        """Narrowing the probe must not stop genuine format failures being caught."""
        for content in ['not a database at all', '', '\x00\x01\x02']:
            with self.assertRaises(UnsupportedDatabaseFormatError):
                cantools.database.load_string(content)

    def test_add_bad_kcd_string(self):
        db = cantools.database.Database()

        with self.assertRaises(ParseError) as cm:
            db.add_kcd_string('not xml')

        self.assertEqual(str(cm.exception), 'syntax error: line 1, column 0')

    def test_malformed_string_raises_parse_error(self):
        cases = [
            ('dbc', dbc_loader.load_string, 'abc',
             'Invalid syntax at line 1, column 1: ">>!<<abc"'),
            ('kcd', kcd.load_string, 'not xml',
             'syntax error: line 1, column 0'),
            ('kcd', kcd.load_string, '<WrongRootElement/>',
             ('Expected root element tag '
              '{http://kayak.2codeornot2code.org/1.0}NetworkDefinition, but '
              'got WrongRootElement.')),
            ('sym', sym.load_string, 'FormatVersion=6.0\nFoo="Jopp"',
             'Invalid syntax at line 2, column 1: ">>!<<Foo="Jopp""'),
            ('arxml', arxml.load_string, 'not xml',
             'syntax error: line 1, column 0'),
            ('arxml', arxml.load_string, '<AUTOSAR/>',
             "No XML namespace specified or illegal root tag name 'AUTOSAR'"),
            ('cdd', cdd.load_string, 'not xml',
             'syntax error: line 1, column 0'),
            ('cdd', cdd.load_string, '<ROOT/>',
             'Could not find ECUDOC root element!'),
        ]

        for fmt, load, string, message in cases:
            with self.subTest(fmt=fmt, string=string):
                with self.assertRaises(ParseError) as cm:
                    load(string)

                self.assertNotIsInstance(cm.exception, ValueError)
                self.assertEqual(str(cm.exception), message)

                with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
                    cantools.database.load_string(string, database_format=fmt)

                self.assertIsInstance(getattr(cm.exception, f'e_{fmt}'),
                                      ParseError)
                self.assertEqual(str(cm.exception),
                                 f'{fmt.upper()}: "{message}"')

    def test_load_string_probing(self):
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_string('abc')

        for e in [cm.exception.e_arxml,
                  cm.exception.e_dbc,
                  cm.exception.e_kcd,
                  cm.exception.e_sym,
                  cm.exception.e_cdd]:
            self.assertIsInstance(e, ParseError)

        unsupported = '<AUTOSAR xmlns="http://autosar.org/2.1.DAI.0"/>'

        with (unittest.mock.patch.object(dbc, 'load_string',
                                         wraps=dbc.load_string) as load_dbc,
              self.assertRaises(NotImplementedError) as cm):
            cantools.database.load_string(unsupported)

        self.assertEqual(str(cm.exception),
                         'This class only supports AUTOSAR versions 3 and 4')
        load_dbc.assert_not_called()

        with self.assertRaises(NotImplementedError):
            cantools.database.load_string(unsupported, database_format='arxml')

        kcd_string = (
            '<NetworkDefinition xmlns="http://kayak.2codeornot2code.org/1.0">'
            '<Bus name="B"><Message id="0x1" name="M">'
            '<Signal name="S" offset="0" length="8"/>'
            '</Message></Bus></NetworkDefinition>')
        bug = ('DBC: "RuntimeError: boom" '
               '(this is a bug in cantools that ought to be fixed)')

        with unittest.mock.patch.object(dbc, 'load_string',
                                        side_effect=RuntimeError('boom')):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                db = cantools.database.load_string(kcd_string)

            self.assertEqual(db.messages[0].name, 'M')
            reported = [str(w.message) for w in caught
                        if 'does not say whether' in str(w.message)]
            self.assertEqual(len(reported), 1)
            self.assertIn('probing for dbc raised RuntimeError', reported[0])
            self.assertIn('boom', reported[0])

            with (self.assertWarnsRegex(UserWarning,
                                        'probing for dbc raised RuntimeError'),
                  self.assertRaises(UnsupportedDatabaseFormatError) as cm):
                cantools.database.load_string('abc')

            self.assertIsInstance(cm.exception.e_dbc, RuntimeError)
            self.assertIsInstance(cm.exception.e_kcd, ParseError)
            self.assertIn(bug, str(cm.exception))

            with (self.assertWarnsRegex(UserWarning,
                                        'probing for dbc raised RuntimeError'),
                  self.assertRaises(UnsupportedDatabaseFormatError) as cm):
                cantools.database.load_string('abc', database_format='dbc')

            self.assertEqual(str(cm.exception), bug)
            self.assertIsInstance(cm.exception.__cause__, RuntimeError)

    @pytest.mark.loader_may_raise
    def test_load_string_sort_signals_exception(self):
        sentinel = TypeError('raised by sort_signals')

        def sort_signals(signals):
            raise sentinel

        with (self.assertWarnsRegex(UserWarning,
                                    'probing for dbc raised TypeError'),
              self.assertRaises(UnsupportedDatabaseFormatError) as cm):
            cantools.database.load_string(
                'VERSION "1"\nBO_ 1 M: 8 N\n SG_ S : 0|8@1+ (1,0) [0|0] "" N\n',
                sort_signals=sort_signals)

        self.assertIs(cm.exception.e_dbc, sentinel)
        self.assertIn('DBC: "TypeError: raised by sort_signals" '
                      '(this is a bug in cantools that ought to be fixed)',
                      str(cm.exception))

    def test_malformed_content_raises_parse_error(self):
        kcd_string = (
            '<NetworkDefinition xmlns="http://kayak.2codeornot2code.org/1.0">'
            '<Node id="1" name="N"/>'
            '<Bus name="B"><Message id="0x1" name="M">'
            '<Signal name="S" offset="0" length="8">'
            '<LabelSet><Label name="L" value="1"/></LabelSet>'
            '</Signal></Message></Bus></NetworkDefinition>')
        sym_string = ('FormatVersion=6.0 // Do not edit this line!\n'
                      '{SIGNALS}\n'
                      'Sig=S unsigned 8\n'
                      '{SENDRECEIVE}\n'
                      '[M]\n'
                      'ID=001h\n'
                      'Sig=S 0\n')
        sym_multiplexed_string = ('FormatVersion=6.0 // Do not edit this line!\n'
                                  '{SENDRECEIVE}\n'
                                  '[M]\n'
                                  'ID=001h\n'
                                  'Len=4\n'
                                  'Mux=A 0,8 1\n'
                                  'Var=X unsigned 8,1\n'
                                  '[M]\n'
                                  'Len=8.5\n'
                                  'Mux=B 0,8 2\n'
                                  'Var=Y unsigned 8,1\n')
        dbc_string = ('VERSION "1"\n'
                      'BO_ 1 M: 8 N\n'
                      ' SG_ S : 0|8@1+ (1,0) [0|0] "" N\n')
        cdd_string = (
            '<CANDELA><ECUDOC>'
            '<DATATYPES><IDENT id="t"><NAME><TUV>T</TUV></NAME>'
            '<CVALUETYPE bl="8" bo="21"/></IDENT></DATATYPES>'
            '<ECU><VAR><DIAGCLASS><DIAGINST id="d"><SIMPLECOMPCONT>'
            '<DATAOBJ id="x" dtref="t"><QUAL>Q</QUAL></DATAOBJ>'
            '</SIMPLECOMPCONT><STATICVALUE v="1"/><QUAL>D</QUAL>'
            '</DIAGINST></DIAGCLASS></VAR></ECU>'
            '</ECUDOC></CANDELA>')

        with open('tests/files/arxml/system-4.2.arxml', encoding='utf-8') as fin:
            arxml_string = fin.read()

        with open('tests/files/arxml/ecu-extract-4.2.arxml',
                  encoding='utf-8') as fin:
            ecu_extract_string = fin.read()

        for load, string in [(kcd.load_string, kcd_string),
                             (sym.load_string, sym_string),
                             (dbc.load_string, dbc_string),
                             (cdd.load_string, cdd_string)]:
            load(string)

        cases = [
            ('kcd', kcd.load_string,
             kcd_string.replace('length="8"', 'length=""'),
             ("Expected an integer for attribute 'length' of Signal 'S', "
              "but got ''.")),
            ('kcd', kcd.load_string,
             kcd_string.replace('value="1"', 'value="x"'),
             ("Expected an integer for attribute 'value' of Label 'L', "
              "but got 'x'.")),
            ('kcd', kcd.load_string,
             kcd_string.replace(' offset="0"', ''),
             "Missing attribute 'offset' of Signal 'S'."),
            ('sym', sym.load_string,
             sym_string.replace('Sig=S 0', 'Sig=U 0'),
             "Signal 'U' is not defined."),
            ('sym', sym.load_string,
             sym_string.replace('unsigned 8', 'unsigned 8.5'),
             ("Expected an integer for the length of signal 'S', "
              "but got '8.5'.")),
            ('sym', sym.load_string,
             sym_multiplexed_string,
             ("Expected an integer for the length of message 'M', "
              "but got '8.5'.")),
            ('dbc', dbc.load_string,
             dbc_string.replace('BO_ 1 M', 'BO_ 1.5 M'),
             "Expected an integer for the frame id of BO_ M, but got '1.5'."),
            ('dbc', dbc.load_string,
             dbc_string + 'BA_ "Nope" BO_ 1 1;\n',
             "Attribute 'Nope' is not defined."),
            ('dbc', dbc.load_string,
             dbc_string + ('BA_DEF_ BO_ "F" FLOAT 0 10;\n'
                           'BA_ "F" BO_ 1 "sNaN";\n'),
             "Expected a number as attribute value, but got 'sNaN'."),
            ('dbc', dbc.load_string,
             dbc_string + 'BA_DEF_ "A" INT 0;\n',
             "Expected a minimum and a maximum for attribute 'A', but got '0'."),
            ('dbc', dbc.load_string,
             dbc_string + 'BA_DEF_ "A" FLOAT 1.5;\n',
             ("Expected a minimum and a maximum for attribute 'A', "
              "but got '1.5'.")),
            ('dbc', dbc.load_string,
             dbc_string + 'BA_DEF_REL_ BU_SG_REL_ "R" INT 0;\n',
             ("Expected a minimum and a maximum for relation attribute 'R', "
              "but got '0'.")),
            ('dbc', dbc.load_string,
             dbc_string + 'BA_DEF_REL_ BU_BO_REL_ "R" FLOAT 1.5;\n',
             ("Expected a minimum and a maximum for relation attribute 'R', "
              "but got '1.5'.")),
            ('arxml', arxml.load_string,
             arxml_string.replace('<FRAME-LENGTH>2<', '<FRAME-LENGTH>x<', 1),
             "Expected a number, but got 'x'"),
            ('arxml', arxml.load_string,
             re.sub(r'(ComBitPosition</DEFINITION-REF>\s*<VALUE>)4',
                    r'\1x',
                    ecu_extract_string,
                    count=1),
             ("Expected an integer for parameter 'ComBitPosition', "
              "but got 'x'.")),
            ('cdd', cdd.load_string,
             cdd_string.replace('bl="8"', 'bl="x"'),
             ("Expected an integer for attribute 'bl' of CVALUETYPE in data "
              "type T, but got 'x'.")),
            ('cdd', cdd.load_string,
             cdd_string.replace('dtref="t"', 'dtref="u"'),
             'Could not find data type u referenced by data with id=x!'),
        ]

        for fmt, load, string, message in cases:
            with self.subTest(fmt=fmt, message=message):
                with self.assertRaises(ParseError) as cm:
                    load(string)

                self.assertEqual(str(cm.exception), message)

                with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
                    cantools.database.load_string(string)

                self.assertIsInstance(getattr(cm.exception, f'e_{fmt}'),
                                      ParseError)
                self.assertNotIn('bug in cantools', str(cm.exception))

    def test_dbc_attribute_definition_ignores_extra_bounds(self):
        db = dbc.load_string('VERSION "1"\n'
                             'BO_ 1 M: 8 N\n'
                             ' SG_ S : 0|8@1+ (1,0) [0|0] "" N\n'
                             'BA_DEF_ "I" INT 0 1 2;\n'
                             'BA_DEF_REL_ BU_SG_REL_ "R" INT 0 1 2;\n')

        definition = db.dbc.attribute_definitions['I']
        self.assertEqual(definition.minimum, 0)
        self.assertEqual(definition.maximum, 1)

        definition = db.dbc.relation_attribute_definitions['R']
        self.assertEqual(definition.minimum, 0)
        self.assertEqual(definition.maximum, 1)

    def test_files_raise_only_parse_error(self):
        encodings = {'.dbc': 'cp1252', '.sym': 'cp1252', '.cdd': 'iso-8859-1'}

        for path in sorted(Path('tests/files').rglob('*')):
            if not path.is_file():
                continue

            with open(path,
                      encoding=encodings.get(path.suffix, 'utf-8'),
                      errors='replace') as fin:
                string = fin.read()

            for database_format in ['arxml', 'dbc', 'kcd', 'sym', 'cdd']:
                for strict in [True, False]:
                    with self.subTest(file=str(path),
                                      database_format=database_format,
                                      strict=strict):
                        try:
                            cantools.database.load_string(
                                string,
                                database_format=database_format,
                                strict=strict)
                        except NotImplementedError:
                            pass
                        except UnsupportedDatabaseFormatError as e:
                            self.assertNotIn('bug in cantools', str(e))

    def test_bus(self):
        bus = cantools.database.Bus('foo')
        self.assertEqual(repr(bus), "bus('foo', None)")

        bus = cantools.database.Bus('foo', 'bar')
        self.assertEqual(repr(bus), "bus('foo', 'bar')")

    def test_num(self):
        self.assertEqual(cantools.database.can.formats.utils.num('1'), 1)
        self.assertEqual(cantools.database.can.formats.utils.num('1.0'), 1.0)

        with self.assertRaises(ParseError):
            cantools.database.can.formats.utils.num('x')

    def test_timing(self):
        filename = 'tests/files/dbc/timing.dbc'
        db = cantools.database.load_file(filename)

        # Message cycle time is 200, as given by BA_.
        message = db.get_message_by_frame_id(1)
        self.assertEqual(message.cycle_time, 200)
        self.assertEqual(message.send_type, 'Cyclic')

        # Default message cycle time is None which is defined in the
        # DBC as 0 (as given by BA_DEF_DEF_)
        message = db.get_message_by_frame_id(2)
        self.assertEqual(message.cycle_time, None)
        self.assertEqual(message.send_type, 'NoMsgSendType')

        self.assert_dbc_dump(db, filename)

    def test_set_send_type(self):
        db = cantools.database.load_file('tests/files/dbc/timing.dbc')
        first, second = db.messages
        first.send_type = 'IfActive'
        second.send_type = 'Cyclic'
        saved = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(saved.messages[0].send_type, 'IfActive')
        self.assertEqual(saved.messages[1].send_type, 'Cyclic')
        self.assertEqual(first.dbc.attributes['GenMsgSendType'].value, 0)
        self.assertNotIn('GenMsgSendType', second.dbc.attributes)

    def test_send_type_default(self):
        db = cantools.database.load_file('tests/files/dbc/timing.dbc')
        for value in ('NoMsgSendType', None):
            with self.subTest(value=value):
                db.messages[0].send_type = value
                text = db.as_dbc_string()
                self.assertNotIn('BA_ "GenMsgSendType"', text)
                saved = cantools.database.load_string(text, 'dbc')
                self.assertEqual(saved.messages[0].send_type, 'NoMsgSendType')

    def test_send_type_without_definition(self):
        first = Message(1, 'First', 1, [], send_type='Cyclic')
        second = Message(2, 'Second', 1, [])
        second.send_type = 'Event'
        db = cantools.database.Database(messages=[first, second])
        saved = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(saved.messages[0].send_type, 'Cyclic')
        self.assertEqual(saved.messages[1].send_type, 'Event')
        second.send_type = None
        saved = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(saved.dbc.attribute_definitions['GenMsgSendType'].default_value, '')
        self.assertIsNone(saved.messages[1].send_type)
        self.assertNotIn('GenMsgSendType', saved.messages[1].dbc.attributes)

    def test_send_type_empty_default(self):
        db = cantools.database.load_string('''
BO_ 1 First: 1 Vector__XXX
BO_ 2 Second: 1 Vector__XXX
BA_DEF_ BO_ "GenMsgSendType" STRING;
BA_DEF_DEF_ "GenMsgSendType" "";
BA_ "GenMsgSendType" BO_ 1 "";
''', 'dbc')
        saved = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(saved.messages[0].send_type, '')
        self.assertIsNone(saved.messages[1].send_type)

    def test_send_type_numeric_definition(self):
        for kind in ('INT', 'HEX', 'FLOAT'):
            with self.subTest(kind=kind):
                db = cantools.database.load_string(
                    f'BO_ 1 First: 1 Vector__XXX\nBA_DEF_ BO_ "GenMsgSendType" {kind} 0 5;',
                    'dbc')
                self.assertIn(f'"GenMsgSendType" {kind}', db.as_dbc_string())
                db.messages[0].send_type = 'Event'
                with self.assertRaisesRegex(ValueError, 'GenMsgSendType'):
                    db.as_dbc_string()

    def test_set_string_send_type(self):
        db = cantools.database.load_file('tests/files/dbc/attribute_Event.dbc')
        db.messages[0].send_type = 'Cyclic'
        saved = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(saved.messages[0].send_type, 'Cyclic')
        db.messages[0].send_type = None
        saved = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertIsNone(saved.messages[0].send_type)

    def test_send_type_duplicate_choices(self):
        # Several indices mean "NotUsed". Keep the original index on round trips.
        text = Path('tests/files/dbc/timing.dbc').read_text()
        text = text.replace('"GenMsgSendType" BO_ 1 0;', '"GenMsgSendType" BO_ 1 5;')
        db = cantools.database.load_string(text, 'dbc')
        self.assertEqual(db.messages[0].send_type, 'NotUsed')
        self.assertIn('BA_ "GenMsgSendType" BO_ 1 5;', db.as_dbc_string())
        db.dbc.attribute_definitions['GenMsgSendType'].default_value = 'NotUsed'
        db.messages[1].send_type = 'NotUsed'
        saved = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(saved.messages[0].dbc.attributes['GenMsgSendType'].value, 5)
        self.assertNotIn('GenMsgSendType', saved.messages[1].dbc.attributes)

    def test_non_string_send_type(self):
        db = cantools.database.load_file('tests/files/dbc/attribute_Event.dbc')
        db.messages[0].send_type = 1
        with self.assertRaisesRegex(TypeError, 'GenMsgSendType'):
            db.as_dbc_string()

    def test_unknown_send_type(self):
        db = cantools.database.load_file('tests/files/dbc/timing.dbc')
        db.messages[0].send_type = 'unknown'
        with self.assertRaisesRegex(ValueError, 'GenMsgSendType'):
            db.as_dbc_string()

    def test_multiplex(self):
        db = cantools.database.load_file('tests/files/dbc/multiplex.dbc')

        message_1 = db.messages[0]
        self.assertTrue(message_1.is_multiplexed())

        self.assertEqual(message_1.signal_tree,
                         [
                             {
                                 'Multiplexor': {
                                     8: [
                                         'BIT_J', 'BIT_C', 'BIT_G', 'BIT_L'
                                     ],
                                     16: [
                                         'BIT_J', 'BIT_C', 'BIT_G', 'BIT_L'
                                     ],
                                     24: [
                                         'BIT_J', 'BIT_C', 'BIT_G', 'BIT_L',
                                         'BIT_A', 'BIT_K', 'BIT_E', 'BIT_D',
                                         'BIT_B', 'BIT_H', 'BIT_F'
                                     ]
                                 }
                             }
                         ])

        signal_multiplexor = message_1.signals[0]
        self.assertEqual(signal_multiplexor.is_multiplexer, True)

        signal_bit_j = message_1.signals[1]
        self.assertEqual(signal_bit_j.is_multiplexer, False)
        self.assertEqual(signal_bit_j.multiplexer_ids, [8, 16, 24])

        signal_bit_a = message_1.signals[5]
        self.assertEqual(signal_bit_a.is_multiplexer, False)
        self.assertEqual(signal_bit_a.multiplexer_ids, [24])

        # Encoding and decoding.
        messages = [
            (
                {
                    'Multiplexor': 8,
                    'BIT_C': 1, 'BIT_G': 1, 'BIT_J': 1, 'BIT_L': 1
                },
                b'\x20\x00\x8c\x01\x00\x00\x00\x00'
            ),
            (
                {
                    'Multiplexor': 16,
                    'BIT_C': 1, 'BIT_G': 1, 'BIT_J': 1, 'BIT_L': 1
                },
                b'\x40\x00\x8c\x01\x00\x00\x00\x00'
            ),
            (
                {
                    'Multiplexor': 24,
                    'BIT_A': 1, 'BIT_B': 1, 'BIT_C': 1, 'BIT_D': 1,
                    'BIT_E': 1, 'BIT_F': 1, 'BIT_G': 1, 'BIT_H': 1,
                    'BIT_J': 1, 'BIT_K': 1, 'BIT_L': 1
                },
                b'\x60\x00\x8c\x35\xc3\x00\x00\x00'
            )
        ]

        for decoded_message, encoded_message in messages:
            encoded = message_1.encode(decoded_message)
            self.assertEqual(encoded, encoded_message)
            decoded = message_1.decode(encoded)
            self.assertEqual(decoded, decoded_message)

        self.assert_dbc_dump(db, 'tests/files/dbc/multiplex_dumped.dbc')

    def test_multiplex_choices(self):
        db = cantools.database.load_file('tests/files/dbc/multiplex_choices.dbc',
                                   prune_choices=False)

        # With Multiplexor and BIT_L as strings.
        decoded_message = {
            'Multiplexor': 'MULTIPLEXOR_8',
            'BIT_C': 1, 'BIT_G': 1, 'BIT_J': 1, 'BIT_L': 'On'
        }
        encoded_message = b'\x20\x00\x8c\x01\x00\x00\x00\x00'

        message_1 = db.messages[0]

        encoded = message_1.encode(decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = message_1.decode(encoded)
        self.assertEqual(decoded, decoded_message)

        # With Multiplexor and BIT_L as numbers.
        decoded_message = {
            'Multiplexor': 8,
            'BIT_C': 1, 'BIT_G': 1, 'BIT_J': 1, 'BIT_L': 1
        }
        encoded_message = b'\x20\x00\x8c\x01\x00\x00\x00\x00'

        message_1 = db.messages[0]

        encoded = message_1.encode(decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = message_1.decode(encoded, decode_choices=False)
        self.assertEqual(decoded, decoded_message)

        # With Multiplexor as the only signal.
        decoded_message = {
            'Multiplexor': 4
        }
        encoded_message = b'\x10\x00\x00\x00\x00\x00\x00\x00'

        message_2 = db.messages[1]

        encoded = message_2.encode(decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = message_2.decode(encoded, decode_choices=False)
        self.assertEqual(decoded, decoded_message)

        self.assertEqual(message_2.signal_tree,
                         [
                             {
                                 'Multiplexor': {
                                     4: [],
                                     8: [
                                         'BIT_J', 'BIT_C', 'BIT_G', 'BIT_L'
                                     ],
                                     16: [
                                         'BIT_J', 'BIT_C', 'BIT_G', 'BIT_L'
                                     ],
                                     24: [
                                         'BIT_J', 'BIT_C', 'BIT_G', 'BIT_L',
                                         'BIT_A', 'BIT_K', 'BIT_E', 'BIT_D',
                                         'BIT_B', 'BIT_H', 'BIT_F'
                                     ]
                                 }
                             }
                         ])

        self.assert_dbc_dump(db, 'tests/files/dbc/multiplex_choices_dumped.dbc')

    def test_multiplex_2(self):
        db = cantools.database.load_file('tests/files/dbc/multiplex_2.dbc')

        # Shared.
        message = db.messages[0]
        self.assertEqual(message.signal_tree,
                         [
                             {
                                 'S0': {
                                     1: ['S1'],
                                     2: ['S2'],
                                     3: ['S1', 'S2'],
                                     4: ['S2'],
                                     5: ['S2']
                                 }
                             }
                         ])

        # Normal.
        message = db.messages[1]
        self.assertEqual(message.signal_tree,
                         [
                             {
                                 'S0': {
                                     0: ['S1'],
                                     1: ['S2']
                                 }
                             }
                         ])

        # Extended.
        message = db.messages[2]
        self.assertEqual(message.signal_tree,
                         [
                             {
                                 'S0': {
                                     0: [
                                         {
                                             'S1': {
                                                 0: ['S2', 'S3'],
                                                 2: ['S4']
                                             }
                                         }
                                     ],
                                     1: ['S5']
                                 }
                             },
                             {
                                 'S6': {
                                     1: ['S7'],
                                     2: ['S8']
                                 }
                             }
                         ])

        # Extended types.
        message = db.messages[3]
        self.assertEqual(message.signal_tree,
                         [
                             {
                                 'S11': {
                                     3: [
                                         {
                                             'S0': {
                                                 0: [
                                                     'S10'
                                                 ]
                                             }
                                         }
                                     ],
                                     5: [
                                         'S9'
                                     ]
                                 }
                             }
                         ])

        self.assert_dbc_dump(db, 'tests/files/dbc/multiplex_2_dumped.dbc')

    def test_multiplex_extended(self):
        #            tree              |  bits
        # =============================+========
        # -- {root}                    |
        #    +-- S0                    |  0..4
        #    |   +-- 0                 |
        #    |   |   +-- S1            |  4..8
        #    |   |       +-- 0         |
        #    |   |       |   +-- S2    |  8..16
        #    |   |       |   +-- S3    | 16..32
        #    |   |       +-- 2         |
        #    |   |           +-- S4    |  8..32
        #    |   +-- 1                 |
        #    |       +-- S5            |  4..32
        #    +-- S6                    | 32..40
        #        +-- 1                 |
        #        |   +-- S7            | 40..64
        #        +-- 2                 |
        #            +-- S8            | 40..48
        #
        signals = [
            cantools.database.Signal(name='S0',
                               start=0,
                               length=4,
                               is_multiplexer=True),
            cantools.database.Signal(name='S1',
                               start=4,
                               length=4,
                               is_multiplexer=True,
                               multiplexer_ids=[0],
                               multiplexer_signal='S0'),
            cantools.database.Signal(name='S2',
                               start=8,
                               length=8,
                               multiplexer_ids=[0],
                               multiplexer_signal='S1'),
            cantools.database.Signal(name='S3',
                               start=16,
                               length=16,
                               multiplexer_ids=[0],
                               multiplexer_signal='S1'),
            cantools.database.Signal(name='S4',
                               start=8,
                               length=24,
                               multiplexer_ids=[2],
                               multiplexer_signal='S1'),
            cantools.database.Signal(name='S5',
                               start=4,
                               length=28,
                               multiplexer_ids=[1],
                               multiplexer_signal='S0'),
            cantools.database.Signal(name='S6',
                               start=32,
                               length=8,
                               is_multiplexer=True),
            cantools.database.Signal(name='S7',
                               start=40,
                               length=24,
                               multiplexer_ids=[1],
                               multiplexer_signal='S6'),
            cantools.database.Signal(name='S8',
                               start=40,
                               length=8,
                               multiplexer_ids=[2],
                               multiplexer_signal='S6')
        ]

        message = cantools.database.Message(frame_id=1,
                                      name='M0',
                                      length=8,
                                      signals=signals)

        self.assertEqual(message.signal_tree,
                         [
                             {
                                 'S0': {
                                     0: [
                                         {
                                             'S1': {
                                                 0: ['S2', 'S3'],
                                                 2: ['S4']
                                             }
                                         }
                                     ],
                                     1: ['S5']
                                 }
                             },
                             {
                                 'S6': {
                                     1: ['S7'],
                                     2: ['S8']
                                 }
                             }
                         ])

        # Encode and decode a few messages with different
        # multiplexing.
        messages = [
            (
                {'S0': 0, 'S1': 2, 'S4': 10000, 'S6': 1, 'S7': 33},
                b'\x20\x10\x27\x00\x01\x21\x00\x00'
            ),
            (
                {'S0': 0, 'S1': 0, 'S2': 100, 'S3': 5000, 'S6': 2, 'S8': 22},
                b'\x00\x64\x88\x13\x02\x16\x00\x00'
            ),
            (
                {'S0': 1, 'S5': 3, 'S6': 1, 'S7': 772},
                b'\x31\x00\x00\x00\x01\x04\x03\x00'
            )
        ]

        for decoded_message, encoded_message in messages:
            encoded = message.encode(decoded_message)
            self.assertEqual(encoded, encoded_message)
            decoded = message.decode(encoded)
            self.assertEqual(decoded, decoded_message)

            # make sure that encoding is idempotent for multiplexed messages
            encoded2 = message.encode(decoded_message)
            self.assertEqual(encoded2, encoded)

            # strict encoding ought to fail when specifying unknown signals, non-strict encoding ought to succeed
            decoded['UndefinedMutiplexerSignal'] = 'Boo!'

            encoded2 = message.encode(decoded, strict=False)
            self.assertEqual(encoded2, encoded)

            with self.assertRaises(cantools.database.EncodeError):
                encoded2 = message.encode(decoded)

    def test_dbc_parse_error_messages(self):
        # No valid entry.
        with self.assertRaises(ParseError) as cm:

            dbc_loader.load_string('abc')

        self.assertEqual(
            str(cm.exception),
            'Invalid syntax at line 1, column 1: ">>!<<abc"')

        # Bad message frame id.
        with self.assertRaises(ParseError) as cm:
            dbc_loader.load_string('VERSION "1.0"\n'
                                   'BO_ dssd\n')

        self.assertEqual(
            str(cm.exception),
            'Invalid syntax at line 2, column 5: "BO_ >>!<<dssd"')

        # Bad entry key.
        with self.assertRaises(ParseError) as cm:
            dbc_loader.load_string('VERSION "1.0"\n'
                                   'dd\n')

        self.assertEqual(
            str(cm.exception),
            'Invalid syntax at line 2, column 1: ">>!<<dd"')

        # Missing colon in message.
        with self.assertRaises(ParseError) as cm:
            dbc_loader.load_string('VERSION "1.0"\n'
                                   'BO_ 546 EMV_Stati 8 EMV_Statusmeldungen\n')

        self.assertEqual(
            str(cm.exception),
            'Invalid syntax at line 2, column 19: "BO_ 546 EMV_Stati '
            '>>!<<8 EMV_Statusmeldungen"')

        # Missing frame id in message comment.
        with self.assertRaises(ParseError) as cm:
            dbc_loader.load_string('CM_ BO_ "Foo.";')

        self.assertEqual(
            str(cm.exception),
            'Invalid syntax at line 1, column 9: "CM_ BO_ >>!<<"Foo.";"')

        # Missing frame id in message comment, using load_string().
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_string('CM_ BO_ "Foo.";')

        self.assertEqual(
            str(cm.exception),
            "ARXML: \"syntax error: line 1, column 0\", DBC: \"Invalid syntax "
            "at line 1, column 9: \"CM_ BO_ >>!<<\"Foo.\";\"\", KCD: \"syntax "
            "error: line 1, column 0\", SYM: \"Only SYM version 6.0 is "
            "supported.\", CDD: \"syntax error: line 1, column 0\"")

    def test_dbc_invalid_multiplexed_signal_marker(self):
        dbc = ('VERSION ""\n'
               '\n'
               'BU_: ECU\n'
               '\n'
               'BO_ 100 M: 8 ECU\n'
               ' SG_ Mux M : 0|8@1+ (1,0) [0|255] "" ECU\n'
               ' SG_ Sig x0 : 8|8@1+ (1,0) [0|255] "" ECU\n')

        with self.assertRaises(ParseError) as cm:
            dbc_loader.load_string(dbc)

        self.assertEqual(
            str(cm.exception),
            'multiplexed signals must specify a m<ID> as their multiplexer marker')

        # The marker check must also apply when Python runs with optimizations
        # enabled, where assert statements are stripped.
        script = (
            'from cantools.database.can.formats.dbc import dbc_loader\n'
            'from cantools.database.errors import ParseError\n'
            f'dbc = {dbc!r}\n'
            'try:\n'
            '    dbc_loader.load_string(dbc)\n'
            'except ParseError:\n'
            '    pass\n'
            'else:\n'
            '    raise SystemExit("ParseError not raised")\n'
        )
        result = subprocess.run([sys.executable, '-O', '-c', script],
                                capture_output=True,
                                text=True,
                                check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dbc_multiplexer_ids_sorted(self):
        dbc = ('VERSION ""\n'
               '\n'
               'BU_: ECU\n'
               '\n'
               'BO_ 100 M: 8 ECU\n'
               ' SG_ Mux M : 0|8@1+ (1,0) [0|255] "" ECU\n'
               ' SG_ Sig m24 : 8|8@1+ (1,0) [0|255] "" ECU\n'
               '\n'
               'SG_MUL_VAL_ 100 Sig Mux 8-8, 16-16;\n')

        message = dbc_loader.load_string(dbc).messages[0]
        signal = message.get_signal_by_name('Sig')

        self.assertEqual(signal.multiplexer_ids, [8, 16, 24])

    def test_encode_invalid_multiplexer_choice_error_message(self):
        dbc = ('VERSION ""\n'
               '\n'
               'BU_: ECU\n'
               '\n'
               'BO_ 100 M: 8 ECU\n'
               ' SG_ Mux M : 0|8@1+ (1,0) [0|255] "" ECU\n'
               ' SG_ Sig m1 : 8|8@1+ (1,0) [0|255] "" ECU\n'
               '\n'
               'VAL_ 100 Mux 1 "One" 2 "Two" ;\n')

        message = dbc_loader.load_string(dbc).messages[0]

        with self.assertRaises(EncodeError) as cm:
            message.encode({'Mux': 'Bogus', 'Sig': 5})

        self.assertEqual(
            str(cm.exception),
            'Invalid value specified for signal "Mux": "Bogus"')

    def test_get_node_by_name(self):
        db = cantools.database.load_file('tests/files/kcd/the_homer.kcd')

        self.assertIs(db.get_node_by_name('Motor alternative supplier'),
                      db.nodes[1])

        with self.assertRaises(KeyError) as cm:
            db.get_node_by_name('Missing')

        self.assertEqual(str(cm.exception), "'Missing'")

    def test_get_bus_by_name(self):
        db = cantools.database.load_file('tests/files/kcd/the_homer.kcd')

        self.assertIs(db.get_bus_by_name('Comfort'), db.buses[2])

        with self.assertRaises(KeyError) as cm:
            db.get_bus_by_name('Missing')

        self.assertEqual(str(cm.exception), "'Missing'")

    def test_load_file_with_database_format(self):
        filename_dbc = 'tests/files/dbc/foobar.dbc'
        filename_kcd = 'tests/files/kcd/the_homer.kcd'
        filename_sym = 'tests/files/sym/jopp-6.0.sym'

        # Matching file contents and database format.
        cantools.database.load_file(filename_dbc, database_format=None)
        cantools.database.load_file(filename_dbc, database_format='dbc')
        cantools.database.load_file(filename_kcd, database_format='kcd')
        cantools.database.load_file(filename_sym, database_format='sym')

        # KCD database format, but file is DBC.
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file(filename_dbc, database_format='kcd')

        self.assertEqual(
            str(cm.exception),
            "KCD: \"not well-formed (invalid token): line 1, column 0\"")

        # DBC database format, but file is KCD.
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file(filename_kcd, database_format='dbc')

        self.assertEqual(
            str(cm.exception),
            "DBC: \"Invalid syntax at line 1, column 1: \">>!<<<!--\"\"")

        # SYM database format, but file is KCD.
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file(filename_kcd, database_format='sym')

        self.assertEqual(
            str(cm.exception),
            "SYM: \"Only SYM version 6.0 is supported.\"")

        # Unsupported database format.
        with self.assertRaises(ValueError) as cm:
            cantools.database.load_file(filename_kcd, database_format='bad')

        self.assertEqual(
            str(cm.exception),
            "expected database format 'arxml', 'dbc', 'kcd', 'sym', 'cdd' or "
            "None, but got 'bad'")

    def test_load_file_encoding(self):
        # Override default encoding.
        #
        # Does not fail to load using UTF-8 encoding because encoding
        # errors are replaced (fopen(errors='replace')).
        db = cantools.database.load_file('tests/files/dbc/cp1252.dbc',
                                         encoding='utf-8')

        replaced = 123 * b'\xef\xbf\xbd'.decode('utf-8')

        self.assertEqual(
            db.nodes[0].comment,
            r" !#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTU"
            r"VWXYZ[\]^_`abcdefghijklmnopqrstuvwxyz{|}~"
            + replaced)

    def test_load_file_with_utf8_byte_order_mark(self):
        for path in ['dbc/choices.dbc', 'sym/special-chars-6.0.sym']:
            source = Path('tests/files') / path
            database_format = source.suffix[1:]

            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                filename = Path(directory) / source.name
                filename.write_text(source.read_text(encoding='cp1252'),
                                    encoding='utf-8-sig')

                added_db = cantools.database.Database()
                getattr(added_db, f'add_{database_format}_file')(filename)

                expected_db = cantools.database.load_file(source)

                for db in [
                    cantools.database.load_file(filename),
                    cantools.database.load_file(filename, encoding='utf-8'),
                    added_db,
                ]:
                    self.assertEqual(
                        getattr(db, f'as_{database_format}_string')(),
                        getattr(expected_db, f'as_{database_format}_string')())

    def test_add_xml_file_with_utf8_byte_order_mark(self):
        for path in ['arxml/system-4.2.arxml', 'kcd/the_homer.kcd']:
            source = Path('tests/files') / path
            add_file = f'add_{source.suffix[1:]}_file'

            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                filename = Path(directory) / source.name
                filename.write_text(source.read_text(encoding='utf-8'),
                                    encoding='utf-8-sig')

                expected_db = cantools.database.Database()
                getattr(expected_db, add_file)(source)

                for encoding in ['utf-8', 'cp1252']:
                    db = cantools.database.Database()
                    getattr(db, add_file)(filename, encoding=encoding)
                    self.assertEqual(repr(db), repr(expected_db))

    def test_performance_big_endian_signals(self):
        """Test encode/decode performance of a frame with big endian signals.

        """

        iterations = 10000

        signals = [
            cantools.database.Signal('S0',  7, 4,  'big_endian'),
            cantools.database.Signal('S1',  3, 4,  'big_endian'),
            cantools.database.Signal('S2', 15, 4,  'big_endian'),
            cantools.database.Signal('S3', 11, 8,  'big_endian'),
            cantools.database.Signal('S4', 19, 1,  'big_endian'),
            cantools.database.Signal('S5', 17, 17, 'big_endian'),
            cantools.database.Signal('S6', 47, 15, 'big_endian')
        ]

        message = cantools.database.Message(frame_id=1,
                                      name='M0',
                                      length=8,
                                      signals=signals)

        # Encode.
        def encode():
            message.encode({
                'S0': 3,
                'S1': 0,
                'S2': 2,
                'S3': 55,
                'S4': 1,
                'S5': 2323,
                'S6': 3224
            })

        time = timeit.timeit(encode, number=iterations)

        print()
        print(f"Encode time: {time} s ({time / iterations} s/encode)")

        # Decode.
        def decode():
            message.decode(b'\x30\x23\x78\x12\x26\x19\x30\x00')

        time = timeit.timeit(decode, number=iterations)

        print(f"Decode time: {time} s ({time / iterations} s/decode)")

    def test_padding_one(self):
        """Test to encode a message with padding as one.

        """

        signals = [
            cantools.database.Signal('S1',  3, 4,  'big_endian'),
            cantools.database.Signal('S2', 15, 4,  'big_endian'),
            cantools.database.Signal('S3', 11, 8,  'big_endian'),
            cantools.database.Signal('S4', 19, 1,  'big_endian'),
            cantools.database.Signal('S5', 17, 17, 'big_endian'),
            cantools.database.Signal('S6', 47, 15, 'big_endian')
        ]

        message = cantools.database.Message(frame_id=1,
                                      name='M0',
                                      length=8,
                                      signals=signals,
                                      unused_bit_pattern=0xff)

        decoded_message = {
            'S1': 0,
            'S2': 2,
            'S3': 55,
            'S4': 1,
            'S5': 2323,
            'S6': 3224
        }
        encoded_message = b'\xf0\x23\x7c\x12\x27\x19\x31\xff'

        encoded = message.encode(decoded_message, padding=True)
        self.assertEqual(encoded, encoded_message)
        decoded = message.decode(encoded)
        self.assertEqual(decoded, decoded_message)

    def test_multiplex_choices_padding_one(self):
        """Test to encode a multiplexed message with padding as one.

        """

        db = cantools.database.load_file('tests/files/dbc/multiplex_choices.dbc',
                                   prune_choices=True)

        decoded_message = {
            'Multiplexor': 'MULTIPLEXOR_8',
            'BIT_C': 0, 'BIT_G': 0, 'BIT_J': 0, 'BIT_L': 'Off'
        }
        encoded_message = b'\x23\xff\x73\xfe\xff\xff\xff\xff'

        message_1 = db.messages[0]

        encoded = message_1.encode(decoded_message, padding=True)
        self.assertEqual(encoded, encoded_message)
        encoded = db.encode_message(message_1.name,
                                    decoded_message,
                                    padding=True)
        self.assertEqual(encoded, encoded_message)
        decoded = message_1.decode(encoded)
        self.assertEqual(decoded, decoded_message)

    def test_multiplex_bad_multiplexer(self):
        """Test to encode and decode a multiplexer not part of the
        multiplexer.

        """

        db = cantools.database.load_file('tests/files/dbc/multiplex_choices.dbc',
                                   prune_choices=False)

        message_1 = db.messages[0]

        # Encode.
        with self.assertRaises(cantools.database.EncodeError) as cm:
            message_1.encode({'Multiplexor': 7})

        self.assertEqual(str(cm.exception),
                         'A valid value for the multiplexer selector signal '
                         '"Multiplexor" is required: Expected one of '
                         '{8, 16 or 24}, but got 7')

        # Decode.
        with self.assertRaises(cantools.database.DecodeError) as cm:
            message_1.decode(b'\x1f\xff\x73\xfe\xff\xff\xff\xff')

        self.assertEqual(str(cm.exception),
                         'expected multiplexer id 8, 16 or 24, but got 7')

        message_3 = db.messages[2]

        # Encode with single multiplexer id 8.
        with self.assertRaises(cantools.database.EncodeError) as cm:
            message_3.encode({'Multiplexor': 7})

        self.assertEqual(str(cm.exception),
                         'A valid value for the multiplexer selector '
                         'signal "Multiplexor" is required: Expected '
                         'one of {8}, but got 7')

        # Decode with single multiplexer id 8.
        with self.assertRaises(cantools.database.DecodeError) as cm:
            message_3.decode(b'\x1f\xff\x73\xfe\xff\xff\xff\xff')

        self.assertEqual(str(cm.exception),
                         'expected multiplexer id 8, but got 7')

    def test_multiplex_allow_unknown_mux(self):
        db = cantools.database.load_file('tests/files/dbc/multiplex_choices.dbc',
                                   prune_choices=False)
        message_1 = db.messages[0]
        data = b'\x1f\xff\x73\xfe\xff\xff\xff\xff'

        # Only the multiplexer and the signals that do not depend on it
        # are decoded.
        decoded = message_1.decode(data, allow_unknown_mux=True)
        self.assertEqual(set(decoded),
                         {signal.name for signal in message_1.signals
                          if signal.multiplexer_ids is None})
        self.assertEqual(decoded['Multiplexor'], 7)

        self.assertEqual(db.decode_message(message_1.frame_id,
                                           data,
                                           allow_unknown_mux=True),
                         decoded)
        self.assertEqual(message_1.decode_simple(data,
                                                 allow_unknown_mux=True),
                         decoded)

        # Without the option the unknown multiplexer id is still an error.
        with self.assertRaises(cantools.database.DecodeError):
            db.decode_message(message_1.frame_id, data)

    def test_multiplex_allow_unknown_mux_extended(self):
        db = cantools.database.load_file('tests/files/dbc/multiplex_2.dbc')
        message = db.get_message_by_name('Extended')

        # S0 = 0 and S1 = 0 are known, S6 = 0 is not.
        decoded = message.decode(b'\x00\x00\x00\x00\x00\x00\x00\x00',
                                 allow_unknown_mux=True)
        self.assertEqual(sorted(decoded), ['S0', 'S1', 'S2', 'S3', 'S6'])

        # The nested multiplexer S1 = 1 is unknown, S6 = 1 is known.
        decoded = message.decode(b'\x10\x00\x00\x00\x01\x00\x00\x00',
                                 allow_unknown_mux=True)
        self.assertEqual(sorted(decoded), ['S0', 'S1', 'S6', 'S7'])
        self.assertEqual(decoded['S1'], 1)

    def test_dbc_undefined_range(self):
        dbc = ('VERSION ""\n'
               'BU_: Node\n'
               'BO_ 1 Message: 1 Node\n'
               ' SG_ Signal : 0|8@1+ (1,0) [{}] "" Node\n')

        for signal_range in ('0|0', '0.0|0.0', '0|0.0', '0.00|0', '-0.0|0.0'):
            with self.subTest(signal_range=signal_range):
                db = cantools.database.load_string(dbc.format(signal_range), 'dbc')
                signal = db.messages[0].signals[0]
                self.assertIsNone(signal.minimum)
                self.assertIsNone(signal.maximum)
                self.assertEqual(db.encode_message('Message', {'Signal': 5}), b'\x05')

        db = cantools.database.load_string(dbc.format('0.0|1.5'), 'dbc')
        signal = db.messages[0].signals[0]
        self.assertEqual((signal.minimum, signal.maximum), (0, 1.5))

    def test_multiplex_scaled_multiplexer_decode(self):
        # The multiplexer ids are raw values, so a multiplexer with an
        # offset must select the same signals whether or not the
        # decoded values are scaled.
        dbc = '''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 8 Node
 SG_ Mux M : 0|8@1+ (1,10) [10|265] "" Node
 SG_ A m1 : 8|8@1+ (1,0) [0|255] "" Node
 SG_ B m2 : 8|8@1+ (1,0) [0|255] "" Node
'''
        db = cantools.database.load_string(dbc, database_format='dbc')
        message = db.messages[0]
        data = b'\x01\x55\x00\x00\x00\x00\x00\x00'

        self.assertEqual(message.decode(data, scaling=False),
                         {'Mux': 1, 'A': 0x55})
        self.assertEqual(message.decode(data), {'Mux': 11, 'A': 0x55})

    def test_multiplex_scaled_multiplexer_encode(self):
        # The multiplexer ids are raw values, as for decoding, so
        # encoding a decoded frame must give the frame back.
        dbc = '''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 8 Node
 SG_ Mux M : 0|8@1+ ({factor},{offset}) [0|1000] "" Node
 SG_ A m{id_a} : 8|8@1+ (1,0) [0|255] "" Node
 SG_ B m{id_b} : 8|8@1+ (1,0) [0|255] "" Node
'''
        # (factor, offset, id of A, id of B)
        multiplexers = [(2, 0, 0, 1), (1, 1, 1, 2), (1, 10, 0, 1)]

        for factor, offset, id_a, id_b in multiplexers:
            db = cantools.database.load_string(
                dbc.format(factor=factor, offset=offset, id_a=id_a, id_b=id_b),
                database_format='dbc')
            message = db.messages[0]

            for raw_id, name in [(id_a, 'A'), (id_b, 'B')]:
                data = bytes([raw_id, 0x07]) + bytes(6)

                for scaling in [True, False]:
                    decoded = message.decode(data, scaling=scaling)
                    self.assertEqual(decoded.keys(), {'Mux', name})

                    for strict in [True, False]:
                        with self.subTest(factor=factor,
                                          offset=offset,
                                          raw_id=raw_id,
                                          scaling=scaling,
                                          strict=strict):
                            self.assertEqual(
                                message.encode(decoded,
                                               scaling=scaling,
                                               strict=strict),
                                data)

                    with self.subTest(factor=factor,
                                      offset=offset,
                                      raw_id=raw_id,
                                      scaling=scaling,
                                      gather=True):
                        self.assertEqual(
                            message.gather_signals(decoded, scaling=scaling),
                            decoded)

    def test_multiplex_scaled_multiplexer_encode_wrong_branch(self):
        # Mux 2 is raw id 1 for an offset of 1, which selects signal A
        # and not signal B.
        dbc = '''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 8 Node
 SG_ Mux M : 0|8@1+ (1,1) [0|255] "" Node
 SG_ A m1 : 8|8@1+ (1,0) [0|255] "" Node
 SG_ B m2 : 8|8@1+ (1,0) [0|255] "" Node
'''
        db = cantools.database.load_string(dbc, database_format='dbc')
        message = db.messages[0]

        self.assertEqual(message.encode({'Mux': 2, 'A': 7}),
                         b'\x01\x07\x00\x00\x00\x00\x00\x00')

        with self.assertRaises(cantools.database.EncodeError):
            message.encode({'Mux': 2, 'B': 7})

        with self.assertRaisesRegex(cantools.database.EncodeError,
                                    r'Expected one of \{1 or 2\}, but got 0$'):
            message.encode({'Mux': 1, 'A': 7})

    def test_gather_container_with_nested_scaled_multiplexers(self):
        dbc = '''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Nested: 3 Node
 SG_ Outer M : 0|8@1+ (1,10) [0|255] "" Node
 SG_ Inner m1M : 8|8@1+ (2,20) [0|255] "" Node
 SG_ A m2 : 16|8@1+ (1,0) [0|255] "" Node
 SG_ B m3 : 16|8@1+ (1,0) [0|255] "" Node
SG_MUL_VAL_ 100 Inner Outer 1-1;
SG_MUL_VAL_ 100 A Inner 2-2;
SG_MUL_VAL_ 100 B Inner 3-3;
'''
        db = cantools.database.load_string(dbc, database_format='dbc')
        message = db.messages[0]
        message.header_id = 0x010203
        container = cantools.database.Message(
            frame_id=101,
            name='Container',
            length=7,
            signals=[],
            contained_messages=[message],
        )
        cases = [
            (True, {'Outer': 11, 'Inner': 24, 'A': 7}),
            (False, {'Outer': 1, 'Inner': 2, 'A': 7}),
        ]

        for scaling, signals in cases:
            with self.subTest(scaling=scaling):
                supplied = {**signals, 'B': 8}
                gathered = container.gather_container(
                    [message.name], supplied, scaling=scaling)
                self.assertEqual(gathered, [(message, signals)])
                self.assertEqual(container.encode(gathered, scaling=scaling),
                                 b'\x01\x02\x03\x03\x01\x02\x07')

    def test_multiplex_dump(self):
        db = cantools.database.load_file('tests/files/dbc/test_multiplex_dump.dbc')
        dumped_db = cantools.database.load_string(db.as_dbc_string())
        dumped_msg = dumped_db.get_message_by_frame_id(0x100)

        self.assertEqual(dumped_msg.signals[0].name, "MultiplexorSig")
        self.assertEqual(dumped_msg.signals[0].is_multiplexer, True)
        self.assertEqual(dumped_msg.signals[0].multiplexer_ids, None)
        self.assertEqual(dumped_msg.signals[1].name, "MultiplexedSig")
        self.assertEqual(dumped_msg.signals[1].is_multiplexer, False)
        self.assertEqual(dumped_msg.signals[1].multiplexer_ids[0], 0x2a)
        self.assertEqual(dumped_msg.signals[2].name, "UnmultiplexedSig")
        self.assertEqual(dumped_msg.signals[2].multiplexer_ids, None)
        self.assertEqual(dumped_msg.signals[2].is_multiplexer, False)

    def test_sym_signal_in_several_mux_sections(self):
        """A signal listed with the same definition in the section of each
        of its multiplexer ids is loaded as one signal with all of these
        ids.

        """

        def load(*sections):
            return cantools.database.load_string(
                'FormatVersion=6.0 // Do not edit this line!\n'
                'Title="Test"\n'
                '{SIGNALS}\n'
                'Sig=Speed unsigned 8 /f:0.5\n'
                'Sig=Temp unsigned 8\n'
                '{SENDRECEIVE}\n'
                + '\n'.join('[Message1]\n'
                            + ('ID=100h\n' if i == 1 else '')
                            + f'Len=3\nMux=Page 0,8 {i}h\n{section}\n'
                            for i, section in enumerate(sections, 1)),
                database_format='sym')

        def ids(message, name):
            return [signal.multiplexer_ids
                    for signal in message.signals
                    if signal.name == name]

        db = load('Sig=Speed 8\nSig=Temp 16', 'Sig=Speed 8')
        message = db.messages[0]
        self.assertEqual(ids(message, 'Speed'), [[1, 2]])
        self.assertEqual(ids(message, 'Temp'), [[1]])
        self.assertEqual(message.signal_tree,
                         [{'Page': {1: ['Speed', 'Temp'], 2: ['Speed']}}])
        self.assertEqual(message.decode(b'\x02\x0a\x00'),
                         {'Page': 2, 'Speed': 5.0})

        # The signal keeps its name and ids in the other formats.
        for database_format in ['dbc', 'kcd', 'sym']:
            dumped = getattr(db, f'as_{database_format}_string')()
            loaded = cantools.database.load_string(dumped, database_format)
            self.assertEqual(ids(loaded.messages[0], 'Speed'), [[1, 2]])

        # Different definitions stay separate signals.
        message = load('Sig=Speed 8', 'Sig=Speed 16').messages[0]
        self.assertEqual(ids(message, 'Speed'), [[1], [2]])

    def test_multiplex_sym_dump(self):
        db = cantools.database.load_file('tests/files/sym/test_multiplex_dump.sym')
        dumped_db = cantools.database.load_string(db.as_sym_string())

        dumped_msg = dumped_db.get_message_by_frame_id(0x100)
        self.assertEqual(dumped_msg.signals[0].name, "MultiplexorSig")
        self.assertEqual(dumped_msg.signals[0].is_multiplexer, True)
        self.assertEqual(dumped_msg.signals[0].multiplexer_ids, None)
        self.assertEqual(dumped_msg.signals[1].name, "MultiplexedSig")
        self.assertEqual(dumped_msg.signals[1].is_multiplexer, False)
        self.assertEqual(dumped_msg.signals[1].multiplexer_ids[0], 0x2a)

    def test_multiplex_sym_with_empty_signal_name_dump(self):
        db = cantools.database.load_file('tests/files/sym/test_multiplex_dump.sym')
        # change the name of the multiplexer signal to empty to trigger the condition in function _dump_message
        db.messages[0].signals[0].name = ''
        with self.assertRaises(ValueError) as context:
            cantools.database.load_string(db.as_sym_string())

        self.assertTrue(str(context.exception).endswith("The database is corrupt."))

    def test_string_attribute_definition_dump(self):
        db = cantools.database.load_file('tests/files/dbc/test_multiplex_dump.dbc')
        dumped_db = cantools.database.load_string(db.as_dbc_string())
        attribute = dumped_db.dbc.attribute_definitions

        self.assertEqual(attribute['BusType'].type_name, "STRING")

    @parameterized.expand([
        ('empty', '', '""'),
        ('plain', 'demo_2', '"demo_2"'),
        ('quotes', 'say "hello"', r'"say \"hello\""'),
        ('only_quotes', '""', r'"\"\""'),
        ('backslashes', r'C:\tools\logs', r'"C:\tools\logs"'),
        ('backslash_before_quote', r'path\"name', r'"path\\"name"'),
        ('two_backslashes_before_quote', r'path\\"name', r'"path\\\"name"'),
    ])
    def test_string_attribute_escaping_dump(self, _, value, formatted_value):
        db = cantools.database.load_file(
            'tests/files/dbc/string_attribute_escaping.dbc')

        def attributes(database):
            return [
                database.dbc.attributes['DatabaseText'],
                database.nodes[0].dbc.attributes['NodeText'],
                database.messages[0].dbc.attributes['MessageText'],
                database.messages[0].signals[0].dbc.attributes['SignalText'],
                database.dbc.environment_variables['EnvVar'].dbc.attributes[
                    'EnvironmentText'],
                database.dbc.relation_attributes.node_signal_relations[
                    1]['Signal']['Node']['SignalRelationText'],
                database.dbc.relation_attributes.node_message_relations[
                    1]['Node']['MessageRelationText'],
            ]

        for attribute in attributes(db):
            self.assertEqual(attribute.value, 'say "hello"')
            attribute.value = value

        for _round in range(2):
            dumped = db.as_dbc_string()
            assignments = [
                line for line in dumped.splitlines()
                if line.startswith(('BA_ ', 'BA_REL_ '))
                and 'Text"' in line
            ]
            self.assertEqual(len(assignments), 7)
            for line in assignments:
                self.assertTrue(line.endswith(f' {formatted_value};'), line)

            db = cantools.database.load_string(dumped, database_format='dbc')
            for attribute in attributes(db):
                self.assertEqual(attribute.value, value)
                self.assertEqual(attribute.definition.type_name, 'STRING')
            for name, expected in [('IntegerValue', 7), ('HexValue', 15),
                                   ('FloatValue', 1.5), ('EnumValue', 1)]:
                self.assertEqual(db.dbc.attributes[name].value, expected)

    @parameterized.expand([
        ('version', r'VERSION "a \"b\""'),
        ('enum_choice', r'BA_DEF_ BO_  "E" ENUM  "a \"b\"","c";'),
        ('enum_default', r'BA_DEF_DEF_  "E" "a \"b\"";'),
        ('string_default', r'BA_DEF_DEF_  "S" "a \"b\"";'),
        ('relation_enum_choice', r'BA_DEF_REL_ BU_SG_REL_  "RE" ENUM  "a \"b\"","c";'),
        ('relation_enum_default', r'BA_DEF_DEF_REL_ "RE" "a \"b\"";'),
        ('relation_string_default', r'BA_DEF_DEF_REL_ "RS" "a \"b\"";'),
    ])
    def test_definition_escaping_dump(self, _, line):
        db = cantools.database.load_file(
            'tests/files/dbc/definition_escaping.dbc')
        dumped = db.as_dbc_string()
        self.assertIn(line, dumped.splitlines())

        db = cantools.database.load_string(dumped, 'dbc')
        self.assertEqual(db.version, 'a "b"')
        for definitions, prefix in [(db.dbc.attribute_definitions, ''),
                                    (db.dbc.relation_attribute_definitions, 'R')]:
            self.assertEqual(definitions[prefix + 'E'].choices, ['a "b"', 'c'])
            self.assertEqual(definitions[prefix + 'E'].default_value, 'a "b"')
            self.assertEqual(definitions[prefix + 'S'].default_value, 'a "b"')

    def test_extended_id_dump(self):
        db = cantools.database.load_file('tests/files/dbc/test_extended_id_dump.dbc')
        dumped_db = cantools.database.load_string(db.as_dbc_string())
        reg_id_msg = dumped_db.get_message_by_frame_id(0x100)
        ext_id_msg = dumped_db.get_message_by_frame_id(0x1c2a2a2a)

        self.assertEqual(reg_id_msg.is_extended_frame, False)
        self.assertEqual(ext_id_msg.is_extended_frame, True)

    def test_extended_id_sym_dump(self):
        db = cantools.database.load_file('tests/files/sym/test_extended_id_dump.sym')
        dumped_db = cantools.database.load_string(db.as_sym_string())
        reg_id_msg = dumped_db.get_message_by_frame_id(0x100)
        ext_id_msg = dumped_db.get_message_by_frame_id(0x1c2a2a2a)

        self.assertEqual(reg_id_msg.is_extended_frame, False)
        self.assertEqual(ext_id_msg.is_extended_frame, True)

    def test_event_attributes(self):
        db = cantools.database.load_file('tests/files/dbc/attribute_Event.dbc')

        self.assertEqual(db.messages[0].send_type, 'Event')
        self.assertEqual(db.messages[0].frame_id, 1234)
        self.assertEqual( db.messages[0].name, 'INV2EventMsg1')

    def test_dbc_unquoted_attributes(self):
        filename = 'tests/files/dbc/unquoted_attributes.dbc'
        db = cantools.database.load_file(filename)
        attributes = [
            (db.dbc.attributes['DatabaseText'], 'DatabaseValue'),
            (db.nodes[0].dbc.attributes['NodeText'], '_NodeValue_2'),
            (db.messages[0].dbc.attributes['MessageText'], 'MessageValue3'),
            (db.messages[0].signals[0].dbc.attributes['SignalText'],
             'SignalValue'),
            (db.dbc.environment_variables['TestEnvironment'].dbc.attributes[
                'EnvironmentText'], 'EnvironmentValue'),
        ]

        dumped = db.as_dbc_string()
        for attribute, expected in attributes:
            self.assertEqual(attribute.value, expected)
            self.assertEqual(attribute.definition.type_name, 'STRING')
            self.assertIn(f'"{expected}";', dumped)

        self.assert_dbc_dump(db, filename)

    @parameterized.expand([
        ('bare', 'demo', 'demo'),
        ('underscore', '_demo_2', '_demo_2'),
        ('quoted', '"demo"', 'demo'),
        ('empty', '""', ''),
        ('punctuation', '"two words-a.b"', 'two words-a.b'),
        ('keyword', '"VERSION"', 'VERSION'),
        ('number', '123', '123'),
        ('scientific', '1.25e+2', '1.25e+2'),
    ])
    def test_dbc_attribute_string_values(self, _name, literal, expected):
        db = cantools.database.load_string(
            f'BA_DEF_ "Text" STRING ;\nBA_ "Text" {literal};\n',
            database_format='dbc')
        self.assertEqual(db.dbc.attributes['Text'].value, expected)
        reloaded = cantools.database.load_string(
            db.as_dbc_string(), database_format='dbc')
        self.assertEqual(reloaded.dbc.attributes['Text'].value, expected)

    def test_dbc_attribute_string_values_with_escaped_quote(self):
        db = cantools.database.load_string(
            r'BA_DEF_ "Text" STRING ; BA_ "Text" "say \"hello\"";',
            database_format='dbc')
        self.assertEqual(db.dbc.attributes['Text'].value, 'say "hello"')

    @parameterized.expand([
        ('spaces', 'two words'),
        ('hyphen', 'some-value'),
        ('dot', 'some.value'),
        ('digit_prefix', '123abc'),
        ('keyword', 'VERSION'),
        ('missing', ''),
    ])
    def test_dbc_attribute_rejects_non_word_values(self, _name, literal):
        with self.assertRaises(UnsupportedDatabaseFormatError):
            cantools.database.load_string(
                f'BA_DEF_ "Text" STRING ;\nBA_ "Text" {literal};\n',
                database_format='dbc')

    @parameterized.expand([
        ('integer', 'INT 0 10'),
        ('hex', 'HEX 0 10'),
        ('float', 'FLOAT 0 10'),
        ('enum', 'ENUM "one","two"'),
    ])
    def test_dbc_numeric_attribute_rejects_word(self, _name, definition):
        with self.assertRaises(UnsupportedDatabaseFormatError):
            cantools.database.load_string(
                f'BA_DEF_ "Numeric" {definition};\n'
                'BA_ "Numeric" Vendor;\n',
                database_format='dbc')

    def test_attributes(self):
        filename = 'tests/files/dbc/attributes.dbc'

        with open(filename) as fin:
            db = cantools.database.load(fin)

        # Signal attributes.
        attributes = db.messages[0].signals[0].dbc.attributes

        attribute = attributes['TheSignalStringAttribute']
        self.assertEqual(attribute.name, 'TheSignalStringAttribute')
        self.assertEqual(attribute.value, 'TestString')
        self.assertEqual(attribute.definition,
                         db.dbc.attribute_definitions['TheSignalStringAttribute'])
        self.assertEqual(attribute.definition.default_value, '100')
        self.assertEqual(attribute.definition.kind, 'SG_')
        self.assertEqual(attribute.definition.type_name, 'STRING')
        self.assertEqual(attribute.definition.minimum, None)
        self.assertEqual(attribute.definition.maximum, None)
        self.assertEqual(attribute.definition.choices, [])

        attribute = attributes['GenSigSendType']
        self.assertEqual(attribute.name, 'GenSigSendType')
        self.assertEqual(attribute.value, 1)
        self.assertEqual(attribute.definition,
                         db.dbc.attribute_definitions['GenSigSendType'])
        self.assertEqual(attribute.definition.default_value, 'Cyclic')
        self.assertEqual(attribute.definition.kind, 'SG_')
        self.assertEqual(attribute.definition.type_name, 'ENUM')
        self.assertEqual(attribute.definition.minimum, None)
        self.assertEqual(attribute.definition.maximum, None)
        self.assertEqual(attribute.definition.choices,
                         [
                             'Cyclic',
                             'OnWrite',
                             'OnWriteWithRepetition',
                             'OnChange',
                             'OnChangeWithRepetition',
                             'IfActive',
                             'IfActiveWithRepetition',
                             'NoSigSendType',
                             'NotUsed',
                             'NotUsed',
                             'NotUsed',
                             'NotUsed',
                             'NotUsed'
                         ])

        # Message attribute.
        attributes = db.messages[0].dbc.attributes
        self.assertEqual(len(attributes), 4)

        attribute = attributes['TheHexAttribute']
        self.assertEqual(attribute.name, 'TheHexAttribute')
        self.assertEqual(attribute.value, 5)
        self.assertEqual(repr(attribute), "attribute('TheHexAttribute', 5)")
        self.assertEqual(attribute.definition,
                         db.dbc.attribute_definitions['TheHexAttribute'])
        self.assertEqual(repr(attribute.definition),
                         "attribute_definition('TheHexAttribute', 4)")
        self.assertEqual(attribute.definition.default_value, 4)
        self.assertEqual(attribute.definition.kind, 'BO_')
        self.assertEqual(attribute.definition.type_name, 'HEX')
        self.assertEqual(attribute.definition.minimum, 0)
        self.assertEqual(attribute.definition.maximum, 8)
        self.assertEqual(attribute.definition.choices, [])

        attribute = attributes['TheFloatAttribute']
        self.assertEqual(attribute.name, 'TheFloatAttribute')
        self.assertEqual(attribute.value, 58.7)
        self.assertEqual(attribute.definition,
                         db.dbc.attribute_definitions['TheFloatAttribute'])
        self.assertEqual(attribute.definition.default_value, 55.0)
        self.assertEqual(attribute.definition.kind, 'BO_')
        self.assertEqual(attribute.definition.type_name, 'FLOAT')
        self.assertEqual(attribute.definition.minimum, 5.0)
        self.assertEqual(attribute.definition.maximum, 87.0)
        self.assertEqual(attribute.definition.choices, [])

        # Node attributes.
        node = db.nodes[0]
        self.assertEqual(node.name, 'TheNode')
        self.assertEqual(node.comment, 'TheNodeComment')

        attribute = node.dbc.attributes['TheNodeAttribute']
        self.assertEqual(attribute.name, 'TheNodeAttribute')
        self.assertEqual(attribute.value, 99)
        self.assertEqual(attribute.definition,
                         db.dbc.attribute_definitions['TheNodeAttribute'])
        self.assertEqual(attribute.definition.default_value, 100)
        self.assertEqual(attribute.definition.kind, 'BU_')
        self.assertEqual(attribute.definition.type_name, 'INT')
        self.assertEqual(attribute.definition.minimum, 50)
        self.assertEqual(attribute.definition.maximum, 150)
        self.assertEqual(attribute.definition.choices, [])

        # Database attributes.
        attribute = db.dbc.attributes['BusType']
        self.assertEqual(attribute.name, 'BusType')
        self.assertEqual(attribute.value, 'CAN')
        self.assertEqual(attribute.definition,
                         db.dbc.attribute_definitions['BusType'])
        self.assertEqual(attribute.definition.default_value, '')
        self.assertEqual(attribute.definition.kind, None)
        self.assertEqual(attribute.definition.type_name, 'STRING')
        self.assertEqual(attribute.definition.minimum, None)
        self.assertEqual(attribute.definition.maximum, None)
        self.assertEqual(attribute.definition.choices, [])

        attribute = db.dbc.attributes['TheNetworkAttribute']
        self.assertEqual(attribute.name, 'TheNetworkAttribute')
        self.assertEqual(attribute.value, 51)
        self.assertEqual(attribute.definition,
                         db.dbc.attribute_definitions['TheNetworkAttribute'])
        self.assertEqual(attribute.definition.default_value, 50)
        self.assertEqual(attribute.definition.kind, None)
        self.assertEqual(attribute.definition.type_name, 'INT')
        self.assertEqual(attribute.definition.minimum, 0)
        self.assertEqual(attribute.definition.maximum, 100)
        self.assertEqual(attribute.definition.choices, [])

        # Message send type.
        message = db.get_message_by_frame_id(0x39, force_extended_id=True)
        self.assertEqual(message.cycle_time, 1000)
        self.assertEqual(message.send_type, 'Cyclic')

        self.assert_dbc_dump(db, filename)

    def test_big_numbers(self):
        filename = 'tests/files/dbc/big_numbers.dbc'

        with open(filename) as fin:
            db = cantools.database.load(fin)

        # Node attributes.
        node = db.nodes[0]
        attribute = node.dbc.attributes['TheNodeAttribute']
        self.assertEqual(attribute.name, 'TheNodeAttribute')
        self.assertEqual(attribute.value, 99)
        self.assertEqual(attribute.definition,
                         db.dbc.attribute_definitions['TheNodeAttribute'])
        self.assertEqual(attribute.definition.default_value, 100)
        self.assertEqual(attribute.definition.kind, 'BU_')
        self.assertEqual(attribute.definition.type_name, 'INT')
        self.assertEqual(attribute.definition.minimum, -9223372036854780000)
        self.assertEqual(attribute.definition.maximum, 18446744073709600000)
        self.assertEqual(attribute.definition.choices, [])

    def test_setters(self):
        with open('tests/files/dbc/attributes.dbc') as fin:
            db = cantools.database.load(fin)

        # Calling the setters for coverage. Assertions are not
        # necessary here since functionality is trivial.
        db.nodes[0].name = 'SetterName'
        db.nodes[0].comment = 'SetterComment'
        db.dbc.attributes['BusType'].value = 'LIN'
        db.messages[0].name = 'SetterName'
        db.messages[0].frame_id = 0x12121212
        db.messages[0].is_extended_frame = True
        db.messages[0].is_fd = True
        db.messages[0].length = 6
        db.messages[0].comment = 'TheNewComment'
        db.messages[0].bus_name = 'TheNewBusName'
        db.messages[0].signals[0].name = 'SetterName'
        db.messages[0].signals[0].start = 8
        db.messages[0].signals[0].length = 8
        db.messages[0].signals[0].byte_order = 'big_endian'
        db.messages[0].signals[0].is_signed = True
        db.messages[0].signals[0].is_float = True
        db.messages[0].signals[0].scale = 10
        db.messages[0].signals[0].offset = 1
        db.messages[0].signals[0].minimum = 0
        db.messages[0].signals[0].maximum = 100
        db.messages[0].signals[0].unit = 'TheNewUnit'
        db.messages[0].signals[0].is_multiplexer = True
        db.messages[0].signals[0].multiplexer_signal = db.messages[0].signals[0]
        db.messages[0].signals[0].comment = 'TheNewComment'
        db.messages[0].signals[0].spn = 500

    def test_refresh(self):
        with open('tests/files/dbc/attributes.dbc') as fin:
            db = cantools.database.load(fin)

        message = db.get_message_by_frame_id(0x39, force_extended_id=True)
        self.assertEqual(message.name, 'TheMessage')
        message.frame_id = 0x40
        db.refresh()
        message = db.get_message_by_frame_id(0x40, force_extended_id=True)
        self.assertEqual(message.name, 'TheMessage')
        self.assertEqual(message.frame_id, 0x40)

        message.name = 'TheNewMessage'
        db.refresh()
        message = db.get_message_by_name('TheNewMessage')
        self.assertEqual(message.name, 'TheNewMessage')
        self.assertEqual(message.frame_id, 0x40)

        with self.assertRaises(KeyError) as cm:
            db.get_message_by_name('TheMissingMessage')

        self.assertEqual(str(cm.exception), "'TheMissingMessage'")

        with self.assertRaises(KeyError) as cm:
            db.get_message_by_frame_id(0x41, force_extended_id=True)

        self.assertEqual(cm.exception.args[0], 0x80000000 | 0x41)

    def test_missing_dbc_specifics(self):
        db = cantools.database.Database()

        node = cantools.database.Node('FakeNode', 'Comment')
        db.nodes.append(node)

        signals = [cantools.database.Signal('C', 0, 8)]
        message = cantools.database.Message(0x20, 'D', 8, signals)
        db.messages.append(message)

        # Test that dump executes without raising.
        db.as_dbc_string()

    def test_strict_no_multiplexer(self):
        Data = namedtuple('Data', ['start', 'length', 'byte_order'])

        # Signals not overlapping.
        datas = [
            (
                Data(start=7, length=1, byte_order='big_endian'),
                Data(start=6, length=1, byte_order='big_endian')
            ),
            (
                Data(start=7, length=8, byte_order='big_endian'),
                Data(start=15, length=8, byte_order='big_endian')
            ),
            (
                Data(start=7, length=7, byte_order='big_endian'),
                Data(start=0, length=2, byte_order='big_endian')
            ),
            (
                Data(start=2, length=6, byte_order='little_endian'),
                Data(start=0, length=2, byte_order='little_endian')
            ),
            (
                Data(start=2, length=7, byte_order='little_endian'),
                Data(start=1, length=9, byte_order='big_endian')
            )
        ]

        for data0, data1 in datas:
            signal_0 = cantools.database.Signal('S0',
                                          data0.start,
                                          data0.length,
                                          data0.byte_order)
            signal_1 = cantools.database.Signal('S1',
                                          data1.start,
                                          data1.length,
                                          data1.byte_order)
            cantools.database.Message(1,
                                'M',
                                7,
                                [signal_0, signal_1],
                                strict=True)

        # Signals overlapping.
        datas = [
            (
                Data(start=7, length=1, byte_order='big_endian'),
                Data(start=7, length=1, byte_order='big_endian')
            ),
            (
                Data(start=7, length=8, byte_order='big_endian'),
                Data(start=5, length=10, byte_order='big_endian')
            ),
            (
                Data(start=2, length=7, byte_order='little_endian'),
                Data(start=1, length=10, byte_order='big_endian')
            )
        ]

        for data0, data1 in datas:
            signal_0 = cantools.database.Signal('S0',
                                          data0.start,
                                          data0.length,
                                          data0.byte_order)
            signal_1 = cantools.database.Signal('S1',
                                          data1.start,
                                          data1.length,
                                          data1.byte_order)

            with self.assertRaises(cantools.database.Error) as cm:
                cantools.database.Message(1,
                                    'M',
                                    7,
                                    [signal_0, signal_1],
                                    strict=True)

            self.assertEqual(str(cm.exception),
                             'The signals S1 and S0 are overlapping in message M.')

        # Signal outside the message.
        datas = [
            Data(start=-1, length=1, byte_order='big_endian'),
            Data(start=-1, length=1, byte_order='little_endian'),
            Data(start=56, length=2, byte_order='big_endian'),
            Data(start=63, length=2, byte_order='little_endian'),
            Data(start=64, length=1, byte_order='big_endian'),
            Data(start=64, length=1, byte_order='little_endian'),
            Data(start=7, length=65, byte_order='big_endian'),
            Data(start=0, length=65, byte_order='little_endian')
        ]

        for data in datas:
            signal = cantools.database.Signal('S',
                                        data.start,
                                        data.length,
                                        data.byte_order)

            with self.assertRaises(cantools.database.Error) as cm:
                cantools.database.Message(1,
                                    'M',
                                    8,
                                    [signal],
                                    strict=True)

            self.assertEqual(str(cm.exception),
                             'The signal S does not fit in message M.')

    def test_strict_unaligned_signal_layouts(self):
        # Little endian signals spanning bytes occupy byte-swapped bit
        # offsets; together they fill the two-byte message exactly.
        signals = [
            cantools.database.Signal('S0', 0, 4, 'little_endian'),
            cantools.database.Signal('S1', 4, 8, 'little_endian'),
            cantools.database.Signal('S2', 12, 4, 'little_endian')
        ]
        message = cantools.database.Message(1, 'M', 2, signals, strict=True)
        self.assertEqual([signal.name for signal in message.signals],
                         ['S0', 'S1', 'S2'])

        # Big endian signals starting at bit 7 and bit 13 fill the two-byte
        # message without overlap.
        signals = [
            cantools.database.Signal('S0', 7, 10, 'big_endian'),
            cantools.database.Signal('S1', 13, 6, 'big_endian')
        ]
        message = cantools.database.Message(1, 'M', 2, signals, strict=True)
        self.assertEqual([signal.name for signal in message.signals],
                         ['S0', 'S1'])

        # Overlap errors must name the first conflict in message bit order.
        overlap_cases = [
            (
                [
                    cantools.database.Signal('S0', 4, 4, 'little_endian'),
                    cantools.database.Signal('S1', 8, 4, 'little_endian'),
                    cantools.database.Signal('S2', 4, 8, 'little_endian')
                ],
                'The signals S2 and S0 are overlapping in message M.'
            ),
            (
                [
                    cantools.database.Signal('S0', 8, 4, 'little_endian'),
                    cantools.database.Signal('S1', 4, 8, 'little_endian')
                ],
                'The signals S0 and S1 are overlapping in message M.'
            ),
            (
                [
                    cantools.database.Signal('S0', 7, 10, 'big_endian'),
                    cantools.database.Signal('S1', 0, 2, 'big_endian')
                ],
                'The signals S1 and S0 are overlapping in message M.'
            )
        ]

        for signals, expected in overlap_cases:
            with self.subTest(expected=expected):
                with self.assertRaises(cantools.database.Error) as cm:
                    cantools.database.Message(1, 'M', 2, signals, strict=True)

                self.assertEqual(str(cm.exception), expected)

        # Signals that exceed the message length must still be rejected.
        fit_errors = [
            cantools.database.Signal('S', 8, 9, 'little_endian'),
            cantools.database.Signal('S', 15, 9, 'big_endian')
        ]

        for signal in fit_errors:
            with self.subTest(signal=signal):
                with self.assertRaises(cantools.database.Error) as cm:
                    cantools.database.Message(1, 'M', 2, [signal], strict=True)

                self.assertEqual(
                    str(cm.exception),
                    'The signal S does not fit in message M.')

    def test_strict_unaligned_multiplexed_layout(self):
        signals = [
            cantools.database.Signal('Mux', 4, 4, 'little_endian',
                                     is_multiplexer=True),
            cantools.database.Signal('Child0', 0, 4, 'little_endian',
                                     multiplexer_ids=[0],
                                     multiplexer_signal='Mux'),
            cantools.database.Signal('Child1', 0, 4, 'little_endian',
                                     multiplexer_ids=[1],
                                     multiplexer_signal='Mux'),
            cantools.database.Signal('Other', 12, 4, 'little_endian')
        ]
        message = cantools.database.Message(1, 'M', 2, signals, strict=True)
        self.assertTrue(message.is_multiplexed())
        self.assertEqual({signal.name for signal in message.signals},
                         {'Mux', 'Child0', 'Child1', 'Other'})

        # A regular signal overlapping a multiplexed child must still fail.
        signals[-1] = cantools.database.Signal('Other', 0, 4, 'little_endian')
        with self.assertRaises(cantools.database.Error) as cm:
            cantools.database.Message(1, 'M', 2, signals, strict=True)

        self.assertEqual(
            str(cm.exception),
            'The signals Child0 and Other are overlapping in message M.')

    def test_strict_mixed_endian_cross_byte_boundaries(self):
        # Big-endian signal occupies bits 1, 0, 15, 14, leaving bits 2..13.
        big = Signal('Big', 1, 4, byte_order='big_endian')
        little = Signal('Little', 2, 12, byte_order='little_endian')
        message = Message(1, 'M', 2, [big, little], strict=True)
        self.assertEqual(message.encode({'Big': 15, 'Little': 0}), b'\x03\xc0')
        self.assertEqual(message.encode({'Big': 0, 'Little': 4095}), b'\xfc\x3f')

        for start in (1, 2):
            with self.subTest(start=start), self.assertRaisesRegex(Error, 'overlapping'):
                Message(1, 'M', 2, [big, Signal('Little', start, 13)], strict=True)

    def test_strict_multiplexer(self):
        # Signals not overlapping.
        signals = [
            cantools.database.Signal('S0',
                               7,
                               2,
                               'big_endian',
                               is_multiplexer=True),
            cantools.database.Signal('S1',
                               5,
                               2,
                               'big_endian',
                               multiplexer_ids=[0],
                               multiplexer_signal='S0'),
            cantools.database.Signal('S2',
                               5,
                               1,
                               'big_endian',
                               multiplexer_ids=[1],
                               multiplexer_signal='S0'),
            cantools.database.Signal('S3',
                               3,
                               1,
                               'big_endian'),
            cantools.database.Signal('S4',
                               2,
                               2,
                               'big_endian',
                               is_multiplexer=True),
            cantools.database.Signal('S5',
                               0,
                               2,
                               'big_endian',
                               multiplexer_ids=[0],
                               multiplexer_signal='S4'),
            cantools.database.Signal('S6',
                               0,
                               2,
                               'big_endian',
                               is_multiplexer=True,
                               multiplexer_ids=[1],
                               multiplexer_signal='S4'),
            cantools.database.Signal('S7',
                               14,
                               1,
                               'big_endian',
                               multiplexer_ids=[0],
                               multiplexer_signal='S6')
        ]

        cantools.database.Message(1,
                            'M',
                            7,
                            signals,
                            strict=True)

        # Signals overlapping.
        datas = [
            (
                [
                    cantools.database.Signal('S0',
                                       7,
                                       2,
                                       'big_endian',
                                       is_multiplexer=True,
                                       multiplexer_ids=None,
                                       multiplexer_signal=None),
                    cantools.database.Signal('S1',
                                       5,
                                       2,
                                       'big_endian',
                                       is_multiplexer=False,
                                       multiplexer_ids=[0],
                                       multiplexer_signal='S0'),
                    cantools.database.Signal('S2',
                                       5,
                                       1,
                                       'big_endian',
                                       is_multiplexer=False,
                                       multiplexer_ids=[1],
                                       multiplexer_signal='S0'),
                    cantools.database.Signal('S3',
                                       4,
                                       1,
                                       'big_endian',
                                       is_multiplexer=False,
                                       multiplexer_ids=None,
                                       multiplexer_signal=None)
                ],
                'The signals S3 and S1 are overlapping in message M.'
            ),
            (
                [
                    cantools.database.Signal('S0',
                                       7,
                                       2,
                                       'big_endian',
                                       is_multiplexer=True),
                    cantools.database.Signal('S1',
                                       5,
                                       2,
                                       'big_endian',
                                       multiplexer_ids=[0],
                                       multiplexer_signal='S0'),
                    cantools.database.Signal('S2',
                                       5,
                                       1,
                                       'big_endian',
                                       multiplexer_ids=[1],
                                       multiplexer_signal='S0'),
                    cantools.database.Signal('S3',
                                       3,
                                       1,
                                       'big_endian'),
                    cantools.database.Signal('S4',
                                       2,
                                       2,
                                       'big_endian',
                                       is_multiplexer=True),
                    cantools.database.Signal('S5',
                                       0,
                                       2,
                                       'big_endian',
                                       multiplexer_ids=[0],
                                       multiplexer_signal='S4'),
                    cantools.database.Signal('S6',
                                       0,
                                       2,
                                       'big_endian',
                                       is_multiplexer=True,
                                       multiplexer_ids=[1],
                                       multiplexer_signal='S4'),
                    cantools.database.Signal('S7',
                                       7,
                                       1,
                                       'big_endian',
                                       multiplexer_ids=[0],
                                       multiplexer_signal='S6')
                ],
                'The signals S7 and S0 are overlapping in message M.'
            ),
            (
                [
                    cantools.database.Signal('S0',
                                       7,
                                       2,
                                       'big_endian',
                                       is_multiplexer=True),
                    cantools.database.Signal('S1',
                                       5,
                                       2,
                                       'big_endian',
                                       multiplexer_ids=[0],
                                       multiplexer_signal='S0'),
                    cantools.database.Signal('S2',
                                       5,
                                       1,
                                       'big_endian',
                                       multiplexer_ids=[1],
                                       multiplexer_signal='S0'),
                    cantools.database.Signal('S3',
                                       3,
                                       1,
                                       'big_endian'),
                    cantools.database.Signal('S4',
                                       2,
                                       2,
                                       'big_endian',
                                       is_multiplexer=True),
                    cantools.database.Signal('S5',
                                       0,
                                       2,
                                       'big_endian',
                                       multiplexer_ids=[0],
                                       multiplexer_signal='S4'),
                    cantools.database.Signal('S6',
                                       1,
                                       2,
                                       'big_endian',
                                       is_multiplexer=True,
                                       multiplexer_ids=[1],
                                       multiplexer_signal='S4'),
                    cantools.database.Signal('S7',
                                       14,
                                       1,
                                       'big_endian',
                                       multiplexer_ids=[0],
                                       multiplexer_signal='S6')
                ],
                'The signals S6 and S4 are overlapping in message M.'
            )
        ]

        for signals, expected_overlpping in datas:
            with self.assertRaises(cantools.database.Error) as cm:
                cantools.database.Message(1, 'M', 7, signals, strict=True)

            self.assertEqual(str(cm.exception), expected_overlpping)

    def test_strict_load(self):
        filenames = [
            'tests/files/kcd/bad_message_length.kcd',
            'tests/files/dbc/bad_message_length.dbc',
            'tests/files/sym/bad_message_length.sym'
        ]

        for filename in filenames:
            # Strict true.
            with self.assertRaises(cantools.database.Error) as cm:
                cantools.database.load_file(filename, strict=True)

            self.assertTrue(str(cm.exception).endswith(
                '"The signal Signal1 does not fit in message Message1."'))

            # Strict false.
            db = cantools.database.load_file(filename, strict=False)

            # Sanity checks.
            message_1 = db.get_message_by_frame_id(1)
            self.assertEqual(message_1.length, 1)
            self.assertEqual(message_1.signals[0].start, 8)
            self.assertEqual(message_1.signals[0].length, 1)

    def test_overlapping_little_endian_signals_decode_and_encode(self):
        # Issue #205: overlapping Intel signals (bit flags plus the
        # whole byte as a status code) used to raise "Short data".
        dbc = '''VERSION ""

NS_ :
    NS_DESC_
    CM_
    BA_DEF_
    BA_
    VAL_
    CAT_DEF_
    CAT_
    FILTER
    BA_DEF_DEF_
    EV_DATA_
    ENVVAR_DATA_
    SGTYPE_
    SGTYPE_VAL_
    BA_DEF_SGTYPE_
    BA_SGTYPE_
    SIG_TYPE_REF_
    VAL_TABLE_
    SIG_GROUP_
    SIG_VALTYPE_
    SIGTYPE_VALTYPE_
    BO_TX_BU_
    BA_DEF_REL_
    BA_REL_
    BA_DEF_DEF_REL_
    BU_SG_REL_
    BU_EV_REL_
    BU_BO_REL_
    SG_MUL_VAL_

BS_:

BU_:

BO_ 287 Message01: 1 Vector__XXX
 SG_ Flag1 : 0|1@1+ (1,0) [0|1] "" Vector__XXX
 SG_ Flag2 : 1|1@1+ (1,0) [0|1] "" Vector__XXX
 SG_ Flag3 : 2|1@1+ (1,0) [0|1] "" Vector__XXX
 SG_ Flag4 : 3|1@1+ (1,0) [0|1] "" Vector__XXX
 SG_ Flag5 : 4|1@1+ (1,0) [0|1] "" Vector__XXX
 SG_ Flag6 : 5|1@1+ (1,0) [0|1] "" Vector__XXX
 SG_ Flag7 : 6|1@1+ (1,0) [0|1] "" Vector__XXX
 SG_ Flag8 : 7|1@1+ (1,0) [0|1] "" Vector__XXX
 SG_ Status : 0|8@1+ (1,0) [0|255] "" Vector__XXX
'''
        db = cantools.database.load_string(dbc, strict=False)
        decoded = db.decode_message(287, b'\x00')
        self.assertEqual(decoded, {
            'Flag1': 0,
            'Flag2': 0,
            'Flag3': 0,
            'Flag4': 0,
            'Flag5': 0,
            'Flag6': 0,
            'Flag7': 0,
            'Flag8': 0,
            'Status': 0,
        })

        decoded = db.decode_message(287, b'\xaa')
        self.assertEqual(decoded, {
            'Flag1': 0,
            'Flag2': 1,
            'Flag3': 0,
            'Flag4': 1,
            'Flag5': 0,
            'Flag6': 1,
            'Flag7': 0,
            'Flag8': 1,
            'Status': 0b10101010,
        })

        encoded = db.encode_message(287, decoded, strict=False)
        self.assertEqual(encoded, b'\xaa')

        # Overlapping signals survive a dump/load round trip (#763).
        db_reloaded = cantools.database.load_string(db.as_dbc_string(),
                                                    strict=False)
        self.assertEqual(
            sorted((s.name, s.start, s.length)
                   for s in db_reloaded.get_message_by_name('Message01').signals),
            sorted((s.name, s.start, s.length)
                   for s in db.get_message_by_name('Message01').signals))
        self.assertEqual(db_reloaded.decode_message(287, b'\xaa'), decoded)

    def test_overlapping_big_endian_signals_decode_and_encode(self):
        status = cantools.database.can.Signal(
            'Status', 7, 8, 'big_endian')
        msb = cantools.database.can.Signal(
            'Msb', 7, 1, 'big_endian')
        message = cantools.database.can.Message(
            1, 'M', 1, [status, msb], strict=False)

        decoded = message.decode(b'\x80')
        self.assertEqual(decoded, {'Status': 0x80, 'Msb': 1})

        encoded = message.encode(decoded, strict=False)
        self.assertEqual(encoded, b'\x80')

    def test_overlapping_signals_padding(self):
        # 'Low' (bits 0-3) and 'Wide' (bits 2-5) end up in different
        # layers. Only bits 6-7 are unused, so only these may be
        # filled with the unused bit pattern.
        low = cantools.database.can.Signal('Low', 0, 4, 'little_endian')
        wide = cantools.database.can.Signal('Wide', 2, 4, 'little_endian')
        message = cantools.database.can.Message(
            1, 'M', 1, [low, wide], strict=False, unused_bit_pattern=0xff)

        encoded = message.encode({'Low': 0, 'Wide': 0},
                                 strict=False,
                                 padding=True)
        self.assertEqual(encoded, b'\xc0')
        self.assertEqual(message.decode(encoded), {'Low': 0, 'Wide': 0})

    def test_overlapping_signals_issue_205_sym(self):
        # Reduced/obfuscated SYM based on a real multiplexed boot-log
        # frame: a 32-bit status word shares its MSB with a 1-bit flag
        # (issue #205).
        filename = 'tests/files/sym/issue_205.sym'

        with self.assertRaises(cantools.database.Error) as cm:
            cantools.database.load_file(filename, strict=True)

        self.assertIn('overlapping', str(cm.exception))

        db = cantools.database.load_file(filename, strict=False)
        self.assertEqual(len(db.messages), 1)

        flags_frame = bytes([0x00, 0x00, 0x03, 0x00, 0x00, 0x00, 0x00, 0x80])
        decoded = db.decode_message('BootLog', flags_frame)
        self.assertEqual(decoded, {
            'Selector': 0x030000,
            'StatusWord': 0x80000000,
            'StatusMsb': 1,
        })
        encoded = db.encode_message('BootLog', decoded, strict=False)
        self.assertEqual(encoded, flags_frame)

        # Non-overlapping mux variant still decodes individual bits.
        reset_frame = bytes([0x00, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x00])
        decoded = db.decode_message('BootLog', reset_frame)
        self.assertEqual(decoded['Selector'], 0)
        self.assertEqual(decoded['StatusBitA'], 1)
        self.assertEqual(decoded['StatusBitB'], 0)

    def test_multiplexer_choices_with_the_same_name(self):
        db = cantools.database.load_string(
            'VERSION ""\n'
            'BU_: ECU\n'
            'BO_ 100 Status: 2 ECU\n'
            ' SG_ Page M : 0|8@1+ (1,0) [0|0] "" ECU\n'
            ' SG_ Speed m0 : 8|8@1+ (1,0) [0|0] "" ECU\n'
            ' SG_ Temp m1 : 8|8@1+ (1,0) [0|0] "" ECU\n'
            'VAL_ 100 Page 0 "Reserved" 1 "Reserved" ;\n',
            database_format='dbc')
        message = db.get_message_by_name('Status')

        for frame, signal_name in [(b'\x00\x2a', 'Speed'), (b'\x01\x2a', 'Temp')]:
            for scaling in (True, False):
                with self.subTest(frame=frame, scaling=scaling):
                    decoded = message.decode(frame, scaling=scaling)
                    self.assertEqual(decoded, {'Page': 'Reserved', signal_name: 42})
                    self.assertEqual(message.gather_signals(decoded), decoded)
                    self.assertEqual(message.encode(decoded, scaling=scaling), frame)

        page = message.get_signal_by_name('Page')
        for value in (0, 1):
            self.assertEqual(
                page.choice_to_number(NamedSignalValue(value, 'Reserved')), value)

    def test_invalid_named_signal_values(self):
        db = cantools.database.load_string(
            'VERSION ""\n'
            'BU_: ECU\n'
            'BO_ 100 Status: 3 ECU\n'
            ' SG_ Page M : 0|8@1+ (1,0) [0|0] "" ECU\n'
            ' SG_ Speed m0 : 8|8@1+ (1,0) [0|0] "" ECU\n'
            ' SG_ Temp m1 : 8|8@1+ (1,0) [0|0] "" ECU\n'
            ' SG_ Mode : 16|8@1+ (1,0) [0|0] "" ECU\n'
            'BO_ 101 NoTable: 2 ECU\n'
            ' SG_ Page M : 0|8@1+ (1,0) [0|0] "" ECU\n'
            ' SG_ Speed m0 : 8|8@1+ (1,0) [0|0] "" ECU\n'
            'VAL_ 100 Page 0 "Reserved" 1 "Reserved" ;\n'
            'VAL_ 100 Mode 0 "Off" 1 "On" ;\n',
            database_format='dbc')
        status = db.get_message_by_name('Status')
        no_table = db.get_message_by_name('NoTable')

        # Wrong name, unknown value and a signal without a value table.
        for message, page in [(status, NamedSignalValue(0, 'Wrong')),
                              (status, NamedSignalValue(99, 'Reserved')),
                              (no_table, NamedSignalValue(0, 'Reserved'))]:
            data = {'Page': page, 'Speed': 42}
            if message is status:
                data['Mode'] = 'On'

            with self.subTest(message=message.name, value=page.value, name=page.name):
                with self.assertRaises(KeyError):
                    message.get_signal_by_name('Page').choice_to_number(page)

                with self.assertRaises(EncodeError):
                    message.gather_signals(data)

                for scaling in (True, False):
                    with self.assertRaises(EncodeError):
                        message.assert_signals_encodable(data, scaling=scaling)

                    for strict in (True, False):
                        with self.assertRaises(EncodeError):
                            message.encode(data, scaling=scaling, strict=strict)

        # A signal which is not a multiplexer.
        for mode in (NamedSignalValue(0, 'On'), NamedSignalValue(99, 'On'), 'Wrong'):
            with self.subTest(value=getattr(mode, 'value', None), name=str(mode)):
                data = {'Page': 0, 'Speed': 42, 'Mode': mode}

                with self.assertRaises(EncodeError) as cm:
                    status.assert_signals_encodable(data, scaling=True)

                self.assertEqual(
                    str(cm.exception),
                    f'Invalid value specified for signal "Mode": "{mode}"')

    def test_overlapping_multiplexed_signals_decode_and_encode(self):
        # Codecs are compiled per multiplexer variant, so overlapping
        # signals in a muxed frame use extra bitstruct layers too.
        mux = cantools.database.can.Signal(
            'Mux', 0, 8, is_multiplexer=True)
        status = cantools.database.can.Signal(
            'Status', 8, 8,
            multiplexer_ids=[1],
            multiplexer_signal='Mux')
        flag = cantools.database.can.Signal(
            'Flag', 8, 1,
            multiplexer_ids=[1],
            multiplexer_signal='Mux')
        other = cantools.database.can.Signal(
            'Other', 8, 8,
            multiplexer_ids=[0],
            multiplexer_signal='Mux')
        message = cantools.database.can.Message(
            1, 'M', 2, [mux, status, flag, other], strict=False)

        decoded = message.decode(b'\x01\xab')
        self.assertEqual(decoded, {
            'Mux': 1,
            'Status': 0xab,
            'Flag': 1,
        })
        encoded = message.encode(decoded, strict=False)
        self.assertEqual(encoded, b'\x01\xab')

        decoded = message.decode(b'\x00\x55')
        self.assertEqual(decoded, {
            'Mux': 0,
            'Other': 0x55,
        })
        encoded = message.encode(decoded, strict=False)
        self.assertEqual(encoded, b'\x00\x55')

    def test_database_signals_check_failure(self):
        signal = cantools.database.can.Signal('S',
                                              7,
                                              33,
                                              'big_endian')

        message = cantools.database.can.Message(37,
                                                'M',
                                                4,
                                                [signal],
                                                strict=False)

        with self.assertRaises(Error) as cm:
            cantools.database.can.Database([message])

        self.assertEqual(str(cm.exception),
                         'The signal S does not fit in message M.')

    def test_add_two_dbc_files(self):
        """Test adding two DBC-files to the same database.

        """

        db = cantools.database.Database()

        db.add_dbc_file('tests/files/dbc/add_two_dbc_files_1.dbc')
        self.assertEqual(len(db.messages), 2)
        self.assertEqual(db.get_message_by_name('M1').frame_id, 1)
        self.assertEqual(db.get_message_by_frame_id(2).name, 'M2')

        db.add_dbc_file('tests/files/dbc/add_two_dbc_files_2.dbc')
        self.assertEqual(len(db.messages), 3)
        self.assertEqual(db.get_message_by_name('M1').frame_id, 2)
        self.assertEqual(db.get_message_by_frame_id(2).name, 'M1')

    def test_empty_ns_dbc(self):
        """Test loading a DBC-file with empty NS_.

        """

        db = cantools.database.Database()

        db.add_dbc_file('tests/files/dbc/empty_ns.dbc')
        self.assertEqual(len(db.nodes), 0)

    def test_as_kcd_string(self):
        """Test the KCD dump functionality.

        """

        filename = 'tests/files/kcd/dump.kcd'
        db = cantools.database.load_file(filename)

        with open(filename) as fin:
            self.assertEqual(db.as_kcd_string(), fin.read())

    def test_as_kcd_string_undeclared_nodes(self):
        """Senders and receivers that are not in the node list are
        declared as nodes in the KCD dump.

        """

        db = cantools.database.load_string(
            'VERSION ""\n'
            'BU_: Declared\n'
            'BO_ 1 M: 8 Undeclared\n'
            ' SG_ S : 0|8@1+ (1,0) [0|0] "" Declared,OtherRx\n',
            database_format='dbc')

        db = cantools.database.load_string(db.as_kcd_string(),
                                           database_format='kcd')
        self.assertEqual([node.name for node in db.nodes],
                         ['Declared', 'Undeclared', 'OtherRx'])
        message = db.get_message_by_name('M')
        self.assertEqual(message.senders, ['Undeclared'])
        self.assertEqual(message.get_signal_by_name('S').receivers,
                         ['Declared', 'OtherRx'])

        # SYM files have no node list.
        sym = cantools.database.load_file('tests/files/sym/big-endian.sym')
        kcd = cantools.database.load_string(sym.as_kcd_string(),
                                            database_format='kcd')
        self.assertEqual(kcd.get_message_by_name('Msg1').senders,
                         ['ECU', 'Peripherals'])

    def test_as_kcd_string_buses(self):
        """Every bus is written with its name, baudrate and messages.

        """

        db = cantools.database.load_file('tests/files/kcd/the_homer.kcd')
        kcd_string = db.as_kcd_string()
        kcd_db = cantools.database.load_string(kcd_string, 'kcd')

        self.assertEqual([(bus.name, bus.baudrate) for bus in kcd_db.buses],
                         [('Motor', 500000),
                          ('Instrumentation', 125000),
                          ('Comfort', 125000)])
        self.assertEqual([(m.name, m.bus_name) for m in kcd_db.messages],
                         [(m.name, m.bus_name) for m in db.messages])
        self.assertIn('<Bus name="Motor">', kcd_string)

    def test_as_kcd_string_messages_without_bus(self):
        """Messages that do not belong to a bus are written to a bus
        with a default name.

        """

        db = cantools.database.load_file('tests/files/kcd/tester.kcd')
        bus_message_names = [message.name for message in db.messages]
        db.add_dbc_string('BO_ 1 NoBus: 8 Vector__XXX\n')
        kcd_db = cantools.database.load_string(db.as_kcd_string(), 'kcd')

        self.assertEqual([bus.name for bus in kcd_db.buses], ['Bus1', 'Bus'])
        self.assertEqual({m.name: m.bus_name for m in kcd_db.messages},
                         {**dict.fromkeys(bus_message_names, 'Bus1'),
                          'NoBus': 'Bus'})

    def test_as_kcd_string_fd(self):
        """CAN FD messages are written with fd="true" and stay CAN FD
        in a KCD round trip.

        """

        db = cantools.database.load_file('tests/files/dbc/fd_test.dbc')
        kcd_string = db.as_kcd_string()
        kcd_db = cantools.database.load_string(kcd_string,
                                               database_format='kcd')

        for message in db.messages:
            self.assertEqual(kcd_db.get_message_by_name(message.name).is_fd,
                             message.is_fd,
                             message.name)

        self.assertNotIn('fd="false"', kcd_string)

    def test_as_kcd_string_nested_multiplexer(self):
        for filename, message_name, signal_name in [
                ('issue_184_extended_mux_cascaded.dbc',
                 'ext_MUX_cascaded', 'muxed_A_2_MUX_B'),
                ('multiplex_2.dbc', 'Extended', 'S1'),
        ]:
            with self.subTest(filename=filename):
                db = cantools.database.load_file(f'tests/files/dbc/{filename}')

                with self.assertRaises(ValueError) as context:
                    db.as_kcd_string()

                self.assertEqual(
                    str(context.exception),
                    f"Signal '{signal_name}' in message '{message_name}' is a "
                    "multiplexed multiplexer, which cannot be written to KCD.")

    def test_as_kcd_string_independent_multiplexers(self):
        # Several multiplexers side by side are still written.
        db = cantools.database.load_file(
            'tests/files/dbc/issue_184_extended_mux_independent_multiplexors.dbc')

        reloaded = cantools.database.load_string(db.as_kcd_string(), 'kcd')
        self.assertEqual(reloaded.messages[0].signal_tree,
                         db.messages[0].signal_tree)

    def test_as_kcd_string_signal_in_several_mux_groups(self):
        """A signal multiplexed under several ids is written to the
        MuxGroup of each id and keeps all of them in a KCD round trip.

        """

        db = cantools.database.load_file('tests/files/dbc/bus_comment.dbc')
        db = cantools.database.load_string(db.as_kcd_string(),
                                           database_format='kcd')
        message = db.get_message_by_name('Message1')
        self.assertEqual([signal.name for signal in message.signals].count('BIT_J'),
                         1)
        self.assertEqual(message.get_signal_by_name('BIT_J').multiplexer_ids,
                         [8, 16, 24])
        self.assertEqual(message.decode(b'\x40\x00\x8c' + 5 * b'\x00'),
                         {
                             'Multiplexor': 16,
                             'BIT_J': 1,
                             'BIT_C': 1,
                             'BIT_G': 1,
                             'BIT_L': 0
                         })

    def test_issue_62(self):
        """Test issue 62.

        """

        db = cantools.database.load_file('tests/files/dbc/issue_62.dbc')
        self.assertEqual(len(db.messages), 0)

    def test_issue_63(self):
        """Test issue 63.

        """

        filename = 'tests/files/dbc/issue_63.dbc'

        with self.assertRaises(Error) as cm:
            cantools.database.load_file(filename)

        self.assertEqual(
            str(cm.exception),
            'DBC: "The signals HtrRes and MaxRes are overlapping in message '
            'AFT1PSI2."')

    def test_j1939_dbc(self):
        db = cantools.database.load_file('tests/files/dbc/j1939.dbc')

        self.assertEqual(db.messages[0].name, 'Message1')
        self.assertEqual(db.messages[0].frame_id, 0x15340201)
        self.assertEqual(db.messages[0].protocol, 'j1939')

        signal = db.messages[0].signals[0]
        self.assertEqual(signal.spn, 500)

        signal = db.messages[1].signals[0]
        self.assertEqual(signal.spn, 0)

    def test_j1939_frame_id_pack_unpack(self):
        Data = namedtuple('Data',
                          [
                              'priority',
                              'reserved',
                              'data_page',
                              'pdu_format',
                              'pdu_specific',
                              'source_address',
                              'packed'
                          ])

        datas = [
            Data(priority=0x7,
                 reserved=0x1,
                 data_page=0x1,
                 pdu_format=0xff,
                 pdu_specific=0xff,
                 source_address=0xff,
                 packed=0x1fffffff),
            Data(priority=0x5,
                 reserved=0x0,
                 data_page=0x0,
                 pdu_format=0x12,
                 pdu_specific=0x34,
                 source_address=0x56,
                 packed=0x14123456)
        ]

        for data in datas:
            packed = cantools.j1939.frame_id_pack(*data[:-1])
            self.assertEqual(packed, data.packed)
            unpacked = cantools.j1939.frame_id_unpack(packed)
            self.assertEqual(unpacked, data[:-1])

    def test_j1939_frame_id_pack_bad_data(self):
        Data = namedtuple('Data',
                          [
                              'priority',
                              'reserved',
                              'data_page',
                              'pdu_format',
                              'pdu_specific',
                              'source_address',
                              'message'
                          ])

        datas = [
            Data(priority=8,
                 reserved=0,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=0,
                 source_address=0,
                 message='Expected priority 0..7, but got 8.'),
            Data(priority=0,
                 reserved=2,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=0,
                 source_address=0,
                 message='Expected reserved 0..1, but got 2.'),
            Data(priority=0,
                 reserved=0,
                 data_page=2,
                 pdu_format=0,
                 pdu_specific=0,
                 source_address=0,
                 message='Expected data page 0..1, but got 2.'),
            Data(priority=0,
                 reserved=0,
                 data_page=0,
                 pdu_format=0x100,
                 pdu_specific=0,
                 source_address=0,
                 message='Expected PDU format 0..255, but got 256.'),
            Data(priority=0,
                 reserved=0,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=0x100,
                 source_address=0,
                 message='Expected PDU specific 0..255, but got 256.'),
            Data(priority=0,
                 reserved=0,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=0,
                 source_address=256,
                 message='Expected source address 0..255, but got 256.'),
            Data(priority=-1,
                 reserved=0,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=0,
                 source_address=0,
                 message='Expected priority 0..7, but got -1.'),
            Data(priority=0,
                 reserved=-1,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=0,
                 source_address=0,
                 message='Expected reserved 0..1, but got -1.'),
            Data(priority=0,
                 reserved=0,
                 data_page=-1,
                 pdu_format=0,
                 pdu_specific=0,
                 source_address=0,
                 message='Expected data page 0..1, but got -1.'),
            Data(priority=0,
                 reserved=0,
                 data_page=0,
                 pdu_format=-1,
                 pdu_specific=0,
                 source_address=0,
                 message='Expected PDU format 0..255, but got -1.'),
            Data(priority=0,
                 reserved=0,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=-1,
                 source_address=0,
                 message='Expected PDU specific 0..255, but got -1.'),
            Data(priority=0,
                 reserved=0,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=0,
                 source_address=-1,
                 message='Expected source address 0..255, but got -1.')
        ]

        for data in datas:
            with self.assertRaises(cantools.Error) as cm:
                cantools.j1939.frame_id_pack(*data[:-1])

            self.assertEqual(str(cm.exception), data.message)

    def test_j1939_frame_id_unpack_bad_data(self):
        Data = namedtuple('Data', ['data', 'message'])

        datas = [
            Data(data=0x100000000,
                 message=('Expected a frame id 0..0x1fffffff, but got '
                          '0x100000000.'))
        ]

        for data in datas:
            with self.assertRaises(cantools.Error) as cm:
                cantools.j1939.frame_id_unpack(data.data)

            self.assertEqual(str(cm.exception), data.message)

    def test_j1939_pgn_pack_unpack(self):
        Data = namedtuple('Data',
                          [
                              'reserved',
                              'data_page',
                              'pdu_format',
                              'pdu_specific',
                              'packed'
                          ])

        datas = [
            Data(reserved=1,
                 data_page=1,
                 pdu_format=0xff,
                 pdu_specific=0xff,
                 packed=0x3ffff),
            Data(reserved=0,
                 data_page=1,
                 pdu_format=0xef,
                 pdu_specific=0,
                 packed=0x1ef00),
            Data(reserved=0,
                 data_page=0,
                 pdu_format=0xf0,
                 pdu_specific=0x34,
                 packed=0xf034)
        ]

        for data in datas:
            packed = cantools.j1939.pgn_pack(*data[:4])
            self.assertEqual(packed, data.packed)
            unpacked = cantools.j1939.pgn_unpack(packed)
            self.assertEqual(unpacked, data[:4])

    def test_j1939_pgn_pack_bad_data(self):
        Data = namedtuple('Data',
                          [
                              'reserved',
                              'data_page',
                              'pdu_format',
                              'pdu_specific',
                              'message'
                          ])

        datas = [
            Data(reserved=2,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=0,
                 message='Expected reserved 0..1, but got 2.'),
            Data(reserved=0,
                 data_page=2,
                 pdu_format=0,
                 pdu_specific=0,
                 message='Expected data page 0..1, but got 2.'),
            Data(reserved=0,
                 data_page=0,
                 pdu_format=0x100,
                 pdu_specific=0,
                 message='Expected PDU format 0..255, but got 256.'),
            Data(reserved=0,
                 data_page=0,
                 pdu_format=0xf0,
                 pdu_specific=0x100,
                 message='Expected PDU specific 0..255, but got 256.'),
            Data(reserved=0,
                 data_page=0,
                 pdu_format=0xef,
                 pdu_specific=1,
                 message=('Expected PDU specific 0 when PDU format is 0..239, '
                          'but got 1.')),
            Data(reserved=-1,
                 data_page=0,
                 pdu_format=0,
                 pdu_specific=0,
                 message='Expected reserved 0..1, but got -1.'),
            Data(reserved=0,
                 data_page=-1,
                 pdu_format=0,
                 pdu_specific=0,
                 message='Expected data page 0..1, but got -1.'),
            Data(reserved=0,
                 data_page=0,
                 pdu_format=-1,
                 pdu_specific=1,
                 message='Expected PDU format 0..255, but got -1.'),
            Data(reserved=0,
                 data_page=0,
                 pdu_format=0xf0,
                 pdu_specific=-1,
                 message='Expected PDU specific 0..255, but got -1.')
        ]

        for data in datas:
            with self.assertRaises(cantools.Error) as cm:
                cantools.j1939.pgn_pack(*data[:4])

            self.assertEqual(str(cm.exception), data.message)

    def test_j1939_pgn_unpack_bad_data(self):
        Data = namedtuple('Data', ['data', 'message'])

        datas = [
            Data(data=0x40000,
                 message=('Expected a parameter group number 0..0x3ffff, '
                          'but got 0x40000.'))
        ]

        for data in datas:
            with self.assertRaises(cantools.Error) as cm:
                cantools.j1939.pgn_unpack(data.data)

            self.assertEqual(str(cm.exception), data.message)

    def test_float_dbc(self):
        filename = 'tests/files/dbc/floating_point.dbc'
        db = cantools.database.load_file(filename)

        # Double.
        message = db.get_message_by_frame_id(1024)
        signal = message.get_signal_by_name('Signal1')
        self.assertEqual(signal.is_float, True)
        self.assertEqual(signal.length, 64)

        decoded_message = {'Signal1': -129.448}
        encoded_message = b'\x75\x93\x18\x04\x56\x2e\x60\xc0'

        encoded = message.encode(decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = message.decode(encoded)
        self.assertEqual(decoded, decoded_message)

        # Float.
        message = db.get_message_by_frame_id(1025)
        signal = message.get_signal_by_name('Signal1')
        self.assertEqual(signal.is_float, True)
        self.assertEqual(signal.length, 32)

        decoded_message = {
            'Signal1': 129.5,
            'Signal2': 1234500.5
        }
        encoded_message = b'\x00\x80\x01\x43\x24\xb2\x96\x49'

        encoded = message.encode(decoded_message)
        self.assertEqual(encoded, encoded_message)
        decoded = message.decode(encoded)
        self.assertEqual(decoded, decoded_message)

        self.assert_dbc_dump(db, filename)

    def test_float16_dbc(self):
        filename = 'tests/files/dbc/floating_point_16.dbc'
        db = cantools.database.load_file(filename)

        message = db.get_message_by_frame_id(1024)
        self.assertEqual([(signal.is_float, signal.length) for signal in message.signals],
                         3 * [(True, 16)])

        decoded_message = {'Signal1': 1.5, 'Signal2': -2.0, 'Signal3': 0.25}
        encoded_message = b'\x00\x3e\x00\x80\x01\x38\x00\x00'
        self.assertEqual(message.encode(decoded_message), encoded_message)
        self.assertEqual(message.decode(encoded_message), decoded_message)

        # DBC has no type for 16 bits floats, they are floats (type 1)
        # of that length.
        dumped = db.as_dbc_string()
        for name in decoded_message:
            self.assertIn(f'SIG_VALTYPE_ 1024 {name} : 1;', dumped)
        self.assert_dbc_dump(db, filename)

        # Also if they come from another format.
        kcd_db = cantools.database.load_string(db.as_kcd_string(), 'kcd')
        reloaded = cantools.database.load_string(kcd_db.as_dbc_string(), 'dbc')
        self.assertEqual(reloaded.decode_message(1024, encoded_message),
                         decoded_message)

    def test_signed_dbc(self):
        db = cantools.database.load_file('tests/files/dbc/signed.dbc')

        datas = [
            (
                'Message64',
                {'s64': -5},
                b'\xfb\xff\xff\xff\xff\xff\xff\xff'
            ),
            (
                'Message33',
                {'s33': -5},
                b'\xfb\xff\xff\xff\x01\x00\x00\x00'
            ),
            (
                'Message32',
                {'s32': -5},
                b'\xfb\xff\xff\xff\x00\x00\x00\x00'
            ),
            (
                'Message64big',
                {'s64big': -5},
                b'\xff\xff\xff\xff\xff\xff\xff\xfb'
            ),
            (
                'Message33big',
                {'s33big': -5},
                b'\xff\xff\xff\xfd\x80\x00\x00\x00'
            ),
            (
                'Message32big',
                {'s32big': -5},
                b'\xff\xff\xff\xfb\x00\x00\x00\x00'
            ),
            (
                'Message378910',
                {
                    's7': -40,
                    's8big': 0x5a,
                    's9': 0xa5,
                    's8': -43,
                    's3big': -4,
                    's3': 1,
                    's10big': -253,
                    's7big': -9
                },
                b'\xb0\xb4\x4a\x55\x87\x01\x81\xf7'
            )
        ]

        for name, decoded_message, encoded_message in datas:
            encoded = db.encode_message(name, decoded_message)
            self.assertEqual(encoded, encoded_message)
            decoded = db.decode_message(name, encoded)
            self.assertEqual(decoded, decoded_message)

    def test_long_names_dbc(self):
        db = cantools.database.load_file('tests/files/dbc/long_names.dbc')

        # Nodes.
        self.assertEqual(db.nodes[0].name, 'NN123456789012345678901234567890123')
        self.assertEqual(db.nodes[1].name, 'N123456789012345678901234567890123')
        self.assertEqual(db.nodes[2].name, 'N1234567890123456789012345678901')
        self.assertEqual(db.nodes[3].name, 'N12345678901234567890123456789012')

        # Messages.
        self.assertEqual(db.messages[0].name, 'SS12345678901234567890123458789012345')
        self.assertEqual(db.messages[1].name, 'SS1234567890123456789012345778901')
        self.assertEqual(db.messages[2].name, 'SS1234567890123456789012345878901234')
        self.assertEqual(db.messages[3].name, 'SS123456789012345678901234577890')
        self.assertEqual(db.messages[4].name, 'SS12345678901234567890123456789012')
        self.assertEqual(db.messages[5].name, 'S12345678901234567890123456789012')
        self.assertEqual(db.messages[6].name, 'M123456789012345678901234567890123')
        self.assertEqual(db.messages[7].name, 'M1234567890123456789012345678901')
        self.assertEqual(db.messages[8].name, 'M12345678901234567890123456789012')
        self.assertEqual(db.messages[9].name, 'MM12345678901234567890123456789012')

        self.assertEqual(db.messages[7].senders, ['N1234567890123456789012345678901'])
        self.assertEqual(db.messages[8].senders, ['N12345678901234567890123456789012'])

        # Signals.
        self.assertEqual(db.messages[5].signals[0].name,
                         'SS12345678901234567890123456789012')
        self.assertEqual(db.messages[6].signals[0].name,
                         'SSS12345678901234567890123456789012')
        self.assertEqual(db.messages[7].signals[0].name,
                         'S1234567890123456789012345678901')
        self.assertEqual(db.messages[7].signals[1].name,
                         'S123456789012345678901234567890123')
        self.assertEqual(db.messages[7].signals[2].name,
                         'SS12345678901234567890123456789012')
        self.assertEqual(db.messages[7].signals[3].name,
                         'SS1234567890123456789012345678901233')
        self.assertEqual(db.messages[7].signals[4].name,
                         'SS12345678901234567890123456789012332')
        self.assertEqual(db.messages[8].signals[0].name,
                         'S123456789012345678901234567890123')
        self.assertEqual(db.messages[8].signals[1].name,
                         'S12345678901234567890123456789012')
        self.assertEqual(db.messages[8].signals[2].name,
                         'SS12345678901234567890123456789012')
        self.assertEqual(db.messages[8].signals[3].name,
                         'SS12345678901234567890123456789012dw')
        self.assertEqual(db.messages[9].signals[0].name,
                         'SS1234567890123456789012345678901233')
        self.assertEqual(db.messages[9].signals[1].name,
                         'SSS12345678901234567890123456789012')

        self.assertEqual(db.messages[7].signals[2].receivers,
                         ['N123456789012345678901234567890123'])

        # environment variables
        envvar_names = db.dbc.environment_variables
        self.assertTrue('E1234567890123456789012345678901' in envvar_names)
        self.assertFalse('E12345678901234567890123456_0000' in envvar_names)
        self.assertTrue('E12345678901234567890123456789012' in envvar_names)

        # signal groups
        signal_group = db.messages[9].signal_groups[0]
        self.assertEqual(signal_group.name, 'SS1234_sg')
        self.assertEqual(signal_group.signal_names[0], 'SS1234567890123456789012345678901233')
        self.assertEqual(signal_group.signal_names[1], 'SSS12345678901234567890123456789012')

    def test_long_names_converter(self):
        lnc = LongNamesConverter([
            "SSSSSSSSSSSSSSSSSSSSSSSSSSSXLLLLA",
            "SSSSSSSSSSSSSSSSSSSSSSSSSSSXLLLLB",
            "SSSSSSSSSSSSSSSSSSSSSSSSSSSYLLLLA",
            "SSSSSSSSSSSSSSSSSSSSSSSSSSSYLLLLB",
        ])
        self.assertEqual(lnc.long_to_short["SSSSSSSSSSSSSSSSSSSSSSSSSSSXLLLLA"], "SSSSSSSSSSSSSSSSSSSSSSSSSSSXLLLL")
        self.assertEqual(lnc.long_to_short["SSSSSSSSSSSSSSSSSSSSSSSSSSSXLLLLB"], "SSSSSSSSSSSSSSSSSSSSSSSSSSS_0000")
        self.assertEqual(lnc.long_to_short["SSSSSSSSSSSSSSSSSSSSSSSSSSSYLLLLA"], "SSSSSSSSSSSSSSSSSSSSSSSSSSSYLLLL")
        self.assertEqual(lnc.long_to_short["SSSSSSSSSSSSSSSSSSSSSSSSSSSYLLLLB"], "SSSSSSSSSSSSSSSSSSSSSSSSSSS_0001")

    def test_illegal_namespace(self):
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file('tests/files/arxml/system-illegal-namespace-4.2.arxml')

        self.assertEqual(
            str(cm.exception),
            'ARXML: "Unrecognized XML namespace \'http://autosar.org/schema/argh4.0\'"')

        root = ElementTree.parse('tests/files/arxml/system-illegal-namespace-4.2.arxml').getroot()
        with self.assertRaises(ParseError) as cm:
            cantools.database.can.formats.arxml.SystemLoader(root, strict=False)

        self.assertEqual(
            str(cm.exception),
            'Unrecognized AUTOSAR XML namespace \'http://autosar.org/schema/argh4.0\'')

    def test_illegal_root(self):
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file('tests/files/arxml/system-illegal-root-4.2.arxml')

        self.assertEqual(
            str(cm.exception),
            'ARXML: "No XML namespace specified or illegal root tag name \'{http://autosar.org/schema/r4.0}AUTOSARGH\'"')

        root = ElementTree.parse('tests/files/arxml/system-illegal-root-4.2.arxml').getroot()
        with self.assertRaises(ParseError) as cm:
            cantools.database.can.formats.arxml.SystemLoader(root, strict=False)

        self.assertEqual(
            str(cm.exception),
            'No XML namespace specified or illegal root tag name \'{http://autosar.org/schema/r4.0}AUTOSARGH\'')

    def test_illegal_version(self):
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file('tests/files/arxml/system-illegal-version-4.2.2.1.0.arxml')

        self.assertEqual(
            str(cm.exception),
            'ARXML: "Could not parse AUTOSAR version \'4.2.2.1.0\'"')

    def test_arxml_global_comment(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')
        self.assertEqual(db.comment, 'Global system comment.')
        self.assertEqual(db.comments, {'FOR-ALL': 'Global system comment.',
                                       'DE': 'Globaler Systemkommentar.'})

        db = cantools.database.load_file('tests/files/arxml/system-3.2.3.arxml')
        self.assertIsNone(db.comment)

    def test_unsupported_autosar_version_arxml(self):
        with self.assertRaises(NotImplementedError) as cm:
            arxml.load_string('<AUTOSAR xmlns="http://autosar.org/2.1.DAI.0"/>')

        self.assertEqual(str(cm.exception),
                         'This class only supports AUTOSAR versions 3 and 4')

    def test_arxml_version(self):
        root = ElementTree.parse('tests/files/arxml/system-4.2.arxml').getroot()
        loader = cantools.database.can.formats.arxml.SystemLoader(root, strict=False)

        self.assertEqual(loader.autosar_version_newer(3), True)
        self.assertEqual(loader.autosar_version_newer(4), True)
        self.assertEqual(loader.autosar_version_newer(5), False)

        # for AUTOSAR 4, we always pretend to be version 4.0
        self.assertEqual(loader.autosar_version_newer(4, 0), True)
        self.assertEqual(loader.autosar_version_newer(4, 1), False)
        self.assertEqual(loader.autosar_version_newer(4, 2), False)
        self.assertEqual(loader.autosar_version_newer(4, 3), False)

    def test_DAI_namespace(self):
        cantools.database.load_file('tests/files/arxml/system-DAI-3.1.2.arxml')

    def test_system_3_arxml(self):
        db = cantools.database.load_file('tests/files/arxml/system-3.2.3.arxml')

        self.assertEqual(len(db.buses), 1)
        bus = db.buses[0]
        self.assertEqual(bus.name, 'Network')
        self.assertEqual(bus.comment, None)
        self.assertEqual(bus.comments, None)
        self.assertEqual(bus.baudrate, 250000)
        self.assertEqual(bus.fd_baudrate, None)

        self.assertEqual(len(db.nodes), 2)
        self.assertEqual(len(db.messages), 2)
        self.assertTrue(db.autosar is not None)
        self.assertTrue(db.dbc is None)
        self.assertEqual(db.autosar.arxml_version, "3.2.3")

        node1 = db.nodes[0]
        self.assertEqual(node1.name, 'Driver')
        self.assertEqual(node1.comments, {'DE': 'Der rätselhafte Fahrer', 'EN': 'The enigmatic driver'})

        node2 = db.nodes[1]
        self.assertEqual(node2.name, 'Passenger')
        self.assertEqual(node2.comments, {'FOR-ALL': 'A boring passenger', 'DE': 'Ein langweiliger Passagier'})

        mux_message = db.messages[0]
        self.assertEqual(mux_message.frame_id, 4)
        self.assertEqual(mux_message.is_extended_frame, False)
        self.assertEqual(mux_message.is_fd, False)
        self.assertEqual(mux_message.name, 'Multiplexed')
        self.assertEqual(mux_message.length, 2)
        self.assertEqual(mux_message.senders, [])
        self.assertEqual(mux_message.send_type, None)
        self.assertEqual(mux_message.cycle_time, None)
        self.assertEqual(len(mux_message.signals), 6)
        self.assertEqual(mux_message.comments, None)
        self.assertEqual(mux_message.bus_name, 'Network')
        self.assertTrue(mux_message.dbc is None)
        self.assertTrue(mux_message.autosar is not None)
        self.assertEqual(mux_message.autosar.pdu_paths, [
            '/Network/CanCluster/CAN/PDUs/Multiplexed',
            '/Network/CanCluster/CAN/PDUs/Multiplexed_0',
            '/Network/CanCluster/CAN/PDUs/Multiplexed_1',
            '/Network/CanCluster/CAN/PDUs/Multiplexed_Static',
        ])

        mux_signal_selector = mux_message.signals[0]
        self.assertEqual(mux_signal_selector.name, 'Multiplexed_selector1')
        self.assertEqual(mux_signal_selector.start, 7)
        self.assertEqual(mux_signal_selector.length, 2)
        self.assertEqual(mux_signal_selector.receivers, [])
        self.assertEqual(mux_signal_selector.byte_order, 'big_endian')
        self.assertEqual(mux_signal_selector.initial, 0)
        self.assertEqual(mux_signal_selector.is_signed, False)
        self.assertEqual(mux_signal_selector.is_float, False)
        self.assertEqual(mux_signal_selector.scale, 1.0)
        self.assertEqual(mux_signal_selector.offset, 0.0)
        self.assertEqual(mux_signal_selector.minimum, None)
        self.assertEqual(mux_signal_selector.maximum, None)
        self.assertEqual(mux_signal_selector.unit, None)
        self.assertEqual(mux_signal_selector.choices, None)
        self.assertEqual(mux_signal_selector.comments, None)
        self.assertEqual(mux_signal_selector.is_multiplexer, True)
        self.assertEqual(mux_signal_selector.multiplexer_signal , None)
        self.assertEqual(mux_signal_selector.multiplexer_ids, None)

        mux_signal_static = mux_message.signals[1]
        self.assertEqual(mux_signal_static.name, 'Static')
        self.assertEqual(mux_signal_static.start, 0)
        self.assertEqual(mux_signal_static.length, 3)
        self.assertEqual(mux_signal_static.receivers, [])
        self.assertEqual(mux_signal_static.byte_order, 'little_endian')
        self.assertEqual(mux_signal_static.initial, False)
        self.assertEqual(mux_signal_static.is_signed, False)
        self.assertEqual(mux_signal_static.is_float, False)
        self.assertEqual(mux_signal_static.scale, 1.0)
        self.assertEqual(mux_signal_static.offset, 0.0)
        self.assertEqual(mux_signal_static.minimum, None)
        self.assertEqual(mux_signal_static.maximum, None)
        self.assertEqual(mux_signal_static.unit, None)
        self.assertEqual(mux_signal_static.choices, None)
        self.assertEqual(mux_signal_static.comments, None)
        self.assertEqual(mux_signal_static.is_multiplexer, False)
        self.assertEqual(mux_signal_static.multiplexer_signal , None)
        self.assertEqual(mux_signal_static.multiplexer_ids, None)

        mux_signal_hello = mux_message.signals[2]
        self.assertEqual(mux_signal_hello.name, 'Hello')
        self.assertEqual(mux_signal_hello.start, 3)
        self.assertEqual(mux_signal_hello.length, 3)
        self.assertEqual(mux_signal_hello.receivers, [])
        self.assertEqual(mux_signal_hello.byte_order, 'little_endian')
        self.assertEqual(mux_signal_hello.initial, 7)
        self.assertEqual(mux_signal_hello.is_signed, False)
        self.assertEqual(mux_signal_hello.is_float, False)
        self.assertEqual(mux_signal_hello.scale, 1.0)
        self.assertEqual(mux_signal_hello.offset, 0.0)
        self.assertEqual(mux_signal_hello.minimum, None)
        self.assertEqual(mux_signal_hello.maximum, None)
        self.assertEqual(mux_signal_hello.unit, None)
        self.assertEqual(mux_signal_hello.choices, None)
        self.assertEqual(mux_signal_hello.comments, None)
        self.assertEqual(mux_signal_hello.is_multiplexer, False)
        self.assertEqual(mux_signal_hello.multiplexer_signal, 'Multiplexed_selector1')
        self.assertEqual(mux_signal_hello.multiplexer_ids, [0])

        mux_signal_world2 = mux_message.signals[3]
        self.assertEqual(mux_signal_world2.name, 'World2')
        self.assertEqual(mux_signal_world2.start, 3)
        self.assertEqual(mux_signal_world2.length, 1)
        self.assertEqual(mux_signal_world2.receivers, [])
        self.assertEqual(mux_signal_world2.byte_order, 'little_endian')
        self.assertEqual(mux_signal_world2.raw_initial, None)
        self.assertEqual(mux_signal_world2.initial, None)
        self.assertEqual(mux_signal_world2.is_signed, False)
        self.assertEqual(mux_signal_world2.is_float, False)
        self.assertEqual(mux_signal_world2.scale, 1.0)
        self.assertEqual(mux_signal_world2.offset, 0.0)
        self.assertEqual(mux_signal_world2.minimum, None)
        self.assertEqual(mux_signal_world2.maximum, None)
        self.assertEqual(mux_signal_world2.unit, None)
        self.assertEqual(mux_signal_world2.choices, None)
        self.assertEqual(mux_signal_world2.comments, None)
        self.assertEqual(mux_signal_world2.is_multiplexer, False)
        self.assertEqual(mux_signal_world2.multiplexer_signal, 'Multiplexed_selector1')
        self.assertEqual(mux_signal_world2.multiplexer_ids, [1])

        mux_signal_world1 = mux_message.signals[4]
        self.assertEqual(mux_signal_world1.name, 'World1')
        self.assertEqual(mux_signal_world1.start, 4)
        self.assertEqual(mux_signal_world1.length, 2)
        self.assertEqual(mux_signal_world1.receivers, [])
        self.assertEqual(mux_signal_world1.byte_order, 'little_endian')
        self.assertEqual(mux_signal_world1.raw_initial, None)
        self.assertEqual(mux_signal_world1.initial, None)
        self.assertEqual(mux_signal_world1.is_signed, False)
        self.assertEqual(mux_signal_world1.is_float, False)
        self.assertEqual(mux_signal_world1.scale, 1.0)
        self.assertEqual(mux_signal_world1.offset, 0.0)
        self.assertEqual(mux_signal_world1.minimum, None)
        self.assertEqual(mux_signal_world1.maximum, None)
        self.assertEqual(mux_signal_world1.unit, None)
        self.assertEqual(mux_signal_world1.choices, None)
        self.assertEqual(mux_signal_world1.comments, None)
        self.assertEqual(mux_signal_world1.is_multiplexer, False)
        self.assertEqual(mux_signal_world1.multiplexer_signal, 'Multiplexed_selector1')
        self.assertEqual(mux_signal_world1.multiplexer_ids, [1])

        message_1 = db.messages[1]
        self.assertEqual(message_1.frame_id, 123)
        self.assertEqual(message_1.is_extended_frame, False)
        self.assertEqual(message_1.is_fd, False)
        self.assertEqual(message_1.name, 'Status')
        self.assertEqual(message_1.length, 3)
        self.assertEqual(message_1.senders, [])
        self.assertEqual(message_1.send_type, None)
        self.assertEqual(message_1.cycle_time, 500)
        self.assertEqual(len(message_1.signals), 6)
        self.assertEqual(message_1.comments[None], 'The lonely frame description')
        self.assertEqual(message_1.bus_name, 'Network')
        self.assertTrue(message_1.dbc is None)
        self.assertTrue(message_1.autosar is not None)
        self.assertEqual(message_1.autosar.pdu_paths, [ '/Network/CanCluster/CAN/PDUs/Status' ])

        signal_1 = message_1.signals[0]
        self.assertEqual(signal_1.name, 'Checksum')
        self.assertEqual(signal_1.start, 0)
        self.assertEqual(signal_1.length, 8)
        self.assertEqual(signal_1.receivers, [])
        self.assertEqual(signal_1.byte_order, 'little_endian')
        self.assertEqual(signal_1.raw_initial, None)
        self.assertEqual(signal_1.initial, None)
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1.0)
        self.assertEqual(signal_1.offset, 0.0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comments, {'EN': 'AUTOSAR end-to-end protection CRC according to profile 2'})
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        signal_2 = message_1.signals[1]
        self.assertEqual(signal_2.name, 'SequenceCounter')
        self.assertEqual(signal_2.start, 12)
        self.assertEqual(signal_2.length, 4)
        self.assertEqual(signal_2.receivers, [])
        self.assertEqual(signal_2.byte_order, 'little_endian')
        self.assertEqual(signal_2.raw_initial, None)
        self.assertEqual(signal_2.initial, None)
        self.assertEqual(signal_2.is_signed, False)
        self.assertEqual(signal_2.is_float, False)
        self.assertEqual(signal_2.scale, 1.0)
        self.assertEqual(signal_2.offset, 0.0)
        self.assertEqual(signal_2.minimum, None)
        self.assertEqual(signal_2.maximum, None)
        self.assertEqual(signal_2.unit, None)
        self.assertEqual(signal_2.choices, None)
        self.assertEqual(signal_2.comments, {'EN': 'AUTOSAR end-to-end protection sequence counter according to profile 2'})
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

        signal_3 = message_1.signals[2]
        self.assertEqual(signal_3.name, 'Alive')
        self.assertEqual(signal_3.start, 16)
        self.assertEqual(signal_3.length, 1)
        self.assertEqual(signal_3.receivers, [])
        self.assertEqual(signal_3.byte_order, 'little_endian')
        self.assertEqual(signal_3.raw_initial, False)
        self.assertEqual(signal_3.initial, False)
        self.assertEqual(signal_3.is_signed, False)
        self.assertEqual(signal_3.is_float, False)
        self.assertEqual(signal_3.scale, 1.0)
        self.assertEqual(signal_3.offset, 0.0)
        self.assertEqual(signal_3.minimum, None)
        self.assertEqual(signal_3.maximum, None)
        self.assertEqual(signal_3.unit, None)
        self.assertEqual(signal_3.choices, None)
        self.assertEqual(signal_3.comments, {'DE': 'Lebt', 'EN': 'Is alive'})
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)

        signal_4 = message_1.signals[3]
        self.assertEqual(signal_4.name, 'Sleeps')
        self.assertEqual(signal_4.start, 17)
        self.assertEqual(signal_4.length, 1)
        self.assertEqual(signal_4.receivers, [])
        self.assertEqual(signal_4.byte_order, 'little_endian')
        self.assertEqual(signal_4.raw_initial, True)
        self.assertEqual(signal_4.initial, True)
        self.assertEqual(signal_4.is_signed, False)
        self.assertEqual(signal_4.is_float, False)
        self.assertEqual(signal_4.scale, 1.0)
        self.assertEqual(signal_4.offset, 0.0)
        self.assertEqual(signal_4.minimum, None)
        self.assertEqual(signal_4.maximum, None)
        self.assertEqual(signal_4.unit, None)
        self.assertEqual(signal_4.choices, None)
        self.assertEqual(signal_4.comments, None)
        self.assertEqual(signal_4.is_multiplexer, False)
        self.assertEqual(signal_4.multiplexer_ids, None)

        signal_5 = message_1.signals[4]
        self.assertEqual(signal_5.name, 'Position')
        self.assertEqual(signal_5.start, 19)
        self.assertEqual(signal_5.length, 2)
        self.assertEqual(signal_5.receivers, [])
        self.assertEqual(signal_5.byte_order, 'little_endian')
        self.assertEqual(signal_5.is_signed, False)
        self.assertEqual(signal_5.is_float, False)
        self.assertEqual(signal_5.scale, 1.0)
        self.assertEqual(signal_5.offset, 0.0)
        self.assertEqual(signal_5.minimum, None)
        self.assertEqual(signal_5.maximum, None)
        self.assertEqual(signal_5.unit, None)
        self.assertEqual(signal_5.choices, { 0: 'STANDARD_POSITION',
                                             1: 'FORWARD_POSITION',
                                             2: 'BACKWARD_POSITION'})
        self.assertEqual(signal_5.comments, None)
        self.assertEqual(signal_5.is_multiplexer, False)
        self.assertEqual(signal_5.multiplexer_ids, None)

        signal_6 = message_1.signals[5]
        self.assertEqual(signal_6.name, 'Movement')
        self.assertEqual(signal_6.start, 21)
        self.assertEqual(signal_6.length, 3)
        self.assertEqual(signal_6.receivers, [])
        self.assertEqual(signal_6.byte_order, 'little_endian')
        self.assertEqual(signal_6.is_signed, False)
        self.assertEqual(signal_6.is_float, False)
        self.assertEqual(signal_6.scale, 10.0/4)
        self.assertEqual(signal_6.offset, 40.0/4)
        self.assertEqual(signal_6.minimum, 10.0)
        self.assertEqual(signal_6.maximum, 10.0 + 3*10.0/4)
        self.assertEqual(signal_6.unit, None)
        self.assertEqual(signal_6.choices, None)
        self.assertEqual(signal_6.comment, 'Lonely system signal comment')
        self.assertEqual(signal_6.is_multiplexer, False)
        self.assertEqual(signal_6.multiplexer_ids, None)

    def test_system_4_arxml(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')

        self.assertEqual(len(db.buses), 1)
        bus = db.buses[0]
        self.assertEqual(bus.name, 'Cluster0')
        self.assertEqual(bus.comment, 'The great CAN cluster')
        self.assertEqual(bus.comments, { 'FOR-ALL': 'The great CAN cluster' })
        self.assertEqual(bus.baudrate, 500000)
        self.assertEqual(bus.fd_baudrate, 2000000)

        self.assertEqual(len(db.nodes), 3)
        self.assertEqual(len(db.messages), 8)
        self.assertTrue(db.autosar is not None)
        self.assertTrue(db.dbc is None)
        self.assertEqual(db.autosar.arxml_version, "4.0.0")

        node1 = db.nodes[0]
        self.assertEqual(node1.name, 'DJ')
        self.assertEqual(node1.comments, None)

        node2 = db.nodes[1]
        self.assertEqual(node2.name, 'Dancer')
        self.assertEqual(node2.comments, {'FOR-ALL': 'Rhythm is a Dancer!'})
        self.assertEqual(node2.comment, 'Rhythm is a Dancer!')

        node3 = db.nodes[2]
        self.assertEqual(node3.name, 'Guard')

        # multiplexed message
        mux_message = db.messages[0]
        self.assertEqual(mux_message.frame_id, 4)
        self.assertEqual(mux_message.is_extended_frame, False)
        self.assertEqual(mux_message.is_fd, True)
        self.assertEqual(mux_message.name, 'MultiplexedMessage')
        self.assertEqual(mux_message.length, 2)
        self.assertEqual(mux_message.unused_bit_pattern, 0xff)
        self.assertEqual(mux_message.senders, ['Dancer'])
        self.assertEqual(mux_message.send_type, None)
        self.assertEqual(mux_message.cycle_time, None)
        self.assertEqual(len(mux_message.signals), 6)
        self.assertEqual(mux_message.bus_name, 'Cluster0')
        self.assertEqual(mux_message.comments, None)
        self.assertEqual(mux_message.comment, None)
        self.assertTrue(mux_message.dbc is None)
        self.assertTrue(mux_message.autosar is not None)
        self.assertEqual(mux_message.autosar.pdu_paths, [
            '/MultiplexedIPdu/multiplexed_message',
            '/ISignalIPdu/multiplexed_message_0',
            '/ISignalIPdu/multiplexed_message_1',
            '/ISignalIPdu/multiplexed_message_static',
        ])

        selector = mux_message.get_signal_by_name('MultiplexedMessage_selector1')
        self.assertEqual(selector.raw_invalid, 7)
        self.assertEqual(selector.invalid, 7)

        mux_signal_static = mux_message.signals[0]
        self.assertEqual(mux_signal_static.name, 'MultiplexedStatic')
        self.assertEqual(mux_signal_static.start, 0)
        self.assertEqual(mux_signal_static.length, 3)
        self.assertEqual(mux_signal_static.raw_initial, 7)
        self.assertEqual(mux_signal_static.initial, 7)
        self.assertEqual(mux_signal_static.receivers, ['DJ'])
        self.assertEqual(mux_signal_static.byte_order, 'little_endian')
        self.assertEqual(mux_signal_static.is_signed, True)
        self.assertEqual(mux_signal_static.is_float, False)
        self.assertEqual(mux_signal_static.scale, 1.0)
        self.assertEqual(mux_signal_static.offset, 0.0)
        self.assertEqual(mux_signal_static.minimum, None)
        self.assertEqual(mux_signal_static.maximum, None)
        self.assertEqual(mux_signal_static.unit, None)
        self.assertEqual(mux_signal_static.choices, None)
        self.assertEqual(mux_signal_static.comment, None)
        self.assertEqual(mux_signal_static.comments, None)
        self.assertEqual(mux_signal_static.is_multiplexer, False)
        self.assertEqual(mux_signal_static.multiplexer_ids, None)

        mux_signal_hello = mux_message.signals[1]
        self.assertEqual(mux_signal_hello.name, 'Hello')
        self.assertEqual(mux_signal_hello.start, 3)
        self.assertEqual(mux_signal_hello.length, 3)
        self.assertEqual(mux_signal_hello.raw_initial, 0)
        self.assertEqual(mux_signal_hello.initial, 0)
        self.assertEqual(mux_signal_hello.receivers, ['DJ'])
        self.assertEqual(mux_signal_hello.byte_order, 'little_endian')
        self.assertEqual(mux_signal_hello.is_signed, True)
        self.assertEqual(mux_signal_hello.is_float, False)
        self.assertEqual(mux_signal_hello.scale, 1.0)
        self.assertEqual(mux_signal_hello.offset, 0.0)
        self.assertEqual(mux_signal_hello.minimum, None)
        self.assertEqual(mux_signal_hello.maximum, None)
        self.assertEqual(mux_signal_hello.unit, None)
        self.assertEqual(mux_signal_hello.choices, None)
        self.assertEqual(mux_signal_hello.comment, None)
        self.assertEqual(mux_signal_hello.comments, None)
        self.assertEqual(mux_signal_hello.is_multiplexer, False)
        self.assertEqual(mux_signal_hello.multiplexer_signal, 'MultiplexedMessage_selector1')
        self.assertEqual(mux_signal_hello.multiplexer_ids, [ 0 ])

        mux_signal_world2 = mux_message.signals[2]
        self.assertEqual(mux_signal_world2.name, 'World2')
        self.assertEqual(mux_signal_world2.start, 3)
        self.assertEqual(mux_signal_world2.length, 1)
        self.assertEqual(mux_signal_world2.raw_initial, 0)
        self.assertEqual(mux_signal_world2.initial, 0)
        self.assertEqual(mux_signal_world2.receivers, ['DJ'])
        self.assertEqual(mux_signal_world2.byte_order, 'little_endian')
        self.assertEqual(mux_signal_world2.is_signed, True)
        self.assertEqual(mux_signal_world2.is_float, False)
        self.assertEqual(mux_signal_world2.scale, 1.0)
        self.assertEqual(mux_signal_world2.offset, 0.0)
        self.assertEqual(mux_signal_world2.minimum, None)
        self.assertEqual(mux_signal_world2.maximum, None)
        self.assertEqual(mux_signal_world2.unit, None)
        self.assertEqual(mux_signal_world2.choices, None)
        self.assertEqual(mux_signal_world2.comment, None)
        self.assertEqual(mux_signal_world2.comments, None)
        self.assertEqual(mux_signal_world2.is_multiplexer, False)
        self.assertEqual(mux_signal_world2.multiplexer_signal, 'MultiplexedMessage_selector1')
        self.assertEqual(mux_signal_world2.multiplexer_ids, [ 1 ])

        mux_signal_world1 = mux_message.signals[3]
        self.assertEqual(mux_signal_world1.name, 'World1')
        self.assertEqual(mux_signal_world1.start, 4)
        self.assertEqual(mux_signal_world1.length, 2)
        self.assertEqual(mux_signal_world1.raw_initial, 3)
        self.assertEqual(mux_signal_world1.initial, 3)
        self.assertEqual(mux_signal_world1.receivers, ['DJ'])
        self.assertEqual(mux_signal_world1.byte_order, 'little_endian')
        self.assertEqual(mux_signal_world1.is_signed, True)
        self.assertEqual(mux_signal_world1.is_float, False)
        self.assertEqual(mux_signal_world1.scale, 1.0)
        self.assertEqual(mux_signal_world1.offset, 0.0)
        self.assertEqual(mux_signal_world1.minimum, None)
        self.assertEqual(mux_signal_world1.maximum, None)
        self.assertEqual(mux_signal_world1.unit, None)
        self.assertEqual(mux_signal_world1.choices, None)
        self.assertEqual(mux_signal_world1.comment, None)
        self.assertEqual(mux_signal_world1.comments, None)
        self.assertEqual(mux_signal_world1.is_multiplexer, False)
        self.assertEqual(mux_signal_world1.multiplexer_signal, 'MultiplexedMessage_selector1')
        self.assertEqual(mux_signal_world1.multiplexer_ids, [ 1 ])

        message_1 = db.messages[1]
        self.assertEqual(message_1.frame_id, 5)
        self.assertEqual(message_1.is_extended_frame, False)
        self.assertEqual(message_1.is_fd, True)
        self.assertEqual(message_1.name, 'Message1')
        self.assertEqual(message_1.length, 9)
        self.assertEqual(message_1.senders, ['DJ'])
        self.assertEqual(message_1.send_type, None)
        self.assertEqual(message_1.cycle_time, None)
        self.assertEqual(len(message_1.signals), 5)
        self.assertEqual(message_1.comments["DE"], 'Kommentar1')
        self.assertEqual(message_1.comments["EN"], 'Comment1')
        self.assertEqual(message_1.bus_name, 'Cluster0')
        self.assertEqual(message_1.comment, 'Comment1')
        message_1.comments = {'DE': 'Kommentar eins', 'EN': 'Comment one'}
        self.assertEqual(message_1.comments,
                         {
                             'DE': 'Kommentar eins',
                             'EN': 'Comment one'
                         })
        self.assertTrue(message_1.dbc is None)
        self.assertTrue(message_1.autosar is not None)
        self.assertEqual(message_1.autosar.pdu_paths, [ '/ISignalIPdu/message1' ])

        signal_1 = message_1.signals[0]
        self.assertEqual(signal_1.name, 'message1_SeqCounter')
        self.assertEqual(signal_1.start, 0)
        self.assertEqual(signal_1.length, 16)
        self.assertEqual(signal_1.raw_initial, None)
        self.assertEqual(signal_1.initial, None)
        self.assertEqual(signal_1.receivers, ['Dancer'])
        self.assertEqual(signal_1.byte_order, 'little_endian')
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comment, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        signal_2 = message_1.signals[1]
        self.assertEqual(signal_2.name, 'message1_CRC')
        self.assertEqual(signal_2.start, 16)
        self.assertEqual(signal_2.length, 16)
        self.assertEqual(signal_2.raw_initial, None)
        self.assertEqual(signal_2.initial, None)
        self.assertEqual(signal_2.receivers, ['Dancer'])
        self.assertEqual(signal_2.byte_order, 'little_endian')
        self.assertEqual(signal_2.is_signed, False)
        self.assertEqual(signal_2.is_float, False)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, 0)
        self.assertEqual(signal_2.minimum, None)
        self.assertEqual(signal_2.maximum, None)
        self.assertEqual(signal_2.unit, None)
        self.assertEqual(signal_2.choices, None)
        self.assertEqual(signal_2.comment, None)
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

        signal_3 = message_1.signals[2]
        self.assertEqual(signal_3.name, 'signal6')
        self.assertEqual(signal_3.start, 32)
        self.assertEqual(signal_3.length, 1)
        self.assertEqual(signal_3.raw_initial, 0)
        self.assertEqual(signal_3.initial, 'zero')
        self.assertEqual(signal_3.receivers, ['Dancer'])
        self.assertEqual(signal_3.byte_order, 'little_endian')
        self.assertEqual(signal_3.is_signed, False)
        self.assertEqual(signal_3.is_float, False)
        self.assertEqual(signal_3.scale, 0.1)
        self.assertEqual(signal_3.offset, 0.0)
        self.assertEqual(signal_3.minimum, 0)
        self.assertEqual(signal_3.maximum, 0.1)
        self.assertEqual(signal_3.unit, "wp")
        self.assertEqual(signal_3.choices, {0: 'zero'})
        self.assertEqual(signal_3.comment, None)
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)

        signal_4 = message_1.signals[3]
        self.assertEqual(signal_4.name, 'signal1')
        self.assertEqual(signal_4.start, 36)
        self.assertEqual(signal_4.length, 3)
        self.assertEqual(signal_4.raw_initial, 5)
        self.assertEqual(signal_4.initial, 25.0)
        self.assertEqual(signal_4.receivers, ['Dancer'])
        self.assertEqual(signal_4.byte_order, 'big_endian')
        self.assertEqual(signal_4.is_signed, False)
        self.assertEqual(signal_4.is_float, False)
        self.assertEqual(signal_4.scale, 5.0)
        self.assertEqual(signal_4.offset, 0.0)
        self.assertEqual(signal_4.minimum, 0.0)
        self.assertEqual(signal_4.maximum, 20.0)
        self.assertEqual(signal_4.unit, 'm')
        self.assertEqual(signal_4.choices, None)
        self.assertEqual(signal_4.comments["EN"], 'Signal comment!')
        self.assertEqual(signal_4.comments["DE"], 'Signalkommentar!')
        self.assertEqual(signal_4.comment, 'Signal comment!')
        signal_4.comments = {'DE': 'Kein Kommentar!', 'EN': 'No comment!'}
        self.assertEqual(signal_4.comments,
                         {
                             'DE': 'Kein Kommentar!',
                             'EN': 'No comment!'
                         })

        self.assertEqual(signal_4.is_multiplexer, False)
        self.assertEqual(signal_4.multiplexer_ids, None)

        signal_5 = message_1.signals[4]
        self.assertEqual(signal_5.name, 'signal5')
        self.assertEqual(signal_5.start, 40)
        self.assertEqual(signal_5.raw_initial, None)
        self.assertEqual(signal_5.initial, None)
        self.assertEqual(signal_5.length, 32)
        self.assertEqual(signal_5.receivers, ['Dancer'])
        self.assertEqual(signal_5.byte_order, 'little_endian')
        self.assertEqual(signal_5.is_signed, False)
        self.assertEqual(signal_5.is_float, True)
        self.assertEqual(signal_5.scale, 1)
        self.assertEqual(signal_5.offset, 0)
        self.assertEqual(signal_5.minimum, None)
        self.assertEqual(signal_5.maximum, None)
        self.assertEqual(signal_5.unit, None)
        self.assertEqual(signal_5.choices, None)
        self.assertEqual(signal_5.comment, None)
        self.assertEqual(signal_5.is_multiplexer, False)
        self.assertEqual(signal_5.multiplexer_ids, None)

        message_2 = db.messages[2]
        self.assertEqual(message_2.frame_id, 6)
        self.assertEqual(message_2.is_extended_frame, True)
        self.assertEqual(message_2.is_fd, True)
        self.assertEqual(message_2.name, 'Message2')
        self.assertEqual(message_2.length, 7)
        self.assertEqual(message_2.senders, ['Dancer'])
        self.assertEqual(message_2.send_type, None)
        self.assertEqual(message_2.cycle_time, 200)
        self.assertEqual(len(message_2.signals), 3)
        self.assertEqual(message_2.comment, None)
        self.assertEqual(message_2.bus_name, 'Cluster0')
        self.assertTrue(message_2.dbc is None)
        self.assertTrue(message_2.autosar is not None)
        self.assertEqual(message_2.autosar.pdu_paths, [ '/ISignalIPdu/message2' ])

        signal_1 = message_2.signals[0]
        self.assertEqual(signal_1.name, 'signal3')
        self.assertEqual(signal_1.start, 6)
        self.assertEqual(signal_1.length, 2)
        self.assertEqual(signal_1.receivers, ['DJ'])
        self.assertEqual(signal_1.byte_order, 'little_endian')
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comment, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        signal_2 = message_2.signals[1]
        self.assertEqual(signal_2.name, 'signal2')
        self.assertEqual(signal_2.start, 18)
        self.assertEqual(signal_2.length, 11)
        self.assertEqual(signal_2.receivers, ['DJ'])
        self.assertEqual(signal_2.byte_order, 'little_endian')
        self.assertEqual(signal_2.is_signed, True)
        self.assertEqual(signal_2.is_float, False)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, 0)
        self.assertEqual(signal_2.minimum, None)
        self.assertEqual(signal_2.maximum, None)
        self.assertEqual(signal_2.unit, None)
        self.assertEqual(signal_2.choices, None)
        self.assertEqual(signal_2.comments["FOR-ALL"], 'Signal comment!')
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

        signal_3 = message_2.signals[2]
        self.assertEqual(signal_3.name, 'signal4')
        self.assertEqual(signal_3.start, 30)
        self.assertEqual(signal_3.length, 4)
        self.assertEqual(signal_3.receivers, ['DJ'])
        self.assertEqual(signal_3.byte_order, 'little_endian')
        self.assertEqual(signal_3.is_signed, False)
        self.assertEqual(signal_3.is_float, False)
        self.assertEqual(signal_3.scale, 1)
        self.assertEqual(signal_3.offset, 0)
        self.assertEqual(signal_3.minimum, None)
        self.assertEqual(signal_3.maximum, None)
        self.assertEqual(signal_3.unit, None)
        self.assertEqual(signal_3.choices, {1: 'one', 2: 'two'})
        self.assertEqual(signal_3.choices[1].comments,
                         {'EN': 'One Comment', 'DE': 'Ein Kommentar'})
        self.assertEqual(signal_3.comment, None)
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)

        message_3 = db.messages[3]
        self.assertEqual(message_3.frame_id, 100)
        self.assertEqual(message_3.is_extended_frame, False)
        self.assertEqual(message_3.is_fd, False)
        self.assertEqual(message_3.name, 'Message3')
        self.assertEqual(message_3.length, 6)
        self.assertEqual(message_3.unused_bit_pattern, 0xff)
        self.assertEqual(message_3.senders, ['Dancer'])
        self.assertEqual(message_3.send_type, None)
        self.assertEqual(message_3.cycle_time, None)
        self.assertEqual(len(message_3.signals), 4)
        self.assertEqual(message_3.comment, None)
        self.assertEqual(message_3.bus_name, 'Cluster0')
        self.assertTrue(message_3.dbc is None)
        self.assertTrue(message_3.autosar is not None)
        self.assertEqual(message_3.autosar.pdu_paths,
                         [
                             '/SecuredIPdu/message3_secured',
                             '/ISignalIPdu/message3'
                         ])

        signal_1 = message_3.signals[0]
        self.assertEqual(signal_1.name, 'message3_CRC')
        self.assertEqual(signal_1.start, 0)
        self.assertEqual(signal_1.length, 8)
        self.assertEqual(signal_1.receivers, ['DJ'])
        self.assertEqual(signal_1.byte_order, 'little_endian')
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comment, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        signal_2 = message_3.signals[1]
        self.assertEqual(signal_2.name, 'message3_SeqCounter')
        self.assertEqual(signal_2.start, 8)
        self.assertEqual(signal_2.length, 4)
        self.assertEqual(signal_2.receivers, ['DJ'])
        self.assertEqual(signal_2.byte_order, 'little_endian')
        self.assertEqual(signal_2.is_signed, False)
        self.assertEqual(signal_2.is_float, False)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, 0)
        self.assertEqual(signal_2.minimum, None)
        self.assertEqual(signal_2.maximum, None)
        self.assertEqual(signal_2.unit, None)
        self.assertEqual(signal_2.choices, None)
        self.assertEqual(signal_2.comment, None)
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

        signal_3 = message_3.signals[2]
        self.assertEqual(signal_3.name, 'Message3_Freshness')
        self.assertEqual(signal_3.start, 39)
        self.assertEqual(signal_3.length, 6)
        self.assertEqual(signal_3.receivers, ['DJ'])
        self.assertEqual(signal_3.byte_order, 'big_endian')
        self.assertEqual(signal_3.is_signed, False)
        self.assertEqual(signal_3.is_float, False)
        self.assertEqual(signal_3.scale, 1)
        self.assertEqual(signal_3.offset, 0)
        self.assertEqual(signal_3.minimum, None)
        self.assertEqual(signal_3.maximum, None)
        self.assertEqual(signal_3.unit, None)
        self.assertEqual(signal_3.choices, None)
        self.assertEqual(signal_3.comment, "Truncated freshness value for 'Message3'")
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)

        signal_4 = message_3.signals[3]
        self.assertEqual(signal_4.name, 'Message3_Authenticator')
        self.assertEqual(signal_4.start, 33)
        self.assertEqual(signal_4.length, 10)
        self.assertEqual(signal_4.receivers, ['DJ'])
        self.assertEqual(signal_4.byte_order, 'big_endian')
        self.assertEqual(signal_4.is_signed, False)
        self.assertEqual(signal_4.is_float, False)
        self.assertEqual(signal_4.scale, 1)
        self.assertEqual(signal_4.offset, 0)
        self.assertEqual(signal_4.minimum, None)
        self.assertEqual(signal_4.maximum, None)
        self.assertEqual(signal_4.unit, None)
        self.assertEqual(signal_4.choices, None)
        self.assertEqual(signal_4.comment, "Truncated authenticator value for 'Message3'")
        self.assertEqual(signal_4.is_multiplexer, False)
        self.assertEqual(signal_4.multiplexer_ids, None)

        # message 4 tests different base encodings
        message_4 = db.messages[4]
        self.assertEqual(message_4.frame_id, 101)
        self.assertEqual(message_4.is_extended_frame, False)
        self.assertEqual(message_4.is_fd, False)
        self.assertEqual(message_4.name, 'Message4')
        self.assertEqual(message_4.length, 6)
        self.assertEqual(message_4.unused_bit_pattern, 0x55)
        self.assertEqual(message_4.senders, ['DJ'])
        self.assertEqual(message_4.send_type, None)
        self.assertEqual(message_4.cycle_time, None)
        self.assertEqual(len(message_4.signals), 3)
        self.assertEqual(message_4.comment, None)
        self.assertEqual(message_4.bus_name, 'Cluster0')
        self.assertTrue(message_4.dbc is None)
        self.assertTrue(message_4.autosar is not None)
        self.assertEqual(message_4.autosar.pdu_paths, [ '/ISignalIPdu/message4' ])

        signal_2 = message_4.signals[0]
        self.assertEqual(signal_2.name, 'signal2')
        self.assertEqual(signal_2.is_signed, True)
        self.assertEqual(signal_2.is_float, False)

        signal_2_1c = message_4.signals[1]
        self.assertEqual(signal_2_1c.name, 'signal2_1c')
        self.assertEqual(signal_2_1c.is_signed, True)
        self.assertEqual(signal_2_1c.is_float, False)

        signal_2_sm = message_4.signals[2]
        self.assertEqual(signal_2_sm.name, 'signal2_sm')
        self.assertEqual(signal_2_sm.is_signed, True)
        self.assertEqual(signal_2_sm.is_float, False)

        container_message = db.messages[5]
        self.assertEqual(container_message.frame_id, 102)
        self.assertEqual(container_message.is_extended_frame, False)
        self.assertEqual(container_message.name, 'OneToContainThemAll')
        self.assertEqual(container_message.length, 64)
        self.assertEqual(container_message.unused_bit_pattern, 0xff)
        self.assertEqual(container_message.senders, ['DJ', 'Dancer'])
        self.assertEqual(container_message.send_type, None)
        self.assertEqual(container_message.cycle_time, None)
        self.assertEqual(len(container_message.signals), 0)
        self.assertEqual(container_message.comment, None)
        self.assertEqual(container_message.bus_name, 'Cluster0')
        self.assertEqual(len(container_message._contained_messages), 5)
        header_ids = sorted([cm.header_id for cm in container_message._contained_messages])
        self.assertEqual(header_ids, [ 0x010203, 0x040506, 0x070809, 0x0a0b0c, 0x1d2e3f ])
        self.assertTrue(container_message.dbc is None)
        self.assertTrue(container_message.autosar is not None)
        self.assertEqual(container_message.autosar.pdu_paths,
            [
                '/ContainerIPdu/OneToContainThemAll',
                '/ISignalIPdu/message1',
                '/ISignalIPdu/message2',
                '/ISignalIPdu/message3',
                '/ISignalIPdu/message3',
                '/SecuredIPdu/message3_secured',
                '/ISignalIPdu/multiplexed_message_0',
                '/ISignalIPdu/multiplexed_message_1',
                '/ISignalIPdu/multiplexed_message_static',
                '/MultiplexedIPdu/multiplexed_message'
            ])

        nm_message = db.messages[6]
        self.assertEqual(nm_message.frame_id, 1001)
        self.assertEqual(nm_message.is_extended_frame, False)
        self.assertEqual(nm_message.name, 'AlarmStatus')
        self.assertEqual(nm_message.length, 1)
        self.assertEqual(nm_message.senders, ['Guard'])
        self.assertEqual(nm_message.send_type, None)
        self.assertEqual(nm_message.cycle_time, None)
        self.assertEqual(len(nm_message.signals), 1)
        self.assertEqual(nm_message.comment, None)
        self.assertEqual(nm_message.bus_name, 'Cluster0')
        self.assertTrue(nm_message.dbc is None)
        self.assertTrue(nm_message.autosar is not None)

        msg_without_pdu = db.messages[7]
        self.assertEqual(msg_without_pdu.frame_id, 1002)
        self.assertEqual(msg_without_pdu.is_extended_frame, False)
        self.assertEqual(msg_without_pdu.name, 'MessageWithoutPDU')
        self.assertEqual(msg_without_pdu.length, 8)
        self.assertEqual(msg_without_pdu.senders, [])
        self.assertEqual(msg_without_pdu.send_type, None)
        self.assertEqual(msg_without_pdu.cycle_time, None)
        self.assertEqual(len(msg_without_pdu.signals), 0)
        self.assertEqual(msg_without_pdu.comment, None)
        self.assertEqual(msg_without_pdu.bus_name, 'Cluster0')
        self.assertTrue(msg_without_pdu.dbc is None)
        self.assertTrue(msg_without_pdu.autosar is not None)

    def test_arxml_multiple_contained_multiplexers(self):
        root = ElementTree.parse('tests/files/arxml/system-4.2.arxml').getroot()
        elements = root.find('.//{*}MULTIPLEXED-I-PDU/..')
        second = deepcopy(elements.find('{*}MULTIPLEXED-I-PDU'))
        second.find('{*}SHORT-NAME').text = 'second_mux'
        second.find('.//{*}HEADER-ID-SHORT-HEADER').text = '42'
        elements.append(second)

        triggerings = root.find('.//{*}PDU-TRIGGERINGS')
        trigger = deepcopy(triggerings.find(
            "{*}PDU-TRIGGERING[{*}SHORT-NAME='multiplexed_triggering']"))
        trigger.find('{*}SHORT-NAME').text = 'second_trigger'
        trigger.find('{*}I-PDU-REF').text = '/MultiplexedIPdu/second_mux'
        triggerings.append(trigger)
        refs = root.find('.//{*}CONTAINED-PDU-TRIGGERING-REFS')
        ref = deepcopy(refs[-1])
        ref.text = '/Cluster/Cluster0/Pch0/second_trigger'
        refs.append(ref)

        db = cantools.database.load_string(ElementTree.tostring(root, encoding='unicode'), 'arxml')
        container = db.get_message_by_name('OneToContainThemAll')
        selectors = [sig.name for msg in container.contained_messages
                     for sig in msg.signals if sig.is_multiplexer]
        self.assertEqual(selectors, ['OneToContainThemAll_selector1',
                                     'OneToContainThemAll_selector2'])

    def test_arxml_without_packages(self):
        db = arxml.load_string('<AUTOSAR xmlns="http://autosar.org/schema/r4.0"/>')
        self.assertEqual((db.buses, db.nodes, db.messages), ([], [], []))

    def test_arxml_pdu_group_without_direction(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        tag = '<COMMUNICATION-DIRECTION>OUT</COMMUNICATION-DIRECTION>'
        reference = arxml.load_string(xml)
        db = arxml.load_string(xml.replace(tag, ''))
        self.assertTrue(any(m.senders for m in reference.messages if not m.autosar.is_nm))
        self.assertFalse(any(m.senders for m in db.messages if not m.autosar.is_nm))

    def test_arxml_package_requires_name(self):
        for name in ('', '<SHORT-NAME/>', '<SHORT-NAME>  </SHORT-NAME>'):
            xml = (f'<AUTOSAR xmlns="http://autosar.org/schema/r4.0">'
                   f'<AR-PACKAGES><AR-PACKAGE>{name}</AR-PACKAGE></AR-PACKAGES></AUTOSAR>')
            with self.subTest(name=name), self.assertRaisesRegex(ParseError, 'SHORT-NAME'):
                arxml.load_string(xml)

    def test_arxml_ignores_unnamed_element(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        reference = arxml.load_string(xml)
        siblings = '<SDG><SHORT-NAME/></SDG>' * 2
        db = arxml.load_string(xml.replace('<ELEMENTS>', '<ELEMENTS>' + siblings, 1))
        self.assertEqual([m.name for m in db.messages], [m.name for m in reference.messages])

    def test_arxml_missing_required_frame_length(self):
        xml = Path('tests/files/arxml/system-missing-rational-4.2.arxml').read_text(encoding='utf-8')
        with self.assertRaisesRegex(ParseError, 'Missing required ARXML child FRAME-LENGTH'):
            arxml.load_string(xml.replace('<FRAME-LENGTH>6</FRAME-LENGTH>', ''))

    def test_arxml_blank_frame_numbers(self):
        xml = Path('tests/files/arxml/system-missing-rational-4.2.arxml').read_text(encoding='utf-8')
        for tag, value in (('IDENTIFIER', '5'), ('FRAME-LENGTH', '6')):
            with self.subTest(tag=tag), self.assertRaisesRegex(ParseError, tag):
                arxml.load_string(xml.replace(f'<{tag}>{value}</{tag}>', f'<{tag}>  </{tag}>'))

    def test_arxml_invalid_reference_base(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        for tag, value in (('SHORT-LABEL', 'ConstantBase'), ('PACKAGE-REF', '/Constants')):
            for replacement in ('', f'<{tag}/>', f'<{tag}>  </{tag}>'):
                with self.subTest(tag=tag, replacement=replacement), self.assertRaisesRegex(
                        ParseError, tag):
                    arxml.load_string(re.sub(f'<{tag}[^>]*>{value}</{tag}>', replacement, xml, count=1))

    def test_arxml_empty_references(self):
        for version, path in (
                ('4.2', '/CanFrame/Message1'),
                ('4.2', '/ISignalIPdu/multiplexed_message_static'),
                ('4.2', '/ECU/DJ/Observe'),
                ('3.2.3', '/Constants/BooleanFalse/literal')):
            xml = Path(f'tests/files/arxml/system-{version}.arxml').read_text(encoding='utf-8')
            for text in ('', '  '):
                with self.subTest(path=path, text=text), self.assertRaises(ParseError):
                    arxml.load_string(xml.replace(f'>{path}</', f'>{text}</', 1))

    def test_arxml_blank_optional_integer(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        with self.assertRaisesRegex(ParseError, 'BAUDRATE'):
            arxml.load_string(xml.replace('<BAUDRATE>500000', '<BAUDRATE>  '))

    def test_arxml_missing_frame_or_signal_length(self):
        xml = Path('tests/files/arxml/system-missing-rational-4.2.arxml').read_text(encoding='utf-8')
        with self.assertRaisesRegex(ParseError, 'no associated FRAME'):
            arxml.load_string(xml.replace('<FRAME-REF DEST="CAN-FRAME">/CanFrame/Message1</FRAME-REF>', ''))
        with self.assertRaisesRegex(ParseError, "Signal 'signal1' does not specify a length"):
            arxml.load_string(xml.replace('<LENGTH>3</LENGTH>', ''))

    def test_arxml_invalid_pdu_references(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        with self.assertRaisesRegex(ParseError, 'Missing required ARXML child .*PAYLOAD'):
            arxml.load_string(re.sub(r'<PAYLOAD-REF [^>]*>[^<]*</PAYLOAD-REF>', '', xml))
        with self.assertRaisesRegex(ParseError, 'Dangling static PDU reference'):
            arxml.load_string(xml.replace('/ISignalIPdu/multiplexed_message_static</I-PDU-REF>',
                                          '/ISignalIPdu/missing</I-PDU-REF>'))

    def test_arxml_pdu_without_length(self):
        xml = Path('tests/files/arxml/system-float-limits-missing-compu-scale-4.2.arxml').read_text(encoding='utf-8')
        db = arxml.load_string(xml.replace('<LENGTH>2</LENGTH>', '', 1))
        self.assertEqual(db.messages[0].length, 2)

    def test_system_arxml_traversal(self):
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file(
                'tests/files/arxml/system-dangling-reference-4.2.arxml')
        self.assertEqual(str(cm.exception),
                         'ARXML: \"Encountered dangling reference FRAME-REF ' \
                         'of type "CAN-FRAME": /PackageDoesNotExist/Message1"')

        root = ElementTree.parse('tests/files/arxml/system-4.2.arxml').getroot()
        loader = cantools.database.can.formats.arxml.SystemLoader(root, strict=True)

        # a base node must always be specified
        with self.assertRaises(ParseError) as cm:
            loader._get_arxml_children(None, ["AR-PACKAGES", "*AR-PACKAGE"])
        self.assertEqual(str(cm.exception), "Cannot retrieve a child element of a non-existing node!")

        # test multiple child node matches
        children1 = loader._get_arxml_children(loader._root_elem, ["AR-PACKAGES", "*AR-PACKAGE"])
        childen1_short_names = \
            [loader._get_text(x, "SHORT-NAME") for x in children1]

        self.assertEqual(childen1_short_names,
                         [
                             'ECU',
                             'PDU_GROUPS',
                             'NMConfig',
                             'Cluster',
                             'CanFrame',
                             'ISignal',
                             'Transformers',
                             'Constants',
                             'MultiplexedIPdu',
                             'ContainerIPdu',
                             'ISignalIPdu',
                             'NMPdu',
                             'SecuredIPdu',
                             'SecOCProps',
                             'Unit',
                             'CompuMethod',
                             'SystemSignal',
                             'SwBaseType',
                             'System'
                         ])

        # test unique location specifier if child nodes exist
        with self.assertRaises(ParseError) as cm:
            loader._get_arxml_children(loader._root_elem, ["AR-PACKAGES", "AR-PACKAGE"])
        self.assertEqual(str(cm.exception),
                         "Encountered a non-unique child node of type AR-PACKAGE which ought to be unique")

        # test the reference cache
        foo = loader._follow_arxml_reference(loader._root_elem, "/CanFrame/Message1", "CAN-FRAME")
        bar = loader._follow_arxml_reference(loader._root_elem, "/CanFrame/Message1", "CAN-FRAME")
        self.assertEqual(foo, bar)

        # test non-unique location while assuming that it is unique
        with self.assertRaises(ParseError) as cm:
            loader._get_child(loader._root_elem, ["AR-PACKAGES", "*AR-PACKAGE"])
        self.assertEqual(str(cm.exception), "['AR-PACKAGES', '*AR-PACKAGE'] does not resolve into a unique node")

    def test_arxml_3_signal_types(self):
        xml = Path('tests/files/arxml/system-3.2.3.arxml').read_text(encoding='utf-8')
        extra_types = """
          <SW-BASE-TYPE><SHORT-NAME>Signed</SHORT-NAME><BASE-TYPE-SIZE>3</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>2C</BASE-TYPE-ENCODING></SW-BASE-TYPE>
          <SW-BASE-TYPE><SHORT-NAME>Alias</SHORT-NAME><BASE-TYPE-REF DEST="SW-BASE-TYPE">/DataTypes/Signed</BASE-TYPE-REF></SW-BASE-TYPE>
          <SW-BASE-TYPE><SHORT-NAME>IEEE32</SHORT-NAME><BASE-TYPE-ENCODING>IEEE754</BASE-TYPE-ENCODING></SW-BASE-TYPE>
          <SW-BASE-TYPE><SHORT-NAME>NoEnc</SHORT-NAME></SW-BASE-TYPE>
          <INTEGER-TYPE><SHORT-NAME>SignedViaBase</SHORT-NAME><SW-DATA-DEF-PROPS><BASE-TYPE-REF DEST="SW-BASE-TYPE">/DataTypes/Alias</BASE-TYPE-REF></SW-DATA-DEF-PROPS></INTEGER-TYPE>
          <REAL-TYPE><SHORT-NAME>FloatViaBase</SHORT-NAME><SW-DATA-DEF-PROPS><BASE-TYPE-REF DEST="SW-BASE-TYPE">/DataTypes/IEEE32</BASE-TYPE-REF></SW-DATA-DEF-PROPS><ENCODING>SINGLE</ENCODING></REAL-TYPE>
          <INTEGER-TYPE><SHORT-NAME>SignedViaLimit</SHORT-NAME><SW-DATA-DEF-PROPS><BASE-TYPE-REF DEST="SW-BASE-TYPE">/DataTypes/NoEnc</BASE-TYPE-REF></SW-DATA-DEF-PROPS><LOWER-LIMIT>-4</LOWER-LIMIT><UPPER-LIMIT>3</UPPER-LIMIT></INTEGER-TYPE>
          <REAL-TYPE><SHORT-NAME>FloatViaReal</SHORT-NAME><ENCODING>SINGLE</ENCODING></REAL-TYPE>
          <CONSTANT-SPECIFICATION>
            <SHORT-NAME>Initial</SHORT-NAME>
            <VALUE><REAL-LITERAL><SHORT-NAME>literal</SHORT-NAME><VALUE>1.25</VALUE></REAL-LITERAL></VALUE>
          </CONSTANT-SPECIFICATION>
"""
        xml = xml.replace('<ELEMENTS>', '<ELEMENTS>' + extra_types, 1)
        for dest, dt, expected in (
            ('INTEGER-TYPE', '/DataTypes/SignedViaBase', (True, False)),
            ('REAL-TYPE', '/DataTypes/FloatViaBase', (False, True)),
            ('INTEGER-TYPE', '/DataTypes/SignedViaLimit', (True, False)),
            ('REAL-TYPE', '/DataTypes/FloatViaReal', (False, True)),
        ):
            with self.subTest(data_type=dt):
                case = xml.replace(
                    '<DATA-TYPE-REF DEST="INTEGER-TYPE">/DataTypes/Movement</DATA-TYPE-REF>',
                    f'<DATA-TYPE-REF DEST="{dest}">{dt}</DATA-TYPE-REF>',
                    1,
                )
                if dt == '/DataTypes/SignedViaBase':
                    case = re.sub(r'(MovementStop/literal</INIT-VALUE-REF>)\s*<LENGTH>3</LENGTH>', r'\1', case)
                if dest == 'REAL-TYPE':
                    case = re.sub(
                        r'<INIT-VALUE-REF DEST="INTEGER-LITERAL">/Constants/MovementStop/literal</INIT-VALUE-REF>'
                        r'\s*<LENGTH>3</LENGTH>',
                        '<INIT-VALUE-REF DEST="REAL-LITERAL">/DataTypes/Initial/literal</INIT-VALUE-REF>'
                        '<LENGTH>32</LENGTH>',
                        case,
                    )
                    case = case.replace('<START-POSITION>21</START-POSITION>', '<START-POSITION>24</START-POSITION>')
                    case = case.replace('<FRAME-LENGTH>3</FRAME-LENGTH>', '<FRAME-LENGTH>7</FRAME-LENGTH>')
                    case = re.sub(r'<LENGTH>3</LENGTH>(?=\s*<I-PDU-TIMING-SPECIFICATION>)',
                                  '<LENGTH>7</LENGTH>', case)
                msg = cantools.database.load_string(case, 'arxml').get_message_by_name('Status')
                sig = msg.get_signal_by_name('Movement')
                self.assertEqual((sig.is_signed, sig.is_float), expected)
                if sig.is_float:
                    self.assertEqual(sig.raw_initial, 1.25)
                    self.assertEqual(msg.decode(bytes.fromhex('0000000000a03f'))['Movement'], 1.25)
                else:
                    self.assertEqual(msg.decode(bytes.fromhex('0000e0'))['Movement'], -1)

    def test_arxml_3_unit_and_data_constr(self):
        xml = Path('tests/files/arxml/system-3.2.3.arxml').read_text(encoding='utf-8')
        extra = """
          <UNIT><SHORT-NAME>Celsius</SHORT-NAME><DISPLAY-NAME>degC</DISPLAY-NAME></UNIT>
          <DATA-CONSTR>
            <SHORT-NAME>PhysLimits</SHORT-NAME>
            <DATA-CONSTR-RULES>
              <DATA-CONSTR-RULE>
                <PHYS-CONSTRS>
                  <LOWER-LIMIT>-40</LOWER-LIMIT>
                  <UPPER-LIMIT>85</UPPER-LIMIT>
                </PHYS-CONSTRS>
              </DATA-CONSTR-RULE>
            </DATA-CONSTR-RULES>
          </DATA-CONSTR>
          <INTEGER-TYPE>
            <SHORT-NAME>TempType</SHORT-NAME>
            <SW-DATA-DEF-PROPS>
              <DATA-CONSTR-REF DEST="DATA-CONSTR">/DataTypes/PhysLimits</DATA-CONSTR-REF>
              <UNIT-REF DEST="UNIT">/DataTypes/Celsius</UNIT-REF>
            </SW-DATA-DEF-PROPS>
          </INTEGER-TYPE>
"""
        xml = xml.replace('<ELEMENTS>', '<ELEMENTS>' + extra, 1).replace(
            '<DATA-TYPE-REF DEST="INTEGER-TYPE">/DataTypes/Movement</DATA-TYPE-REF>',
            '<DATA-TYPE-REF DEST="INTEGER-TYPE">/DataTypes/TempType</DATA-TYPE-REF>',
            1,
        )
        unit_ref = '<UNIT-REF DEST="UNIT">/DataTypes/Celsius</UNIT-REF>'
        via_constraint = xml.replace(unit_ref, '').replace('</PHYS-CONSTRS>', unit_ref + '</PHYS-CONSTRS>')
        for case in (xml, via_constraint):
            msg = cantools.database.load_string(case, 'arxml').get_message_by_name('Status')
            sig = msg.get_signal_by_name('Movement')
            self.assertEqual(sig.unit, 'degC')
            self.assertEqual(sig.minimum, -40)
            self.assertEqual(sig.maximum, 85)

    def test_arxml_3_internal_limits_supplement_linear_scale(self):
        xml = Path('tests/files/arxml/system-3.2.3.arxml').read_text(encoding='utf-8')
        xml = xml.replace('<ELEMENTS>', """<ELEMENTS>
          <DATA-CONSTR>
            <SHORT-NAME>Limits</SHORT-NAME>
            <DATA-CONSTR-RULES>
              <DATA-CONSTR-RULE>
                <INTERNAL-CONSTRS>
                  <LOWER-LIMIT>1</LOWER-LIMIT>
                  <UPPER-LIMIT>2</UPPER-LIMIT>
                </INTERNAL-CONSTRS>
              </DATA-CONSTR-RULE>
            </DATA-CONSTR-RULES>
          </DATA-CONSTR>""", 1).replace(
            '</COMPU-METHOD-REF>',
            '</COMPU-METHOD-REF><DATA-CONSTR-REF DEST="DATA-CONSTR">/DataTypes/Limits</DATA-CONSTR-REF>',
            1,
        ).replace('<UPPER-LIMIT>3</UPPER-LIMIT>', '', 1)
        for numerator, expected in ((10, (10, 15)), (-10, (5, 10))):
            with self.subTest(numerator=numerator):
                case = xml.replace('<V>10</V>', f'<V>{numerator}</V>', 1)
                msg = cantools.database.load_string(case, 'arxml').get_message_by_name('Status')
                sig = msg.get_signal_by_name('Movement')
                self.assertEqual((sig.minimum, sig.maximum), expected)

    def test_arxml_3_constant_reference_init_value(self):
        xml = Path('tests/files/arxml/system-3.2.3.arxml').read_text(encoding='utf-8')
        extra = """
          <CONSTANT-SPECIFICATION>
            <SHORT-NAME>ConstInit</SHORT-NAME>
            <VALUE>
              <INTEGER-LITERAL>
                <SHORT-NAME>Lit</SHORT-NAME>
                <VALUE>5</VALUE>
              </INTEGER-LITERAL>
            </VALUE>
          </CONSTANT-SPECIFICATION>
          <CONSTANT-SPECIFICATION>
            <SHORT-NAME>Alias</SHORT-NAME>
            <VALUE>
              <CONSTANT-REFERENCE>
                <SHORT-NAME>Ref</SHORT-NAME>
                <CONSTANT-REF DEST="CONSTANT-SPECIFICATION">/Constants/ConstInit</CONSTANT-REF>
              </CONSTANT-REFERENCE>
            </VALUE>
          </CONSTANT-SPECIFICATION>
          <CONSTANT-SPECIFICATION>
            <SHORT-NAME>ConstRefWrap</SHORT-NAME>
            <VALUE>
              <CONSTANT-REFERENCE>
                <SHORT-NAME>RefInit</SHORT-NAME>
                <CONSTANT-REF DEST="CONSTANT-SPECIFICATION">/Constants/Alias</CONSTANT-REF>
              </CONSTANT-REFERENCE>
            </VALUE>
          </CONSTANT-SPECIFICATION>
"""
        xml = re.sub(
            r'(<SHORT-NAME>Constants</SHORT-NAME>\s*<ELEMENTS>)',
            r'\1' + extra,
            xml,
            count=1,
        ).replace(
            '<INIT-VALUE-REF DEST="INTEGER-LITERAL">/Constants/Integer7/literal</INIT-VALUE-REF>',
            '<INIT-VALUE-REF DEST="CONSTANT-REFERENCE">/Constants/ConstRefWrap/RefInit</INIT-VALUE-REF>',
            1,
        )
        sig = cantools.database.load_string(xml, 'arxml').get_message_by_name('Multiplexed').get_signal_by_name('Hello')
        self.assertEqual(sig.raw_initial, 5)
        with self.assertRaisesRegex(ParseError, 'Circular CONSTANT-REFERENCE'):
            arxml.load_string(xml.replace('/Constants/ConstInit', '/Constants/ConstRefWrap'))

    def test_arxml_4_chained_constant_reference_init_value(self):
        xml = Path('tests/files/arxml/system-missing-rational-4.2.arxml').read_text(encoding='utf-8')
        constants = """
    <AR-PACKAGE>
      <SHORT-NAME>Constants</SHORT-NAME>
      <ELEMENTS>
        <CONSTANT-SPECIFICATION>
          <SHORT-NAME>ConstWrap</SHORT-NAME>
          <VALUE-SPEC>
            <CONSTANT-REFERENCE>
              <CONSTANT-REF DEST="CONSTANT-SPECIFICATION">/Constants/ConstLeaf</CONSTANT-REF>
            </CONSTANT-REFERENCE>
          </VALUE-SPEC>
        </CONSTANT-SPECIFICATION>
        <CONSTANT-SPECIFICATION>
          <SHORT-NAME>ConstLeaf</SHORT-NAME>
          <VALUE-SPEC>
            <NUMERICAL-VALUE-SPECIFICATION>
              <VALUE>3</VALUE>
            </NUMERICAL-VALUE-SPECIFICATION>
          </VALUE-SPEC>
        </CONSTANT-SPECIFICATION>
      </ELEMENTS>
    </AR-PACKAGE>
  </AR-PACKAGES>"""
        xml = xml.replace('</AR-PACKAGES>', constants, 1).replace(
            '<LENGTH>3</LENGTH>',
            '<INIT-VALUE><CONSTANT-REFERENCE>'
            '<CONSTANT-REF DEST="CONSTANT-SPECIFICATION">/Constants/ConstWrap</CONSTANT-REF>'
            '</CONSTANT-REFERENCE></INIT-VALUE>'
            '<LENGTH>3</LENGTH>',
            1,
        )
        sig = arxml.load_string(xml).messages[0].signals[0]
        self.assertEqual(sig.raw_initial, 3)
        with self.assertRaisesRegex(ParseError, 'Circular CONSTANT-REFERENCE'):
            arxml.load_string(xml.replace('/Constants/ConstLeaf', '/Constants/ConstWrap'))

    def test_arxml_3_nested_pdu_groups(self):
        xml = Path('tests/files/arxml/system-3.2.3.arxml').read_text(encoding='utf-8')
        groups = """
    <AR-PACKAGE>
      <SHORT-NAME>PduGroups</SHORT-NAME>
      <ELEMENTS>
        <I-PDU-GROUP>
          <SHORT-NAME>OuterRx</SHORT-NAME>
          <COMMUNICATION-DIRECTION>IN</COMMUNICATION-DIRECTION>
          <CONTAINED-I-PDU-GROUPS-REFS>
            <CONTAINED-I-PDU-GROUPS-REF DEST="I-PDU-GROUP">/PduGroups/MidRx</CONTAINED-I-PDU-GROUPS-REF>
          </CONTAINED-I-PDU-GROUPS-REFS>
        </I-PDU-GROUP>
        <I-PDU-GROUP>
          <SHORT-NAME>MidRx</SHORT-NAME>
          <CONTAINED-I-PDU-GROUPS-REFS>
            <CONTAINED-I-PDU-GROUPS-REF DEST="I-PDU-GROUP">/PduGroups/InnerRx</CONTAINED-I-PDU-GROUPS-REF>
            <CONTAINED-I-PDU-GROUPS-REF DEST="I-PDU-GROUP">/PduGroups/OuterRx</CONTAINED-I-PDU-GROUPS-REF>
          </CONTAINED-I-PDU-GROUPS-REFS>
        </I-PDU-GROUP>
        <I-PDU-GROUP>
          <SHORT-NAME>InnerRx</SHORT-NAME>
          <I-PDU-REFS>
            <I-PDU-REF DEST="SIGNAL-I-PDU">/Network/CanCluster/CAN/PDUs/Status</I-PDU-REF>
          </I-PDU-REFS>
        </I-PDU-GROUP>
      </ELEMENTS>
    </AR-PACKAGE>
  </TOP-LEVEL-PACKAGES>"""
        xml = xml.replace('</TOP-LEVEL-PACKAGES>', groups, 1).replace(
            '</ECU-INSTANCE>',
            '<ASSOCIATED-I-PDU-GROUP-REFS>'
            '<ASSOCIATED-I-PDU-GROUP-REF DEST="I-PDU-GROUP">/PduGroups/InnerRx</ASSOCIATED-I-PDU-GROUP-REF>'
            '<ASSOCIATED-I-PDU-GROUP-REF DEST="I-PDU-GROUP">/PduGroups/OuterRx</ASSOCIATED-I-PDU-GROUP-REF>'
            '</ASSOCIATED-I-PDU-GROUP-REFS></ECU-INSTANCE>',
            1,
        )
        msg = cantools.database.load_string(xml, 'arxml').get_message_by_name('Status')
        self.assertEqual(msg.receivers, {'Driver'})

    def test_arxml_4_nested_pdu_groups(self):
        xml = Path('tests/files/arxml/system-missing-rational-4.2.arxml').read_text(encoding='utf-8')
        extra = """
    <AR-PACKAGE>
      <SHORT-NAME>PduGroups</SHORT-NAME>
      <ELEMENTS>
        <ECU-INSTANCE>
          <SHORT-NAME>TxEcu</SHORT-NAME>
          <ASSOCIATED-COM-I-PDU-GROUP-REFS>
            <ASSOCIATED-COM-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/PduGroups/TxOuter</ASSOCIATED-COM-I-PDU-GROUP-REF>
          </ASSOCIATED-COM-I-PDU-GROUP-REFS>
        </ECU-INSTANCE>
        <ECU-INSTANCE>
          <SHORT-NAME>RxEcu</SHORT-NAME>
          <ASSOCIATED-COM-I-PDU-GROUP-REFS>
            <ASSOCIATED-COM-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/PduGroups/RxInner</ASSOCIATED-COM-I-PDU-GROUP-REF>
            <ASSOCIATED-COM-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/PduGroups/RxOuter</ASSOCIATED-COM-I-PDU-GROUP-REF>
          </ASSOCIATED-COM-I-PDU-GROUP-REFS>
        </ECU-INSTANCE>
        <I-SIGNAL-I-PDU-GROUP>
          <SHORT-NAME>TxOuter</SHORT-NAME>
          <COMMUNICATION-DIRECTION>OUT</COMMUNICATION-DIRECTION>
          <CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS>
            <CONTAINED-I-SIGNAL-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/PduGroups/TxMid</CONTAINED-I-SIGNAL-I-PDU-GROUP-REF>
          </CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS>
        </I-SIGNAL-I-PDU-GROUP>
        <I-SIGNAL-I-PDU-GROUP>
          <SHORT-NAME>TxMid</SHORT-NAME>
          <COMMUNICATION-DIRECTION>OUT</COMMUNICATION-DIRECTION>
          <CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS>
            <CONTAINED-I-SIGNAL-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/PduGroups/TxInner</CONTAINED-I-SIGNAL-I-PDU-GROUP-REF>
            <CONTAINED-I-SIGNAL-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/PduGroups/TxOuter</CONTAINED-I-SIGNAL-I-PDU-GROUP-REF>
          </CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS>
        </I-SIGNAL-I-PDU-GROUP>
        <I-SIGNAL-I-PDU-GROUP>
          <SHORT-NAME>TxInner</SHORT-NAME>
          <COMMUNICATION-DIRECTION>OUT</COMMUNICATION-DIRECTION>
          <I-SIGNAL-I-PDUS>
            <I-SIGNAL-I-PDU-REF-CONDITIONAL>
              <I-SIGNAL-I-PDU-REF DEST="I-SIGNAL-I-PDU">/ISignalIPdu/message1</I-SIGNAL-I-PDU-REF>
            </I-SIGNAL-I-PDU-REF-CONDITIONAL>
          </I-SIGNAL-I-PDUS>
        </I-SIGNAL-I-PDU-GROUP>
        <I-SIGNAL-I-PDU-GROUP>
          <SHORT-NAME>RxOuter</SHORT-NAME>
          <COMMUNICATION-DIRECTION>IN</COMMUNICATION-DIRECTION>
          <CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS>
            <CONTAINED-I-SIGNAL-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/PduGroups/RxMid</CONTAINED-I-SIGNAL-I-PDU-GROUP-REF>
          </CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS>
        </I-SIGNAL-I-PDU-GROUP>
        <I-SIGNAL-I-PDU-GROUP>
          <SHORT-NAME>RxMid</SHORT-NAME>
          <CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS>
            <CONTAINED-I-SIGNAL-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/PduGroups/RxInner</CONTAINED-I-SIGNAL-I-PDU-GROUP-REF>
          </CONTAINED-I-SIGNAL-I-PDU-GROUP-REFS>
        </I-SIGNAL-I-PDU-GROUP>
        <I-SIGNAL-I-PDU-GROUP>
          <SHORT-NAME>RxInner</SHORT-NAME>
          <I-SIGNAL-I-PDUS>
            <I-SIGNAL-I-PDU-REF-CONDITIONAL>
              <I-SIGNAL-I-PDU-REF DEST="I-SIGNAL-I-PDU">/ISignalIPdu/message1</I-SIGNAL-I-PDU-REF>
            </I-SIGNAL-I-PDU-REF-CONDITIONAL>
          </I-SIGNAL-I-PDUS>
        </I-SIGNAL-I-PDU-GROUP>
      </ELEMENTS>
    </AR-PACKAGE>
  </AR-PACKAGES>"""
        msg = arxml.load_string(xml.replace('</AR-PACKAGES>', extra, 1)).messages[0]
        self.assertEqual(msg.senders, ['TxEcu'])
        self.assertEqual(msg.receivers, {'RxEcu'})
        self.assertEqual(msg.signals[0].receivers, ['RxEcu'])

    def test_arxml_3_pdu_triggering_timing_requirement(self):
        xml = Path('tests/files/arxml/system-3.2.3.arxml').read_text(encoding='utf-8')
        xml = xml.replace(
            '/Frames/Status</FRAME-REF>',
            '/Frames/Status</FRAME-REF>'
            '<I-PDU-TRIGGERING-REFS>'
            '<I-PDU-TRIGGERING-REF DEST="I-PDU-TRIGGERING">'
            '/Network/CanCluster/Network/Network/PT_Other'
            '</I-PDU-TRIGGERING-REF>'
            '<I-PDU-TRIGGERING-REF DEST="I-PDU-TRIGGERING">'
            '/Network/CanCluster/Network/Network/PT_Status'
            '</I-PDU-TRIGGERING-REF>'
            '</I-PDU-TRIGGERING-REFS>',
            1,
        ).replace(
            '</FRAME-TRIGGERINGSS>',
            '</FRAME-TRIGGERINGSS>'
            '<I-PDU-TRIGGERINGS>'
            '<I-PDU-TRIGGERING>'
            '<SHORT-NAME>PT_Other</SHORT-NAME>'
            '<I-PDU-REF DEST="MULTIPLEXED-I-PDU">/Network/CanCluster/CAN/PDUs/Multiplexed</I-PDU-REF>'
            '<TIMING-REQUIREMENT>'
            '<CYCLIC-TIMING><REPEATING-TIME><VALUE>0.1</VALUE></REPEATING-TIME></CYCLIC-TIMING>'
            '</TIMING-REQUIREMENT>'
            '</I-PDU-TRIGGERING>'
            '<I-PDU-TRIGGERING>'
            '<SHORT-NAME>PT_Status</SHORT-NAME>'
            '<I-PDU-REF DEST="SIGNAL-I-PDU">/Network/CanCluster/CAN/PDUs/Status</I-PDU-REF>'
            '<TIMING-REQUIREMENT>'
            '<CYCLIC-TIMING><REPEATING-TIME><VALUE>0.25</VALUE></REPEATING-TIME></CYCLIC-TIMING>'
            '</TIMING-REQUIREMENT>'
            '</I-PDU-TRIGGERING>'
            '</I-PDU-TRIGGERINGS>',
            1,
        )
        self.assertEqual(cantools.database.load_string(xml, 'arxml').get_message_by_name('Status').cycle_time, 500)
        xml = re.sub(r'<I-PDU-TIMING-SPECIFICATION>.*?</I-PDU-TIMING-SPECIFICATION>', '', xml, flags=re.DOTALL)
        msg = cantools.database.load_string(xml, 'arxml').get_message_by_name('Status')
        self.assertEqual(msg.cycle_time, 250)

    def test_arxml_3_general_purpose_pdus(self):
        xml = Path('tests/files/arxml/system-3.2.3.arxml').read_text(encoding='utf-8')
        xml = re.sub(
            r'<END-TO-END-PROTECTION-SET[^>]*>.*?</END-TO-END-PROTECTION-SET>',
            '',
            xml,
            flags=re.DOTALL,
        )
        for tag, body in (
            ('USER-DEFINED-PDU', '<SHORT-NAME>Status</SHORT-NAME><CDD-TYPE>Custom</CDD-TYPE>'),
            ('DCM-I-PDU', '<SHORT-NAME>Status</SHORT-NAME><LENGTH>64</LENGTH>'),
        ):
            with self.subTest(tag=tag):
                case = re.sub(
                    r'<SIGNAL-I-PDU[^>]*>\s*<SHORT-NAME>Status</SHORT-NAME>.*?</SIGNAL-I-PDU>',
                    f'<{tag}>{body}</{tag}>',
                    xml,
                    count=1,
                    flags=re.DOTALL,
                ).replace(
                    '<PDU-REF DEST="SIGNAL-I-PDU">/Network/CanCluster/CAN/PDUs/Status</PDU-REF>',
                    f'<PDU-REF DEST="{tag}">/Network/CanCluster/CAN/PDUs/Status</PDU-REF>',
                    1,
                )
                msg = cantools.database.load_string(case, 'arxml').get_message_by_name('Status')
                self.assertTrue(msg.autosar.is_general_purpose)

    def test_arxml_4_general_purpose_pdus(self):
        xml = Path('tests/files/arxml/system-missing-rational-4.2.arxml').read_text(encoding='utf-8')
        for tag in ('USER-DEFINED-PDU', 'DCM-I-PDU'):
            with self.subTest(tag=tag):
                case = re.sub(
                    r'<I-SIGNAL-I-PDU>.*?</I-SIGNAL-I-PDU>',
                    f'<{tag}><SHORT-NAME>message1</SHORT-NAME><LENGTH>6</LENGTH></{tag}>',
                    xml, flags=re.DOTALL,
                ).replace('DEST="I-SIGNAL-I-PDU"', f'DEST="{tag}"')
                msg = arxml.load_string(case).messages[0]
                self.assertTrue(msg.autosar.is_general_purpose)

    def test_no_compu_method_category_arxml(self):
        db = cantools.database.load_file('tests/files/arxml/compu_method_no_category.arxml')

        self.assertEqual(len(db.buses), 1)
        bus = db.buses[0]
        self.assertEqual(bus.name, 'MY_CLUSTER')
        self.assertEqual(bus.comment, None)
        self.assertEqual(bus.comments, None)
        self.assertEqual(bus.baudrate, 500000)
        self.assertEqual(bus.fd_baudrate, None)

        self.assertEqual(len(db.nodes), 0)

        self.assertEqual(len(db.messages), 1)

        # message
        message_1 = db.messages[0]
        self.assertEqual(message_1.frame_id, 0x5f0)
        self.assertEqual(message_1.is_extended_frame, False)
        self.assertEqual(message_1.is_fd, False)
        self.assertEqual(message_1.name, 'MY_MESSAGE_XIX_MY_CLUSTER')
        self.assertEqual(message_1.length, 8)
        self.assertEqual(message_1.senders, [])
        self.assertEqual(message_1.send_type, None)
        self.assertEqual(message_1.cycle_time, 200)
        self.assertEqual(message_1.comments, None)
        self.assertEqual(message_1.bus_name, 'MY_CLUSTER')
        self.assertEqual(len(message_1.signals), 1)

        # signal
        signal_1 = message_1.signals[0]
        self.assertEqual(signal_1.name, 'MY_SIGNAL_XIX_MY_MESSAGE_XIX_MY_CLUSTER')
        self.assertEqual(signal_1.start, 15)
        self.assertEqual(signal_1.length, 1)
        self.assertEqual(signal_1.receivers, [])
        self.assertEqual(signal_1.byte_order, 'little_endian')
        self.assertEqual(signal_1.raw_initial, 0)
        self.assertEqual(signal_1.initial, 0)
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comments, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

    def test_unused_bit_pattern(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')

        message4 = db.get_message_by_name('Message4')
        input_dict = {
            'signal2': 0x3ff,
            'signal2_1c': 0x3ff,
            'signal2_sm': 0x3ff,
        }

        message4.unused_bit_pattern = 0x00
        encoded_ref = b'\xff\x03\xff\x03\xff\x03'
        encoded1 = message4.encode(input_dict, padding=False)
        encoded2 = message4.encode(input_dict, padding=True)
        self.assertEqual(encoded1, encoded_ref)
        self.assertEqual(encoded2, encoded_ref)

        input_dict = {
            'signal2': 0,
            'signal2_1c': 0,
            'signal2_sm': 0,
        }

        message4.unused_bit_pattern = 0xff
        encoded_ref1 = b'\x00\x00\x00\x00\x00\x00'
        encoded_ref2 = b'\x00\xf8\x00\xf8\x00\xf8'
        encoded1 = message4.encode(input_dict, padding=False)
        encoded2 = message4.encode(input_dict, padding=True)
        self.assertEqual(encoded1, encoded_ref1)
        self.assertEqual(encoded2, encoded_ref2)

        message4.unused_bit_pattern = 0x55
        encoded_ref = b'\x00\x50\x00\x50\x00\x50'
        encoded = message4.encode(input_dict, padding=True)
        self.assertEqual(encoded, encoded_ref)

    def test_system_arxml_float_values(self):
        db = cantools.database.load_file('tests/files/arxml/system-float-values.arxml')

        self.assertEqual(len(db.buses), 1)
        bus = db.buses[0]
        self.assertEqual(bus.name, 'CCB')
        self.assertEqual(bus.comment, None)
        self.assertEqual(bus.comments, None)
        self.assertEqual(bus.baudrate, 500000)
        self.assertEqual(bus.fd_baudrate, 2000000)

        self.assertEqual([x.name for x in db.nodes], [ 'IDCM_A' ])

        self.assertEqual(len(db.messages), 1)

        # message
        message_1 = db.messages[0]
        self.assertEqual(message_1.frame_id, 0xda)
        self.assertEqual(message_1.is_extended_frame, False)
        self.assertEqual(message_1.name, 'Test_Frame')
        self.assertEqual(message_1.length, 2)
        self.assertEqual(message_1.senders, ['IDCM_A'])
        self.assertEqual(message_1.send_type, None)
        self.assertEqual(message_1.cycle_time, 100)
        self.assertEqual(message_1.comments, None)
        self.assertEqual(message_1.bus_name, 'CCB')
        self.assertEqual(len(message_1.signals), 2)

        # first signal
        signal_1 = message_1.signals[0]
        self.assertEqual(signal_1.name, 'IMessage_2')
        self.assertEqual(signal_1.start, 7)
        self.assertEqual(signal_1.length, 7)
        self.assertEqual(signal_1.receivers, [])
        self.assertEqual(signal_1.byte_order, 'big_endian')
        self.assertEqual(signal_1.raw_initial, 0)
        self.assertEqual(signal_1.initial, 0.0)
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, 0.0)
        self.assertEqual(signal_1.maximum, 127.0)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comments, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        # second signal
        signal_2 = message_1.signals[1]
        self.assertEqual(signal_2.name, 'IMessage_1')
        self.assertEqual(signal_2.start, 15)
        self.assertEqual(signal_2.length, 5)
        self.assertEqual(signal_2.receivers, [])
        self.assertEqual(signal_2.byte_order, 'big_endian')
        self.assertEqual(signal_2.raw_initial, 0)
        self.assertEqual(signal_2.initial, 0.0)
        self.assertEqual(signal_2.is_signed, False)
        self.assertEqual(signal_2.is_float, False)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, 0)
        self.assertEqual(signal_2.minimum, 0.0)
        self.assertEqual(signal_2.maximum, 31.0)
        self.assertEqual(signal_2.unit, None)
        self.assertEqual(signal_2.choices, None)
        self.assertEqual(signal_2.comments, None)
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

    def test_system_missing_factor_arxml(self):
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file(
                'tests/files/arxml/system-missing-factor-4.2.arxml')

        self.assertEqual(
            str(cm.exception),
            'ARXML: "Expected 2 numerator values for linear scaling, but got 1."')

    def test_system_missing_denominator_arxml(self):
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file(
                'tests/files/arxml/system-missing-denominator-4.2.arxml')

        self.assertEqual(
            str(cm.exception),
            'ARXML: "Expected 1 denominator value for linear scaling, but got 0."')

    def test_arxml_scaling_in_network_representation(self):
        xml = Path('tests/files/arxml/system-float-values.arxml').read_text(encoding='utf-8')
        xml = xml.replace('<V>1.0</V>', '<V>0.5</V>').replace('<DISPLAY-NAME>NoUnit<', '<DISPLAY-NAME>rpm<')
        # only the I-signals refer to the compu methods
        xml = re.sub(r'(?s)<PHYSICAL-PROPS>.*?</PHYSICAL-PROPS>', '', xml)
        variants = {
            'system signal without properties': xml,
            'no system signal': re.sub('<SYSTEM-SIGNAL-REF .*?</SYSTEM-SIGNAL-REF>', '', xml),
            'no category': xml.replace('<CATEGORY>LINEAR</CATEGORY>', ''),
            'empty coefficient': xml.replace('</COMPU-DENOMINATOR>', '<V/></COMPU-DENOMINATOR>'),
        }
        for name, variant in variants.items():
            with self.subTest(name):
                signal = arxml.load_string(variant).messages[0].signals[0]
                self.assertEqual((signal.scale, signal.offset), (0.5, 0.0))
                self.assertEqual((signal.minimum, signal.maximum), (0.0, 63.5))
                self.assertEqual(signal.unit, 'rpm')
                self.assertIsNone(signal.choices)

        no_limit = re.sub('<LOWER-LIMIT .*?</LOWER-LIMIT>', '<LOWER-LIMIT/>', xml)
        signal = arxml.load_string(no_limit).messages[0].signals[0]
        self.assertEqual((signal.minimum, signal.maximum), (None, 63.5))

    def test_arxml_compu_methods_without_category(self):
        def load_scaling(text):
            return [(s.name, s.scale, s.offset, s.minimum, s.maximum, s.choices)
                    for m in arxml.load_string(text).messages for s in m.signals]

        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        without_category = re.sub(
            '<CATEGORY>(LINEAR|TEXTTABLE|SCALE_LINEAR_AND_TEXTTABLE)</CATEGORY>', '', xml)
        self.assertNotEqual(without_category, xml)
        self.assertEqual(load_scaling(without_category), load_scaling(xml))

    def test_arxml_rejects_multiple_linear_scales(self):
        xml = Path('tests/files/arxml/system-missing-rational-4.2.arxml').read_text(encoding='utf-8')
        xml = xml.replace('<COMPU-SCALES>', '<COMPU-SCALES><COMPU-SCALE/>')
        for category in ('LINEAR', 'SCALE_LINEAR_AND_TEXTTABLE'):
            with self.subTest(category=category), self.assertRaisesRegex(
                    ParseError, f'Multiple linear scales are not supported for {category}'):
                arxml.load_string(xml.replace('>LINEAR<', f'>{category}<'))

    def test_arxml_texttable_ignores_fractional_value(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        xml = xml.replace('<LOWER-LIMIT>3</LOWER-LIMIT>', '<LOWER-LIMIT>3.5</LOWER-LIMIT>', 1)
        xml = xml.replace('<UPPER-LIMIT>3</UPPER-LIMIT>', '<UPPER-LIMIT>3.5</UPPER-LIMIT>', 1)
        with self.assertLogs('cantools', 'WARNING') as logs:
            db = arxml.load_string(xml)
        self.assertTrue(any('INVALID_SELECTION' in line for line in logs.output))
        selector = next(s for m in db.messages for s in m.signals
                        if s.name == 'MultiplexedMessage_selector1')
        self.assertEqual(dict(selector.choices), {0: 'SELECT_HELLO', 1: 'SELECT_WORLD'})

    def test_arxml_texttable_ignores_blank_labels(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        xml = xml.replace('<VT>one</VT>', '<VT/>').replace('<VT>zero</VT>', '<VT>  </VT>')
        with self.assertLogs('cantools', 'WARNING') as logs:
            db = arxml.load_string(xml)
        self.assertTrue(any('empty label' in line for line in logs.output))
        signals = {s.name: s for m in db.messages for s in m.signals}
        self.assertEqual(dict(signals['signal4'].choices), {2: 'two'})
        self.assertEqual(signals['signal6'].raw_to_scaled(0), 0)
        self.assertEqual(signals['signal6'].raw_to_scaled(1), 0.1)

    def test_arxml_mixed_scale_ignores_fractional_choice(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        prefix, category, mixed = xml.partition('<CATEGORY>SCALE_LINEAR_AND_TEXTTABLE</CATEGORY>')
        mixed = mixed.replace('>0</LOWER-LIMIT>', '>0.5</LOWER-LIMIT>', 1)
        mixed = mixed.replace('>0</UPPER-LIMIT>', '>0.5</UPPER-LIMIT>', 1)
        with self.assertLogs('cantools', 'WARNING') as logs:
            db = arxml.load_string(prefix + category + mixed)
        self.assertTrue(any('non-integer enumeration value 0.5' in line for line in logs.output))
        signal = next(s for m in db.messages for s in m.signals if s.name == 'signal6')
        self.assertFalse(signal.choices)
        self.assertEqual(signal.raw_to_scaled(1), 0.1)

    def test_system_missing_rational_arxml(self):
        db = cantools.database.load_file(
            'tests/files/arxml/system-missing-rational-4.2.arxml')

        signal_1 = db.messages[0].signals[0]
        self.assertEqual(signal_1.scale, 1.0)
        self.assertEqual(signal_1.offset, 0.0)
        self.assertEqual(signal_1.minimum, 0.0)
        self.assertEqual(signal_1.maximum, 4.0)

    def test_system_float_limits_and_missing_compu_scale_arxml(self):
        # regression test for two edge cases
        db = cantools.database.load_file(
            'tests/files/arxml/system-float-limits-missing-compu-scale-4.2.arxml')

        self.assertEqual(len(db.messages), 1)
        message = db.messages[0]
        self.assertEqual(message.name, 'FrameA')
        self.assertEqual(len(message.signals), 1)

        signal = message.signals[0]
        self.assertEqual(signal.name, 'SignalA')

        # float limits: "0.0" and "1.0" are accepted as the raw values 0 and 1
        self.assertIn(0, signal.choices)
        self.assertIn(1, signal.choices)
        self.assertEqual(signal.choices[0], 'OFF')
        self.assertEqual(signal.choices[1], 'ON')

        # missing-lower-limit entry: lower_limit was absent, so it was inferred
        # from upper_limit=2 and the entry is present rather than dropped.
        self.assertIn(2, signal.choices)
        self.assertEqual(signal.choices[2], 'INVALID')

    def test_system_float_enumeration_limits_arxml(self):
        # enumeration limits written as "0.0" must give integer choice
        # values, or encoding by name and DBC/KCD output break
        db = cantools.database.load_file(
            'tests/files/arxml/system-float-limits-missing-compu-scale-4.2.arxml')
        message = db.messages[0]
        choices = message.signals[0].choices

        for value in choices:
            self.assertIs(type(value), int)

        encoded = message.encode({'SignalA': 'ON'})
        self.assertEqual(message.decode(encoded)['SignalA'], 'ON')

        dbc = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(dbc.messages[0].signals[0].choices, choices)
        kcd = cantools.database.load_string(db.as_kcd_string(), 'kcd')
        self.assertEqual(kcd.messages[0].signals[0].choices, choices)

    def test_system_arxml_secoc_missing_freshness_tx_length(self):
        with open('tests/files/arxml/system-4.2.arxml', encoding='utf-8') as fin:
            lines = [line for line in fin
                     if 'FRESHNESS-VALUE-TX-LENGTH' not in line]

        db = cantools.database.load_string(''.join(lines), 'arxml')
        message = db.get_message_by_name('Message3')
        names = [signal.name for signal in message.signals]

        self.assertNotIn('Message3_Freshness', names)
        authenticator = message.get_signal_by_name('Message3_Authenticator')
        self.assertEqual(authenticator.start, 39)
        self.assertEqual(authenticator.length, 10)
        self.assertIsNone(message.autosar.secoc.freshness_tx_bit_length)

    def test_arxml_choice_comment_without_language(self):
        with open('tests/files/arxml/system-float-limits-missing-compu-scale-4.2.arxml',
                  encoding='utf-8') as fin:
            arxml = fin.read().replace(
                '<COMPU-SCALE>',
                '<COMPU-SCALE><DESC><L-2>No language tag</L-2></DESC>', 1)

        db = cantools.database.load_string(arxml, 'arxml')
        self.assertEqual(db.messages[0].signals[0].choices[0].comments,
                         {None: 'No language tag'})

    def test_system_bad_root_tag(self):
        with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
            cantools.database.load_file(
                'tests/files/arxml/system-bad-root-tag-4.2.arxml')

        self.assertEqual(
            str(cm.exception),
            'ARXML: "No XML namespace specified or illegal root tag name \'{http://autosar.org/schema/r4.0}NOT-AUTOSAR\'"')

    def test_system_arxml_opaque_endianness(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        db = cantools.database.load_string(
            xml.replace('MOST-SIGNIFICANT-BYTE-FIRST', 'OPAQUE', 1), 'arxml')
        self.assertEqual(
            db.get_message_by_name('Message1').get_signal_by_name('signal1').byte_order,
            'big_endian')

    def test_ecu_extract_opaque_endianness(self):
        xml = Path('tests/files/arxml/ecu-extract-4.2.arxml').read_text(encoding='utf-8')
        reference = cantools.database.load_string(xml, 'arxml')
        with self.assertLogs('cantools', 'WARNING') as logs:
            db = cantools.database.load_string(
                xml.replace('BIG_ENDIAN', 'OPAQUE', 1), 'arxml')
        self.assertIn("'OPAQUE'", logs.output[0])
        self.assertEqual([(s.name, s.byte_order) for m in db.messages for s in m.signals],
                         [(s.name, s.byte_order) for m in reference.messages for s in m.signals])

    def test_opaque_start_position_arxml(self):
        # the position of an opaque signal is bit 0 of its first byte
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        system, count = re.subn(
            r'(?s)(/ISignal/message1_SeqCounter</I-SIGNAL-REF>\s*<PACKING-BYTE-ORDER>)MOST-SIGNIFICANT-BYTE-LAST',
            r'\1OPAQUE', xml)
        self.assertEqual(count, 1)
        message = cantools.database.load_string(system, 'arxml').get_message_by_name('Message1')
        signal = message.get_signal_by_name('message1_SeqCounter')
        self.assertEqual((signal.start, signal.length, signal.byte_order), (7, 16, 'big_endian'))
        self.assertEqual(message.decode(b'\x12\x34' + bytes(message.length - 2))[signal.name], 0x1234)

        xml = Path('tests/files/arxml/ecu-extract-4.2.arxml').read_text(encoding='utf-8')
        ecu_extract, count = re.subn(
            r'(?s)(ComBitPosition</DEFINITION-REF>\s*<VALUE>16</VALUE>.{,900}?)LITTLE_ENDIAN',
            r'\1OPAQUE', xml)
        self.assertEqual(count, 1)
        signal = cantools.database.load_string(ecu_extract, 'arxml').messages[0].signals[1]
        self.assertEqual((signal.start, signal.length, signal.byte_order), (23, 32, 'big_endian'))

    def test_ecu_extract_missing_message_name(self):
        xml = Path('tests/files/arxml/ecu-extract-4.2.arxml').read_text(encoding='utf-8')
        for replacement in ('', '<SHORT-NAME/>', '<SHORT-NAME>  </SHORT-NAME>'):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(
                    UnsupportedDatabaseFormatError, 'Missing required element .*SHORT-NAME'):
                cantools.database.load_string(
                    xml.replace('<SHORT-NAME>Message1</SHORT-NAME>', replacement, 1), 'arxml')

    def test_ecu_extract_blank_signal_reference(self):
        xml = Path('tests/files/arxml/ecu-extract-4.2.arxml').read_text(encoding='utf-8')
        with self.assertRaisesRegex(ParseError, 'VALUE-REF'):
            arxml.load_string(xml.replace('/MyEcu/Com/ComConfig/Signal1<', '  <', 1))

    def test_ecu_extract_empty_parameter_value(self):
        xml = Path('tests/files/arxml/ecu-extract-4.2.arxml').read_text(encoding='utf-8')
        unused = ('<ECUC-TEXTUAL-PARAM-VALUE>'
                  '<DEFINITION-REF>/Com/Unused</DEFINITION-REF>'
                  '<VALUE/></ECUC-TEXTUAL-PARAM-VALUE>')
        db = arxml.load_string(xml.replace('<PARAMETER-VALUES>', '<PARAMETER-VALUES>' + unused, 1))
        self.assertEqual([m.name for m in db.messages], ['Message1', 'Message2', 'Message3'])
        with self.assertRaisesRegex(ParseError, 'ns:VALUE'):
            arxml.load_string(xml.replace('<VALUE>SEND</VALUE>', '<VALUE/>', 1))

    def test_arxml_can_fd_frame_support(self):
        xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        rx = '<CAN-FRAME-RX-BEHAVIOR>CAN-20</CAN-FRAME-RX-BEHAVIOR>'
        tx = '<CAN-FRAME-TX-BEHAVIOR>CAN-20</CAN-FRAME-TX-BEHAVIOR>'
        legacy = '<CAN-FD-FRAME-SUPPORT>true</CAN-FD-FRAME-SUPPORT>'
        xml = xml.replace(rx, legacy + rx, 1)
        for omitted in ('', rx, tx):
            with self.subTest(omitted=omitted):
                source = xml.replace(omitted, '') if omitted else xml
                self.assertFalse(cantools.database.load_string(source, 'arxml').messages[0].is_fd)
        source = xml.replace(rx, '').replace(tx, '')
        self.assertTrue(cantools.database.load_string(source, 'arxml').messages[0].is_fd)

    def test_arxml_secoc_props_in_secure_communication_props(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        xml = xml.replace(
            '<AUTHENTICATION-PROPS-REF DEST="SECURE-COMMUNICATION-AUTHENTICATION-PROPS">/SecOCProps/S/KnockKnock</AUTHENTICATION-PROPS-REF>\n'
            '          <FRESHNESS-PROPS-REF DEST="SECURE-COMMUNICATION-FRESHNESS-PROPS">/SecOCProps/S/SmellyCheese</FRESHNESS-PROPS-REF>',
            '',
            1,
        )
        xml = xml.replace(
            '<DATA-ID>1337</DATA-ID>',
            '<AUTH-ALGORITHM>CMAC-AES-128</AUTH-ALGORITHM>'
            '<AUTH-INFO-TX-LENGTH>10</AUTH-INFO-TX-LENGTH>'
            '<DATA-ID>1337</DATA-ID>'
            '<FRESHNESS-VALUE-LENGTH>32</FRESHNESS-VALUE-LENGTH>'
            '<FRESHNESS-VALUE-TX-LENGTH>6</FRESHNESS-VALUE-TX-LENGTH>',
            1,
        )
        db = cantools.database.load_string(xml, 'arxml')
        secoc = db.get_message_by_name('Message3').autosar.secoc
        self.assertEqual(secoc.auth_algorithm_name, 'CMAC-AES-128')
        self.assertEqual(secoc.auth_tx_bit_length, 10)
        self.assertEqual(secoc.freshness_bit_length, 32)
        self.assertEqual(secoc.freshness_tx_bit_length, 6)

    def test_arxml_secoc_references_take_precedence(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        xml = xml.replace(
            '<SHORT-NAME>KnockKnock</SHORT-NAME>',
            '<SHORT-NAME>KnockKnock</SHORT-NAME><AUTH-ALGORITHM>CMAC</AUTH-ALGORITHM>',
        ).replace(
            '<DATA-ID>1337</DATA-ID>',
            '<AUTH-ALGORITHM>Legacy</AUTH-ALGORITHM>'
            '<AUTH-INFO-TX-LENGTH>8</AUTH-INFO-TX-LENGTH>'
            '<DATA-ID>1337</DATA-ID>'
            '<FRESHNESS-VALUE-LENGTH>16</FRESHNESS-VALUE-LENGTH>'
            '<FRESHNESS-VALUE-TX-LENGTH>4</FRESHNESS-VALUE-TX-LENGTH>',
        )
        db = cantools.database.load_string(xml, 'arxml')
        secoc = db.get_message_by_name('Message3').autosar.secoc
        self.assertEqual(secoc.auth_algorithm_name, 'CMAC')
        self.assertEqual(secoc.auth_tx_bit_length, 10)
        self.assertEqual(secoc.freshness_bit_length, 32)
        self.assertEqual(secoc.freshness_tx_bit_length, 6)

    def test_arxml_transmission_mode_false_timing(self):
        xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        xml = xml.replace('TRANSMISSION-MODE-TRUE-TIMING', 'TRANSMISSION-MODE-FALSE-TIMING')
        db = cantools.database.load_string(xml.replace('>ALWAYS<', '>NEVER<'), 'arxml')
        self.assertEqual(db.messages[0].cycle_time, 200)

        xml = xml.replace(
            '</TRANSMISSION-MODE-DECLARATION>',
            '<TRANSMISSION-MODE-TRUE-TIMING><EVENT-CONTROLLED-TIMING>'
            '<NUMBER-OF-REPETITIONS>0</NUMBER-OF-REPETITIONS>'
            '</EVENT-CONTROLLED-TIMING></TRANSMISSION-MODE-TRUE-TIMING>'
            '</TRANSMISSION-MODE-DECLARATION>',
        )
        self.assertIsNone(cantools.database.load_string(xml, 'arxml').messages[0].cycle_time)

        xml_ar3 = Path('tests/files/arxml/system-3.2.3.arxml').read_text(encoding='utf-8')
        xml_ar3 = xml_ar3.replace(
            '<CYCLIC-TIMING>',
            '<TRANSMISSION-MODE-DECLARATION><TRANSMISSION-MODE-FALSE-TIMING><CYCLIC-TIMING>',
            1,
        ).replace(
            '</CYCLIC-TIMING>',
            '</CYCLIC-TIMING></TRANSMISSION-MODE-FALSE-TIMING></TRANSMISSION-MODE-DECLARATION>',
            1,
        )
        self.assertEqual(
            cantools.database.load_string(xml_ar3, 'arxml').get_message_by_name('Status').cycle_time,
            500,
        )
        xml_ar3 = xml_ar3.replace(
            '</TRANSMISSION-MODE-DECLARATION>',
            '<TRANSMISSION-MODE-TRUE-TIMING><EVENT-CONTROLLED-TIMING/>'
            '</TRANSMISSION-MODE-TRUE-TIMING></TRANSMISSION-MODE-DECLARATION>',
        )
        self.assertIsNone(
            cantools.database.load_string(xml_ar3, 'arxml').get_message_by_name('Status').cycle_time
        )

    def test_arxml_network_representation_scale_linear(self):
        xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        ref = '<COMPU-METHOD-REF DEST="COMPU-METHOD">/Semantics/CM_MY_SIGNAL</COMPU-METHOD-REF>'
        xml = xml.replace(ref, '').replace('</BASE-TYPE-REF>', '</BASE-TYPE-REF>' + ref)
        xml = xml.replace('<BASE-TYPE-ENCODING>NONE</BASE-TYPE-ENCODING>', '')
        xml = xml.replace(
            '<COMPU-INTERNAL-TO-PHYS>\n            <COMPU-SCALES/>\n          </COMPU-INTERNAL-TO-PHYS>',
            '<CATEGORY>SCALE_LINEAR</CATEGORY>'
            '<UNIT-REF DEST="UNIT">/Semantics/U_MY_SIGNAL</UNIT-REF>'
            '<COMPU-INTERNAL-TO-PHYS><COMPU-SCALES><COMPU-SCALE>'
            '<COMPU-RATIONAL-COEFFS>'
            '<COMPU-NUMERATOR><V>10</V><V>2</V></COMPU-NUMERATOR>'
            '<COMPU-DENOMINATOR><V>1</V></COMPU-DENOMINATOR>'
            '</COMPU-RATIONAL-COEFFS>'
            '</COMPU-SCALE></COMPU-SCALES></COMPU-INTERNAL-TO-PHYS>',
        )
        xml = xml.replace(
            '</COMPU-METHOD>',
            '</COMPU-METHOD>'
            '<UNIT><SHORT-NAME>U_MY_SIGNAL</SHORT-NAME>'
            '<LONG-NAME><L-4 L="EN">rpm</L-4></LONG-NAME></UNIT>',
        )
        db = cantools.database.load_string(xml, 'arxml')
        sig = db.messages[0].signals[0]
        self.assertEqual(sig.scale, 2.0)
        self.assertEqual(sig.offset, 10.0)
        self.assertEqual(sig.unit, 'rpm')
        self.assertFalse(sig.is_signed)
        self.assertFalse(sig.is_float)

    def test_arxml_compu_method_rat_func_and_identical(self):
        base_xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        placeholder = '<COMPU-INTERNAL-TO-PHYS>\n            <COMPU-SCALES/>\n          </COMPU-INTERNAL-TO-PHYS>'

        # Linear RAT_FUNC with trailing-zero denominator [2, 0]
        xml_linear = base_xml.replace(
            placeholder,
            '<CATEGORY>RAT_FUNC</CATEGORY>'
            '<COMPU-INTERNAL-TO-PHYS><COMPU-SCALES><COMPU-SCALE>'
            '<COMPU-RATIONAL-COEFFS>'
            '<COMPU-NUMERATOR><V>10</V><V>4</V><V>0</V></COMPU-NUMERATOR>'
            '<COMPU-DENOMINATOR><V>2</V><V>0</V></COMPU-DENOMINATOR>'
            '</COMPU-RATIONAL-COEFFS>'
            '</COMPU-SCALE></COMPU-SCALES></COMPU-INTERNAL-TO-PHYS>',
        )
        sig = cantools.database.load_string(xml_linear, 'arxml').messages[0].signals[0]
        self.assertEqual(sig.scale, 2.0)
        self.assertEqual(sig.offset, 5.0)

        piecewise = xml_linear.replace('</COMPU-SCALES>', '<COMPU-SCALE/></COMPU-SCALES>')
        for variant in (
            xml_linear.replace('<V>2</V><V>0</V>', '<V>0</V><V>2</V>'),
            xml_linear.replace('<V>4</V><V>0</V>', '<V>4</V><V>1</V>'),
            piecewise,
            piecewise.replace('RAT_FUNC', 'SCALE_LINEAR'),
        ):
            with self.subTest(xml=variant), self.assertLogs('cantools.database.can.formats.arxml', 'WARNING'):
                sig = arxml.load_string(variant).messages[0].signals[0]
                self.assertEqual((sig.scale, sig.offset), (1, 0))

        # IDENTICAL category
        xml_ident = base_xml.replace(placeholder, '<CATEGORY>IDENTICAL</CATEGORY>')
        sig_id = cantools.database.load_string(xml_ident, 'arxml').messages[0].signals[0]
        self.assertEqual(sig_id.scale, 1)
        self.assertEqual(sig_id.offset, 0)

    def test_arxml_multiplexed_without_repeated_selector(self):
        root = ElementTree.parse('tests/files/arxml/system-4.2.arxml').getroot()
        selector = "{*}I-SIGNAL-TO-I-PDU-MAPPING[{*}SHORT-NAME='multiplexed_message_selector']"
        for mappings in root.findall('.//{*}I-SIGNAL-TO-PDU-MAPPINGS'):
            for mapping in mappings.findall(selector):
                mappings.remove(mapping)

        def load_mux():
            xml = ElementTree.tostring(root, encoding='unicode')
            return cantools.database.load_string(xml, 'arxml').get_message_by_name('MultiplexedMessage')

        msg = load_mux()
        self.assertIn('Hello', msg.decode(bytes(msg.length)))
        self.assertIn('World1', msg.decode(b'\x40' + bytes(msg.length - 1)))

        mux = root.find('.//{*}MULTIPLEXED-I-PDU')
        root.find(".//{*}CAN-FRAME[{*}SHORT-NAME='MultiplexedMessage']/{*}FRAME-LENGTH").text = '3'
        order = ElementTree.Element('{http://autosar.org/schema/r4.0}SELECTOR-FIELD-BYTE-ORDER')
        order.text = 'OPAQUE'
        mux.insert(list(mux).index(mux.find('{*}SELECTOR-FIELD-LENGTH')), order)
        mux.find('{*}SELECTOR-FIELD-START-POSITION').text = '16'
        mux.find('{*}SELECTOR-FIELD-LENGTH').text = '8'
        msg = load_mux()
        self.assertIn('World1', msg.decode(b'\x00\x00\x01'))

    def test_arxml_container_triggering_header_id_override(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        # Remove message2's PDU-level HEADER-ID-SHORT-HEADER before adding triggering-level props.
        xml = xml.replace('<HEADER-ID-SHORT-HEADER>0x1D2E3F</HEADER-ID-SHORT-HEADER>', '', 1)
        # Add triggering-level override for message1 (which keeps its PDU-level header ID)
        # and triggering-level header ID for message2 (which no longer has a PDU-level one).
        xml = xml.replace(
            '<CONTAINED-PDU-TRIGGERING-REFS>',
            '<CONTAINED-I-PDU-TRIGGERING-PROPSS>'
            '<CONTAINED-I-PDU-PROPS>'
            '<CONTAINED-PDU-TRIGGERING-REF DEST="PDU-TRIGGERING">/Cluster/Cluster0/Pch0/message1_triggering</CONTAINED-PDU-TRIGGERING-REF>'
            '<HEADER-ID-SHORT-HEADER>9001</HEADER-ID-SHORT-HEADER>'
            '</CONTAINED-I-PDU-PROPS>'
            '<CONTAINED-I-PDU-PROPS>'
            '<CONTAINED-PDU-TRIGGERING-REF DEST="PDU-TRIGGERING">/Cluster/Cluster0/Pch0/message2_triggering</CONTAINED-PDU-TRIGGERING-REF>'
            '<HEADER-ID-SHORT-HEADER>9002</HEADER-ID-SHORT-HEADER>'
            '</CONTAINED-I-PDU-PROPS>'
            '</CONTAINED-I-PDU-TRIGGERING-PROPSS>'
            '<CONTAINED-PDU-TRIGGERING-REFS>',
            1,
        )

        db = cantools.database.load_string(xml, 'arxml')
        container = db.get_message_by_name('OneToContainThemAll')
        self.assertEqual(len(container.contained_messages), 5)
        self.assertEqual(container.get_contained_message_by_name('message1').header_id, 9001)
        self.assertEqual(container.get_contained_message_by_name('message2').header_id, 9002)

        # R26-11 no longer needs the separate list of triggerings.
        xml = re.sub(r'(?s)<CONTAINED-PDU-TRIGGERING-REFS>.*?</CONTAINED-PDU-TRIGGERING-REFS>', '', xml)
        xml = xml.replace('<HEADER-ID-SHORT-HEADER>9001</HEADER-ID-SHORT-HEADER>', '')
        container = cantools.database.load_string(xml, 'arxml').get_message_by_name('OneToContainThemAll')
        self.assertEqual([(m.name, m.header_id) for m in container.contained_messages],
                         [('message1', 0x0a0b0c), ('message2', 9002)])

    def test_arxml_invalid_value_constant_ref_and_multilang_unit(self):
        xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        xml = xml.replace(
            '<COMPU-METHOD-REF DEST="COMPU-METHOD">/Semantics/CM_MY_SIGNAL</COMPU-METHOD-REF>',
            '<COMPU-METHOD-REF DEST="COMPU-METHOD">/Semantics/CM_MY_SIGNAL</COMPU-METHOD-REF>'
            '<INVALID-VALUE><CONSTANT-REFERENCE>'
            '<CONSTANT-REF DEST="CONSTANT-SPECIFICATION">/Semantics/C_INV</CONSTANT-REF>'
            '</CONSTANT-REFERENCE></INVALID-VALUE>'
            '<UNIT-REF DEST="UNIT">/Semantics/U_MULTI</UNIT-REF>',
        )
        xml = xml.replace(
            '</COMPU-METHOD>',
            '</COMPU-METHOD>'
            '<CONSTANT-SPECIFICATION><SHORT-NAME>C_INV</SHORT-NAME>'
            '<VALUE-SPEC><NUMERICAL-VALUE-SPECIFICATION><VALUE>1</VALUE>'
            '</NUMERICAL-VALUE-SPECIFICATION></VALUE-SPEC>'
            '</CONSTANT-SPECIFICATION>'
            '<UNIT><SHORT-NAME>U_MULTI</SHORT-NAME>'
            '<LONG-NAME><L-4 L="DE">Umdrehungen</L-4><L-4 L="EN">rpm</L-4></LONG-NAME>'
            '</UNIT>',
        )
        db = cantools.database.load_string(xml, 'arxml')
        sig = db.messages[0].signals[0]
        self.assertEqual(sig.raw_invalid, 1)
        self.assertEqual(sig.unit, 'rpm')

        xml = xml.replace('>NONE</BASE-TYPE-ENCODING>', '>IEEE754</BASE-TYPE-ENCODING>')
        xml = xml.replace('<LENGTH>1</LENGTH>', '<LENGTH>32</LENGTH>')
        xml = xml.replace('<BASE-TYPE-SIZE>1', '<BASE-TYPE-SIZE>32')
        xml = xml.replace('<START-POSITION>15', '<START-POSITION>0')
        xml = xml.replace('<VALUE>1</VALUE>', '<VALUE>1.25</VALUE>')
        self.assertEqual(arxml.load_string(xml).messages[0].signals[0].raw_invalid, 1.25)

    def _arxml_with_ports(self):
        xml = Path('tests/files/arxml/system-float-values.arxml').read_text(encoding='utf-8')
        # Remove ASSOCIATED-COM-I-PDU-GROUP-REFS and change one I-SIGNAL-PORT to IN
        start = xml.index('<ASSOCIATED-COM-I-PDU-GROUP-REFS>')
        end = xml.index('</ASSOCIATED-COM-I-PDU-GROUP-REFS>') + len('</ASSOCIATED-COM-I-PDU-GROUP-REFS>')
        xml = xml[:start] + xml[end:]
        xml = xml.replace(
            '<SHORT-NAME>Message_1</SHORT-NAME>\n                      <COMMUNICATION-DIRECTION>OUT</COMMUNICATION-DIRECTION>',
            '<SHORT-NAME>Message_1</SHORT-NAME>\n                      <COMMUNICATION-DIRECTION>IN</COMMUNICATION-DIRECTION>',
            1,
        )
        return xml

    def test_arxml_3_signal_port_and_pdu_port_senders_receivers(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
<AUTOSAR xmlns="http://autosar.org/3.2.3">
  <TOP-LEVEL-PACKAGES>
    <AR-PACKAGE>
      <SHORT-NAME>Cluster</SHORT-NAME>
      <ELEMENTS>
        <CAN-CLUSTER>
          <SHORT-NAME>Bus1</SHORT-NAME>
          <PHYSICAL-CHANNELS>
            <PHYSICAL-CHANNEL>
              <SHORT-NAME>Ch1</SHORT-NAME>
              <FRAME-TRIGGERINGSS>
                <CAN-FRAME-TRIGGERING>
                  <SHORT-NAME>FT1</SHORT-NAME>
                  <FRAME-REF DEST="FRAME">/Frames/F1</FRAME-REF>
                  <I-PDU-TRIGGERING-REFS>
                    <I-PDU-TRIGGERING-REF DEST="I-PDU-TRIGGERING">/Cluster/Bus1/Ch1/PT1</I-PDU-TRIGGERING-REF>
                  </I-PDU-TRIGGERING-REFS>
                  <CAN-ADDRESSING-MODE>STANDARD</CAN-ADDRESSING-MODE>
                  <IDENTIFIER>10</IDENTIFIER>
                </CAN-FRAME-TRIGGERING>
              </FRAME-TRIGGERINGSS>
              <I-PDU-TRIGGERINGS>
                <I-PDU-TRIGGERING>
                  <SHORT-NAME>PT1</SHORT-NAME>
                  <I-PDU-PORT-REFS>
                    <I-PDU-PORT-REF DEST="I-PDU-PORT">/ECUs/EcuTx/Conn/PduOut</I-PDU-PORT-REF>
                    <I-PDU-PORT-REF DEST="I-PDU-PORT">/ECUs/EcuPduRx/Conn/PduIn</I-PDU-PORT-REF>
                  </I-PDU-PORT-REFS>
                  <I-PDU-REF DEST="SIGNAL-I-PDU">/PDUs/P1</I-PDU-REF>
                  <I-SIGNAL-TRIGGERING-REFS>
                    <I-SIGNAL-TRIGGERING-REF DEST="I-SIGNAL-TRIGGERING">/Cluster/Bus1/Ch1/ST1</I-SIGNAL-TRIGGERING-REF>
                  </I-SIGNAL-TRIGGERING-REFS>
                </I-PDU-TRIGGERING>
              </I-PDU-TRIGGERINGS>
              <I-SIGNAL-TRIGGERINGS>
                <I-SIGNAL-TRIGGERING>
                  <SHORT-NAME>ST1</SHORT-NAME>
                  <I-SIGNAL-PORT-REFS>
                    <I-SIGNAL-PORT-REF DEST="SIGNAL-PORT">/ECUs/EcuSigRx/Conn/SigIn</I-SIGNAL-PORT-REF>
                  </I-SIGNAL-PORT-REFS>
                  <SIGNAL-REF DEST="I-SIGNAL">/ISignals/S1</SIGNAL-REF>
                </I-SIGNAL-TRIGGERING>
              </I-SIGNAL-TRIGGERINGS>
            </PHYSICAL-CHANNEL>
          </PHYSICAL-CHANNELS>
          <SPEED>500000</SPEED>
        </CAN-CLUSTER>
      </ELEMENTS>
    </AR-PACKAGE>
    <AR-PACKAGE>
      <SHORT-NAME>ECUs</SHORT-NAME>
      <ELEMENTS>
        <ECU-INSTANCE>
          <SHORT-NAME>EcuTx</SHORT-NAME>
          <CONNECTORS>
            <COMMUNICATION-CONNECTOR>
              <SHORT-NAME>Conn</SHORT-NAME>
              <ECU-COMM-PORT-INSTANCES>
                <I-PDU-PORT>
                  <SHORT-NAME>PduOut</SHORT-NAME>
                  <COMMUNICATION-DIRECTION>OUT</COMMUNICATION-DIRECTION>
                </I-PDU-PORT>
              </ECU-COMM-PORT-INSTANCES>
            </COMMUNICATION-CONNECTOR>
          </CONNECTORS>
        </ECU-INSTANCE>
        <ECU-INSTANCE>
          <SHORT-NAME>EcuPduRx</SHORT-NAME>
          <CONNECTORS>
            <COMMUNICATION-CONNECTOR>
              <SHORT-NAME>Conn</SHORT-NAME>
              <ECU-COMM-PORT-INSTANCES>
                <I-PDU-PORT>
                  <SHORT-NAME>PduIn</SHORT-NAME>
                  <COMMUNICATION-DIRECTION>IN</COMMUNICATION-DIRECTION>
                </I-PDU-PORT>
              </ECU-COMM-PORT-INSTANCES>
            </COMMUNICATION-CONNECTOR>
          </CONNECTORS>
        </ECU-INSTANCE>
        <ECU-INSTANCE>
          <SHORT-NAME>EcuSigRx</SHORT-NAME>
          <CONNECTORS>
            <COMMUNICATION-CONNECTOR>
              <SHORT-NAME>Conn</SHORT-NAME>
              <ECU-COMM-PORT-INSTANCES>
                <SIGNAL-PORT>
                  <SHORT-NAME>SigIn</SHORT-NAME>
                  <COMMUNICATION-DIRECTION>IN</COMMUNICATION-DIRECTION>
                </SIGNAL-PORT>
              </ECU-COMM-PORT-INSTANCES>
            </COMMUNICATION-CONNECTOR>
          </CONNECTORS>
        </ECU-INSTANCE>
      </ELEMENTS>
    </AR-PACKAGE>
    <AR-PACKAGE>
      <SHORT-NAME>Frames</SHORT-NAME>
      <ELEMENTS>
        <FRAME>
          <SHORT-NAME>F1</SHORT-NAME>
          <FRAME-LENGTH>2</FRAME-LENGTH>
          <PDU-TO-FRAME-MAPPINGS>
            <PDU-TO-FRAME-MAPPING>
              <SHORT-NAME>M1</SHORT-NAME>
              <PDU-REF DEST="SIGNAL-I-PDU">/PDUs/P1</PDU-REF>
            </PDU-TO-FRAME-MAPPING>
          </PDU-TO-FRAME-MAPPINGS>
        </FRAME>
      </ELEMENTS>
    </AR-PACKAGE>
    <AR-PACKAGE>
      <SHORT-NAME>PDUs</SHORT-NAME>
      <ELEMENTS>
        <SIGNAL-I-PDU>
          <SHORT-NAME>P1</SHORT-NAME>
          <LENGTH>16</LENGTH>
          <SIGNAL-TO-PDU-MAPPINGS>
            <I-SIGNAL-TO-I-PDU-MAPPING>
              <SHORT-NAME>Map1</SHORT-NAME>
              <PACKING-BYTE-ORDER>MOST-SIGNIFICANT-BYTE-LAST</PACKING-BYTE-ORDER>
              <SIGNAL-REF DEST="I-SIGNAL">/ISignals/S1</SIGNAL-REF>
              <START-POSITION>0</START-POSITION>
            </I-SIGNAL-TO-I-PDU-MAPPING>
            <I-SIGNAL-TO-I-PDU-MAPPING>
              <SHORT-NAME>Map2</SHORT-NAME>
              <PACKING-BYTE-ORDER>MOST-SIGNIFICANT-BYTE-LAST</PACKING-BYTE-ORDER>
              <SIGNAL-REF DEST="I-SIGNAL">/ISignals/S2</SIGNAL-REF>
              <START-POSITION>8</START-POSITION>
            </I-SIGNAL-TO-I-PDU-MAPPING>
          </SIGNAL-TO-PDU-MAPPINGS>
        </SIGNAL-I-PDU>
      </ELEMENTS>
    </AR-PACKAGE>
    <AR-PACKAGE>
      <SHORT-NAME>ISignals</SHORT-NAME>
      <ELEMENTS>
        <I-SIGNAL>
          <SHORT-NAME>S1</SHORT-NAME>
          <SYSTEM-SIGNAL-REF DEST="SYSTEM-SIGNAL">/SysSignals/Sys1</SYSTEM-SIGNAL-REF>
        </I-SIGNAL>
        <I-SIGNAL>
          <SHORT-NAME>S2</SHORT-NAME>
          <SYSTEM-SIGNAL-REF DEST="SYSTEM-SIGNAL">/SysSignals/Sys2</SYSTEM-SIGNAL-REF>
        </I-SIGNAL>
      </ELEMENTS>
    </AR-PACKAGE>
    <AR-PACKAGE>
      <SHORT-NAME>SysSignals</SHORT-NAME>
      <ELEMENTS>
        <SYSTEM-SIGNAL>
          <SHORT-NAME>Sys1</SHORT-NAME>
          <LENGTH>8</LENGTH>
        </SYSTEM-SIGNAL>
        <SYSTEM-SIGNAL>
          <SHORT-NAME>Sys2</SHORT-NAME>
          <LENGTH>8</LENGTH>
        </SYSTEM-SIGNAL>
      </ELEMENTS>
    </AR-PACKAGE>
  </TOP-LEVEL-PACKAGES>
</AUTOSAR>
"""
        db = cantools.database.load_string(xml, 'arxml')
        msg = db.get_message_by_name('F1')
        self.assertEqual(msg.senders, ['EcuTx'])
        self.assertEqual(msg.get_signal_by_name('S1').receivers, ['EcuSigRx'])
        self.assertEqual(msg.get_signal_by_name('S2').receivers, ['EcuPduRx'])

    def test_arxml_frame_port_and_signal_port_senders_receivers(self):
        xml = self._arxml_with_ports()
        db = cantools.database.load_string(xml, 'arxml')
        msg = db.messages[0]
        self.assertEqual(msg.senders, ['IDCM_A'])
        self.assertEqual(msg.get_signal_by_name('IMessage_1').receivers, ['IDCM_A'])
        self.assertEqual(msg.get_signal_by_name('IMessage_2').receivers, [])

        xml = re.sub('<PDU-TO-FRAME-MAPPINGS>.*?</PDU-TO-FRAME-MAPPINGS>', '', xml, flags=re.DOTALL)
        msg = cantools.database.load_string(xml, 'arxml').messages[0]
        self.assertEqual(msg.signals, [])
        self.assertEqual(msg.senders, ['IDCM_A'])

        # Whitespace-only ECU SHORT-NAME must not produce empty sender/receiver names.
        blank_ecu = self._arxml_with_ports().replace(
            '<SHORT-NAME>IDCM_A</SHORT-NAME>', '<SHORT-NAME>   </SHORT-NAME>', 1
        ).replace('/IDCM_A/', '/')
        msg = cantools.database.load_string(blank_ecu, 'arxml').messages[0]
        self.assertEqual(msg.senders, [])
        self.assertEqual(msg.get_signal_by_name('IMessage_1').receivers, [])

        # Container frame IN FRAME-PORT fallback propagates to contained message signals.
        container_xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        container_xml = container_xml.replace(
            '<SHORT-NAME>Guard</SHORT-NAME>',
            '<SHORT-NAME>Guard</SHORT-NAME><CONNECTORS><CAN-COMMUNICATION-CONNECTOR>'
            '<SHORT-NAME>Conn</SHORT-NAME><ECU-COMM-PORT-INSTANCES>'
            '<FRAME-PORT><SHORT-NAME>RxContainer</SHORT-NAME>'
            '<COMMUNICATION-DIRECTION>IN</COMMUNICATION-DIRECTION></FRAME-PORT>'
            '</ECU-COMM-PORT-INSTANCES></CAN-COMMUNICATION-CONNECTOR></CONNECTORS>',
            1,
        ).replace(
            '<FRAME-REF DEST="CAN-FRAME">/CanFrame/OneToContainThemAll</FRAME-REF>',
            '<FRAME-PORT-REFS><FRAME-PORT-REF DEST="FRAME-PORT">'
            '/ECU/Guard/Conn/RxContainer</FRAME-PORT-REF></FRAME-PORT-REFS>'
            '<FRAME-REF DEST="CAN-FRAME">/CanFrame/OneToContainThemAll</FRAME-REF>',
            1,
        )
        container = cantools.database.load_string(container_xml, 'arxml').get_message_by_name(
            'OneToContainThemAll'
        )
        self.assertTrue(
            all('Guard' in s.receivers for c in container.contained_messages for s in c.signals)
        )

    def test_arxml_4_pdu_ports_without_frame_ports(self):
        root = ElementTree.fromstring(self._arxml_with_ports())
        frame = root.find('.//{*}CAN-FRAME-TRIGGERING')
        frame.remove(frame.find('{*}FRAME-PORT-REFS'))
        msg = arxml.SystemLoader(root, strict=True).load().messages[0]
        self.assertEqual(msg.senders, ['IDCM_A'])
        root.find('.//{*}I-PDU-PORT/{*}COMMUNICATION-DIRECTION').text = 'IN'
        msg = arxml.SystemLoader(root, strict=True).load().messages[0]
        self.assertEqual(msg.senders, [])
        self.assertEqual(msg.get_signal_by_name('IMessage_2').receivers, ['IDCM_A'])

    def test_arxml_signal_port_channel_isolation(self):
        root = ElementTree.fromstring(self._arxml_with_ports())
        channels = root.find('.//{*}PHYSICAL-CHANNELS')
        other = deepcopy(channels[0])
        other.find('{*}SHORT-NAME').text = 'Other'
        other.find('.//{*}IDENTIFIER').text = '219'
        other.remove(other.find('{*}I-SIGNAL-TRIGGERINGS'))
        other.remove(other.find('{*}PDU-TRIGGERINGS'))
        frame = other.find('.//{*}CAN-FRAME-TRIGGERING')
        frame.remove(frame.find('{*}PDU-TRIGGERINGS'))
        channels.append(other)
        messages = arxml.SystemLoader(root, strict=True).load().messages
        self.assertEqual(messages[0].get_signal_by_name('IMessage_1').receivers, ['IDCM_A'])
        self.assertEqual(messages[1].get_signal_by_name('IMessage_1').receivers, [])

    def test_arxml_signal_port_triggering_scope(self):
        root = ElementTree.fromstring(self._arxml_with_ports())
        links = root.find('.//{*}PDU-TRIGGERING/{*}I-SIGNAL-TRIGGERINGS')
        links.remove(links[0])
        msg = arxml.SystemLoader(root, strict=True).load().messages[0]
        self.assertEqual(msg.get_signal_by_name('IMessage_1').receivers, [])

        # A broken link must not import unrelated triggerings from this channel.
        links[0][0].text = '/Missing'
        msg = arxml.SystemLoader(root, strict=True).load().messages[0]
        self.assertEqual(msg.get_signal_by_name('IMessage_1').receivers, [])

        # Without explicit links, fall back to triggerings on this channel.
        links.clear()
        msg = arxml.SystemLoader(root, strict=True).load().messages[0]
        self.assertEqual(msg.get_signal_by_name('IMessage_1').receivers, ['IDCM_A'])

        root.find('.//{*}CAN-FRAME-TRIGGERING//{*}PDU-TRIGGERING-REF').text = '/Missing'
        msg = arxml.SystemLoader(root, strict=True).load().messages[0]
        self.assertEqual(msg.get_signal_by_name('IMessage_1').receivers, [])

    def test_arxml_signal_group_port(self):
        xml = self._arxml_with_ports()
        ref = '<I-SIGNAL-REF DEST="I-SIGNAL">/Communication/Signals/IMessage_1</I-SIGNAL-REF>'
        before, after = xml.rsplit(ref, 1)
        xml = before + (
            '<I-SIGNAL-GROUP-REF DEST="I-SIGNAL-GROUP">/Communication/Signals/Pair</I-SIGNAL-GROUP-REF>'
        ) + after
        xml = xml.replace(
            '<I-SIGNAL UUID=',
            '<I-SIGNAL-GROUP><SHORT-NAME>Pair</SHORT-NAME><I-SIGNAL-REFS>'
            f'{ref}<I-SIGNAL-REF DEST="I-SIGNAL">/Communication/Signals/IMessage_2</I-SIGNAL-REF>'
            '</I-SIGNAL-REFS></I-SIGNAL-GROUP><I-SIGNAL UUID=',
            1,
        )
        msg = cantools.database.load_string(xml, 'arxml').messages[0]
        self.assertEqual(msg.get_signal_by_name('IMessage_1').receivers, ['IDCM_A'])
        self.assertEqual(msg.get_signal_by_name('IMessage_2').receivers, ['IDCM_A'])

    def test_ecu_extract_fd_can_and_sint64(self):
        xml = Path('tests/files/arxml/ecu-extract-4.2.arxml').read_text(encoding='utf-8')
        xml = xml.replace('<VALUE>STANDARD_CAN</VALUE>', '<VALUE>EXTENDED_FD_CAN</VALUE>', 1)
        xml = xml.replace('<VALUE>EXTENDED_CAN</VALUE>', '<VALUE>STANDARD_FD_CAN</VALUE>', 1)
        xml = xml.replace('<VALUE>STANDARD_CAN</VALUE>', '<VALUE>EXTENDED_NO_FD_CAN</VALUE>', 1)
        xml = xml.replace('<VALUE>UINT8</VALUE>', '<VALUE>SINT64</VALUE>', 1)
        db = cantools.database.load_string(xml, 'arxml')
        self.assertTrue(db.messages[0].is_extended_frame)
        self.assertTrue(db.messages[0].is_fd)
        self.assertTrue(db.messages[0].get_signal_by_name('Signal1').is_signed)
        self.assertFalse(db.messages[1].is_extended_frame)
        self.assertTrue(db.messages[1].is_fd)
        self.assertTrue(db.messages[2].is_extended_frame)
        self.assertFalse(db.messages[2].is_fd)

    def test_message_receiver_compatibility(self):
        msg = Message(5, 'Demo', 8, [], None, None, 'big_endian', 0, None,
                      ['TX'], 'cyclic', 100)
        self.assertEqual(msg.send_type, 'cyclic')
        self.assertEqual(msg.cycle_time, 100)
        self.assertEqual(msg.receivers, set())
        msg.message_receivers.add('RX')
        container = Message(6, 'Container', 16, [], contained_messages=[msg],
                            receivers=('Other',))
        self.assertEqual(container.receivers, {'RX', 'Other'})
        msg.message_receivers.remove('RX')
        self.assertEqual(container.receivers, {'Other'})

    def test_message_receiver_single_name(self):
        msg = Message(1, 'Diag', 1, [], receivers='RX')
        self.assertEqual(msg.receivers, {'RX'})

    def test_dbc_message_receiver_name_collisions(self):
        prefix = 'A' * 32
        long_name = prefix + '_Long'
        inherited = Message(1, 'Inherited', 1, [Signal('Data', 0, 8)],
                            receivers=[prefix, long_name])
        explicit = Message(2, 'Explicit', 1, [Signal('Data', 0, 8, receivers=['Sig-Rx'])],
                           receivers=['Sig_Rx'])
        db = cantools.database.Database(messages=[inherited, explicit],
                                        nodes=[cantools.database.Node(long_name)])
        reloaded = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(reloaded.get_message_by_name('Inherited').receivers, {prefix, long_name})
        self.assertEqual(reloaded.get_message_by_name('Explicit').receivers, {'Sig_Rx'})
        self.assertEqual(explicit.message_receivers, {'Sig_Rx'})

    def test_dbc_message_receivers_export_fallback(self):
        signals = [
            Signal('Inherited', 0, 8),
            Signal('Explicit', 8, 8, receivers=['SigRx']),
        ]
        msg = Message(0x10, 'Diag', 2, signals, receivers={'Msg-Rx', 'MsgRx2'})
        db = cantools.database.Database(messages=[msg])

        dbc_reloaded = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        dbc_msg = dbc_reloaded.get_message_by_name('Diag')
        self.assertEqual(
            dbc_msg.get_signal_by_name('Inherited').receivers, ['MsgRx2', 'Msg_Rx']
        )
        self.assertEqual(dbc_msg.get_signal_by_name('Explicit').receivers, ['SigRx'])

    def test_kcd_message_receivers_export_fallback(self):
        signals = [
            Signal('Inherited', 0, 8),
            Signal('Explicit', 8, 8, receivers=['SigRx']),
        ]
        msg = Message(0x10, 'Diag', 2, signals, receivers={'Msg-Rx', 'MsgRx2'})
        db = cantools.database.Database(messages=[msg])

        kcd_reloaded = cantools.database.load_string(db.as_kcd_string(), 'kcd')
        kcd_msg = kcd_reloaded.get_message_by_name('Diag')
        self.assertEqual(
            kcd_msg.get_signal_by_name('Inherited').receivers, ['Msg-Rx', 'MsgRx2']
        )
        self.assertEqual(kcd_msg.get_signal_by_name('Explicit').receivers, ['SigRx'])

    def test_arxml_signal_less_message_receivers(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
<AUTOSAR xmlns="http://autosar.org/schema/r4.0">
  <AR-PACKAGES>
    <AR-PACKAGE>
      <SHORT-NAME>Cluster</SHORT-NAME>
      <ELEMENTS>
        <CAN-CLUSTER>
          <SHORT-NAME>Bus</SHORT-NAME>
          <CAN-CLUSTER-VARIANTS>
            <CAN-CLUSTER-CONDITIONAL>
              <PHYSICAL-CHANNELS>
                <CAN-PHYSICAL-CHANNEL>
                  <SHORT-NAME>Ch</SHORT-NAME>
                  <FRAME-TRIGGERINGS>
                    <CAN-FRAME-TRIGGERING>
                      <SHORT-NAME>FT_Diag</SHORT-NAME>
                      <FRAME-REF DEST="CAN-FRAME">/Frames/DiagFrame</FRAME-REF>
                      <IDENTIFIER>100</IDENTIFIER>
                    </CAN-FRAME-TRIGGERING>
                  </FRAME-TRIGGERINGS>
                </CAN-PHYSICAL-CHANNEL>
              </PHYSICAL-CHANNELS>
            </CAN-CLUSTER-CONDITIONAL>
          </CAN-CLUSTER-VARIANTS>
        </CAN-CLUSTER>
      </ELEMENTS>
    </AR-PACKAGE>
    <AR-PACKAGE>
      <SHORT-NAME>Frames</SHORT-NAME>
      <ELEMENTS>
        <CAN-FRAME>
          <SHORT-NAME>DiagFrame</SHORT-NAME>
          <FRAME-LENGTH>8</FRAME-LENGTH>
          <PDU-TO-FRAME-MAPPINGS>
            <PDU-TO-FRAME-MAPPING>
              <SHORT-NAME>Map</SHORT-NAME>
              <PDU-REF DEST="I-SIGNAL-I-PDU">/Pdus/DiagPdu</PDU-REF>
              <START-POSITION>0</START-POSITION>
            </PDU-TO-FRAME-MAPPING>
          </PDU-TO-FRAME-MAPPINGS>
        </CAN-FRAME>
      </ELEMENTS>
    </AR-PACKAGE>
    <AR-PACKAGE>
      <SHORT-NAME>Pdus</SHORT-NAME>
      <ELEMENTS>
        <I-SIGNAL-I-PDU>
          <SHORT-NAME>DiagPdu</SHORT-NAME>
          <LENGTH>8</LENGTH>
        </I-SIGNAL-I-PDU>
        <I-SIGNAL-I-PDU-GROUP>
          <SHORT-NAME>TxGroup</SHORT-NAME>
          <COMMUNICATION-DIRECTION>OUT</COMMUNICATION-DIRECTION>
          <I-SIGNAL-I-PDUS>
            <I-SIGNAL-I-PDU-REF-CONDITIONAL>
              <I-SIGNAL-I-PDU-REF DEST="I-SIGNAL-I-PDU">/Pdus/DiagPdu</I-SIGNAL-I-PDU-REF>
            </I-SIGNAL-I-PDU-REF-CONDITIONAL>
          </I-SIGNAL-I-PDUS>
        </I-SIGNAL-I-PDU-GROUP>
        <I-SIGNAL-I-PDU-GROUP>
          <SHORT-NAME>RxGroup</SHORT-NAME>
          <COMMUNICATION-DIRECTION>IN</COMMUNICATION-DIRECTION>
          <I-SIGNAL-I-PDUS>
            <I-SIGNAL-I-PDU-REF-CONDITIONAL>
              <I-SIGNAL-I-PDU-REF DEST="I-SIGNAL-I-PDU">/Pdus/DiagPdu</I-SIGNAL-I-PDU-REF>
            </I-SIGNAL-I-PDU-REF-CONDITIONAL>
          </I-SIGNAL-I-PDUS>
        </I-SIGNAL-I-PDU-GROUP>
      </ELEMENTS>
    </AR-PACKAGE>
    <AR-PACKAGE>
      <SHORT-NAME>Ecus</SHORT-NAME>
      <ELEMENTS>
        <ECU-INSTANCE>
          <SHORT-NAME>TX_ECU</SHORT-NAME>
          <ASSOCIATED-COM-I-PDU-GROUP-REFS>
            <ASSOCIATED-COM-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/Pdus/TxGroup</ASSOCIATED-COM-I-PDU-GROUP-REF>
          </ASSOCIATED-COM-I-PDU-GROUP-REFS>
        </ECU-INSTANCE>
        <ECU-INSTANCE>
          <SHORT-NAME>RX_ECU</SHORT-NAME>
          <ASSOCIATED-COM-I-PDU-GROUP-REFS>
            <ASSOCIATED-COM-I-PDU-GROUP-REF DEST="I-SIGNAL-I-PDU-GROUP">/Pdus/RxGroup</ASSOCIATED-COM-I-PDU-GROUP-REF>
          </ASSOCIATED-COM-I-PDU-GROUP-REFS>
        </ECU-INSTANCE>
      </ELEMENTS>
    </AR-PACKAGE>
  </AR-PACKAGES>
</AUTOSAR>"""
        db = cantools.database.load_string(xml, 'arxml')
        msg = db.get_message_by_name('DiagFrame')
        self.assertEqual(msg.signals, [])
        self.assertEqual(msg.senders, ['TX_ECU'])
        self.assertEqual(msg.receivers, {'RX_ECU'})

    def test_arxml_mixed_addressing_mode(self):
        xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        xml = xml.replace('<CAN-ADDRESSING-MODE>STANDARD</CAN-ADDRESSING-MODE>',
                          '<CAN-ADDRESSING-MODE>MIXED</CAN-ADDRESSING-MODE>')
        db_std = cantools.database.load_string(xml, 'arxml')
        mixed = db_std.messages[0]
        self.assertFalse(mixed.is_extended_frame)
        self.assertIs(db_std.get_message_by_frame_id(1520), mixed)
        self.assertIs(db_std.get_message_by_frame_id(1520, force_extended_id=True), mixed)
        values = {mixed.signals[0].name: 1}
        data = db_std.encode_message(1520, values)
        self.assertEqual(db_std.decode_message(1520, data, force_extended_id=True), values)

        db_ext = cantools.database.load_string(
            xml.replace('<IDENTIFIER>1520</IDENTIFIER>', '<IDENTIFIER>4096</IDENTIFIER>'),
            'arxml',
        )
        self.assertTrue(db_ext.messages[0].is_extended_frame)
        self.assertIs(db_ext.get_message_by_frame_id(4096), db_ext.messages[0])
        masked = cantools.database.Database(messages=db_ext.messages, frame_id_mask=0x7ff)
        with self.assertRaises(KeyError):
            masked.get_message_by_frame_id(0)

    def test_arxml_mixed_addressing_prefers_explicit_format(self):
        xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        mixed = arxml.load_string(xml.replace('>STANDARD<', '>MIXED<')).messages[0]
        for extended, mixed_first in product((False, True), repeat=2):
            with self.subTest(extended=extended, mixed_first=mixed_first):
                explicit = Message(mixed.frame_id, 'Explicit', 8, [], is_extended_frame=extended)
                messages = [mixed, explicit] if mixed_first else [explicit, mixed]
                db = cantools.database.Database(messages=messages, frame_id_mask=0x7ff)
                self.assertIs(db.get_message_by_frame_id(mixed.frame_id, extended), explicit)
                self.assertIs(db.get_message_by_frame_id(mixed.frame_id, not extended), mixed)
                self.assertIs(db.get_message_by_name(mixed.name), mixed)

    def test_arxml_can_frame_rx_behavior_any_no_warning(self):
        xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        xml_any = xml.replace('<CAN-FRAME-RX-BEHAVIOR>CAN-20</CAN-FRAME-RX-BEHAVIOR>',
                              '<CAN-FRAME-RX-BEHAVIOR>ANY</CAN-FRAME-RX-BEHAVIOR>')
        with self.assertNoLogs('cantools.database.can.formats.arxml', level='WARNING'):
            db = cantools.database.load_string(xml_any, 'arxml')
        self.assertFalse(db.messages[0].is_fd)

        # RX-only frame with RX-BEHAVIOR=ANY should still consult CAN-FD-FRAME-SUPPORT.
        xml_rx_only_fd = xml_any.replace(
            '<CAN-FRAME-TX-BEHAVIOR>CAN-20</CAN-FRAME-TX-BEHAVIOR>',
            '<CAN-FD-FRAME-SUPPORT>1</CAN-FD-FRAME-SUPPORT>',
        )
        db_fd = cantools.database.load_string(xml_rx_only_fd, 'arxml')
        self.assertTrue(db_fd.messages[0].is_fd)

    def test_arxml_signal_length_base_type_size_fallback(self):
        xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        xml = xml.replace('<BASE-TYPE-SIZE>1', '<BASE-TYPE-SIZE>8')
        self.assertEqual(arxml.load_string(xml).messages[0].signals[0].length, 1)
        xml = xml.replace('<LENGTH>1</LENGTH>', '', 1)
        self.assertEqual(arxml.load_string(xml).messages[0].signals[0].length, 8)

        # A physical base type alone cannot determine the wire layout.
        ref = '<BASE-TYPE-REF DEST="SW-BASE-TYPE">/BaseType/BT_MY_SIGNAL</BASE-TYPE-REF>'
        xml = xml.replace(ref, '').replace('<COMPU-METHOD-REF', ref + '<COMPU-METHOD-REF')
        with self.assertRaisesRegex(ParseError, 'does not specify a length'):
            arxml.load_string(xml)

    def test_ecu_extract_arxml(self):
        db = cantools.database.Database()
        db.add_arxml_file('tests/files/arxml/ecu-extract-4.2.arxml')

        self.assertEqual(len(db.nodes), 0)

        self.assertEqual(len(db.messages), 3)

        message_1 = db.messages[0]
        self.assertEqual(message_1.frame_id, 5)
        self.assertEqual(message_1.is_extended_frame, False)
        self.assertEqual(message_1.is_fd, False)
        self.assertEqual(message_1.name, 'Message1')
        self.assertEqual(message_1.length, 6)
        self.assertEqual(message_1.senders, [])
        self.assertEqual(message_1.send_type, None)
        self.assertEqual(message_1.cycle_time, None)
        self.assertEqual(len(message_1.signals), 2)
        self.assertEqual(message_1.comment, None)  # ToDo: 'Comment1'
        self.assertEqual(message_1.bus_name, None)

        signal_1 = message_1.signals[0]
        self.assertEqual(signal_1.name, 'Signal1')
        self.assertEqual(signal_1.start, 4)
        self.assertEqual(signal_1.length, 3)
        self.assertEqual(signal_1.receivers, [])
        self.assertEqual(signal_1.byte_order, 'big_endian')
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        # Signal scale, offset, minimum and maximum are not part of an
        # ECU extract it seems.
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0.0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comment, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        signal_2 = message_1.signals[1]
        self.assertEqual(signal_2.name, 'Signal5')
        self.assertEqual(signal_2.start, 16)
        self.assertEqual(signal_2.length, 32)
        self.assertEqual(signal_2.receivers, [])
        self.assertEqual(signal_2.byte_order, 'little_endian')
        self.assertEqual(signal_2.is_signed, False)
        self.assertEqual(signal_2.is_float, True)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, 0)
        self.assertEqual(signal_2.minimum, None)
        self.assertEqual(signal_2.maximum, None)
        self.assertEqual(signal_2.unit, None)
        self.assertEqual(signal_2.choices, None)
        self.assertEqual(signal_2.comment, None)
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

        message_2 = db.messages[1]
        self.assertEqual(message_2.frame_id, 6)
        self.assertEqual(message_2.is_extended_frame, True)
        self.assertEqual(message_2.is_fd, False)
        self.assertEqual(message_2.name, 'Message2')
        self.assertEqual(message_2.length, 7)
        self.assertEqual(message_2.senders, [])
        self.assertEqual(message_2.send_type, None)
        self.assertEqual(message_2.cycle_time, None)
        self.assertEqual(len(message_2.signals), 3)
        self.assertEqual(message_2.comment, None)
        self.assertEqual(message_2.bus_name, None)

        signal_1 = message_2.signals[0]
        self.assertEqual(signal_1.name, 'Signal3')
        self.assertEqual(signal_1.start, 6)
        self.assertEqual(signal_1.length, 2)
        self.assertEqual(signal_1.receivers, [])
        self.assertEqual(signal_1.byte_order, 'little_endian')
        self.assertEqual(signal_1.is_signed, False)
        self.assertEqual(signal_1.is_float, False)
        self.assertEqual(signal_1.scale, 1)
        self.assertEqual(signal_1.offset, 0)
        self.assertEqual(signal_1.minimum, None)
        self.assertEqual(signal_1.maximum, None)
        self.assertEqual(signal_1.unit, None)
        self.assertEqual(signal_1.choices, None)
        self.assertEqual(signal_1.comment, None)
        self.assertEqual(signal_1.is_multiplexer, False)
        self.assertEqual(signal_1.multiplexer_ids, None)

        signal_2 = message_2.signals[1]
        self.assertEqual(signal_2.name, 'Signal2')
        self.assertEqual(signal_2.start, 18)
        self.assertEqual(signal_2.length, 11)
        self.assertEqual(signal_2.receivers, [])
        self.assertEqual(signal_2.byte_order, 'little_endian')
        self.assertEqual(signal_2.is_signed, True)
        self.assertEqual(signal_2.is_float, False)
        self.assertEqual(signal_2.scale, 1)
        self.assertEqual(signal_2.offset, 0)
        self.assertEqual(signal_2.minimum, None)
        self.assertEqual(signal_2.maximum, None)
        self.assertEqual(signal_2.unit, None)
        self.assertEqual(signal_2.choices, None)
        # Signal comment is not part of an ECU extract it seems.
        self.assertEqual(signal_2.comment, None)
        self.assertEqual(signal_2.is_multiplexer, False)
        self.assertEqual(signal_2.multiplexer_ids, None)

        signal_3 = message_2.signals[2]
        self.assertEqual(signal_3.name, 'Signal4')
        self.assertEqual(signal_3.start, 30)
        self.assertEqual(signal_3.length, 4)
        self.assertEqual(signal_3.receivers, [])
        self.assertEqual(signal_3.byte_order, 'little_endian')
        self.assertEqual(signal_3.is_signed, False)
        self.assertEqual(signal_3.is_float, False)
        # Signal scale, offset, minimum, maximum and choices are not
        # part of an ECU extract it seems.
        self.assertEqual(signal_3.scale, 1)
        self.assertEqual(signal_3.offset, 0)
        self.assertEqual(signal_3.minimum, None)
        self.assertEqual(signal_3.maximum, None)
        self.assertEqual(signal_3.unit, None)
        self.assertEqual(signal_3.choices, None)
        self.assertEqual(signal_3.comment, None)
        self.assertEqual(signal_3.is_multiplexer, False)
        self.assertEqual(signal_3.multiplexer_ids, None)

        message_3 = db.messages[2]
        self.assertEqual(message_3.frame_id, 100)
        self.assertEqual(message_3.is_extended_frame, False)
        self.assertEqual(message_3.is_fd, False)
        self.assertEqual(message_3.name, 'Message3')
        self.assertEqual(message_3.length, 8)
        self.assertEqual(message_3.senders, [])
        self.assertEqual(message_3.send_type, None)
        self.assertEqual(message_3.cycle_time, None)
        self.assertEqual(len(message_3.signals), 0)
        self.assertEqual(message_3.comment, None)
        self.assertEqual(message_3.bus_name, None)

    def test_encode_mixed_signal(self):
        # cf issue #373
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')

        decoded_message = {
            'message1_SeqCounter': 123,
            'message1_CRC': 456,
            'signal1' : 0.0,
            'signal5' : 1e5,
            'signal6' : 'zero',
        }

        encoded_message = db.encode_message('Message1', decoded_message)

        self.assertEqual(encoded_message, b'{\x00\xc8\x01\x00\x00P\xc3G')

        decoded_message2 = db.decode_message('Message1', encoded_message)
        encoded_message2 = db.encode_message('Message1', decoded_message2)

        self.assertEqual(encoded_message2, encoded_message)

    def test_issue_138(self):
        """Test issue 138.

        """

        filename = 'tests/files/sym/issue_138.sym'

        with self.assertRaises(Error) as cm:
            cantools.database.load_file(filename)

        self.assertEqual(
            str(cm.exception),
            'SYM: "The signal M length 0 is not greater than 0 in message Status."')

    def test_multiple_senders(self):
        filename = 'tests/files/dbc/multiple_senders.dbc'
        db = cantools.database.load_file(filename)
        message = db.get_message_by_frame_id(1)
        self.assertEqual(message.senders, ['FOO', 'BAR', 'FIE'])
        self.assertIn('BO_ 1 ' + message.name + f': {message.length} FOO\r\n', db.as_dbc_string())
        self.assert_dbc_dump(db, filename)

    def test_issue_168_upper_case_file_extension(self):
        filename = 'tests/files/dbc/issue_168.DBC'
        db = cantools.database.load_file(filename)

        message = db.get_message_by_name('Foo')
        self.assertEqual(message.name, 'Foo')

    def test_issue_163_dbc_newlines(self):
        filename_in = 'tests/files/dbc/issue_163_newline.dbc'
        filename_dump = 'issue_163_newline_dump.dbc'

        db = cantools.database.load_file(filename_in)
        cantools.database.dump_file(db, filename_dump)

        with open(filename_dump, 'rb') as fin:
            dumped_content = fin.read()

        self.assertIn(b'\r\n', dumped_content)
        self.assertFalse(re.search(br'\r[^\n]', dumped_content))
        self.assertFalse(re.search(br'[^\r]\n', dumped_content))
        os.remove(filename_dump)

    def test_issue_167_long_names_from_scratch(self):
        """Test dbc export with mixed short and long symbol names. Create the
        database by code, i.e. start with an empty database object, add
        nodes, messages and signals, dump that to dbc format. Reload
        the dumped data and check that it matches the original data.

        """

        can = cantools.database.can
        db = cantools.database.Database(
            messages=[
                can.message.Message(
                    frame_id=1,
                    name='MSG456789_123456789_123456789_ABC',
                    length=8,
                    signals=[
                        can.signal.Signal(name='SIG456789_123456789_123456789_ABC',
                                          start=9,
                                          length=8)
                    ],
                    senders=['NODE56789_abcdefghi_ABCDEFGHI_XYZ']),
                can.message.Message(
                    frame_id=2,
                    name='MSG_short',
                    length=8,
                    signals=[
                        can.signal.Signal(name='SIG_short', start=1, length=8)
                    ],
                    senders=['NODE_short'])
            ],
            nodes=[
                can.node.Node('NODE_short', None),
                can.node.Node('NODE56789_abcdefghi_ABCDEFGHI_XYZ', None)
            ],
            version='')

        db.refresh()
        db = cantools.database.load_string(db.as_dbc_string())

        self.assertEqual(len(db.nodes), 2)
        self.assertEqual(db.nodes[0].name, 'NODE_short')
        self.assertEqual(db.nodes[1].name, 'NODE56789_abcdefghi_ABCDEFGHI_XYZ')

        self.assertEqual(len(db.messages), 2)

        message = db.messages[0]
        self.assertEqual(message.name, 'MSG456789_123456789_123456789_ABC')
        self.assertEqual(message.senders, ['NODE56789_abcdefghi_ABCDEFGHI_XYZ'])
        self.assertEqual(message.signals[0].name, 'SIG456789_123456789_123456789_ABC')

        message = db.messages[1]
        self.assertEqual(message.name, 'MSG_short')
        self.assertEqual(message.senders, ['NODE_short'])
        self.assertEqual(message.signals[0].name, 'SIG_short')

    def test_long_names_multiple_relations(self):
        """Test if long names are resolved correctly.

        """

        filename = 'tests/files/dbc/long_names_multiple_relations.dbc'
        filename_dumped = 'tests/files/dbc/long_names_multiple_relations_dumped.dbc'
        db = cantools.database.load_file(filename)
        self.assert_dbc_dump(db, filename_dumped)

    def test_dbc_shared_receiver_list_with_long_node_name(self):
        long_name = 'A' * 33
        receivers = [long_name]
        messages = [Message(i, f'Msg{i}', 1, [Signal('Data', 0, 8, receivers=receivers)])
                    for i in (1, 2)]
        db = cantools.database.Database(messages=messages,
                                        nodes=[cantools.database.Node(long_name)])
        reloaded = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        for message in reloaded.messages:
            self.assertEqual(message.signals[0].receivers, [long_name])
        self.assertEqual(receivers, [long_name])

    def test_long_node_references(self):
        short_name = 'PowertrainControlModuleWithAVery'
        long_name = short_name + 'LongName'
        dbc = f'''VERSION ""
BS_:
BU_: ECU Gateway
BO_ 101 GearData: 8 Gateway
 SG_ Gear : 0|8@1+ (1,0) [0|0] "" ECU
EV_ Mode: 0 [0|1] "" 0 1 DUMMY_NODE_VECTOR0 ECU,Gateway;
BA_DEF_ BU_ "SystemNodeLongSymbol" STRING ;
BA_DEF_REL_ BU_BO_REL_ "RxTimeout" INT 0 65535;
BA_DEF_DEF_ "SystemNodeLongSymbol" "";
BA_DEF_DEF_REL_ "RxTimeout" 0;
BA_ "SystemNodeLongSymbol" BU_ ECU "{long_name}";
BA_REL_ "RxTimeout" BU_BO_REL_ ECU 101 500;
'''
        db = cantools.database.load_string(dbc, 'dbc')
        for shorten, name in [(True, short_name), (False, long_name)]:
            dumped = db.as_dbc_string(shorten_long_names=shorten)
            self.assertIn(f'BU_: {name} Gateway', dumped)
            self.assertIn(f'BA_REL_ "RxTimeout" BU_BO_REL_ {name} 101 500;', dumped)
            self.assertIn(f'DUMMY_NODE_VECTOR0 {name},Gateway;', dumped)
            reloaded = cantools.database.load_string(dumped, 'dbc')
            relations = reloaded.dbc.relation_attributes.node_message_relations
            self.assertEqual(relations[101][long_name]['RxTimeout'].value, 500)
            self.assertEqual(reloaded.dbc.environment_variables['Mode'].access_nodes,
                             [long_name, 'Gateway'])

    def test_issue_784_ba_rel_uses_shortened_signal_name(self):
        """Test that BA_REL_ entries use the shortened signal name."""

        filename = 'tests/files/dbc/issue_784.dbc'
        db = cantools.database.load_file(filename)
        dumped = db.as_dbc_string()

        self.assertIn('BU_: ECU2_123456789012345678901234567 ECU1', dumped)
        self.assertIn(
            'BA_REL_ "SigTimeoutTime" BU_SG_REL_ '
            'ECU2_123456789012345678901234567 SG_ 82 '
            'signal_1_123456789012345678_0000 6000;',
            dumped)
        self.assertNotIn(
            'BA_REL_ "SigTimeoutTime" BU_SG_REL_ '
            'ECU2_123456789012345678901234567 SG_ 82 '
            'signal_1_12345678901234567890124 6000;',
            dumped)

    def test_dbc_long_multiplexer_name(self):
        """Test that the multiplexed signals of a multiplexer with a long
        name are decoded.

        """

        short_name = 'Multiplexer_123456789_123456789_'
        long_name = short_name + '123456789'
        dbc = f'''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 8 Node
 SG_ {short_name} M : 0|8@1+ (1,0) [0|255] "" Node
 SG_ A m1 : 8|8@1+ (1,0) [0|255] "" Node
 SG_ B m2 : 8|8@1+ (1,0) [0|255] "" Node
BA_DEF_ SG_ "SystemSignalLongSymbol" STRING ;
BA_DEF_DEF_ "SystemSignalLongSymbol" "";
BA_ "SystemSignalLongSymbol" SG_ 100 {short_name} "{long_name}";
'''
        mux_values = (f'SG_MUL_VAL_ 100 A {short_name} 1-1, 3-4;\n'
                      f'SG_MUL_VAL_ 100 B {short_name} 2-2;\n')

        # without and with extended multiplexing
        for extended, ids in [(False, [1]), (True, [1, 3, 4])]:
            db = cantools.database.load_string(
                dbc + (mux_values if extended else ''),
                database_format='dbc')
            dumped = db.as_dbc_string()
            self.assertEqual(
                f'SG_MUL_VAL_ 100 A {short_name} 1-1, 3-4;' in dumped,
                extended)

            for database in [db, cantools.database.load_string(dumped)]:
                message = database.messages[0]
                self.assertEqual(
                    message.get_signal_by_name('A').multiplexer_signal,
                    long_name)

                for mux_id in ids:
                    data = bytes([mux_id, 7]) + bytes(6)
                    decoded = message.decode(data)
                    self.assertEqual(decoded, {long_name: mux_id, 'A': 7})
                    self.assertEqual(message.encode(decoded), data)

    def test_dbc_long_nested_multiplexer_name(self):
        """Test that SG_MUL_VAL_ refers to shortened multiplexer names."""

        db = cantools.database.load_file('tests/files/dbc/multiplex_2.dbc')
        message = db.get_message_by_name('Extended')
        data = b'\x00\x00\x00\x00\x01\x00\x00\x00'
        expected = message.decode(data)
        self.assertEqual(message.get_signal_by_name('S2').multiplexer_signal, 'S1')

        long_name = 'S1' + 40 * '_'
        for signal in message.signals:
            if signal.name == 'S1':
                signal.name = long_name
            if signal.multiplexer_signal == 'S1':
                signal.multiplexer_signal = long_name
        db.refresh()
        expected[long_name] = expected.pop('S1')

        dumped = db.as_dbc_string()
        self.assertIn(f' S2 {long_name[:32]} 0-0;', dumped)

        message = cantools.database.load_string(dumped).get_message_by_name('Extended')
        self.assertEqual(message.decode(data), expected)

    def test_database_version(self):
        # default value if db created from scratch (map None to ''):
        db = cantools.database.Database()
        self.assertIsNone(db.version)
        self.assertTrue(db.as_dbc_string().startswith('VERSION ""'))

        # write access to version attribute
        my_version = "my_version"
        db.version = my_version
        self.assertTrue(db.as_dbc_string().startswith(f'VERSION "{my_version}"'))

    def test_dbc_modify_names(self):
        """Test that modified object names are dumped correctly to dbc.
        (Names with original length >32 and new length <= 32 chars)

        """

        filename_src = 'tests/files/dbc/mod_name_len_src.dbc'
        filename_dest = 'tests/files/dbc/mod_name_len_dest.dbc'
        db = cantools.database.load_file(filename_src)

        # Now change the names (to <= 32 chars), dump and readback again:
        db.messages[0].name = 'msg_now_short'
        db.messages[0].signals[0].name = 'sig_now_short'
        db.messages[0].senders[0] = 'node_now_short'
        db.nodes[0].name = 'node_now_short'
        db.refresh()

        self.assert_dbc_dump(db, filename_dest)

    def test_dbc_with_signal_groups(self):
        """Test that signal groups can be loaded and dumped.

        """

        # Read and dump.
        filename = 'tests/files/dbc/sig_groups.dbc'
        db = cantools.database.load_file(filename)

        message = db.get_message_by_name('SGMsg_m')
        self.assertEqual(len(message.signal_groups), 2)

        signal_group = message.signal_groups[0]
        self.assertEqual(signal_group.name, 'Sub2')
        self.assertEqual(signal_group.repetitions, 1)
        self.assertEqual(signal_group.signal_names, ['dupsig', 'subSig2_1'])

        signal_group = message.signal_groups[1]
        self.assertEqual(signal_group.name, 'sub1')
        self.assertEqual(signal_group.repetitions, 1)
        self.assertEqual(signal_group.signal_names,
                         ['dupsig', 'subSig1_2', 'subSig1_1'])

        self.assert_dbc_dump(db, filename)

        # Delete all signal groups.
        for message in db.messages:
            message.signal_groups = None

        filename = 'tests/files/dbc/sig_groups_del.dbc'
        self.assert_dbc_dump(db, filename)

        # Add one signal group to each message with all its signals.
        for message in db.messages[:-1]:
            message.signal_groups = [
                cantools.database.can.signal_group.SignalGroup(
                    message.name,
                    signal_names=[signal.name for signal in message.signals])
            ]

        # Create the last signal group with default values and update
        # it by changing its attributes.
        message = db.messages[-1]
        signal_group = cantools.database.can.signal_group.SignalGroup(
            'New_Signal_Group')
        signal_group.name = message.name
        signal_group.repetitions = 1
        signal_group.signal_names = [signal.name for signal in message.signals]
        message.signal_groups = [signal_group]

        filename = 'tests/files/dbc/sig_groups_out.dbc'
        self.assert_dbc_dump(db, filename)

    def test_dbc_issue_228_empty_signal_groups(self):
        filename = 'tests/files/dbc/issue_228.dbc'

        db = cantools.database.load_file(filename)
        message = db.get_message_by_name('SGMsg')
        signal_group = message.signal_groups[0]
        self.assertEqual(signal_group.name, 'Empty_Signal_Group')
        self.assertEqual(signal_group.repetitions, 1)
        self.assertEqual(signal_group.signal_names, [])

    def test_dbc_dump_signal_group_with_unknown_signal(self):
        db = cantools.database.load_string(
            'BO_ 1 Msg: 8 Vector__XXX\n'
            ' SG_ Sig : 0|8@1+ (1,0) [0|0] "" Vector__XXX\n'
            '\n'
            'SIG_GROUP_ 1 Group 1 : Sig Missing;\n',
            'dbc')

        db = cantools.database.load_string(db.as_dbc_string(), 'dbc')

        self.assertEqual(db.messages[0].signal_groups[0].signal_names, ['Sig'])

    def test_dbc_issue_199_more_than_11_bits_standard_frame_id(self):
        filename = 'tests/files/dbc/issue_199.dbc'

        with self.assertRaises(Error) as cm:
            cantools.database.load_file(filename)

        self.assertEqual(
            str(cm.exception),
            'DBC: "Standard frame id 0x10630000 is more than 11 bits in message '
            'DriverDoorStatus."')

    def test_dbc_issue_199_more_than_29_bits_extended_frame_id(self):
        filename = 'tests/files/dbc/issue_199_extended.dbc'

        with self.assertRaises(Error) as cm:
            cantools.database.load_file(filename)

        self.assertEqual(
            str(cm.exception),
            'DBC: "Extended frame id 0x7fffffff is more than 29 bits in message '
            'DriverDoorStatus."')

    def test_issue_207_tolerate_plus_in_dbc_sig_def(self):
        db = cantools.database.load_file('tests/files/dbc/issue_207_sig_plus.dbc')
        message = db.messages[0]

        for signal in message.signals:
            self.assertEqual(signal.minimum, -128)
            self.assertEqual(signal.maximum, 127)

    def test_issue_184_multiple_mux_values(self):
        db = cantools.database.load_file(
            'tests/files/dbc/issue_184_extended_mux_multiple_values.dbc')

        self.assertEqual(db.messages[0].signal_tree,
                         [
                             {
                                 'MUX': {
                                     0: ['muxed_0_3_4_5'],
                                     1: ['muxed_1'],
                                     2: ['muxed_2'],
                                     3: ['muxed_0_3_4_5'],
                                     4: ['muxed_0_3_4_5'],
                                     5: ['muxed_0_3_4_5']
                                 }
                             }
        ])

        self.assert_dbc_dump(
            db,
            'tests/files/dbc/issue_184_extended_mux_multiple_values_dumped.dbc')

    def test_dbc_BU_BO_REL(self):
        # Loading the file should not generate an exception
        cantools.database.load_file(
            'tests/files/dbc/BU_BO_REL_.dbc')

    def test_issue_184_independent_multiplexors(self):
        db = cantools.database.load_file(
            'tests/files/dbc/issue_184_extended_mux_independent_multiplexors.dbc')

        self.assertEqual(db.messages[0].signal_tree,
                         [
                             {
                                 'MUX_A': {
                                     0: ['muxed_A_0'],
                                     1: ['muxed_A_1']
                                 }
                             },
                             {
                                 'MUX_B': {
                                     1: ['muxed_B_1'],
                                     2: ['muxed_B_2']
                                 }
                             }
        ])

        self.assert_dbc_dump(
            db,
            'tests/files/dbc/issue_184_extended_mux_independent_multiplexors_dumped.dbc')

    def test_issue_184_cascaded_multiplexors(self):
        db = cantools.database.load_file(
            'tests/files/dbc/issue_184_extended_mux_cascaded.dbc')

        self.assertEqual(db.messages[0].signal_tree,
                         [
                             {
                                 'MUX_A': {
                                     1: ['muxed_A_1'],
                                     2: [
                                         {
                                             'muxed_A_2_MUX_B': {
                                                 0: ['muxed_B_0'],
                                                 1: ['muxed_B_1']
                                             }
                                         }
                                     ]
                                 }
                             }
        ])

        self.assert_dbc_dump(
            db,
            'tests/files/dbc/issue_184_extended_mux_cascaded_dumped.dbc')

        # a multiplexer which is itself multiplexed has both markers
        self.assertIn(' SG_ muxed_A_2_MUX_B m2M : ', db.as_dbc_string())

    def test_database_comment(self):
        filename = 'tests/files/dbc/bus_comment.dbc'
        db = cantools.database.load_file(filename)
        self.assertEqual(db.comment, 'SpecialRelease')
        self.assertIsNone(db.buses[0].comment)
        self.assert_dbc_dump(db, filename)

    @parameterized.expand([
        ('build', 'Generated from revision abc123'),
        ('quoted', 'Build "release"; revision abc123'),
        ('path', r'Generated on C:\build\agent'),
        ('multiline', 'Revision abc123\r\nBuild 42'),
        ('unicode', 'Generated by André'),
        ('empty', ''),
    ])
    def test_dbc_database_comment_round_trip(self, _name, comment):
        db = cantools.database.Database(comment=comment)
        dumped = db.as_dbc_string()
        loaded = cantools.database.load_string(dumped, database_format='dbc')
        self.assertEqual(loaded.comment, comment)
        self.assertEqual(loaded.buses, [])
        self.assertEqual(db.comment, comment)
        self.assertEqual(db.buses, [])
        self.assertEqual(loaded.as_dbc_string(), dumped)

    def test_database_comment_set_and_clear(self):
        db = cantools.database.Database()
        self.assertIsNone(db.comment)
        original = db.as_dbc_string()
        db.comment = 'Build 42'
        dumped = db.as_dbc_string()
        self.assertIn('CM_ "Build 42";', dumped)
        self.assertEqual(cantools.database.load_string(dumped, 'dbc').comment,
                         'Build 42')
        db.comment = None
        self.assertEqual(db.as_dbc_string(), original)
        self.assertIsNone(cantools.database.load_string(original, 'dbc').comment)

    def test_dbc_database_and_node_comments_are_separate(self):
        db = cantools.database.load_string(
            'VERSION ""\nBU_: ECU\n'
            'CM_ "Build 42";\nCM_ BU_ ECU "Node documentation";\n', 'dbc')
        self.assertEqual(db.comment, 'Build 42')
        self.assertEqual(db.nodes[0].comment, 'Node documentation')
        self.assertEqual(db.buses, [])
        reloaded = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual(reloaded.comment, 'Build 42')
        self.assertEqual(reloaded.nodes[0].comment, 'Node documentation')

    def test_dump_file_with_database_comment(self):
        db = cantools.database.Database(comment='Build 42')
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / 'build.dbc'
            cantools.database.dump_file(db, filename)
            self.assertEqual(filename.read_bytes(),
                             db.as_dbc_string().encode('cp1252'))
            self.assertEqual(cantools.database.load_file(filename).comment,
                             'Build 42')

    def test_database_comment_bare(self):
        # Global comments do not create a synthetic bus. Preserve CANdb++
        # concatenation of multiple unqualified CM_ entries.
        filename = 'tests/files/dbc/bus_comment_bare.dbc'
        expected = 'tests/files/dbc/bus_comment_bare_out.dbc'
        db = cantools.database.load_file(filename)
        self.assertEqual(db.comment, 'Comment1Comment2')
        self.assertEqual(db.buses, [])
        self.assert_dbc_dump(db, expected)

    def test_database_comment_import(self):
        db = cantools.database.Database(comment='Original')
        db.add_dbc_string('VERSION ""\nBU_:\n')
        self.assertEqual(db.comment, 'Original')
        db.add_dbc_string('VERSION ""\nBU_:\nCM_ "Incoming";\n')
        self.assertEqual(db.comment, 'Incoming')
        db.add_dbc_string('VERSION ""\nBU_:\nCM_ "";\n')
        self.assertEqual(db.comment, '')

    def test_relation_attributes(self):
        filename = 'tests/files/dbc/relation_attributes.dbc'
        db = cantools.database.load_file(filename)
        for signal_map in db.dbc.relation_attributes.node_signal_relations.values():
            if 'signal_1' in signal_map:
                rel_attributes = signal_map['signal_1']['ECU2']
                first_timeout_attr = rel_attributes['SigFirstTimeoutTime']
                timeout_attr = rel_attributes['SigTimeoutTime']
                self.assertEqual(first_timeout_attr.value, 24000)
                self.assertEqual(timeout_attr.value, 6000)
                break
        self.assert_dbc_dump(db, filename)

    def test_relation_message_attributes(self):
        filename = 'tests/files/dbc/BU_BO_REL_Message.dbc'
        db = cantools.database.load_file(filename)
        for node_map in db.dbc.relation_attributes.node_message_relations.values():
            rel_attributes = node_map['ECU1']
            msg_attr = rel_attributes['MsgProject']
            self.assertEqual(msg_attr.value, 2)
            break
        self.assert_dbc_dump(db, filename)

    def test_relation_environment_variable_attributes(self):
        filename = 'tests/files/dbc/BU_EV_REL_.dbc'
        db = cantools.database.load_file(filename)
        definition = db.dbc.relation_attribute_definitions[
            'ControlUnitEnvVarAttr']
        self.assertEqual(definition.kind, 'BU_EV_REL_')
        self.assertEqual(definition.type_name, 'STRING')
        self.assertEqual(definition.default_value, 'MyVar')
        self.assert_dbc_dump(db, filename)

    def test_message_receivers_reparse_legacy_cache(self):
        filename = 'tests/files/dbc/motohawk.dbc'
        legacy = cantools.database.load_file(filename)
        del legacy.messages[0]._receivers
        legacy_key = ('dbc', 'cp1252', None, False, True,
                      cantools.database.utils.sort_signals_by_start_bit,
                      filename, os.path.getmtime(filename), 'database-comments')
        with cantools.database.diskcache.Cache(self.cache_dir) as cache:
            cache[legacy_key] = legacy
        db = cantools.database.load_file(filename, cache_dir=self.cache_dir)
        self.assertEqual(db.messages[0].receivers, {'FOO', 'PCM1'})

    def test_database_comment_reparses_legacy_cache(self):
        filename = 'tests/files/dbc/bus_comment.dbc'
        legacy = cantools.database.load_file(filename)
        del legacy._comments
        legacy.buses[:] = [cantools.database.Bus('Network_A',
                                                 comment='SpecialRelease')]
        # Exact pre-migration cache key: objects stored here have global
        # comments on Bus and no Database._comments field.
        legacy_key = ('dbc', 'cp1252', None, False, True,
                      cantools.database.utils.sort_signals_by_start_bit,
                      filename, os.path.getmtime(filename))
        with cantools.database.diskcache.Cache(self.cache_dir) as cache:
            cache[legacy_key] = legacy
        with unittest.mock.patch.object(cantools.database, 'load',
                                         wraps=cantools.database.load) as load:
            db = cantools.database.load_file(filename, cache_dir=self.cache_dir)
            self.assertEqual(db.comment, 'SpecialRelease')
            self.assertIsNone(db.buses[0].comment)
            self.assertIn('CM_ "SpecialRelease";', db.as_dbc_string())
            cached = cantools.database.load_file(filename, cache_dir=self.cache_dir)
            self.assertEqual(cached.comment, 'SpecialRelease')
            self.assertEqual(load.call_count, 1)

    def test_kcd_document_comment_reparses_legacy_cache(self):
        filename = 'tests/files/kcd/tester.kcd'
        legacy = cantools.database.load_file(filename)
        legacy.comment = None
        legacy_key = ('kcd', 'utf-8', None, False, True,
                      cantools.database.utils.sort_signals_by_start_bit,
                      filename, os.path.getmtime(filename), 'database-comments')
        with cantools.database.diskcache.Cache(self.cache_dir) as cache:
            cache[legacy_key] = legacy
        with unittest.mock.patch.object(cantools.database, 'load',
                                        wraps=cantools.database.load) as load:
            for _ in range(2):
                db = cantools.database.load_file(filename, cache_dir=self.cache_dir)
                self.assertEqual(db.comment, '\n    Simulator.\n  ')
            self.assertEqual(load.call_count, 1)

    def test_cache_distinguishes_relative_paths_in_different_directories(self):
        cache_dir = os.path.abspath(self.cache_dir)
        with tempfile.TemporaryDirectory() as root:
            for name in ('Engine', 'Gearbox'):
                directory = Path(root) / name
                directory.mkdir()
                with chdir(directory):
                    filename = 'network.dbc'
                    Path(filename).write_text(f'BO_ 1 {name}: 8 ECU\n', encoding='ascii')
                    os.utime(filename, (1700000000, 1700000000))

                    db = cantools.database.load_file(filename, cache_dir=cache_dir)
                    self.assertEqual(db.messages[0].name, name)

    def test_cache_prune_choices(self):
        filename = 'tests/files/dbc/socialledge.dbc'
        db = cantools.database.load_file(filename, prune_choices=False, cache_dir=self.cache_dir)
        msg = db.get_message_by_name('DRIVER_HEARTBEAT')
        sig = msg.signals[0]

        self.assertEqual(sig.choices[0], 'DRIVER_HEARTBEAT_cmd_NOOP')
        self.assertEqual(sig.choices[1], 'DRIVER_HEARTBEAT_cmd_SYNC')
        self.assertEqual(sig.choices[2], 'DRIVER_HEARTBEAT_cmd_REBOOT')

    def test_encode_pruned_choices(self):
        db = cantools.database.load_file('tests/files/dbc/socialledge.dbc',
                                         prune_choices=True)
        msg = db.get_message_by_name('DRIVER_HEARTBEAT')

        self.assertEqual(msg.decode(b'\x01'), {'DRIVER_HEARTBEAT_cmd': 'SYNC'})
        self.assertEqual(msg.encode({'DRIVER_HEARTBEAT_cmd': 'SYNC'}), b'\x01')

    def test_prune_shared_choices(self):
        # Signals of a SYM file that use the same enum share its choices.
        db = cantools.database.load_string(
            'FormatVersion=6.0 // Do not edit this line!\n'
            'Title="Test"\n'
            '{ENUMS}\n'
            'Enum=Status(1="Msg_Sig_U32_Not_Available")\n'
            '{SIGNALS}\n'
            'Sig=Signal1 unsigned 8 /e:Status\n'
            'Sig=Signal2 unsigned 8 /e:Status\n'
            '{SEND}\n'
            '[Message1]\n'
            'ID=001h\n'
            'Len=2\n'
            'Sig=Signal1 0\n'
            'Sig=Signal2 8\n',
            database_format='sym',
            prune_choices=True)
        msg = db.get_message_by_name('Message1')
        values = {'Signal1': 'Not_Available', 'Signal2': 'Not_Available'}

        self.assertEqual(msg.decode(b'\x01\x01'), values)
        self.assertEqual(msg.encode(values), b'\x01\x01')

    @unittest.mock.patch.dict(os.environ, {'CANTOOLS_CACHE_DIR': 'tests/cache_dir'})
    def test_cache_env_var(self):
        cache_dir_path = Path(__file__).parent / "cache_dir"

        # delete existing
        if cache_dir_path.exists():
            shutil.rmtree(cache_dir_path)

        # load database
        cantools.database.load_file('tests/files/dbc/motohawk.dbc')

        # ensure that cache was created
        self.assertTrue((cache_dir_path / 'cache.db').exists())

        # cleanup
        if cache_dir_path.exists():
            shutil.rmtree(cache_dir_path)

    def test_cache_warning_when_diskcache_unavailable(self):
        with unittest.mock.patch.object(cantools.database, '_DISKCACHE_AVAILABLE', False):
            with self.assertWarns(UserWarning) as cm:
                cantools.database.load_file(
                    'tests/files/dbc/motohawk.dbc',
                    cache_dir=self.cache_dir,
                )
            self.assertIn('diskcache', str(cm.warning))
        self.assertFalse(os.path.exists(self.cache_dir))

    def test_sort_signals_by_name(self):
        filename = 'tests/files/dbc/vehicle.dbc'
        def sort_signals(signals):
            return sorted(signals, key=lambda sig: sig.name)
        db = cantools.database.load_file(filename, sort_signals=sort_signals)
        msg = db.get_message_by_name('RT_DL1MK3_GPS_Speed')

        expected_signal_names = [
            'Accuracy_GPS_Speed',
            'GPS_Speed_2D',
            'GPS_Speed_3D',
            'Validity_GPS_Speed_2D',
            'Validity_GPS_Speed_3D',
        ]

        actual_signal_names = [sig.name for sig in msg.signals]

        self.assertEqual(actual_signal_names, expected_signal_names)

    def test_dont_sort_signals(self):
        filename = 'tests/files/dbc/vehicle.dbc'
        db = cantools.database.load_file(filename, sort_signals=None)
        msg = db.get_message_by_name('RT_DL1MK3_GPS_Speed')

        expected_signal_names = [
            'GPS_Speed_3D',
            'GPS_Speed_2D',
            'Accuracy_GPS_Speed',
            'Validity_GPS_Speed_3D',
            'Validity_GPS_Speed_2D',
        ]

        actual_signal_names = [sig.name for sig in msg.signals]

        self.assertEqual(actual_signal_names, expected_signal_names)

    def test_default_sort_signals(self):
        filename = 'tests/files/dbc/vehicle.dbc'
        db = cantools.database.load_file(filename)
        msg = db.get_message_by_name('RT_DL1MK3_GPS_Speed')

        expected_signal_names = [
            'Validity_GPS_Speed_2D',
            'Validity_GPS_Speed_3D',
            'Accuracy_GPS_Speed',
            'GPS_Speed_2D',
            'GPS_Speed_3D',
        ]

        actual_signal_names = [sig.name for sig in msg.signals]

        self.assertEqual(actual_signal_names, expected_signal_names)

    def test_dbc_sort_attribute_signals(self):
        filename = 'tests/files/dbc/vehicle.dbc'
        db = cantools.database.load_file(filename)
        msg = db.get_message_by_name('RT_SB_INS_Attitude')

        def get_value_defs(msg, db_dump: str):
            # eg: VAL_ 2304273698 Validity_Roll 1 "Valid" 0 "Invalid" ;
            # extract the Validity_Roll part
            frame_id = msg.frame_id
            if msg.is_extended_frame:
                frame_id |= 0x80000000
            prefix = f'VAL_ {frame_id}'
            defs = filter(lambda x: x.startswith(prefix), db_dump.split('\r\n'))

            return [line.split(' ')[2] for line in defs]

        expected_order = [
            'Validity_Roll',
            'Validity_Pitch',
            'Validity_Yaw',
        ]

        actual_order = get_value_defs(msg, db.as_dbc_string())
        self.assertEqual(actual_order, expected_order)

        expected_order = [
            'Validity_Pitch',
            'Validity_Roll',
            'Validity_Yaw',
        ]

        dump = db.as_dbc_string(sort_attribute_signals=sort_signals_by_name)
        actual_order = get_value_defs(msg, dump)
        self.assertEqual(actual_order, expected_order)

    def test_dbc_sort_attributes(self):
        filename = 'tests/files/dbc/attributes.dbc'
        db = cantools.database.load_file(filename)

        def attributes_from_dump(dump: str):
            dump = dump.split('\r\n')
            return [line.split(' ')[1].strip('"') for line in dump if line.startswith('BA_ ')]

        expected_order = [
            'TheNetworkAttribute',
            'BusType',
            'TheNodeAttribute',
            'TheFloatAttribute',
            'TheHexAttribute',
            'GenMsgSendType',
            'GenMsgCycleTime',
            'TheSignalStringAttribute',
            'GenSigSendType',
            'GenSigSendType',
        ]

        dump = db.as_dbc_string()
        actual_order = attributes_from_dump(dump)

        self.assertEqual(actual_order, expected_order)

        expected_order = [
            'BusType',
            'GenMsgCycleTime',
            'GenMsgSendType',
            'GenSigSendType',
            'GenSigSendType',
            'TheFloatAttribute',
            'TheHexAttribute',
            'TheNetworkAttribute',
            'TheNodeAttribute',
            'TheSignalStringAttribute',
        ]

        def sort_attributes_by_name(attributes):
            return sorted(attributes, key = lambda x: x[1].name)

        dump = db.as_dbc_string(sort_attributes=sort_attributes_by_name)
        actual_order = attributes_from_dump(dump)

        self.assertEqual(actual_order, expected_order)

    def test_dbc_sort_choices(self):
        filename = 'tests/files/dbc/vehicle.dbc'
        db = cantools.database.load_file(filename)
        msg = db.get_message_by_name('RT_SB_GPS_Status')
        sig = msg.get_signal_by_name('RTK_Status')

        expected_value_order = [4, 3, 2, 1, 0]
        actual_value_order = list(sig.choices.keys())

        self.assertEqual(actual_value_order, expected_value_order)

        db = cantools.database.load_string(db.as_dbc_string(
            sort_choices=sort_choices_by_value
        ), 'dbc')
        msg = db.get_message_by_name('RT_SB_GPS_Status')
        sig = msg.get_signal_by_name('RTK_Status')

        expected_value_order = [0, 1, 2, 3, 4]
        actual_value_order = list(sig.choices.keys())

        self.assertEqual(actual_value_order, expected_value_order)

    def test_dbc_shorten_long_names(self):
        filename = 'tests/files/dbc/long_names.dbc'
        db = cantools.database.load_file(filename)

        normal_output = db.as_dbc_string()

        self.assertIn('BA_ "SystemSignalLongSymbol"', normal_output)

        long_output = db.as_dbc_string(shorten_long_names=False)

        self.assertNotIn('BA_ "SystemSignalLongSymbol"', long_output)

    def test_dbc_remove_special_chars(self):
        can = cantools.database.can
        db = cantools.database.Database(
            messages=[
                can.message.Message(
                    frame_id=1,
                    name='ValidMessageName',
                    length=8,
                    signals=[
                        can.signal.Signal(name='valid_signal_name',
                                          start=0,
                                          length=8),
                        can.signal.Signal(name='Invalid Signal Name',
                                          start=9,
                                          length=8)
                    ],
                    signal_groups=[
                        can.signal_group.SignalGroup(name='VALIDSIGNALGROUPNAME',
                                                     signal_names=['valid_signal_name', 'Invalid Signal Name'])
                    ],
                    senders=['ValidNodeName']),
                can.message.Message(
                    frame_id=2,
                    name='Invalid Message Name',
                    length=8,
                    signals=[
                        can.signal.Signal(name='Special Chars="$%&/\'!?^',
                                          start=0,
                                          length=8),
                        can.signal.Signal(name='([{Brackets}])',
                                          start=9,
                                          length=8),
                        can.signal.Signal(name='13StartsWithNumber',
                                          start=18,
                                          length=8),
                        can.signal.Signal(name='_5StartsWith_',
                                          start=27,
                                          length=8)
                    ],
                    signal_groups=[
                        can.signal_group.SignalGroup(name='iNvAlId SiGnaL gRoUp NaMe',
                                                     signal_names=['([{Brackets}])', '13StartsWithNumber'])
                    ],
                    senders=['Invalid Node Name'])
            ],
            nodes=[
                can.node.Node('ValidNodeName', None),
                can.node.Node('Invalid Node Name', None)
            ],
            version='')

        db.refresh()
        db = cantools.database.load_string(db.as_dbc_string(), 'dbc')

        self.assertEqual(len(db.nodes), 2)
        self.assertEqual(db.nodes[0].name, 'ValidNodeName')
        self.assertEqual(db.nodes[1].name, 'Invalid_Node_Name')

        self.assertEqual(len(db.messages), 2)

        message = db.messages[0]
        self.assertEqual(message.name, 'ValidMessageName')
        self.assertEqual(message.senders, ['ValidNodeName'])
        self.assertEqual(message.signals[0].name, 'valid_signal_name')
        self.assertEqual(message.signals[1].name, 'Invalid_Signal_Name')

        signal_group = message.signal_groups[0]
        self.assertEqual(signal_group.name, 'VALIDSIGNALGROUPNAME')
        self.assertEqual(signal_group.signal_names[0], 'valid_signal_name')
        self.assertEqual(signal_group.signal_names[1], 'Invalid_Signal_Name')

        message = db.messages[1]
        self.assertEqual(message.name, 'Invalid_Message_Name')
        self.assertEqual(message.senders, ['Invalid_Node_Name'])
        self.assertEqual(message.signals[0].name, 'Special_Chars__________')
        self.assertEqual(message.signals[1].name, '___Brackets___')
        self.assertEqual(message.signals[2].name, '_13StartsWithNumber')
        self.assertEqual(message.signals[3].name, '_5StartsWith_')

        signal_group = message.signal_groups[0]
        self.assertEqual(signal_group.name, 'iNvAlId_SiGnaL_gRoUp_NaMe')
        self.assertEqual(signal_group.signal_names[0], '___Brackets___')
        self.assertEqual(signal_group.signal_names[1], '_13StartsWithNumber')

    def test_dbc_remove_special_chars_special_chars_sym(self):
        # S/ and S= both sanitize to S_; keep them distinct so the DBC loads back.
        db = cantools.database.load_file('tests/files/sym/special-chars-6.0.sym')

        for shorten in (True, False):
            with self.subTest(shorten_long_names=shorten):
                dbc_text = db.as_dbc_string(shorten_long_names=shorten)
                self.assertNotIn('SystemSignalLongSymbol', dbc_text)

                reloaded = cantools.database.load_string(dbc_text, 'dbc')
                message = reloaded.get_message_by_name('A___')
                self.assertEqual(
                    [signal.name for signal in message.signals],
                    ['A_B', 'S_', 'S__2', 'S_SEND_', 'a_b', 'Variable1'])

                sig_slash = message.get_signal_by_name('S_')
                self.assertEqual((sig_slash.offset, sig_slash.unit, sig_slash.comment),
                                 (0, '/', '/'))
                sig_eq = message.get_signal_by_name('S__2')
                self.assertEqual((sig_eq.offset, sig_eq.unit, sig_eq.comment),
                                 (-55, '=', '='))

    def test_dbc_remove_special_chars_collisions(self):
        can = cantools.database.can
        long_prefix = 'S' * 32
        db = cantools.database.Database(
            messages=[
                can.message.Message(
                    frame_id=1,
                    name='Msg/',
                    length=8,
                    signals=[
                        can.signal.Signal(name='S/', start=0, length=8, receivers=['ECU-1']),
                        can.signal.Signal(name='S=', start=8, length=8, receivers=['ECU_1']),
                        can.signal.Signal(name='S_', start=16, length=8, receivers=['ECU.1']),
                        can.signal.Signal(name='S__2', start=24, length=8),
                    ],
                    signal_groups=[
                        can.signal_group.SignalGroup(name='Grp/', signal_names=['S/', 'S=']),
                        can.signal_group.SignalGroup(name='Grp=', signal_names=['S_', 'S__2']),
                    ],
                    senders=['ECU-1']),
                can.message.Message(
                    frame_id=2,
                    name='Msg=',
                    length=8,
                    signals=[
                        can.signal.Signal(name=f'{long_prefix}/', start=0, length=8),
                        can.signal.Signal(name=f'{long_prefix}=', start=8, length=8),
                    ],
                    senders=['ECU_1']),
                can.message.Message(
                    frame_id=3,
                    name='Msg_',
                    length=8,
                    signals=[can.signal.Signal(name='Plain', start=0, length=8)],
                    senders=['ECU.1']),
            ],
            nodes=[
                can.node.Node('ECU-1', None),
                can.node.Node('ECU_1', None),
                can.node.Node('ECU.1', None),
            ],
            version='')

        for shorten in (True, False):
            with self.subTest(shorten_long_names=shorten):
                reloaded = cantools.database.load_string(
                    db.as_dbc_string(shorten_long_names=shorten), 'dbc')

                self.assertEqual([node.name for node in reloaded.nodes],
                                 ['ECU_1_2', 'ECU_1', 'ECU_1_3'])
                self.assertEqual([msg.name for msg in reloaded.messages],
                                 ['Msg__2', 'Msg__3', 'Msg_'])

                msg1 = reloaded.get_message_by_name('Msg__2')
                self.assertEqual(msg1.senders, ['ECU_1_2'])
                self.assertEqual([sig.name for sig in msg1.signals],
                                 ['S__3', 'S__4', 'S_', 'S__2'])
                self.assertEqual(msg1.get_signal_by_name('S__3').receivers, ['ECU_1_2'])
                self.assertEqual(msg1.get_signal_by_name('S__4').receivers, ['ECU_1'])
                self.assertEqual(msg1.get_signal_by_name('S_').receivers, ['ECU_1_3'])
                self.assertEqual([(sg.name, sg.signal_names) for sg in msg1.signal_groups],
                                 [('Grp_', ['S__3', 'S__4']), ('Grp__2', ['S_', 'S__2'])])

                msg2 = reloaded.get_message_by_name('Msg__3')
                self.assertEqual(msg2.senders, ['ECU_1'])
                self.assertEqual([sig.name for sig in msg2.signals],
                                 [f'{long_prefix}_', f'{long_prefix}__2'])

                msg3 = reloaded.get_message_by_name('Msg_')
                self.assertEqual(msg3.senders, ['ECU_1_3'])

    def test_dbc_remove_special_chars_multiplexer_signal(self):
        can = cantools.database.can
        db = cantools.database.Database(
            messages=[
                can.message.Message(
                    frame_id=1,
                    name='ExtMux',
                    length=8,
                    signals=[
                        can.signal.Signal(name='Mux/', start=0, length=8, is_multiplexer=True),
                        can.signal.Signal(name='Mux=', start=8, length=8,
                                          is_multiplexer=True,
                                          multiplexer_ids=[1],
                                          multiplexer_signal='Mux/'),
                        can.signal.Signal(name='Sig-1', start=16, length=8,
                                          multiplexer_ids=[2],
                                          multiplexer_signal='Mux='),
                    ])
            ],
            version='')

        reloaded = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        message = reloaded.get_message_by_name('ExtMux')
        self.assertEqual(message.signal_tree, [{'Mux_': {1: [{'Mux__2': {2: ['Sig_1']}}]}}])

    def test_dbc_remove_special_chars_non_ascii(self):
        can = cantools.database.can
        db = cantools.database.Database(
            messages=[
                can.message.Message(
                    frame_id=1,
                    name='Größe',
                    length=8,
                    signals=[can.signal.Signal(name='Höhe', start=0, length=8, receivers=['Nöde'])],
                    senders=['Nöde'])
            ],
            nodes=[can.node.Node('Nöde', None)],
            version='')

        reloaded = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual([node.name for node in reloaded.nodes], ['N_de'])
        message = reloaded.get_message_by_name('Gr__e')
        self.assertEqual(message.senders, ['N_de'])
        self.assertEqual(message.signals[0].name, 'H_he')
        self.assertEqual(message.signals[0].receivers, ['N_de'])

    def test_dbc_remove_special_chars_empty_name(self):
        can = cantools.database.can
        db = cantools.database.Database(
            messages=[
                can.message.Message(
                    frame_id=1,
                    name='',
                    length=8,
                    signals=[
                        can.signal.Signal(name='', start=0, length=8, receivers=['']),
                        can.signal.Signal(name='_', start=8, length=8, receivers=['_']),
                    ],
                    senders=[''])
            ],
            nodes=[can.node.Node('', None), can.node.Node('_', None)],
            version='')

        reloaded = cantools.database.load_string(db.as_dbc_string(), 'dbc')
        self.assertEqual([node.name for node in reloaded.nodes], ['__2', '_'])
        message = reloaded.get_message_by_name('_')
        self.assertEqual(message.senders, ['__2'])
        self.assertEqual([sig.name for sig in message.signals], ['__2', '_'])
        self.assertEqual(message.get_signal_by_name('__2').receivers, ['__2'])
        self.assertEqual(message.get_signal_by_name('_').receivers, ['_'])

    def test_dbc_remove_special_chars_relation_attributes_and_envvars(self):
        can = cantools.database.can
        dbc_fmt = can.formats.dbc
        long_prefix = 'S' * 32
        msg_rel_def = dbc_fmt.DbcAttributeDefinition(
            name='MsgRelAttr',
            default_value=0,
            kind='BU_BO_REL_',
            type_name='INT',
            minimum=0,
            maximum=100)
        sig_rel_def = dbc_fmt.DbcAttributeDefinition(
            name='SigRelAttr',
            default_value=0,
            kind='BU_SG_REL_',
            type_name='INT',
            minimum=0,
            maximum=100)
        relation_attributes = dbc_loader.DbcRelationAttributes(
            node_message_relations=OrderedDict([
                (1, OrderedDict([
                    ('ECU-1', OrderedDict([('MsgRelAttr', dbc_fmt.DbcAttribute(11, msg_rel_def))])),
                    ('ECU_1', OrderedDict([('MsgRelAttr', dbc_fmt.DbcAttribute(22, msg_rel_def))])),
                    ('ECU.1', OrderedDict([('MsgRelAttr', dbc_fmt.DbcAttribute(33, msg_rel_def))])),
                ])),
            ]),
            node_signal_relations=OrderedDict([
                (1, OrderedDict([
                    ('S/', OrderedDict([
                        ('ECU-1', OrderedDict([('SigRelAttr', dbc_fmt.DbcAttribute(1, sig_rel_def))])),
                    ])),
                    ('S=', OrderedDict([
                        ('ECU_1', OrderedDict([('SigRelAttr', dbc_fmt.DbcAttribute(2, sig_rel_def))])),
                    ])),
                    (f'{long_prefix}/', OrderedDict([
                        ('ECU.1', OrderedDict([('SigRelAttr', dbc_fmt.DbcAttribute(3, sig_rel_def))])),
                    ])),
                    (f'{long_prefix}=', OrderedDict([
                        ('ECU-1', OrderedDict([('SigRelAttr', dbc_fmt.DbcAttribute(4, sig_rel_def))])),
                    ])),
                ])),
            ]))
        envvar = dbc_fmt.DbcEnvironmentVariable(
            name='EnvTest',
            env_type=0,
            minimum=0,
            maximum=10,
            unit='',
            initial_value=0,
            env_id=1,
            access_type='DUMMY_NODE_VECTOR0',
            access_nodes=['ECU-1', 'ECU_1', 'ECU.1'],
            comment=None,
            data_size=None,
            dbc_specifics=dbc_fmt.DbcSpecifics())
        dbc_specifics = dbc_fmt.DbcSpecifics(
            environment_variables=OrderedDict([('EnvTest', envvar)]),
            relation_attributes=relation_attributes,
            relation_attribute_definitions=OrderedDict([
                ('MsgRelAttr', msg_rel_def),
                ('SigRelAttr', sig_rel_def),
            ]))
        db = cantools.database.Database(
            messages=[
                can.message.Message(
                    frame_id=1,
                    name='RelMsg',
                    length=8,
                    signals=[
                        can.signal.Signal(name='S/', start=0, length=8, receivers=['ECU-1']),
                        can.signal.Signal(name='S=', start=8, length=8, receivers=['ECU_1']),
                        can.signal.Signal(name=f'{long_prefix}/', start=16, length=8, receivers=['ECU.1']),
                        can.signal.Signal(name=f'{long_prefix}=', start=24, length=8, receivers=['ECU-1']),
                    ],
                    senders=['ECU-1']),
            ],
            nodes=[
                can.node.Node('ECU-1', None),
                can.node.Node('ECU_1', None),
                can.node.Node('ECU.1', None),
            ],
            dbc_specifics=dbc_specifics,
            version='')

        for shorten in (True, False):
            with self.subTest(shorten_long_names=shorten):
                reloaded = cantools.database.load_string(
                    db.as_dbc_string(shorten_long_names=shorten), 'dbc')

                rel = reloaded.dbc.relation_attributes
                self.assertIsNotNone(rel)
                self.assertEqual(
                    {node: attrs['MsgRelAttr'].value
                     for node, attrs in rel.node_message_relations[1].items()},
                    {'ECU_1_2': 11, 'ECU_1': 22, 'ECU_1_3': 33})
                self.assertEqual(
                    {sig: {node: attrs['SigRelAttr'].value for node, attrs in nodes.items()}
                     for sig, nodes in rel.node_signal_relations[1].items()},
                    {
                        'S_': {'ECU_1_2': 1},
                        'S__2': {'ECU_1': 2},
                        f'{long_prefix}_': {'ECU_1_3': 3},
                        f'{long_prefix}__2': {'ECU_1_2': 4},
                    })
                self.assertEqual(
                    reloaded.dbc.environment_variables['EnvTest'].access_nodes,
                    ['ECU_1_2', 'ECU_1', 'ECU_1_3'])

    def test_fd_frames_from_arxml_dump_to_dbc(self):
        # The ARXML database has no DBC "BusType" attribute, but its
        # CAN FD frames must stay CAN FD in the written DBC file.
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')
        fd_messages = [message.name for message in db.messages if message.is_fd]
        self.assertEqual(fd_messages,
                         ['MultiplexedMessage', 'Message1', 'Message2'])

        dumped = cantools.database.load_string(db.as_dbc_string(), 'dbc')

        for message in db.messages:
            self.assertEqual(dumped.get_message_by_name(message.name).is_fd,
                             message.is_fd,
                             message.name)

    def test_fd_dbc_without_bus_type_dumps_no_new_definitions(self):
        # A DBC file marks its CAN FD frames with "VFrameFormat" and need
        # not define "BusType" or "CANFD_BRS". Dumping it must not add
        # definitions that the source did not have.
        with open('tests/files/dbc/fd_test.dbc') as fin:
            source = ''.join(line for line in fin
                             if 'BusType' not in line and 'CANFD_BRS' not in line)

        db = cantools.database.load_string(source, 'dbc')
        self.assertTrue(db.get_message_by_name('TestMsg_FDStd').is_fd)

        self.assertNotIn('CANFD_BRS', db.as_dbc_string())

    def test_fd_dbc_dump_after_clearing_fd(self):
        # A message loaded as CAN FD that is changed to classic CAN must
        # not keep its old "VFrameFormat" value in the written DBC file.
        db = cantools.database.load_file('tests/files/dbc/fd_test.dbc')
        db.get_message_by_name('TestMsg_FDStd').is_fd = False

        dumped = cantools.database.load_string(db.as_dbc_string(), 'dbc')

        for message in db.messages:
            self.assertEqual(dumped.get_message_by_name(message.name).is_fd,
                             message.is_fd,
                             message.name)

    def test_dbc_dump_keeps_loaded_reserved_frame_format(self):
        # Only a loaded frame format is rewritten from the message; a value
        # such as "reserved" carries information the message cannot hold.
        db = cantools.database.load_string(
            'VERSION ""\n'
            'NS_ :\n'
            'BS_:\n'
            'BU_: N\n'
            'BO_ 291 M1: 8 N\n'
            ' SG_ S : 0|8@1+ (1,0) [0|0] "" N\n'
            'BA_DEF_ BO_ "VFrameFormat" ENUM "StandardCAN","ExtendedCAN",'
            '"reserved","J1939PG";\n'
            'BA_DEF_DEF_ "VFrameFormat" "StandardCAN";\n'
            'BA_ "VFrameFormat" BO_ 291 2;\n',
            'dbc')

        self.assertIn('BA_ "VFrameFormat" BO_ 291 2;', db.as_dbc_string())

    def test_fd_dbc_dump_with_classic_frame_format_choices(self):
        # A DBC whose "VFrameFormat" enumeration has no CAN FD choices
        # (e.g. the classic CANdb++ template) must still keep CAN FD frames.
        for loaded_choices, bus_type in (
                (['StandardCAN', 'ExtendedCAN', 'reserved', 'J1939PG'], 'CAN'),
                (['StandardCAN', 'ExtendedCAN', 'reserved', 'J1939PG'], 'CAN FD'),
                (['StandardCAN', 'ExtendedCAN', 'J1939PG'], 'CAN')):
            with self.subTest(loaded_choices=loaded_choices, bus_type=bus_type):
                db = cantools.database.load_string(
                    'VERSION ""\n'
                    'NS_ :\n'
                    'BS_:\n'
                    'BU_: N\n'
                    'BO_ 291 M1: 8 N\n'
                    ' SG_ S : 0|8@1+ (1,0) [0|0] "" N\n'
                    'BO_ 2147484196 M2: 8 N\n'
                    ' SG_ S : 0|8@1+ (1,0) [0|0] "" N\n'
                    'BA_DEF_ "BusType" STRING ;\n'
                    'BA_DEF_ BO_ "VFrameFormat" ENUM '
                    + ','.join(f'"{choice}"' for choice in loaded_choices) + ';\n'
                    'BA_DEF_DEF_ "BusType" "";\n'
                    'BA_DEF_DEF_ "VFrameFormat" "StandardCAN";\n'
                    f'BA_ "BusType" "{bus_type}";\n'
                    'BA_ "VFrameFormat" BO_ 2147484196 1;\n',
                    'dbc')
                for message in db.messages:
                    message.is_fd = True

                dumped = cantools.database.load_string(db.as_dbc_string(), 'dbc')

                for message in dumped.messages:
                    self.assertTrue(message.is_fd, message.name)
                choices = dumped.dbc.attribute_definitions['VFrameFormat'].choices
                self.assertEqual(choices[:len(loaded_choices)], loaded_choices)
                self.assertEqual(choices[14:], ['StandardCAN_FD', 'ExtendedCAN_FD'])
                self.assertEqual(choices.count('J1939PG'), 1)

    def test_fd_dbc_dump_with_integer_frame_format_range(self):
        # An integer "VFrameFormat" definition whose range ends before the
        # CAN FD indices must be widened, or the written values lie outside
        # the file's own definition.
        for loaded_range, written_range in (('0 3', '0 15'),
                                            ('1 3', '1 15'),
                                            ('0 15', '0 15'),
                                            ('0 20', '0 20')):
            with self.subTest(loaded_range=loaded_range):
                db = cantools.database.load_string(
                    'VERSION ""\n'
                    'NS_ :\n'
                    'BS_:\n'
                    'BU_: N\n'
                    'BO_ 291 M1: 8 N\n'
                    ' SG_ S : 0|8@1+ (1,0) [0|0] "" N\n'
                    'BO_ 2147484196 M2: 8 N\n'
                    ' SG_ S : 0|8@1+ (1,0) [0|0] "" N\n'
                    f'BA_DEF_ BO_ "VFrameFormat" INT {loaded_range};\n'
                    'BA_DEF_DEF_ "VFrameFormat" 1;\n'
                    'BA_ "VFrameFormat" BO_ 2147484196 1;\n',
                    'dbc')
                for message in db.messages:
                    message.is_fd = True

                dumped = db.as_dbc_string()

                self.assertIn(
                    f'BA_DEF_ BO_  "VFrameFormat" INT {written_range};',
                    dumped)
                self.assertIn('BA_ "VFrameFormat" BO_ 291 14;', dumped)
                self.assertIn('BA_ "VFrameFormat" BO_ 2147484196 15;', dumped)
                for message in cantools.database.load_string(dumped, 'dbc').messages:
                    self.assertTrue(message.is_fd, message.name)

    def test_fd_detection(self):
        filename = "tests/files/dbc/fd_test.dbc"
        db = cantools.database.load_file(filename)

        msgfdex = db.get_message_by_name('TestMsg_FDEx')
        self.assertEqual(True, msgfdex.is_fd)
        self.assertEqual(True, msgfdex.is_extended_frame)

        msgfdstd = db.get_message_by_name('TestMsg_FDStd')
        self.assertEqual(True, msgfdstd.is_fd)
        self.assertEqual(False, msgfdstd.is_extended_frame)

        msgstd = db.get_message_by_name('TestMsg_Std')
        self.assertEqual(False, msgstd.is_fd)
        self.assertEqual(False, msgstd.is_extended_frame)

        msgex = db.get_message_by_name('TestMsg_Ex')
        self.assertEqual(False, msgex.is_fd)
        self.assertEqual(True, msgex.is_extended_frame)

    def test_fd_detection_int(self):
        filename = "tests/files/dbc/fd_test_int.dbc"
        db = cantools.database.load_file(filename)

        msgfdex = db.get_message_by_name('TestMsg_FDEx')
        self.assertEqual(True, msgfdex.is_fd)
        self.assertEqual(True, msgfdex.is_extended_frame)

        msgfdstd = db.get_message_by_name('TestMsg_FDStd')
        self.assertEqual(True, msgfdstd.is_fd)
        self.assertEqual(False, msgfdstd.is_extended_frame)

        msgstd = db.get_message_by_name('TestMsg_Std')
        self.assertEqual(False, msgstd.is_fd)
        self.assertEqual(False, msgstd.is_extended_frame)

        msgex = db.get_message_by_name('TestMsg_Ex')
        self.assertEqual(False, msgex.is_fd)
        self.assertEqual(True, msgex.is_extended_frame)

        self.assert_dbc_dump(db, filename)

    # TODO Check here
    def test_int_vframeformat_dump(self):
        filename = "tests/files/dbc/fd_test_int.dbc"
        db = cantools.database.load_file(filename)
        self.assert_dbc_dump(db, filename)

        filename = "tests/files/dbc/variable_dlc.dbc"
        db = cantools.database.load_file(filename)
        self.assert_dbc_dump(db, filename)

    # TODO Check here
    def test_int_vframeformat_default_value(self):
        filename = "tests/files/dbc/vframeformat_int.dbc"
        db = cantools.database.load_file(filename)

        msgex = db.get_message_by_name('TestMsg_J1939')
        self.assertEqual(False, msgex.is_fd)
        self.assertEqual(True, msgex.is_extended_frame)

        msgex = db.get_message_by_name('TestMsg_Std')
        self.assertEqual(False, msgex.is_fd)
        self.assertEqual(False, msgex.is_extended_frame)

        # TestMsg_J1939 should saved as J1939 format
        self.assert_dbc_dump(db, filename)

    def test_exceptions_picklable(self):
        # Error
        err_msg = "This is an Error()"
        try:
            raise Error(err_msg)
        except Error as exc:
            pickled = pickle.dumps(exc)
            unpickled = pickle.loads(pickled)
            self.assertEqual(err_msg, str(unpickled))
            self.assertEqual(repr(exc), repr(unpickled))

        # ParseError
        err_msg = "This is a ParseError()"
        try:
            raise ParseError(err_msg)
        except ParseError as exc:
            pickled = pickle.dumps(exc)
            unpickled = pickle.loads(pickled)
            self.assertEqual(err_msg, str(unpickled))
            self.assertEqual(repr(exc), repr(unpickled))

        # EncodeError
        err_msg = "This is an EncodeError()"
        try:
            raise EncodeError(err_msg)
        except EncodeError as exc:
            pickled = pickle.dumps(exc)
            unpickled = pickle.loads(pickled)
            self.assertEqual(err_msg, str(unpickled))
            self.assertEqual(repr(exc), repr(unpickled))

        # DecodeError
        err_msg = "This is a DecodeError()"
        try:
            raise DecodeError(err_msg)
        except DecodeError as exc:
            pickled = pickle.dumps(exc)
            unpickled = pickle.loads(pickled)
            self.assertEqual(err_msg, str(unpickled))
            self.assertEqual(repr(exc), repr(unpickled))

        # UnsupportedDatabaseFormatError
        e_arxml_msg = "Exception in arxml"
        e_arxml = Exception(e_arxml_msg)
        e_dbc_msg = "Exception in dbc"
        e_dbc = Exception(e_dbc_msg)
        e_kcd_msg = "Exception in kcd"
        e_kcd = Exception(e_kcd_msg)
        e_sym_msg = "Exception in sym"
        e_sym = Exception(e_sym_msg)
        e_cdd_msg = "Exception in cdd"
        e_cdd = Exception(e_cdd_msg)
        try:
            raise UnsupportedDatabaseFormatError(e_arxml, e_dbc, e_kcd, e_sym, e_cdd)
        except UnsupportedDatabaseFormatError as exc:
            pickled = pickle.dumps(exc)
            unpickled = pickle.loads(pickled)
            self.assertEqual(e_arxml_msg, str(unpickled.e_arxml))
            self.assertEqual(e_dbc_msg, str(unpickled.e_dbc))
            self.assertEqual(e_kcd_msg, str(unpickled.e_kcd))
            self.assertEqual(e_sym_msg, str(unpickled.e_sym))
            self.assertEqual(e_cdd_msg, str(unpickled.e_cdd))
            self.assertEqual(repr(exc), repr(unpickled))

    @parameterized.expand([
        ('dbc', 'abs.dbc'),
        ('dbc', 'choices.dbc'),
        ('dbc', 'emc32.dbc'),
        # ('dbc', 'foobar.dbc'),  # TODO: add CANFD_BRS
        ('dbc', 'j1939.dbc'),
        ('dbc', 'long_names.dbc'),
        ('dbc', 'long_names_multiple_relations.dbc'),
        ('dbc', 'motohawk.dbc'),
        ('dbc', 'multiplex.dbc'),
        ('dbc', 'sig_groups.dbc'),
        ('dbc', 'vehicle.dbc'),
        ('kcd', 'vehicle.kcd'),
        ('kcd', 'tester.kcd'),
        ('sym', 'multiplexed_variables.sym'),
        ('sym', 'receive-6.0.sym'),
        ('sym', 'send-6.0.sym'),
    ])
    def test_dump_and_load_equivalence(self, fmt, name):
        db_path = Path(__file__).parent / 'files' / fmt / name
        expected_db = cantools.database.load_file(db_path, database_format=fmt)

        dumped_str = getattr(expected_db, f'as_{fmt}_string')()
        dumped_db = cantools.database.load_string(dumped_str, database_format=fmt)

        diff = "\n".join(map(str, expected_db._differences(dumped_db)))
        self.assertTrue(len(diff) == 0, diff)

    def test_node_comment_setter(self):
        node = cantools.database.Node('ECU1')
        self.assertIsNone(node.comment)
        self.assertIsNone(node.comments)

        node.comment = 'Main ECU'
        self.assertEqual(node.comment, 'Main ECU')
        self.assertEqual(node.comments, {None: 'Main ECU'})
        self.assertEqual(repr(node), "node('ECU1', 'Main ECU')")
        self.assertFalse(hasattr(node, '_comment'))

        db = cantools.database.Database(nodes=[node])
        self.assertIn('CM_ BU_ ECU1 "Main ECU";', db.as_dbc_string())

        # Overwrite existing multilingual comments.
        multi = cantools.database.Node(
            'ECU2', {'EN': 'English', 'DE': 'Deutsch'}
        )
        multi.comment = 'Updated'
        self.assertEqual(multi.comment, 'Updated')
        self.assertEqual(multi.comments, {None: 'Updated'})

        # Empty string is preserved as a comment.
        node.comment = ''
        self.assertEqual(node.comment, '')
        self.assertEqual(node.comments, {None: ''})

        # Setting None clears the comment.
        node.comment = None
        self.assertIsNone(node.comment)
        self.assertIsNone(node.comments)
        self.assertEqual(repr(node), "node('ECU1', None)")
        self.assertNotIn('CM_ BU_ ECU1', db.as_dbc_string())

    def test_dbc_frame_format_out_of_range(self):
        for value in (-1, 16):
            string = ('BO_ 1 M: 8 Vector__XXX\n'
                      'BA_DEF_ BO_ "VFrameFormat" INT 0 15;\n'
                      'BA_DEF_DEF_ "VFrameFormat" 0;\n'
                      f'BA_ "VFrameFormat" BO_ 1 {value};\n')

            with self.assertRaises(UnsupportedDatabaseFormatError) as cm:
                cantools.database.load_string(string, database_format='dbc')

            self.assertIn('is out of range', str(cm.exception))

    def test_dbc_comment_on_last_line_without_newline(self):
        db = cantools.database.load_string(
            'VERSION "1.0"\nBO_ 1 M: 8 Vector__XXX\n// end', database_format='dbc')

        self.assertEqual(db.version, '1.0')
        self.assertEqual([message.name for message in db.messages], ['M'])

    def test_arxml_pdu_message_index_dedup_and_order(self):
        """Ensure _build_pdu_message_index deduplicates PDU paths per message
        and keeps top-level messages before contained messages.
        """
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        loader = SystemLoader(ElementTree.fromstring(xml), strict=True, sort_signals=None)

        top_spec = AutosarMessageSpecifics()
        top_spec._pdu_paths = ['/P/Shared', '/P/Shared']
        top_msg = cantools.database.can.Message(
            frame_id=0x10, name='Top', length=8, signals=[], autosar_specifics=top_spec
        )

        contained_spec = AutosarMessageSpecifics()
        contained_spec._pdu_paths = ['/P/Shared', '/P/OnlyChild', '/P/OnlyChild']
        contained_msg = cantools.database.can.Message(
            frame_id=1, header_id=0x20, name='Child', length=8, signals=[],
            autosar_specifics=contained_spec,
        )
        container_spec = AutosarMessageSpecifics()
        container_spec._pdu_paths = ['/P/Container']
        container_msg = cantools.database.can.Message(
            frame_id=0x11, name='Container', length=16, signals=[],
            contained_messages=[contained_msg], autosar_specifics=container_spec,
        )

        loader._build_pdu_message_index([container_msg, top_msg])
        self.assertSequenceEqual(loader._pdu_path_to_messages['/P/Shared'], [top_msg, contained_msg])
        self.assertSequenceEqual(loader._pdu_path_to_messages['/P/OnlyChild'], [contained_msg])
        self.assertSequenceEqual(loader._pdu_path_to_messages['/P/Container'], [container_msg])

    def test_arxml_late_short_name_package(self):
        base_xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')

        # Move SHORT-NAME after ELEMENTS in first AR-PACKAGE with whitespace text -> must raise.
        root = ElementTree.fromstring(base_xml)
        pkg = root.find('.//{*}AR-PACKAGE')
        sn = pkg.find('{*}SHORT-NAME')
        orig_name = sn.text
        pkg.remove(sn)
        sn.text = '   '
        pkg.append(sn)
        with self.assertRaises(ParseError):
            cantools.database.can.formats.arxml.load_string(
                ElementTree.tostring(root, encoding='unicode')
            )

        # Valid late SHORT-NAME must still load cleanly.
        sn.text = orig_name
        db = cantools.database.load_string(ElementTree.tostring(root, encoding='unicode'), 'arxml')
        self.assertIsNotNone(db.get_message_by_name('MY_MESSAGE_XIX_MY_CLUSTER'))

    def test_arxml_lazy_unnamed_node_relative_reference(self):
        """Ensure unnamed XML elements are omitted from _node_to_arxml_path
        until a relative reference triggers lazy population.
        """
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        root = ElementTree.fromstring(xml)
        ns = '{http://autosar.org/schema/r4.0}'
        const_ref = root.find(f'.//{ns}CONSTANT-REFERENCE')
        self.assertIsNotNone(const_ref)

        loader = SystemLoader(root, strict=True, sort_signals=None)
        self.assertNotIn(const_ref, loader._node_to_arxml_path)

        resolved = loader._get_absolute_arxml_path(const_ref, 'BooleanFalse')
        self.assertIn(const_ref, loader._node_to_arxml_path)
        self.assertEqual(resolved, '/Constants/BooleanFalse')

        db = loader.load()
        self.assertGreater(len(db.messages), 0)

    def test_arxml_absolute_references_keep_sparse_index(self):
        root = ElementTree.parse('tests/files/arxml/compu_method_no_category.arxml').getroot()
        loader = SystemLoader(root, strict=True, sort_signals=None)
        db = loader.load()
        self.assertEqual(db.messages[0].autosar.pdu_paths, ['/PDU/MY_MESSAGE_XIX_MY_CLUSTER'])
        pdu_ref = root.find('.//{*}PDU-REF')
        self.assertIsNotNone(pdu_ref)
        self.assertNotIn(pdu_ref, loader._node_to_arxml_path)

    def test_arxml_literal_init_value_lookup(self):
        root = ElementTree.parse('tests/files/arxml/compu_method_no_category.arxml').getroot()
        signal = root.find('.//{*}I-SIGNAL')
        init = signal.find('{*}INIT-VALUE')
        # Only literal wrappers count, and empty ones have no value specification.
        signal.insert(0, ElementTree.Element(init.tag + '-REF'))
        signal.insert(1, ElementTree.Element(init.tag))
        init.find('.//{*}VALUE').text = '1'
        db = SystemLoader(root, strict=True, sort_signals=None).load()
        self.assertEqual(db.messages[0].signals[0].raw_initial, 1)

    def test_arxml_shared_compu_method_choices_isolated(self):
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        root = ElementTree.fromstring(xml)
        ns = '{http://autosar.org/schema/r4.0}'
        cm_with_vt = next(
            cm.find(f'{ns}SHORT-NAME').text
            for cm in root.findall(f'.//{ns}COMPU-METHOD')
            if cm.find(f'.//{ns}VT') is not None
        )
        cm_refs = root.findall(f'.//{ns}COMPU-METHOD-REF')
        target_cm = next(ref.text for ref in cm_refs if ref.text.endswith(f'/{cm_with_vt}'))

        for ref in cm_refs:
            ref.text = target_cm

        db = cantools.database.load_string(ElementTree.tostring(root, encoding='unicode'), 'arxml')
        sigs_with_choices = [s for m in db.messages for s in m.signals if s.choices]
        self.assertGreaterEqual(len(sigs_with_choices), 2)
        first_key = next(iter(sigs_with_choices[0].choices))
        sigs_with_choices[0].choices[first_key].comments['EN'] = 'mutated'
        self.assertNotEqual(
            sigs_with_choices[1].choices[first_key].comments.get('EN'),
            'mutated',
        )

    def test_arxml3_shared_base_type_without_encoding_not_cached(self):
        """Ensure AUTOSAR 3 signals sharing a SW-BASE-TYPE without
        BASE-TYPE-ENCODING still fall back to their own DATA-TYPE signedness.
        """
        xml = Path('tests/files/arxml/system-3.2.3.arxml').read_text(encoding='utf-8')
        root = ElementTree.fromstring(xml)
        ns = '{http://autosar.org/3.2.3}'

        data_types_elems = next(
            pkg.find(f'{ns}ELEMENTS')
            for pkg in root.findall(f'.//{ns}AR-PACKAGE')
            if pkg.find(f'{ns}SHORT-NAME').text == 'DataTypes'
        )
        shared_bt = ElementTree.SubElement(data_types_elems, f'{ns}SW-BASE-TYPE')
        ElementTree.SubElement(shared_bt, f'{ns}SHORT-NAME').text = 'SharedBase'

        for dt_name, lower in (('Movement', '0'), ('Position', '-4')):
            dt = next(
                el for el in data_types_elems.findall(f'{ns}INTEGER-TYPE')
                if el.find(f'{ns}SHORT-NAME').text == dt_name
            )
            props = dt.find(f'{ns}SW-DATA-DEF-PROPS')
            bt_ref = ElementTree.SubElement(
                props, f'{ns}BASE-TYPE-REF', {'DEST': 'SW-BASE-TYPE'}
            )
            bt_ref.text = '/DataTypes/SharedBase'
            dt.find(f'{ns}LOWER-LIMIT').text = lower

        db = cantools.database.load_string(ElementTree.tostring(root, encoding='unicode'), 'arxml')
        sigs = {s.name: s for m in db.messages for s in m.signals}
        self.assertFalse(sigs['Movement'].is_signed)
        self.assertTrue(sigs['Position'].is_signed)

    def test_arxml_loader_reuse_after_mutating_choices(self):
        """Ensure reusing a SystemLoader after mutating choices from an earlier
        load() does not leak mutations into subsequent load() results.
        """
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        loader = SystemLoader(ElementTree.fromstring(xml), strict=True, sort_signals=None)

        db1 = loader.load()
        sig1 = next(s for m in db1.messages for s in m.signals if s.choices)
        first_key = next(iter(sig1.choices))
        sig1.choices[first_key].comments['EN'] = 'mutated'

        db2 = loader.load()
        sig2 = next(s for m in db2.messages for s in m.signals if s.name == sig1.name)
        self.assertNotEqual(sig2.choices[first_key].comments.get('EN'), 'mutated')

    def test_arxml_loader_reloads_signal_metadata(self):
        root = ElementTree.parse('tests/files/arxml/system-4.2.arxml').getroot()
        loader = SystemLoader(root, strict=True, sort_signals=None)

        def load_signals():
            return {s.name: s for m in loader.load().messages for s in m.signals}

        first = load_signals()
        self.assertEqual(first['signal1'].unit, 'm')
        self.assertTrue(first['signal2'].is_signed)
        root.find(".//{*}UNIT[{*}SHORT-NAME='meters']/{*}DISPLAY-NAME").text = 'cm'
        root.find(".//{*}SW-BASE-TYPE[{*}SHORT-NAME='S16']/{*}BASE-TYPE-ENCODING").text = 'NONE'
        second = load_signals()
        self.assertEqual(second['signal1'].unit, 'cm')
        self.assertFalse(second['signal2'].is_signed)

    def test_arxml_loader_releases_messages_on_success_and_failure(self):
        root = ElementTree.parse('tests/files/arxml/system-4.2.arxml').getroot()
        loader = SystemLoader(root, strict=True, sort_signals=None)
        with (
            unittest.mock.patch.object(loader, '_load_e2e_properties', side_effect=ParseError('E2E')),
            self.assertRaisesRegex(ParseError, 'E2E'),
        ):
            loader.load()
        self.assertFalse(loader._pdu_path_to_messages)
        self.assertTrue(loader.load().messages)
        self.assertFalse(loader._pdu_path_to_messages)

    def test_arxml_value_spec_with_xml_comment(self):
        """Ensure XML comments before value specifications are skipped when
        the ElementTree was parsed with insert_comments=True.
        """
        xml = Path('tests/files/arxml/system-4.2.arxml').read_text(encoding='utf-8')
        self.assertIn('<INIT-VALUE>', xml)
        xml_with_comment = xml.replace('<INIT-VALUE>', '<INIT-VALUE><!-- init comment -->', 1)

        parser = ElementTree.XMLParser(
            target=ElementTree.TreeBuilder(insert_comments=True)
        )
        root_with_comment = ElementTree.fromstring(xml_with_comment, parser=parser)
        db_with_comment = SystemLoader(root_with_comment, strict=True, sort_signals=None).load()
        db_plain = SystemLoader(ElementTree.fromstring(xml), strict=True, sort_signals=None).load()

        initials_with_comment = {
            s.name: s.raw_initial for m in db_with_comment.messages for s in m.signals
        }
        initials_plain = {
            s.name: s.raw_initial for m in db_plain.messages for s in m.signals
        }
        self.assertEqual(initials_with_comment, initials_plain)

# This file is not '__main__' when executed via 'python setup.py3
# test'.
logging.basicConfig(level=logging.WARNING)

if __name__ == '__main__':
    unittest.main()
