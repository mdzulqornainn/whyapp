"""Ubah isi kolom `chat.pesan` format sinyal lama menjadi frame bit.

Jalankan sekali sebagai akun database yang memiliki hak UPDATE.
Record AES-GCM berversi dilewati; migrasi ini tidak mendekripsi pesan.
"""

import asyncio
import os

import aiomysql

from app import bytes_to_frame_bits, decode_stored_message, frame_bits_to_bytes


async def main() -> None:
    mysql_user = os.getenv("MYSQL_USER")
    mysql_password = os.getenv("MYSQL_PASSWORD")
    if not mysql_user or not mysql_password:
        raise RuntimeError("Atur MYSQL_USER dan MYSQL_PASSWORD untuk migrasi.")
    connection = await aiomysql.connect(
        host=os.getenv("MYSQL_HOST", "127.0.0.1"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=mysql_user,
        password=mysql_password,
        db=os.getenv("MYSQL_DATABASE", "whyapp"),
        charset="utf8mb4",
        autocommit=False,
    )
    converted = skipped = failed = 0
    try:
        async with connection.cursor() as cursor:
            await cursor.execute("SELECT id_chat, pesan FROM chat")
            rows = await cursor.fetchall()
            for id_chat, pesan in rows:
                if isinstance(pesan, bytes) and pesan.startswith(b"\x01"):
                    skipped += 1
                    continue
                legacy_value = (
                    pesan.decode("ascii", errors="ignore")
                    if isinstance(pesan, bytes)
                    else pesan
                )
                if frame_bits_to_bytes(legacy_value) is not None:
                    skipped += 1
                    continue
                data_bytes = decode_stored_message(legacy_value)
                if data_bytes is None:
                    failed += 1
                    print(f"Tidak bisa dibaca, dilewati: id_chat={id_chat}")
                    continue
                await cursor.execute(
                    "UPDATE chat SET pesan = %s WHERE id_chat = %s",
                    (bytes_to_frame_bits(data_bytes), id_chat),
                )
                converted += 1
        await connection.commit()
    finally:
        connection.close()
    print(f"Selesai: {converted} diubah, {skipped} sudah frame bit, {failed} gagal.")


if __name__ == "__main__":
    asyncio.run(main())
