# unit tests for the autosar specifics of message and database objects
# (message.autosar and db.autosar)
import unittest

import cantools
import cantools.autosar
from cantools.autosar.snakeauth import SnakeOilAuthenticator


class CanToolsAutosarTest(unittest.TestCase):
    def test_autosar3_e2e_profile2(self):
        db = cantools.database.load_file('tests/files/arxml/system-3.2.3.arxml')
        msg = db.get_message_by_name('Status')

        # verify the parameters
        self.assertIsNotNone(msg.autosar)
        self.assertIsNotNone(msg.autosar.e2e)
        self.assertEqual(msg.autosar.e2e.category, 'p2')
        self.assertEqual(msg.autosar.e2e.data_ids, list(range(16)))

        # test the crc calculation
        did = msg.autosar.e2e.data_ids
        self.assertEqual(cantools.autosar.compute_profile2_crc(b'\x00\x51\x22',
                                                               did[5]),
                         173)
        self.assertEqual(cantools.autosar.compute_profile2_crc(b'\x00\x51\x22',
                                                               msg),
                         17)


        # test the apply function
        self.assertIsNone(cantools.autosar.apply_profile2_crc(b'\xff',
                                                              msg))
        self.assertEqual(cantools.autosar.apply_profile2_crc(b'\xff\x51\x22',
                                                             msg),
                         b'\x11\x51\x22')

        # test the check function
        self.assertFalse(cantools.autosar.check_profile2_crc(b'\xff',
                                                             msg))
        self.assertFalse(cantools.autosar.check_profile2_crc(b'\x00\x51\x22',
                                                             msg))
        self.assertTrue(cantools.autosar.check_profile2_crc(b'\x11\x51\x22',
                                                            msg))

        # make sure that profile 5 protected messages cannot be used
        # with the functions for profile 2
        db2 = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')
        pr5msg = db2.get_message_by_name('Message3')
        self.assertIsNone(cantools.autosar.apply_profile2_crc(b'\xff\xff',
                                                              pr5msg))
        self.assertIsNone(cantools.autosar.check_profile2_crc(b'\xff\xff',
                                                              pr5msg))

    def test_autosar4_e2e_profile5(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')
        msg = db.get_message_by_name('Message3')

        # verify the parameters
        self.assertIsNotNone(msg.autosar)
        self.assertTrue(msg.autosar.is_secured)
        self.assertEqual(msg.autosar.secoc.payload_length, 4)
        self.assertIsNotNone(msg.autosar.e2e)
        self.assertEqual(msg.autosar.e2e.category, 'Profile5')
        self.assertEqual(msg.autosar.e2e.data_ids, [321])

        # test the crc calculation
        self.assertEqual(cantools.autosar.compute_profile5_crc(
            b'\x00\x00\x11\x22', msg.autosar.e2e.data_ids[0]),
                         12201)
        self.assertEqual(cantools.autosar.compute_profile5_crc(
            b'\xff\xff\x11\x22\x33\x44\x55', msg),
                         12201
                         )

        # test  the apply function
        self.assertEqual(cantools.autosar.apply_profile5_crc(b'\xff\x51\x22',
                                                             msg),
                         None)
        self.assertEqual(cantools.autosar.apply_profile5_crc(b'\xff\xee\x22\x33',
                                                             msg),
                         b'\xcf\xec"3')

        # test the check function
        self.assertTrue(cantools.autosar.check_profile5_crc(b'\xcf\xec"3',
                                                             msg))
        self.assertFalse(cantools.autosar.check_profile5_crc(b'\xcf\xec"4',
                                                             msg))
        self.assertFalse(cantools.autosar.check_profile5_crc(b'\xcf\xec"',
                                                             msg))

        # make sure that profile 2 protected messages cannot be used
        # with the functions for profile 5
        db2 = cantools.database.load_file('tests/files/arxml/system-3.2.3.arxml')
        pr2msg = db2.get_message_by_name('Status')
        self.assertIsNone(
            cantools.autosar.apply_profile5_crc(b'\xff\xff\xff\xff', pr2msg))
        self.assertIsNone(
            cantools.autosar.check_profile5_crc(b'\xff\xff\xff\xff', pr2msg))

    def test_autosar4_e2e(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')

        # verify the E2E parameters for a message that uses profile 5
        msg = db.get_message_by_name('Message3')
        self.assertTrue(msg.autosar is not None)
        self.assertTrue(msg.autosar.e2e is not None)
        self.assertEqual(msg.autosar.e2e.category, 'Profile5')
        self.assertEqual(msg.autosar.e2e.data_ids, [321])

        # verify the E2E parameters for a message that uses profile 2
        msg = db.get_message_by_name('Message1')
        self.assertTrue(msg.autosar is not None)
        self.assertTrue(msg.autosar.e2e is not None)
        self.assertEqual(msg.autosar.e2e.category, 'Profile2')
        self.assertEqual(msg.autosar.e2e.data_ids, list(range(123, 123+16)))

        # verify the E2E parameters for a contained message
        cmsg = db.get_message_by_name('OneToContainThemAll')
        msg = cmsg.get_contained_message_by_name('message1')
        self.assertTrue(msg.autosar is not None)
        self.assertFalse(msg.autosar.is_secured)
        self.assertTrue(msg.autosar.e2e is not None)
        self.assertEqual(msg.autosar.e2e.category, 'Profile2')
        self.assertEqual(msg.autosar.e2e.data_ids, list(range(123, 123+16)))
        self.assertEqual(msg.autosar.e2e.payload_length, msg.length)

        # verify the E2E parameters for a contained secured message
        cmsg = db.get_message_by_name('OneToContainThemAll')
        msg = cmsg.get_contained_message_by_name('message3_secured')
        self.assertTrue(msg.autosar is not None)
        self.assertTrue(msg.autosar.is_secured)
        self.assertTrue(msg.autosar.e2e is not None)
        self.assertEqual(msg.autosar.e2e.category, 'Profile5')
        self.assertEqual(msg.autosar.e2e.data_ids, [321])
        self.assertEqual(msg.autosar.e2e.payload_length, 4)

    def test_autosar4_secoc(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')

        dbmsg = db.get_message_by_name('Message3')

        self.assertTrue(dbmsg.autosar is not None)
        self.assertTrue(dbmsg.autosar.is_secured)
        self.assertTrue(dbmsg.autosar.secoc is not None)
        self.assertEqual(dbmsg.autosar.secoc.freshness_algorithm_name,
                         'SmellyCheese')
        self.assertEqual(dbmsg.autosar.secoc.auth_algorithm_name,
                         'KnockKnock')
        self.assertEqual(dbmsg.autosar.secoc.payload_length, 4)
        self.assertEqual(dbmsg.autosar.secoc.data_id, 1337)
        self.assertEqual(dbmsg.autosar.secoc.freshness_bit_length, 32)
        self.assertEqual(dbmsg.autosar.secoc.freshness_tx_bit_length, 6)
        self.assertEqual(dbmsg.autosar.secoc.auth_tx_bit_length, 10)

        encoded_raw = bytes([0x00]*dbmsg.length)
        snake_auth = SnakeOilAuthenticator(secret="Psst! Top secretion!")
        encoded = cantools.autosar.apply_authenticator(encoded_raw,
                                                       dbmsg,
                                                       snake_auth,
                                                       0xcccc)

        self.assertEqual(encoded, bytes.fromhex('000000003130'))

        decoded = dbmsg.decode(encoded)
        self.assertEqual(decoded['Message3_Freshness'], 0xcccc&0x3f)
        self.assertEqual(decoded['Message3_Authenticator'], 304)

        self.assertTrue(cantools.autosar.verify_authenticator(encoded,
                                                              dbmsg,
                                                              snake_auth,
                                                              0xcccc))
        self.assertFalse(cantools.autosar.verify_authenticator(encoded,
                                                               dbmsg,
                                                               snake_auth,
                                                               0xdccc))

    def test_autosar4_secoc_without_transmitted_freshness(self):
        with open('tests/files/arxml/system-4.2.arxml', encoding='utf-8') as fin:
            arxml = fin.read()

        # FRESHNESS-VALUE-TX-LENGTH is absent or zero
        for text in [
                ''.join(line for line in arxml.splitlines(keepends=True)
                        if 'FRESHNESS-VALUE-TX-LENGTH' not in line),
                arxml.replace(
                    '<FRESHNESS-VALUE-TX-LENGTH>6</FRESHNESS-VALUE-TX-LENGTH>',
                    '<FRESHNESS-VALUE-TX-LENGTH>0</FRESHNESS-VALUE-TX-LENGTH>')]:
            db = cantools.database.load_string(text, 'arxml')
            dbmsg = db.get_message_by_name('Message3')

            encoded_raw = bytes([0x00]*dbmsg.length)
            snake_auth = SnakeOilAuthenticator(secret="Psst! Top secretion!")
            encoded = cantools.autosar.apply_authenticator(encoded_raw,
                                                           dbmsg,
                                                           snake_auth,
                                                           0xcccc)

            self.assertEqual(encoded, bytes.fromhex('000000004c00'))

            decoded = dbmsg.decode(encoded)
            self.assertEqual(decoded['Message3_Authenticator'], 304)

            self.assertTrue(cantools.autosar.verify_authenticator(encoded,
                                                                  dbmsg,
                                                                  snake_auth,
                                                                  0xcccc))
            self.assertFalse(cantools.autosar.verify_authenticator(encoded,
                                                                   dbmsg,
                                                                   snake_auth,
                                                                   0xdccc))

    def test_autosar4_secoc_without_freshness(self):
        """Like profile 2 of AUTOSAR SecOC (24Bit-CMAC-No-FV)."""
        with open('tests/files/arxml/system-4.2.arxml', encoding='utf-8') as fin:
            arxml = fin.read()

        without_lengths = ''.join(line for line in arxml.splitlines(keepends=True)
                                  if 'FRESHNESS-VALUE-' not in line)
        zero_lengths = arxml.replace(
            '<FRESHNESS-VALUE-LENGTH>32<', '<FRESHNESS-VALUE-LENGTH>0<').replace(
            '<FRESHNESS-VALUE-TX-LENGTH>6<', '<FRESHNESS-VALUE-TX-LENGTH>0<')

        for text in [without_lengths, zero_lengths]:
            db = cantools.database.load_string(text, 'arxml')
            dbmsg = db.get_message_by_name('Message3')
            self.assertFalse(dbmsg.autosar.secoc.freshness_bit_length)

            calls = []

            def authenticator(msg, auth_data, freshness_value, calls=calls):
                calls.append(auth_data)
                return b'\xff\xff'

            payload = b'\x01\x02\x03\x04\x00\x00'
            encoded = cantools.autosar.apply_authenticator(payload,
                                                           dbmsg,
                                                           authenticator,
                                                           0)
            # the data ID 1337 and the payload
            self.assertEqual(calls, [b'\x05\x39\x01\x02\x03\x04'])
            self.assertEqual(encoded, b'\x01\x02\x03\x04\xff\xc0')
            self.assertTrue(cantools.autosar.verify_authenticator(encoded,
                                                                  dbmsg,
                                                                  authenticator,
                                                                  0))

if __name__ == '__main__':
    unittest.main()
