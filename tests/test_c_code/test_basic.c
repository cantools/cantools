/* Include the generated files first to test that all required header
   files are included. */
#include "motohawk.h"
#include "motohawk_use_round.h"
#include "padding_bit_order.h"
#include "vehicle.h"
#include "open_actuator.h"
#include "multiplex.h"
#include "multiplex_2.h"
#include "floating_point.h"
#include "floating_point_16.h"
#include "no_signals.h"
#include "signed.h"
#include "exact_integers.h"
#include "exact_float.h"
#include "my_database_name.h"
#include "min_max_only_6_0.h"
#include "abs.h"

#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <math.h>
#include "test_framework/unity.h"

#define ABS_TOL 0.000001

void test_motohawk_example_message(void) {
    struct {
        struct motohawk_example_message_t unpacked;
        uint8_t packed[8];
    } datas[3] = {
        {
            .unpacked = {
                .temperature = 55,
                .average_radius = 32,
                .enable = 1
            },
            .packed = "\xc0\x06\xe0\x00\x00\x00\x00\x00"
        },
        {
            .unpacked = {
                .temperature = -2047,
                .average_radius = 0,
                .enable = 0
            },
            .packed = "\x01\x00\x20\x00\x00\x00\x00\x00"
        },
        {
            .unpacked = {
                .temperature = -2048,
                .average_radius = 0,
                .enable = 0
            },
            .packed = "\x01\x00\x00\x00\x00\x00\x00\x00"
        }
    };
    struct motohawk_example_message_t unpacked;
    uint8_t buf[8];
    int i;

    for (i = 0; i < 3; i++) {
        memset(&buf[0], 0, sizeof(buf));
        TEST_ASSERT_EQUAL(motohawk_example_message_pack(&buf[0],
                                                        &datas[i].unpacked,
                                                        sizeof(buf)), 8);
        TEST_ASSERT_EQUAL_MEMORY(&buf[0], &datas[i].packed[0], sizeof(buf));
        memset(&unpacked, 0, sizeof(unpacked));
        TEST_ASSERT_EQUAL(motohawk_example_message_unpack(&unpacked,
                                                          &buf[0],
                                                          sizeof(buf)), 0);
        TEST_ASSERT_TRUE(unpacked.temperature == datas[i].unpacked.temperature);
        TEST_ASSERT_TRUE(unpacked.average_radius == datas[i].unpacked.average_radius);
        TEST_ASSERT_TRUE(unpacked.enable == datas[i].unpacked.enable);

        TEST_ASSERT_TRUE(motohawk_example_message_enable_is_in_range(
                        unpacked.enable));
        TEST_ASSERT_TRUE(motohawk_example_message_average_radius_is_in_range(
                        unpacked.average_radius));
        TEST_ASSERT_TRUE(motohawk_example_message_temperature_is_in_range(
                        unpacked.temperature));
    }
}

void test_padding_bit_order_msg0(void) {
    struct padding_bit_order_msg0_t unpacked;
    uint8_t buf[8];

    unpacked.a = 0x2c9;
    unpacked.b = 1;
    unpacked.c = 0x2c9;
    unpacked.d = 0;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(padding_bit_order_msg0_pack(&buf[0],
                                                  &unpacked,
                                                  sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                                  "\x82\xc9\x00\x00\x02\xc9\x00\x00",
                                  sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(padding_bit_order_msg0_unpack(&unpacked,
                                                    &buf[0],
                                                    sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.a == 0x2c9);
    TEST_ASSERT_TRUE(unpacked.b == 1);
    TEST_ASSERT_TRUE(unpacked.c == 0x2c9);
    TEST_ASSERT_TRUE(unpacked.d == 0);
}

void test_padding_bit_order_msg1(void) {
    struct padding_bit_order_msg1_t unpacked;
    uint8_t buf[8];

    unpacked.e = 1;
    unpacked.f = 0x2c9;
    unpacked.g = 0;
    unpacked.h = 0x2c9;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(padding_bit_order_msg1_pack(&buf[0],
                                                  &unpacked,
                                                  sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                                  "\x93\x05\x00\x00\x92\x05\x00\x00",
                                  sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(padding_bit_order_msg1_unpack(&unpacked,
                                                    &buf[0],
                                                    sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.e == 1);
    TEST_ASSERT_TRUE(unpacked.f == 0x2c9);
    TEST_ASSERT_TRUE(unpacked.g == 0);
    TEST_ASSERT_TRUE(unpacked.h == 0x2c9);
}

void test_padding_bit_order_msg2(void) {
    struct padding_bit_order_msg2_t unpacked;
    uint8_t buf[8];

    unpacked.i = 1;
    unpacked.j = 2;
    unpacked.k = 3;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(padding_bit_order_msg2_pack(&buf[0],
                                                  &unpacked,
                                                  sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                                  "\x21\x03\x00\x00\x00\x00\x00\x00",
                                  sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(padding_bit_order_msg2_unpack(&unpacked,
                                                    &buf[0],
                                                    sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.i == 1);
    TEST_ASSERT_TRUE(unpacked.j == 2);
    TEST_ASSERT_TRUE(unpacked.k == 3);
}

void test_padding_bit_order_msg3(void) {
    struct padding_bit_order_msg3_t unpacked;
    uint8_t buf[8];

    unpacked.l = 0x0123456789abcdef;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(padding_bit_order_msg3_pack(&buf[0],
                                                  &unpacked,
                                                  sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                     "\x01\x23\x45\x67\x89\xab\xcd\xef",
                     sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(padding_bit_order_msg3_unpack(&unpacked,
                                                    &buf[0],
                                                    sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.l == 0x0123456789abcdef);
}

void test_padding_bit_order_msg4(void) {
    struct padding_bit_order_msg4_t unpacked;
    uint8_t buf[8];

    unpacked.m = 0x0123456789abcdef;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(padding_bit_order_msg4_pack(&buf[0],
                                                  &unpacked,
                                                  sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                             "\xef\xcd\xab\x89\x67\x45\x23\x01",
                             sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(padding_bit_order_msg4_unpack(&unpacked,
                                                    &buf[0],
                                                    sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.m == 0x0123456789abcdef);
}

void test_multiplex(void) {
    struct {
        struct multiplex_message1_t unpacked;
        uint8_t packed[8];
    } datas[3] = {
        {
            .unpacked = {
                .multiplexor = 8,
                .bit_c = 1,
                .bit_g = 1,
                .bit_j = 1,
                .bit_l = 1
            },
            .packed = "\x20\x00\x8c\x01\x00\x00\x00\x00"
        },
        {
            .unpacked = {
                .multiplexor = 16,
                .bit_c = 1,
                .bit_g = 1,
                .bit_j = 1,
                .bit_l = 1
            },
            .packed = "\x40\x00\x8c\x01\x00\x00\x00\x00"
        },
        {
            .unpacked = {
                .multiplexor = 24,
                .bit_a = 1,
                .bit_b = 1,
                .bit_c = 1,
                .bit_d = 1,
                .bit_e = 1,
                .bit_f = 1,
                .bit_g = 1,
                .bit_h = 1,
                .bit_j = 1,
                .bit_k = 1,
                .bit_l = 1
            },
            .packed = "\x60\x00\x8c\x35\xc3\x00\x00\x00"
        }
    };
    struct multiplex_message1_t unpacked;
    uint8_t buf[8];
    int i;

    for (i = 0; i < 3; i++) {
        memset(&buf[0], 0, sizeof(buf));
        TEST_ASSERT_EQUAL(multiplex_message1_pack(&buf[0],
                                                  &datas[i].unpacked,
                                                  sizeof(buf)), 8);
        TEST_ASSERT_EQUAL_MEMORY(&buf[0], &datas[i].packed[0], sizeof(buf));
        memset(&unpacked, 0, sizeof(unpacked));
        TEST_ASSERT_EQUAL(multiplex_message1_unpack(&unpacked,
                                                    &buf[0],
                                                    sizeof(buf)), 0);
        TEST_ASSERT_TRUE(unpacked.multiplexor == datas[i].unpacked.multiplexor);
        TEST_ASSERT_TRUE(unpacked.bit_a == datas[i].unpacked.bit_a);
        TEST_ASSERT_TRUE(unpacked.bit_b == datas[i].unpacked.bit_b);
        TEST_ASSERT_TRUE(unpacked.bit_c == datas[i].unpacked.bit_c);
        TEST_ASSERT_TRUE(unpacked.bit_d == datas[i].unpacked.bit_d);
        TEST_ASSERT_TRUE(unpacked.bit_e == datas[i].unpacked.bit_e);
        TEST_ASSERT_TRUE(unpacked.bit_f == datas[i].unpacked.bit_f);
        TEST_ASSERT_TRUE(unpacked.bit_g == datas[i].unpacked.bit_g);
        TEST_ASSERT_TRUE(unpacked.bit_h == datas[i].unpacked.bit_h);
        TEST_ASSERT_TRUE(unpacked.bit_j == datas[i].unpacked.bit_j);
        TEST_ASSERT_TRUE(unpacked.bit_k == datas[i].unpacked.bit_k);
        TEST_ASSERT_TRUE(unpacked.bit_l == datas[i].unpacked.bit_l);
    }
}

void test_multiplex_2_extended(void) {
    struct {
        struct multiplex_2_extended_t unpacked;
        uint8_t packed[8];
    } datas[3] = {
        {
            .unpacked = {
                .s0 = 0,
                .s1 = 2,
                .s2 = 0,
                .s3 = 0,
                .s4 = 10000,
                .s5 = 0,
                .s6 = 1,
                .s7 = 33,
                .s8 = 0
            },
            .packed = "\x20\x10\x27\x00\x01\x21\x00\x00"
        },
        {
            .unpacked = {
                .s0 = 0,
                .s1 = 0,
                .s2 = 100,
                .s3 = 5000,
                .s4 = 0,
                .s5 = 0,
                .s6 = 2,
                .s7 = 0,
                .s8 = 22
            },
            .packed = "\x00\x64\x88\x13\x02\x16\x00\x00"
        },
        {
            .unpacked = {
                .s0 = 1,
                .s1 = 0,
                .s2 = 0,
                .s3 = 0,
                .s4 = 0,
                .s5 = 3,
                .s6 = 1,
                .s7 = 772,
                .s8 = 0
            },
            .packed = "\x31\x00\x00\x00\x01\x04\x03\x00"
        },
    };
    struct multiplex_2_extended_t unpacked;
    uint8_t buf[8];
    int i;

    for (i = 0; i < 3; i++) {
        memset(&buf[0], 0, sizeof(buf));
        TEST_ASSERT_EQUAL(multiplex_2_extended_pack(&buf[0],
                                                    &datas[i].unpacked,
                                                    sizeof(buf)), 8);
        TEST_ASSERT_EQUAL_MEMORY(&buf[0], &datas[i].packed[0], sizeof(buf));
        memset(&unpacked, 0, sizeof(unpacked));
        TEST_ASSERT_EQUAL(multiplex_2_extended_unpack(&unpacked,
                                                      &buf[0],
                                                      sizeof(buf)), 0);
        TEST_ASSERT_TRUE(unpacked.s0 == datas[i].unpacked.s0);
        TEST_ASSERT_TRUE(unpacked.s1 == datas[i].unpacked.s1);
        TEST_ASSERT_TRUE(unpacked.s2 == datas[i].unpacked.s2);
        TEST_ASSERT_TRUE(unpacked.s3 == datas[i].unpacked.s3);
        TEST_ASSERT_TRUE(unpacked.s4 == datas[i].unpacked.s4);
        TEST_ASSERT_TRUE(unpacked.s5 == datas[i].unpacked.s5);
        TEST_ASSERT_TRUE(unpacked.s6 == datas[i].unpacked.s6);
        TEST_ASSERT_TRUE(unpacked.s7 == datas[i].unpacked.s7);
        TEST_ASSERT_TRUE(unpacked.s8 == datas[i].unpacked.s8);
    }
}

void test_floating_point_message1(void) {
    double signal1 = -129.448;
    struct floating_point_message1_t unpacked;
    uint8_t buf[8];

    unpacked.signal1 = signal1;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(floating_point_message1_pack(&buf[0],
                                                   &unpacked,
                                                   sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                             "\x75\x93\x18\x04\x56\x2e\x60\xc0",
                             sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(floating_point_message1_unpack(&unpacked,
                                                     &buf[0],
                                                     sizeof(buf)), 0);
    TEST_ASSERT_EQUAL_MEMORY(&unpacked.signal1, &signal1, sizeof(unpacked.signal1));
}

void test_floating_point_message2(void) {
    float signal1 = 129.5f;
    float signal2 = 1234500.5f;
    struct floating_point_message2_t unpacked;
    uint8_t buf[8];

    unpacked.signal1 = signal1;
    unpacked.signal2 = signal2;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(floating_point_message2_pack(&buf[0],
                                                   &unpacked,
                                                   sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                                  "\x00\x80\x01\x43\x24\xb2\x96\x49",
                                  sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(floating_point_message2_unpack(&unpacked,
                                                     &buf[0],
                                                     sizeof(buf)), 0);

    TEST_ASSERT_EQUAL_MEMORY(&unpacked.signal1, &signal1, sizeof(unpacked.signal1));
    TEST_ASSERT_EQUAL_MEMORY(&unpacked.signal2, &signal2, sizeof(unpacked.signal2));
}

void test_exact_integers(void) {
    const uint64_t count = UINT64_MAX - 1;
    const int64_t ticks = -INT64_C(9007199254740993);
    const uint64_t number = UINT64_C(9007199254740993); /* 2^53 + 1 */
    const uint32_t index = 16777217u; /* 2^24 + 1 */

    TEST_ASSERT_TRUE(exact_integers_counter_count_encode(
        exact_integers_counter_count_decode(UINT64_MAX)) == UINT64_MAX);
    TEST_ASSERT_TRUE(exact_integers_position_ticks_encode(
        exact_integers_position_ticks_decode(INT64_MIN)) == INT64_MIN);
    TEST_ASSERT_TRUE(exact_integers_position_ticks_encode(
        exact_integers_position_ticks_decode(INT64_MAX)) == INT64_MAX);
    TEST_ASSERT_TRUE(exact_integers_counter_count_encode(
        exact_integers_counter_count_decode(count)) == count);
    TEST_ASSERT_TRUE(exact_integers_position_ticks_encode(
        exact_integers_position_ticks_decode(ticks)) == ticks);
    TEST_ASSERT_TRUE(exact_integers_sequence_number_encode(
        exact_integers_sequence_number_decode(number)) == number);
    TEST_ASSERT_TRUE(exact_float_sample_index_encode(
        exact_float_sample_index_decode(index)) == index);
    TEST_ASSERT_TRUE(exact_integers_counter_count_is_in_phys_range(count));
    TEST_ASSERT_FALSE(exact_integers_counter_count_is_in_phys_range(UINT64_MAX));

    /* The C argument can hold more bits than the CAN signal. */
    TEST_ASSERT_EQUAL_INT8(-64, exact_integers_sample_delta_encode(INT8_MIN));
    TEST_ASSERT_EQUAL_INT8(63, exact_integers_sample_delta_encode(INT8_MAX));
    TEST_ASSERT_TRUE(exact_float_sample_delta_is_in_phys_range(-64));
    TEST_ASSERT_FALSE(exact_float_sample_delta_is_in_phys_range(-65));
    TEST_ASSERT_EQUAL_UINT32(16777215u, exact_float_sample_value_encode(UINT32_MAX));
    TEST_ASSERT_FALSE(exact_float_sample_index_is_in_phys_range(33554432u));
    TEST_ASSERT_EQUAL_UINT32(33554431u, exact_float_sample_index_encode(UINT32_MAX));
    TEST_ASSERT_TRUE(exact_integers_timestamp_time_encode(UINT64_MAX) == UINT64_C(9007199254740991));

    /* Scaling and offsets still use floating point. */
    TEST_ASSERT_EQUAL_DOUBLE(2.5, exact_integers_distance_length_decode(3));
    TEST_ASSERT_TRUE(exact_integers_distance_length_encode(2.25) == 3);
    TEST_ASSERT_EQUAL_UINT8(1u, exact_float_sample_bias_encode(-9.0f));
    TEST_ASSERT_TRUE(exact_float_sample_bias_decode(1) == -9.0f);
    TEST_ASSERT_FALSE(exact_float_sample_bias_is_in_phys_range(-10.5f));
}

void test_floating_point_16_message1(void) {
    struct floating_point_16_message1_t unpacked;
    uint8_t buf[8];

    /* An ordinary, the largest and the smallest positive value. */
    unpacked.signal1 = -2.5f;
    unpacked.signal2 = 65504.0f;
    unpacked.signal3 = 1.0f / 16777216.0f;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(floating_point_16_message1_pack(&buf[0],
                                                      &unpacked,
                                                      sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                             "\x00\xc1\xfe\xf7\x00\x00\x01\x00",
                             sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(floating_point_16_message1_unpack(&unpacked,
                                                        &buf[0],
                                                        sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.signal1 == -2.5f);
    TEST_ASSERT_TRUE(unpacked.signal2 == 65504.0f);
    TEST_ASSERT_TRUE(unpacked.signal3 == 1.0f / 16777216.0f);

    /* The payload of a NaN is kept. */
    TEST_ASSERT_EQUAL(floating_point_16_message1_unpack(&unpacked,
                                                        (const uint8_t *)"\x01\x7e\x00\x00\x00\x00\x00\x00",
                                                        sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.signal1 != unpacked.signal1);
    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(floating_point_16_message1_pack(&buf[0],
                                                      &unpacked,
                                                      sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                             "\x01\x7e\x00\x00\x00\x00\x00\x00",
                             sizeof(buf));
}

static uint16_t pack_floating_point_16_signal1(float value)
{
    struct floating_point_16_message1_t unpacked;
    uint8_t buf[8];

    memset(&unpacked, 0, sizeof(unpacked));
    unpacked.signal1 = value;
    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(floating_point_16_message1_pack(&buf[0],
                                                      &unpacked,
                                                      sizeof(buf)), 8);

    return (uint16_t)(buf[0] | (buf[1] << 8));
}

static float unpack_floating_point_16_signal1(uint16_t value)
{
    struct floating_point_16_message1_t unpacked;
    uint8_t buf[8];

    memset(&buf[0], 0, sizeof(buf));
    buf[0] = (uint8_t)value;
    buf[1] = (uint8_t)(value >> 8);
    TEST_ASSERT_EQUAL(floating_point_16_message1_unpack(&unpacked,
                                                        &buf[0],
                                                        sizeof(buf)), 0);

    return unpacked.signal1;
}

static float float_from_bits(uint32_t bits)
{
    float value;

    memcpy(&value, &bits, sizeof(value));

    return value;
}

static uint32_t float_to_bits(float value)
{
    uint32_t bits;

    memcpy(&bits, &value, sizeof(bits));

    return bits;
}

void test_floating_point_16_rounding(void) {
    /* Signed zeros and infinities. */
    TEST_ASSERT_EQUAL_HEX16(0x0000, pack_floating_point_16_signal1(0.0f));
    TEST_ASSERT_EQUAL_HEX16(0x8000, pack_floating_point_16_signal1(-0.0f));
    TEST_ASSERT_EQUAL_HEX16(0x7c00, pack_floating_point_16_signal1(float_from_bits(0x7f800000u)));
    TEST_ASSERT_EQUAL_HEX16(0xfc00, pack_floating_point_16_signal1(float_from_bits(0xff800000u)));
    TEST_ASSERT_EQUAL_HEX32(0x80000000u, float_to_bits(unpack_floating_point_16_signal1(0x8000)));
    TEST_ASSERT_EQUAL_HEX32(0x7f800000u, float_to_bits(unpack_floating_point_16_signal1(0x7c00)));
    TEST_ASSERT_EQUAL_HEX32(0xff800000u, float_to_bits(unpack_floating_point_16_signal1(0xfc00)));

    /* Overflow. 65520 is half way between 65504 and 65536. */
    TEST_ASSERT_EQUAL_HEX16(0x7bff, pack_floating_point_16_signal1(65519.0f));
    TEST_ASSERT_EQUAL_HEX16(0x7c00, pack_floating_point_16_signal1(65520.0f));
    TEST_ASSERT_EQUAL_HEX16(0xfc00, pack_floating_point_16_signal1(-1e6f));

    /* Normal values, ties to even. */
    TEST_ASSERT_EQUAL_HEX16(0x3c00, pack_floating_point_16_signal1(1.0f + 1.0f / 2048.0f));
    TEST_ASSERT_EQUAL_HEX16(0x3c02, pack_floating_point_16_signal1(1.0f + 3.0f / 2048.0f));
    TEST_ASSERT_EQUAL_HEX16(0x3c01, pack_floating_point_16_signal1(float_from_bits(0x3f801001u)));

    /* Underflow. 2^-25 is half way between 0 and 2^-24. */
    TEST_ASSERT_EQUAL_HEX16(0x0000, pack_floating_point_16_signal1(float_from_bits(0x33000000u)));
    TEST_ASSERT_EQUAL_HEX16(0x0001, pack_floating_point_16_signal1(float_from_bits(0x33000001u)));
    TEST_ASSERT_EQUAL_HEX16(0x8000, pack_floating_point_16_signal1(float_from_bits(0xb2800000u)));
    TEST_ASSERT_EQUAL_HEX16(0x0000, pack_floating_point_16_signal1(float_from_bits(0x00000001u)));

    /* Subnormal values, ties to even. */
    TEST_ASSERT_EQUAL_HEX16(0x0002, pack_floating_point_16_signal1(3.0f / 33554432.0f));
    TEST_ASSERT_EQUAL_HEX16(0x0002, pack_floating_point_16_signal1(5.0f / 33554432.0f));
    TEST_ASSERT_EQUAL_HEX16(0x83ff, pack_floating_point_16_signal1(-1023.0f / 16777216.0f));
    TEST_ASSERT_TRUE(unpack_floating_point_16_signal1(0x83ff) == -1023.0f / 16777216.0f);
    TEST_ASSERT_TRUE(unpack_floating_point_16_signal1(0x0200) == 1.0f / 32768.0f);

    /* The largest subnormal value rounds up to the smallest normal value. */
    TEST_ASSERT_EQUAL_HEX16(0x0400, pack_floating_point_16_signal1(2047.0f / 33554432.0f));
    TEST_ASSERT_EQUAL_HEX16(0x03ff, pack_floating_point_16_signal1(float_from_bits(0x387fbfffu)));
    TEST_ASSERT_TRUE(unpack_floating_point_16_signal1(0x0400) == 1.0f / 16384.0f);

    /* The scale of signal 3. */
    TEST_ASSERT_TRUE(floating_point_16_message1_signal3_encode(-3.0) == -6.0f);
    TEST_ASSERT_TRUE(floating_point_16_message1_signal3_decode(-6.0f) == -3.0);
}

void test_signed_message64(void) {
    struct signed_message64_t unpacked;
    uint8_t buf[8];

    unpacked.s64 = -5;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(signed_message64_pack(&buf[0],
                                            &unpacked,
                                            sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                             "\xfb\xff\xff\xff\xff\xff\xff\xff",
                             sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(signed_message64_unpack(&unpacked,
                                              &buf[0],
                                              sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.s64 == -5);
}

void test_signed_message33(void) {
    struct signed_message33_t unpacked;
    uint8_t buf[8];

    unpacked.s33 = -5;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(signed_message33_pack(&buf[0],
                                            &unpacked,
                                            sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                             "\xfb\xff\xff\xff\x01\x00\x00\x00",
                             sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(signed_message33_unpack(&unpacked,
                                              &buf[0],
                                              sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.s33 == -5);
}

void test_signed_message32(void) {
    struct signed_message32_t unpacked;
    uint8_t buf[8];

    unpacked.s32 = -5;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(signed_message32_pack(&buf[0],
                                            &unpacked,
                                            sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                             "\xfb\xff\xff\xff\x00\x00\x00\x00",
                             sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(signed_message32_unpack(&unpacked,
                                              &buf[0],
                                              sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.s32 == -5);
}

void test_signed_message64big(void) {
    struct signed_message64big_t unpacked;
    uint8_t buf[8];

    unpacked.s64big = -5;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(signed_message64big_pack(&buf[0],
                                               &unpacked,
                                               sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                                  "\xff\xff\xff\xff\xff\xff\xff\xfb",
                                  sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(signed_message64big_unpack(&unpacked,
                                                 &buf[0],
                                                 sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.s64big == -5);
}

void test_signed_message33big(void) {
    struct signed_message33big_t unpacked;
    uint8_t buf[8];

    unpacked.s33big = -5;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(signed_message33big_pack(&buf[0],
                                               &unpacked,
                                               sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                                  "\xff\xff\xff\xfd\x80\x00\x00\x00",
                                  sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(signed_message33big_unpack(&unpacked,
                                                 &buf[0],
                                                 sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.s33big == -5);
}

void test_signed_message32big(void) {
    struct signed_message32big_t unpacked;
    uint8_t buf[8];

    unpacked.s32big = -5;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(signed_message32big_pack(&buf[0],
                                               &unpacked,
                                               sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                                  "\xff\xff\xff\xfb\x00\x00\x00\x00",
                                  sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(signed_message32big_unpack(&unpacked,
                                                 &buf[0],
                                                 sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.s32big == -5);
}

void test_signed_message378910(void) {
    struct signed_message378910_t unpacked;
    uint8_t buf[8];

    unpacked.s7 = -40;
    unpacked.s8big = 0x5a;
    unpacked.s9 = 0xa5;
    unpacked.s8 = -43;
    unpacked.s3big = -4;
    unpacked.s3 = 1;
    unpacked.s10big = -253;
    unpacked.s7big = -9;

    memset(&buf[0], 0, sizeof(buf));
    TEST_ASSERT_EQUAL(signed_message378910_pack(&buf[0],
                                                &unpacked,
                                                sizeof(buf)), 8);
    TEST_ASSERT_EQUAL_MEMORY(&buf[0],
                                  "\xb0\xb4\x4a\x55\x87\x01\x81\xf7",
                                  sizeof(buf));
    memset(&unpacked, 0, sizeof(unpacked));
    TEST_ASSERT_EQUAL(signed_message378910_unpack(&unpacked,
                                                  &buf[0],
                                                  sizeof(buf)), 0);
    TEST_ASSERT_TRUE(unpacked.s7 == -40);
    TEST_ASSERT_TRUE(unpacked.s8big == 0x5a);
    TEST_ASSERT_TRUE(unpacked.s9 == 0xa5);
    TEST_ASSERT_TRUE(unpacked.s8 == -43);
    TEST_ASSERT_TRUE(unpacked.s3big == -4);
    TEST_ASSERT_TRUE(unpacked.s3 == 1);
    TEST_ASSERT_TRUE(unpacked.s10big == -253);
    TEST_ASSERT_TRUE(unpacked.s7big == -9);
}

void test_is_in_range(void) {
    /* Missing limits. Check that it fits in its number of bits. */
    TEST_ASSERT_TRUE(motohawk_example_message_enable_is_in_range(0));
    TEST_ASSERT_TRUE(motohawk_example_message_enable_is_in_range(1));
    TEST_ASSERT_FALSE(motohawk_example_message_enable_is_in_range(2));

    /* Unsigned value with 0 as lower limit. */
    TEST_ASSERT_TRUE(motohawk_example_message_average_radius_is_in_range(0));
    TEST_ASSERT_TRUE(motohawk_example_message_average_radius_is_in_range(50));
    TEST_ASSERT_FALSE(motohawk_example_message_average_radius_is_in_range(51));

    /* Signed value with upper and lower limits. */
    TEST_ASSERT_FALSE(motohawk_example_message_temperature_is_in_range(-2049));
    TEST_ASSERT_TRUE(motohawk_example_message_temperature_is_in_range(-2048));
    TEST_ASSERT_TRUE(motohawk_example_message_temperature_is_in_range(2047));
    TEST_ASSERT_FALSE(motohawk_example_message_temperature_is_in_range(2048));
}

void test_encode_decode(void) {
    /* Scale=1 and offset=0. */
    TEST_ASSERT_EQUAL(motohawk_example_message_enable_encode(1.0), 1);
    TEST_ASSERT_DOUBLE_WITHIN(ABS_TOL, motohawk_example_message_enable_decode(5), 5.0);

    /* Scale=0.1 and offset=0. */
    TEST_ASSERT_EQUAL(motohawk_example_message_average_radius_encode(5.0), 50);
    TEST_ASSERT_DOUBLE_WITHIN(ABS_TOL, motohawk_example_message_average_radius_decode(50), 5.0);

    /* Scale=0.01 and offset=250. */
    TEST_ASSERT_EQUAL(motohawk_example_message_temperature_encode(251.0), 100);
    TEST_ASSERT_DOUBLE_WITHIN(ABS_TOL, motohawk_example_message_temperature_decode(100), 251.0);
}

void test_unsigned_encode_negative(void) {
    int value;

    /* Clamp negative raw values while preserving nonnegative conversions. */
    for (value = -257; value <= 1; value++) {
        TEST_ASSERT_EQUAL_UINT8((value < 0) ? 0u : (uint8_t)value,
                                motohawk_example_message_enable_encode((double)value));
    }

    /* Scaling, rounding and all generated unsigned integer widths. */
    TEST_ASSERT_EQUAL_UINT8(0u,
                            motohawk_example_message_average_radius_encode(-0.1));
    TEST_ASSERT_EQUAL_UINT8(0u,
                            motohawk_use_round_example_message_average_radius_encode(-0.2));
    TEST_ASSERT_EQUAL_UINT16(0u,
                             abs_bremse_33_whlspeed_fr_encode(-0.015625));
    TEST_ASSERT_EQUAL_UINT32(0u,
                             vehicle_rt_dl1_mk3_gps_time_gps_time_encode(-0.001));
    TEST_ASSERT_EQUAL_UINT64(0u,
                             padding_bit_order_msg3_l_encode(-1.0));
    TEST_ASSERT_EQUAL_UINT64(0u,
                             padding_bit_order_msg3_l_encode(-1.0e100));
    /* A negative physical value may still produce a positive raw value. */
    TEST_ASSERT_TRUE(abs_mm5_10_tx1_yaw_rate_encode(-163.0) > 0u);
    TEST_ASSERT_EQUAL_UINT64(0x8000000000000000ull,
                             padding_bit_order_msg3_l_encode(9223372036854775808.0));
}

void test_encode_saturation(void) {
    int value;

    /* Unsigned: saturate to the signal's bit width (1 bit). */
    for (value = -4; value <= 4; value++) {
        TEST_ASSERT_EQUAL_UINT8((value < 0) ? 0u : (value > 1) ? 1u : (uint8_t)value,
                                motohawk_example_message_enable_encode((double)value));
    }

    /* Unsigned 6 bit, scale 0.1. */
    TEST_ASSERT_EQUAL_UINT8(63u,
                            motohawk_example_message_average_radius_encode(6.4));
    TEST_ASSERT_EQUAL_UINT8(63u,
                            motohawk_example_message_average_radius_encode(1.0e30));
    TEST_ASSERT_EQUAL_UINT8(63u,
                            motohawk_use_round_example_message_average_radius_encode(100.0));

    /* Unsigned 16, 32 and 64 bit. */
    TEST_ASSERT_EQUAL_UINT16(UINT16_MAX,
                             abs_bremse_33_whlspeed_fr_encode(1.0e30));
    TEST_ASSERT_EQUAL_UINT32(UINT32_MAX,
                             vehicle_rt_dl1_mk3_gps_time_gps_time_encode(1.0e30));
    TEST_ASSERT_EQUAL_UINT64(UINT64_MAX,
                             padding_bit_order_msg3_l_encode(1.0e30));

    /* Signed 7 bit, both sides. */
    TEST_ASSERT_EQUAL_INT8(63, signed_message378910_s7_encode(64.0));
    TEST_ASSERT_EQUAL_INT8(63, signed_message378910_s7_encode(1000.0));
    TEST_ASSERT_EQUAL_INT8(-64, signed_message378910_s7_encode(-65.0));
    TEST_ASSERT_EQUAL_INT8(-64, signed_message378910_s7_encode(-1000.0));
    TEST_ASSERT_EQUAL_INT8(-64, signed_message378910_s7_encode(-64.0));
    TEST_ASSERT_EQUAL_INT8(5, signed_message378910_s7_encode(5.0));
    TEST_ASSERT_EQUAL_INT8(-5, signed_message378910_s7_encode(-5.0));

    /* Signed 3 bit. */
    TEST_ASSERT_EQUAL_INT8(3, signed_message378910_s3_encode(4.0));
    TEST_ASSERT_EQUAL_INT8(-4, signed_message378910_s3_encode(-5.0));

    /* Signed 10, 32 and 64 bit. */
    TEST_ASSERT_EQUAL_INT16(511, signed_message378910_s10big_encode(1.0e30));
    TEST_ASSERT_EQUAL_INT16(-512, signed_message378910_s10big_encode(-1.0e30));
    TEST_ASSERT_EQUAL_INT32(INT32_MAX, signed_message32_s32_encode(1.0e30));
    TEST_ASSERT_EQUAL_INT32(INT32_MIN, signed_message32_s32_encode(-1.0e30));
    TEST_ASSERT_EQUAL_INT64(INT64_MAX, signed_message64_s64_encode(1.0e30));
    TEST_ASSERT_EQUAL_INT64(INT64_MIN, signed_message64_s64_encode(-1.0e30));
    TEST_ASSERT_EQUAL_INT64(INT64_MAX, signed_message64_s64_encode(9223372036854775808.0));
}

void test_encode_decode_trunc_vs_round(void) {
    /* Scale=0.1 and offset=0. Truncation */
    TEST_ASSERT_EQUAL(motohawk_example_message_average_radius_encode(2.000000), 20);
    TEST_ASSERT_EQUAL(motohawk_example_message_average_radius_encode(1.999999), 19);
    TEST_ASSERT_EQUAL(motohawk_example_message_average_radius_encode(1.950000), 19);
    TEST_ASSERT_EQUAL(motohawk_example_message_average_radius_encode(1.949999), 19);
    /* Scale=0.1 and offset=0. Rounding */
    TEST_ASSERT_EQUAL(motohawk_use_round_example_message_average_radius_encode(2.000000), 20);
    TEST_ASSERT_EQUAL(motohawk_use_round_example_message_average_radius_encode(1.999999), 20);
    TEST_ASSERT_EQUAL(motohawk_use_round_example_message_average_radius_encode(1.950000), 20);
    TEST_ASSERT_EQUAL(motohawk_use_round_example_message_average_radius_encode(1.949999), 19);

    /* Scale=0.01 and offset=250. Truncation */
    TEST_ASSERT_EQUAL(motohawk_example_message_temperature_encode(234.56), -1543);
    TEST_ASSERT_DOUBLE_WITHIN(ABS_TOL, motohawk_example_message_temperature_decode(-1543), 234.57);
    /* Scale=0.01 and offset=250. Rounding */
    TEST_ASSERT_EQUAL(motohawk_use_round_example_message_temperature_encode(234.56), -1544);
    TEST_ASSERT_DOUBLE_WITHIN(ABS_TOL, motohawk_use_round_example_message_temperature_decode(-1544), 234.56);
}

void test_unpack_does_not_modify_other_mux_signals(void) {
    uint8_t packed_mux_24[] = "\x60\x00\x8c\x35\xc3\x00\x00\x00";
    uint8_t packed_mux_8[] = "\x20\x00\x00\x00\x00\x00\x00\x00";
    struct multiplex_message1_t unpacked;

    memset(&unpacked, 0, sizeof(unpacked));

    /* First unpack, mux 24, which includes all signals. */
    TEST_ASSERT_EQUAL(multiplex_message1_unpack(&unpacked,
                                                &packed_mux_24[0],
                                                sizeof(packed_mux_24)), 0);
    TEST_ASSERT_EQUAL(unpacked.multiplexor, 24);
    TEST_ASSERT_EQUAL(unpacked.bit_a, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_b, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_c, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_d, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_e, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_f, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_g, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_h, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_j, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_k, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_l, 1);

    /* Second unpack, mux 8, which only includes four signals, which
       are all set to zero(0). */
    TEST_ASSERT_EQUAL(multiplex_message1_unpack(&unpacked,
                                                &packed_mux_8[0],
                                                sizeof(packed_mux_8)), 0);
    TEST_ASSERT_EQUAL(unpacked.multiplexor, 8);
    TEST_ASSERT_EQUAL(unpacked.bit_a, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_b, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_c, 0);
    TEST_ASSERT_EQUAL(unpacked.bit_d, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_e, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_f, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_g, 0);
    TEST_ASSERT_EQUAL(unpacked.bit_h, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_j, 0);
    TEST_ASSERT_EQUAL(unpacked.bit_k, 1);
    TEST_ASSERT_EQUAL(unpacked.bit_l, 0);
}
