import struct
import time
import unittest
from pathlib import Path
from queue import Empty, Queue
from unittest.mock import patch

import can
from parameterized import parameterized

import cantools
from cantools.database.can import Bus, Database, Message, Signal
from cantools.database.conversion import BaseConversion


class CanBus(can.BusABC):

    def __init__(self):
        self.channel_info = None
        self._queue = Queue()
        self._periodic_queue = Queue()
        self._input_queue = Queue()
        self._periodic_stop_queue = Queue()

    def stop(self):
        self._periodic_stop_queue.put(None)

    def wait_for_periodic_stop(self):
        return self._periodic_stop_queue.get()

    def send(self, message):
        self._queue.put(message)

    def wait_for_send(self):
        return self._queue.get()

    def send_periodic(self, message, period=None):
        self._periodic_queue.put((message, period))

        return self

    def wait_for_send_periodic(self, timeout=None):
        return self._periodic_queue.get(timeout=timeout)

    def recv(self, timeout=None):
        try:
            return self._input_queue.get(timeout=timeout)
        except Empty:
            return None

    def input_message(self, message):
        self._input_queue.put(message)


def setup_tester(dut_name,
                 on_message=None,
                 decode_choices=False,
                 scaling=False):
    database = cantools.database.load_file('tests/files/kcd/tester.kcd')
    can_bus = CanBus()
    tester = cantools.tester.Tester(dut_name,
                                    database,
                                    can_bus,
                                    'Bus1',
                                    on_message=on_message,
                                    decode_choices=decode_choices,
                                    scaling=scaling)

    return tester, can_bus


class CanToolsTesterTest(unittest.TestCase):

    def test_periodic_message_modify_signal_before_start(self):
        """Test that send_periodic() is called after start(), even if signals
        are modified before start().

        """

        tester, can_bus = setup_tester('Node2')

        tester.messages['PeriodicMessage1']['Signal1'] = 3

        # Periodic messages should not be sent before start().
        with self.assertRaises(Empty):
            can_bus.wait_for_send_periodic(timeout=0.05)

        tester.start()

        message, period = can_bus.wait_for_send_periodic()
        self.assertEqual(message.arbitration_id, 1)
        self.assertEqual(message.data, b'\x03\x00')
        self.assertEqual(period, 0.05)

        tester.stop()
        can_bus.wait_for_periodic_stop()

    def test_set_and_get_signals(self):
        """Set and get signals.

        """

        tester, _ = setup_tester('Node1')

        # Check message default data.
        self.assertEqual(tester.messages['Message2'],
                         {'Signal1': 0, 'Signal2': 0, 'Signal3': 0})

        # Set a single signal.
        tester.messages['Message2']['Signal1'] = 1
        self.assertEqual(tester.messages['Message2'],
                         {'Signal1': 1, 'Signal2': 0, 'Signal3': 0})

        # Set multiple signals at once.
        tester.messages['Message2'].update({'Signal2': 3, 'Signal3': 7})
        self.assertEqual(tester.messages['Message2'],
                         {'Signal1': 1, 'Signal2': 3, 'Signal3': 7})

    def test_rejected_value_is_not_stored(self):
        """Test that a value which cannot be encoded does not replace the old
        one, so that other signals can still be modified afterwards.

        """

        signals = [
            Signal('Limited', 0, 8, minimum=0, maximum=10),
            Signal('Other', 8, 8)
        ]
        database = cantools.database.can.Database(
            [Message(0x1, 'Message', 2, signals)])
        can_bus = CanBus()
        tester = cantools.tester.Tester(None, database, can_bus)
        message = tester.messages['Message']

        with self.assertRaises(cantools.database.EncodeError):
            message['Limited'] = 11

        with self.assertRaises(cantools.database.EncodeError):
            message.update({'Limited': 11, 'Other': 1})

        self.assertEqual(message, {'Limited': 0, 'Other': 0})

        message['Other'] = 2
        message.send()
        self.assertEqual(can_bus.wait_for_send().data, b'\x00\x02')

    def test_enable_disable(self):
        """Test enable and disable functionality for a periodic message.

        """

        tester, can_bus = setup_tester('Node2')

        tester.enable('PeriodicMessage1')
        tester.disable('PeriodicMessage1')
        tester.start()

        with self.assertRaises(Empty):
            can_bus.wait_for_send_periodic(timeout=0.05)

        tester.enable('PeriodicMessage1')

        message, period = can_bus.wait_for_send_periodic()
        self.assertEqual(message.arbitration_id, 1)
        self.assertEqual(message.data, b'\x00\x00')
        self.assertEqual(period, 0.05)

        tester.disable('PeriodicMessage1')
        can_bus.wait_for_periodic_stop()

        tester.stop()

    def test_enable_does_not_send_dut_message(self):
        """Test that enabling a message which is sent by the DUT does not make
        the tester send it.

        """

        tester, can_bus = setup_tester('Node1')

        tester.start()
        tester.disable('PeriodicMessage1')
        tester.enable('PeriodicMessage1')

        with self.assertRaises(Empty):
            can_bus.wait_for_send_periodic(timeout=0.05)

        tester.stop()

    def test_cycle_time_zero_is_not_periodic(self):
        """Test that a message with a cycle time of 0 is not sent
        periodically.

        """

        tester, can_bus = setup_tester('Node2')
        tester.messages['PeriodicMessage1'].database.cycle_time = 0

        tester.start()
        tester.enable('PeriodicMessage1')

        with self.assertRaises(Empty):
            can_bus.wait_for_send_periodic(timeout=0.05)

        tester.stop()

    def test_start_periodic_message_twice(self):
        """Test that a periodic message that is already being sent is not
        started again.

        """

        tester, can_bus = setup_tester('Node2')

        tester.start()
        tester.enable('PeriodicMessage1')
        tester.start()
        self.assertEqual(can_bus._periodic_queue.qsize(), 1)

        tester.stop()
        self.assertEqual(can_bus._periodic_stop_queue.qsize(), 1)

        tester.start()
        self.assertEqual(can_bus._periodic_queue.qsize(), 2)

        tester.stop()

    def test_expect(self):
        """Test the expect method.

        """

        tester, can_bus = setup_tester('Node1')
        tester.start()

        # Input the three messages.
        can_bus.input_message(can.Message(arbitration_id=0x101, is_extended_id=False, data=b'\x00\x00'))
        can_bus.input_message(can.Message(arbitration_id=0x101, is_extended_id=False, data=b'\x00\x01'))
        can_bus.input_message(can.Message(arbitration_id=0x101, is_extended_id=False, data=b'\x02\x03'))

        # Expect Message1 with no filtering.
        message = tester.expect('Message1')
        self.assertEqual(message, {'Signal1': 0, 'Signal2': 0})

        # Expect Message1 with Signal1 filtering.
        message = tester.expect('Message1', {'Signal1': 0})
        self.assertEqual(message, {'Signal1': 0, 'Signal2': 1})

        # Expect Message1 with Signal1 and Signal2 filtering.
        message = tester.expect('Message1', {'Signal1': 2, 'Signal2': 3})
        self.assertEqual(message, {'Signal1': 2, 'Signal2': 3})

        # Expect Message1 with timeout.
        message = tester.expect('Message1', timeout=0.05)
        self.assertIsNone(message)

        # Expect with timeout, with Message2 discarded when expecting Message1.
        can_bus.input_message(can.Message(arbitration_id=0x102, is_extended_id=False, data=b'\x00\x00\x00'))
        message = tester.expect('Message1', timeout=0.05)
        self.assertIsNone(message)
        message = tester.expect('Message2', timeout=0.0)
        self.assertIsNone(message)

        # Expect with timeout 0.0 with wrong message in queue.
        can_bus.input_message(can.Message(arbitration_id=0x102, is_extended_id=False, data=b'\x00\x00\x00'))
        deadline = time.monotonic() + 2
        while tester._input_queue.qsize() < 1 and time.monotonic() < deadline:
            time.sleep(0.001)
        message = tester.expect('Message1', timeout=0.0)
        self.assertIsNone(message)

        # Expect with discard_other_messages set to False.
        can_bus.input_message(can.Message(arbitration_id=0x102, is_extended_id=False, data=b'\x03\x00\x00'))
        can_bus.input_message(can.Message(arbitration_id=0x102, is_extended_id=False, data=b'\x04\x00\x00'))
        can_bus.input_message(can.Message(arbitration_id=0x101, is_extended_id=False, data=b'\x05\x00'))
        message = tester.expect('Message1', discard_other_messages=False)
        self.assertEqual(message, {'Signal1': 5, 'Signal2': 0})
        message = tester.expect('Message1', timeout=0.0, discard_other_messages=False)
        self.assertIsNone(message)
        message = tester.expect('Message2', discard_other_messages=False)
        self.assertEqual(message, {'Signal1': 3, 'Signal2': 0, 'Signal3': 0})
        message = tester.expect('Message2', discard_other_messages=False)
        self.assertEqual(message, {'Signal1': 4, 'Signal2': 0, 'Signal3': 0})
        message = tester.expect('Message1', timeout=0.0)
        self.assertIsNone(message)
        message = tester.expect('Message2', timeout=0.0)
        self.assertIsNone(message)

        tester.stop()

    @parameterized.expand([(True, ), (False, )])
    def test_expect_finds_queued_message(self, discard_other_messages):
        """Test that a message which has already been received is found
        behind other messages, even if there is no time left to wait.

        """

        tester, can_bus = setup_tester('Node1')

        can_bus.input_message(can.Message(arbitration_id=0x102, is_extended_id=False, data=b'\x01\x00\x00'))
        can_bus.input_message(can.Message(arbitration_id=0x102, is_extended_id=False, data=b'\x02\x00\x00'))
        can_bus.input_message(can.Message(arbitration_id=0x101, is_extended_id=False, data=b'\x03\x04'))
        deadline = time.monotonic() + 2
        while tester._input_queue.qsize() < 3 and time.monotonic() < deadline:
            time.sleep(0.001)

        message = tester.expect('Message1',
                                timeout=0.0,
                                discard_other_messages=discard_other_messages)
        self.assertEqual(message, {'Signal1': 3, 'Signal2': 4})

        # The messages in front of it are only kept on request.
        message = tester.expect('Message2', timeout=0.0)
        if discard_other_messages:
            self.assertIsNone(message)
        else:
            self.assertEqual(message, {'Signal1': 1, 'Signal2': 0, 'Signal3': 0})

    def test_flush_input(self):
        """Test the flush_input method.

        """

        tester, can_bus = setup_tester('Node1')
        tester.start()

        can_bus.input_message(can.Message(arbitration_id=0x101, is_extended_id=False, data=b'\x00\x00'))
        can_bus.input_message(can.Message(arbitration_id=0x102, is_extended_id=False, data=b'\x00\x00\x00'))
        deadline = time.monotonic() + 2
        while tester._input_queue.qsize() < 2 and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertIsNone(tester.flush_input())
        message = tester.expect('Message1', timeout=0.0)
        self.assertIsNone(message)

        tester.stop()

    def test_send(self):
        """Test the send method.

        """

        tester, can_bus = setup_tester('Node1')
        tester.start()

        # Without signals.
        tester.send('Message1')
        message = can_bus.wait_for_send()
        self.assertEqual(message.arbitration_id, 0x101)
        self.assertEqual(message.data, b'\x00\x00')

        # With a signal.
        tester.send('Message1', {'Signal1': 1})
        message = can_bus.wait_for_send()
        self.assertEqual(message.arbitration_id, 0x101)
        self.assertEqual(message.data, b'\x01\x00')

        # Without signals again.
        tester.send('Message1')
        message = can_bus.wait_for_send()
        self.assertEqual(message.arbitration_id, 0x101)
        self.assertEqual(message.data, b'\x01\x00')

        tester.stop()

    def test_send_with_scaling(self):
        """Test the send method with scaling.

        """

        tester, can_bus = setup_tester('Node1', scaling=True)
        tester.start()

        tester.send('Message1')
        message = can_bus.wait_for_send()
        self.assertEqual(message.arbitration_id, 0x101)
        self.assertEqual(message.data, b'\x0a\x00')

        tester.stop()

    def test_bad_message_name(self):
        """Try to send an unknown message.

        """

        tester, _ = setup_tester('Node1')
        tester.start()

        with self.assertRaises(cantools.tester.Error) as cm:
            tester.send('MessageMissing')

        self.assertEqual(str(cm.exception),
                         "invalid message name 'MessageMissing'")

        tester.stop()

    def test_bad_dut_name(self):
        """The DUT must exist in the database.

        """

        database = cantools.database.load_file('tests/files/kcd/tester.kcd')
        can_bus = CanBus()

        with self.assertRaises(cantools.tester.Error) as cm:
            cantools.tester.Tester('BadDut', database, can_bus, 'Bus1')

        self.assertEqual(str(cm.exception),
                         "expected DUT name in ['Node1', 'Node2'], but got 'BadDut'")

    def test_bad_bus_name(self):
        """The bus must exist in the database.

        """

        database = cantools.database.load_file('tests/files/kcd/tester.kcd')
        can_bus = CanBus()

        with self.assertRaises(cantools.tester.Error) as cm:
            cantools.tester.Tester('Node1', database, can_bus, 'BadBus')

        self.assertEqual(str(cm.exception),
                         "expected bus name in ['Bus1'], but got 'BadBus'")

    def test_bus_name_none(self):
        """The bus name should be None if no bus is given in the database.

        """

        database = cantools.database.load_file('tests/files/dbc/foobar.dbc')
        can_bus = CanBus()

        with self.assertRaises(cantools.tester.Error) as cm:
            cantools.tester.Tester('FOO', database, can_bus, 'BadBus')

        self.assertEqual(str(cm.exception),
                         "expected bus name in ['TheBusName'], but got 'BadBus'")

    def test_signal_init_out_range(self):
        """The bus name should be None if no bus is given in the database.

        """

        database = cantools.database.load_file('tests/files/dbc/issue_725.dbc')
        can_bus = CanBus()

        with self.assertRaises(cantools.tester.Error) as cm:
            cantools.tester.Tester("Node1",
                                    database,
                                    can_bus,
                                    'test',
                                    on_message=None,
                                    decode_choices=False,
                                    scaling=False)

        self.assertEqual(str(cm.exception),
                         'Expected signal "Signal1" value smaller than or equal to 250 in message "TestMessage", but got 254.')
        try:
            cantools.tester.Tester("Node1",
                                    database,
                                    can_bus,
                                    'test',
                                    on_message=None,
                                    decode_choices=False,
                                    scaling=False,
                                    strict=False)
        except Exception as e:
            self.fail(f"Unexpected exception raised: {e}")

    def test_on_message(self):
        """Test the on_message callback.

        """

        message_queue = Queue()

        def on_message(decoded_message):
            message_queue.put(decoded_message)

        tester, can_bus = setup_tester('Node1', on_message)
        tester.disable('Message2')
        tester.start()

        # Bad message id.
        can_bus.input_message(can.Message(arbitration_id=0x7ff, is_extended_id=False, data=b'\x00\x00'))

        # Disabled message.
        can_bus.input_message(can.Message(arbitration_id=0x102, is_extended_id=False, data=b'\x00\x00\x00'))

        # Good message
        can_bus.input_message(can.Message(arbitration_id=0x101, is_extended_id=False, data=b'\x00\x00'))

        # Check that only the good message was passed to on_message().
        decoded_message = message_queue.get()
        self.assertEqual(decoded_message.name, 'Message1')
        self.assertEqual(decoded_message.signals, {'Signal1': 0, 'Signal2': 0})
        self.assertTrue(message_queue.empty())

        tester.stop()


class UndecodableFrameTest(unittest.TestCase):

    def test_reception_continues(self):
        """Test that a frame which cannot be decoded is ignored, and that
        later frames are still received.

        """

        tester, can_bus = setup_tester('Node1')

        # Too short.
        can_bus.input_message(can.Message(arbitration_id=0x101, is_extended_id=False, data=b'\x00'))
        can_bus.input_message(can.Message(arbitration_id=0x101, is_extended_id=False, data=b'\x00\x01'))

        self.assertEqual(tester.expect('Message1', timeout=2),
                         {'Signal1': 0, 'Signal2': 1})


class ContainerMessageTest(unittest.TestCase):

    def test_container_message_is_left_out(self):
        """The other messages of a database with a container message can be
        sent and received.

        """

        contained = Message(frame_id=0, name='Contained', length=1, header_id=1,
                            signals=[Signal('Signal1', 0, 8)])
        database = Database([
            Message(frame_id=1, name='Container', length=64, is_fd=True, cycle_time=10,
                    signals=[], contained_messages=[contained]),
            Message(frame_id=2, name='Plain', length=1, signals=[Signal('Signal2', 0, 8)])
        ])
        can_bus = CanBus()
        tester = cantools.tester.Tester(None, database, can_bus)
        tester.start()

        self.assertEqual(list(tester.messages), ['Plain'])
        tester.send('Plain', {'Signal2': 5})
        self.assertEqual(can_bus.wait_for_send().data, b'\x05')

        can_bus.input_message(can.Message(arbitration_id=1, is_extended_id=False, is_fd=True,
                                          data=b'\x00\x00\x01\x01\x07'))
        can_bus.input_message(can.Message(arbitration_id=2, is_extended_id=False,
                                          data=b'\x06'))
        self.assertEqual(tester.expect('Plain', timeout=2), {'Signal2': 6})
        tester.stop()


class SharedFrameIdTest(unittest.TestCase):

    def test_mixed_addressing(self):
        xml = Path('tests/files/arxml/compu_method_no_category.arxml').read_text(encoding='utf-8')
        db = cantools.database.load_string(xml.replace('>STANDARD<', '>MIXED<'), 'arxml')
        message = db.messages[0]
        bus = CanBus()
        tester = cantools.tester.Tester(None, db, bus, message.bus_name)
        try:
            values = {message.signals[0].name: 1}
            tester.send(message.name, values)
            sent = bus.wait_for_send()
            self.assertFalse(sent.is_extended_id)
            for extended in (False, True):
                bus.input_message(can.Message(arbitration_id=message.frame_id,
                                              is_extended_id=extended, data=sent.data))
                self.assertEqual(tester.expect(message.name, timeout=2), values)
        finally:
            tester.stop()

    def test_frame_id_used_on_another_bus(self):
        """A message of another bus with the same frame id does not hide the
        one of the tested bus.

        """

        database = Database(
            messages=[
                Message(frame_id=1, name='Wanted', length=1, bus_name='Bus1',
                        signals=[Signal('Signal1', 0, 8)]),
                Message(frame_id=1, name='Other', length=1, bus_name='Bus2',
                        signals=[Signal('Signal2', 0, 8)])
            ],
            buses=[Bus('Bus1'), Bus('Bus2')])
        can_bus = CanBus()
        tester = cantools.tester.Tester(None, database, can_bus, 'Bus1')

        can_bus.input_message(can.Message(arbitration_id=1,
                                          is_extended_id=False,
                                          data=b'\x05'))

        self.assertEqual(tester.expect('Wanted', timeout=2), {'Signal1': 5})
        tester.stop()


class InitialValuesTest(unittest.TestCase):

    def make_message(self, signal, scaling, decode_choices=False):
        database = Message(0x123, 'Initial', signal.length // 8, [signal])
        bus = CanBus()
        message = cantools.tester.Message(
            database, bus, [], Queue(), decode_choices, scaling, False)
        return message, bus

    @parameterized.expand([
        (name + str(scaling), raw, scale, offset, signed, physical,
         expected, minimum, scaling)
        for name, raw, scale, offset, signed, physical, expected, minimum in [
            ('positive', 3, 2, 10, False, 16, b'\x03', None),
            ('raw_zero', 0, 2, 10, False, 10, b'\x00', 10),
            ('physical_zero', 3, 2, -6, False, 0, b'\x03', None),
            ('signed', -2, 2, 10, True, 6, b'\xfe', None),
            ('fractional', 3, 0.5, 0, False, 1.5, b'\x03', None),
        ]
        for scaling in (False, True)
    ])
    def test_declared_initial(self, name, raw, scale, offset, signed,
                              physical, expected, minimum, scaling):
        signal = Signal(
            's', 0, 8, is_signed=signed, raw_initial=raw,
            minimum=minimum,
            conversion=BaseConversion.factory(scale=scale, offset=offset))
        message, bus = self.make_message(signal, scaling)
        self.assertEqual(message['s'], physical if scaling else raw, name)
        message.send()
        self.assertEqual(bytes(bus.wait_for_send().data), expected, name)

    @parameterized.expand([
        (scaling, decode_choices)
        for scaling in (False, True)
        for decode_choices in (False, True)
    ])
    def test_choice_initial(self, scaling, decode_choices):
        signal = Signal(
            's', 0, 8, raw_initial=0,
            conversion=BaseConversion.factory(
                scale=2, offset=10, choices={0: 'Off', 3: 'On'}))
        message, bus = self.make_message(signal, scaling, decode_choices)
        self.assertEqual(message['s'], signal.initial if scaling else 0)
        message.send()
        self.assertEqual(bytes(bus.wait_for_send().data), b'\x00')

    def test_raw_initial_keeps_large_integer_precision(self):
        raw = (1 << 60) + 7
        signal = Signal(
            's', 0, 64, raw_initial=raw,
            conversion=BaseConversion.factory(scale=0.5))
        message, bus = self.make_message(signal, scaling=False)
        self.assertEqual(message['s'], raw)
        message.send()
        self.assertEqual(bytes(bus.wait_for_send().data), struct.pack('<Q', raw))

    def test_raw_float_initial(self):
        signal = Signal(
            's', 0, 32, raw_initial=1.5,
            conversion=BaseConversion.factory(scale=2, offset=4, is_float=True))
        message, bus = self.make_message(signal, scaling=False)
        self.assertEqual(message['s'], 1.5)
        message.send()
        self.assertEqual(bytes(bus.wait_for_send().data), struct.pack('<f', 1.5))

    @parameterized.expand([
        (scaling, minimum)
        for scaling in (False, True)
        for minimum in (None, 10)
    ])
    def test_missing_initial(self, scaling, minimum):
        signal = Signal('s', 0, 8, minimum=minimum, maximum=255)
        message, bus = self.make_message(signal, scaling)
        expected = 0 if minimum is None else minimum
        self.assertEqual(message['s'], expected)
        message.send()
        self.assertEqual(bytes(bus.wait_for_send().data), bytes([expected]))

    @parameterized.expand([
        # name, length, signed, scale, offset, minimum, maximum,
        # scaled value, raw value without scaling
        ('zero', 8, False, 1, 0, None, None, 0, 0),
        ('zero_in_range', 8, False, 1, -40, -40, 215, 0, 0),
        # 0 does not fit into the signal
        ('offset', 7, False, 1, 1, 0, 128, 1, 0),
        ('offset_no_range', 8, False, 1, 1985, None, None, 1985, 0),
        ('offset_minimum', 8, False, 1, 1985, 1990, 2235, 1990, 5),
        ('offset_signed', 8, True, 1, -128, -128, 127, -128, 0),
        ('negative_scale', 8, False, -1, 300, None, None, 45, 0),
        # 0 is out of range, or raw 0 is
        ('minimum', 8, False, 0.5, 0, 10, 100, 10, 20),
        ('minimum_between_raws', 8, False, 0.5, 0, 10.2, 100, 10.2, 21),
        ('negative_scale_minimum', 8, False, -0.5, 100, 10.2, 60, 10.2, 179),
        ('raw_zero_out_of_range', 8, False, 1, -40, -20, 100, 0, 20),
        ('maximum', 8, True, 2, 0, None, -10, -256, -128),
    ])
    def test_missing_initial_can_be_encoded(self, name, length, signed, scale, offset,
                                            minimum, maximum, scaled, raw):
        signal = Signal(
            's', 0, length, is_signed=signed, minimum=minimum, maximum=maximum,
            conversion=BaseConversion.factory(scale=scale, offset=offset))
        database = Message(0x123, 'Initial', 1, [signal])

        for scaling, expected in [(True, scaled), (False, raw)]:
            message = cantools.tester.Message(
                database, CanBus(), [], Queue(), False, scaling, False)
            self.assertEqual(message['s'], expected, name)

    def test_missing_float_initial(self):
        for minimum, maximum, scaled, raw in [
            (None, 100, 0, 0), (-1.5, 100, 0, 0), (3, 100, 3, 1), (-20, -10, -20, -10.5),
            # without a minimum, the lowest value is minus infinity
            (None, -10, -10, -5.5)]:
            signal = Signal(
                's', 0, 32, minimum=minimum, maximum=maximum,
                conversion=BaseConversion.factory(scale=2, offset=1, is_float=True))
            self.assertEqual(self.make_message(signal, scaling=True)[0]['s'], scaled)
            self.assertEqual(self.make_message(signal, scaling=False)[0]['s'], raw)

    def test_vehicle(self):
        database = cantools.database.load_file('tests/files/dbc/vehicle.dbc')

        for scaling in (False, True):
            tester = cantools.tester.Tester(
                'UnusedNode', database, CanBus(), scaling=scaling)
            message = tester.messages['RT_SB_Trigger_Timestamp']
            self.assertEqual(message['Trigger_Number'], 1 if scaling else 0)
            tester.stop()

    @parameterized.expand([
        (str(scaling) + str(factor) + str(offset), scaling, factor, offset)
        for scaling in (False, True)
        for factor, offset in [(1, 0), (2, 0), (1, 1), (1, 10)]
    ])
    def test_multiplexer_with_offset(self, name, scaling, factor, offset):
        dbc = f'''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 8 Node
 SG_ Mux M : 0|8@1+ ({factor},{offset}) [0|1000] "" Node
 SG_ A m1 : 8|8@1+ (1,0) [0|255] "" Node
 SG_ B m2 : 8|8@1+ (1,0) [0|255] "" Node
'''
        database = cantools.database.load_string(dbc, database_format='dbc')
        bus = CanBus()
        message = cantools.tester.Message(
            database.messages[0], bus, [], Queue(), False, scaling, False)

        for raw_id, signal in [(2, 'B'), (1, 'A')]:
            # The selector is in the units of the tester.
            mux = raw_id * factor + offset if scaling else raw_id
            message.update({'Mux': mux, signal: 9})
            decoded = database.messages[0].decode(
                bytes(message._can_message.data), scaling=scaling)
            self.assertEqual(decoded.keys(), {'Mux', signal}, name)
            self.assertEqual(decoded[signal], 9, name)


    @parameterized.expand([
        (f'{initial}_{scaling}', initial, scaling)
        for initial in (0, 1, 2, 7)
        for scaling in (False, True)
    ])
    def test_initial_value_of_multiplexer(self, name, initial, scaling):
        dbc = f'''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 8 Node
 SG_ Mux M : 0|8@1+ (2,10) [0|1000] "" Node
 SG_ A m1 : 8|8@1+ (1,0) [0|255] "" Node
 SG_ B m2 : 8|8@1+ (1,0) [0|255] "" Node

BA_DEF_ SG_ "GenSigStartValue" INT 0 255;
BA_DEF_DEF_ "GenSigStartValue" 0;
BA_ "GenSigStartValue" SG_ 100 Mux {initial};
'''
        database = cantools.database.load_string(dbc, database_format='dbc')
        self.assertEqual(database.messages[0].get_signal_by_name('Mux').raw_initial, initial)
        message = cantools.tester.Message(
            database.messages[0], CanBus(), [], Queue(), False, scaling, False)

        # there are no signals for the multiplexer ids 0 and 7
        self.assertEqual(message._can_message.data[0], initial if initial in (1, 2) else 1, name)

    @staticmethod
    def _load_multiplexed_message(initial, signals):
        signal_a = ' SG_ A m1 : 8|8@1+ (1,0) [0|255] "" Node\n' if signals else ''
        signal_b = ' SG_ B m2 : 8|8@1+ (1,0) [0|255] "" Node\n' if signals else ''
        dbc = f'''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 8 Node
 SG_ Mux M : 0|8@1+ (1,0) [2|255] "" Node
{signal_a}{signal_b}
BA_DEF_ SG_ "GenSigStartValue" INT 0 255;
BA_DEF_DEF_ "GenSigStartValue" 0;
BA_ "GenSigStartValue" SG_ 100 Mux {initial};
VAL_ 100 Mux 4 "Empty" 5 "Other" ;
'''
        database = cantools.database.load_string(dbc, database_format='dbc')
        return database.messages[0]

    @parameterized.expand([
        # the id 4 only exists as a choice, without any signals
        ('valid', 4, True, 4, False),
        # the id 1 is valid, but below the minimum
        ('invalid', 7, True, 2, True),
        ('valid_without_signals', 4, False, 4, False),
        ('invalid_without_signals', 7, False, 4, True),
    ])
    def test_initial_value_of_multiplexer_with_empty_branch(
            self, name, initial, signals, expected, is_warning_expected):
        database_message = self._load_multiplexed_message(initial, signals)

        for scaling in (False, True):
            with patch.object(cantools.tester.LOGGER, 'warning') as warning:
                message = cantools.tester.Message(
                    database_message, CanBus(), [], Queue(), False, scaling, False)

            self.assertEqual(message._can_message.data[0], expected, name)
            self.assertEqual(warning.called, is_warning_expected, name)

    def test_signed_multiplexer(self):
        # the multiplexer id 200 is the value -56
        database = cantools.database.load_string('''VERSION ""
NS_ :
BS_:
BU_: Node
BO_ 100 Msg: 2 Node
 SG_ Mux M : 0|8@1- (1,0) [0|0] "" Node
 SG_ A m200 : 8|8@1+ (1,0) [0|255] "" Node
''', database_format='dbc')

        for scaling in (False, True):
            message = cantools.tester.Message(
                database.messages[0], CanBus(), [], Queue(), False, scaling, False)
            self.assertEqual(message, {'Mux': -56, 'A': 0})
            self.assertEqual(message._can_message.data, b'\xc8\x00')

    def test_nested_multiplexers(self):
        # the initial value of the multiplexer S11 is 2, but only 3 and 5 are used
        database = cantools.database.load_file('tests/files/dbc/multiplex_2.dbc')
        tester = cantools.tester.Tester('', database, CanBus(), 'foo')
        self.assertEqual(tester.messages['ExtendedTypes']['S11'], 3)


if __name__ == '__main__':
    unittest.main()
