CREATE DATABASE IF NOT EXISTS whyapp
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

USE whyapp;

CREATE TABLE IF NOT EXISTS pengguna (
    user_id CHAR(36) PRIMARY KEY,
    nama_pengguna VARCHAR(100) NOT NULL UNIQUE,
    password VARCHAR(60) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS room (
    room_id VARCHAR(32) PRIMARY KEY,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS app_session (
    token_hash CHAR(64) PRIMARY KEY,
    user_id CHAR(36) NOT NULL,
    expires_at DATETIME NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_session_pengguna
        FOREIGN KEY (user_id) REFERENCES pengguna(user_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,
    INDEX idx_session_expiry (expires_at)
);

CREATE TABLE IF NOT EXISTS chat (
    id_chat BIGINT AUTO_INCREMENT PRIMARY KEY,
    room_id VARCHAR(32) NOT NULL,
    user_id CHAR(36) NOT NULL,
    -- Lawan bicara yang ada di room saat pesan dikirim. Riwayat hanya
    -- ditampilkan ke pengirim (user_id) dan penerima (penerima_id).
    penerima_id CHAR(36) NULL,
    -- Versi baru menyimpan version byte + IV + ciphertext AES-GCM.
    -- BYTE lama berisi frame bit; aplikasi masih dapat menampilkannya.
    pesan BLOB NOT NULL,
    waktu_kirim TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_chat_room
        FOREIGN KEY (room_id) REFERENCES room(room_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,
    CONSTRAINT fk_chat_pengguna
        FOREIGN KEY (user_id) REFERENCES pengguna(user_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,
    CONSTRAINT fk_chat_penerima
        FOREIGN KEY (penerima_id) REFERENCES pengguna(user_id)
        ON DELETE SET NULL
        ON UPDATE CASCADE,
    INDEX idx_chat_room_time (room_id, waktu_kirim)
);
