import unittest

from app import (
    bytes_to_frame_bits,
    decode_encrypted_record,
    encode_encrypted_record,
    frame_bits_to_bytes,
)


class FrameProtocolTests(unittest.TestCase):
    def test_complete_frame_for_character_one(self):
        frame = bytes_to_frame_bits([0x31])

        self.assertEqual(frame, "10011000110")
        self.assertEqual(frame_bits_to_bytes(frame), [0x31])

    def test_parity_rejects_one_data_bit_change(self):
        frame = "11011000110"

        self.assertIsNone(frame_bits_to_bytes(frame))

    def test_even_number_of_data_bit_changes_can_pass_parity(self):
        frame = "11111000110"

        self.assertEqual(frame_bits_to_bytes(frame), [0xF1])


class EncryptedStorageTests(unittest.TestCase):
    def test_binary_record_round_trips_and_is_compact(self):
        frame_count = 1000
        iv = bytes(range(12))
        ciphertext = bytes((frame_count * 11 + 7) // 8 + 16)

        record = encode_encrypted_record(frame_count, iv, ciphertext)

        self.assertIsNotNone(record)
        self.assertEqual(len(record), 33 + (frame_count * 11 + 7) // 8)
        self.assertEqual(decode_encrypted_record(record), (frame_count, iv, ciphertext))

    def test_invalid_frame_count_or_ciphertext_length_is_rejected(self):
        self.assertIsNone(encode_encrypted_record(0, bytes(12), bytes(16)))
        self.assertIsNone(encode_encrypted_record(1, bytes(12), bytes(16)))


if __name__ == "__main__":
    unittest.main()
