"""Server untuk aplikasi chat P2P.

Server ini menangani autentikasi, signaling WebRTC, dan penyimpanan riwayat
berupa ciphertext AES-GCM. Kunci enkripsi dibuat di browser dan dibagikan
secara terpisah dari Room ID.
"""

from pathlib import Path
from http.cookies import SimpleCookie
from collections import defaultdict, deque
import base64
import binascii
import hashlib
import os
import re
import secrets
import time
import uuid

import aiomysql
import bcrypt
from aiohttp import web
import socketio


# ---------------------------------------------------------------------------
# Pengaturan dasar
# ---------------------------------------------------------------------------

PROJECT_FOLDER = Path(__file__).parent
PORT = int(os.getenv("PORT", "3001"))
MAX_USERS_IN_ROOM = 2
VALID_ROOM_ID = re.compile(r"^[A-Z0-9-]{4,32}$")
VALID_USERNAME = re.compile(r"^[A-Za-z0-9_.-]{3,100}$")
SESSION_COOKIE = "whyapp_session"
SESSION_TTL = 60 * 60 * 24 * 7
DB_POOL_KEY = web.AppKey("db_pool", aiomysql.Pool)
RATE_LIMITS: dict[tuple[str, str], deque[float]] = defaultdict(deque)
RATE_LIMIT_WINDOW = 15 * 60
RATE_LIMIT_LAST_CLEANUP = 0.0
AUTH_LIMITS = {"login": 5, "register": 3, "verify_password": 10}
ALLOWED_ORIGINS = {
    origin.strip().rstrip("/")
    for origin in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:3001,http://127.0.0.1:3001",
    ).split(",")
    if origin.strip()
}
TURN_URLS = [
    url.strip()
    for url in os.getenv("TURN_URLS", "").split(",")
    if url.strip()
]
TURN_USERNAME = os.getenv("TURN_USERNAME", "")
TURN_CREDENTIAL = os.getenv("TURN_CREDENTIAL", "")
STORAGE_VERSION = b"\x01"
AES_GCM_IV_BYTES = 12
MAX_MESSAGE_CHARS = 5955


# Socket.IO dipakai untuk "signaling", yaitu mengirim offer, answer, dan ICE.
socket_server = socketio.AsyncServer(
    async_mode="aiohttp",
    cors_allowed_origins=sorted(ALLOWED_ORIGINS),
)


@web.middleware
async def cors_middleware(request: web.Request, handler):
    origin = request.headers.get("Origin")
    normalized_origin = origin.rstrip("/") if origin else None
    if normalized_origin and normalized_origin not in ALLOWED_ORIGINS:
        return web.json_response({"message": "Origin tidak diizinkan."}, status=403)

    if request.method == "OPTIONS":
        response = web.Response(status=204)
    else:
        response = await handler(request)

    if normalized_origin:
        response.headers["Access-Control-Allow-Origin"] = normalized_origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Vary"] = "Origin"
    return response


web_app = web.Application(middlewares=[cors_middleware])
socket_server.attach(web_app)


async def init_database(app: web.Application) -> None:
    mysql_password = os.getenv("MYSQL_PASSWORD", "")
    mysql_user = os.getenv("MYSQL_USER", "whyapp_app").strip()
    if not mysql_password or mysql_user.lower() == "root":
        raise RuntimeError(
            "Atur MYSQL_USER ke akun aplikasi khusus dan MYSQL_PASSWORD sebelum menjalankan server."
        )
    app[DB_POOL_KEY] = await aiomysql.create_pool(
        host=os.getenv("MYSQL_HOST", "127.0.0.1"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=mysql_user,
        password=mysql_password,
        db=os.getenv("MYSQL_DATABASE", "whyapp"),
        autocommit=True,
        charset="utf8mb4",
        minsize=1,
        maxsize=10,
    )
    yield
    app[DB_POOL_KEY].close()
    await app[DB_POOL_KEY].wait_closed()


web_app.cleanup_ctx.append(init_database)


# ---------------------------------------------------------------------------
# Halaman web dan endpoint pemeriksaan
# ---------------------------------------------------------------------------

async def show_homepage(request: web.Request) -> web.FileResponse:
    """Kirim halaman utama ke browser."""
    return web.FileResponse(PROJECT_FOLDER / "static" / "index.html")


async def show_health(request: web.Request) -> web.Response:
    """Endpoint kecil untuk memastikan server sedang berjalan."""
    connected_users = socket_server.manager.rooms.get("/", {}).get("", set())
    return web.json_response(
        {
            "status": "ok",
            "connected_users": len(connected_users),
        }
    )


web_app.router.add_get("/", show_homepage)
web_app.router.add_get("/health", show_health)
web_app.router.add_static("/static", PROJECT_FOLDER / "static")


# ---------------------------------------------------------------------------
# Fungsi bantuan room
# ---------------------------------------------------------------------------

def users_in_room(room_id: str) -> set[str]:
    """Kembalikan semua socket ID yang berada di room tertentu."""
    rooms = socket_server.manager.rooms.get("/", {})
    return set(rooms.get(room_id, set()))


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def parse_json_object(request: web.Request) -> dict | None:
    try:
        data = await request.json()
    except (ValueError, web.HTTPBadRequest):
        return None
    return data if isinstance(data, dict) else None


async def session_from_token(token: str | None) -> dict | None:
    if not token:
        return None
    async with web_app[DB_POOL_KEY].acquire() as connection:
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(
                "SELECT s.user_id, p.nama_pengguna AS username "
                "FROM app_session s JOIN pengguna p ON p.user_id = s.user_id "
                "WHERE s.token_hash = %s AND s.expires_at > UTC_TIMESTAMP()",
                (token_digest(token),),
            )
            return await cursor.fetchone()


async def session_from_request(request: web.Request) -> dict | None:
    return await session_from_token(request.cookies.get(SESSION_COOKIE))


async def set_session(response: web.Response, request: web.Request, user: dict) -> None:
    token = secrets.token_urlsafe(32)
    async with web_app[DB_POOL_KEY].acquire() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "DELETE FROM app_session WHERE expires_at <= UTC_TIMESTAMP()"
            )
            await cursor.execute(
                "INSERT INTO app_session (token_hash, user_id, expires_at) "
                "VALUES (%s, %s, DATE_ADD(UTC_TIMESTAMP(), INTERVAL %s SECOND))",
                (token_digest(token), user["user_id"], SESSION_TTL),
            )
    secure_cookie = request.secure or os.getenv("COOKIE_SECURE", "").lower() in {
        "1", "true", "yes"
    }
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL,
        httponly=True,
        secure=secure_cookie,
        samesite="Lax",
        path="/",
    )


def rate_limit_response(request: web.Request, action: str) -> web.Response | None:
    global RATE_LIMIT_LAST_CLEANUP
    address = request.remote or "unknown"
    now = time.monotonic()
    if now - RATE_LIMIT_LAST_CLEANUP >= RATE_LIMIT_WINDOW:
        stale_keys = [
            key for key, values in RATE_LIMITS.items()
            if not values or now - values[-1] >= RATE_LIMIT_WINDOW
        ]
        for key in stale_keys:
            del RATE_LIMITS[key]
        RATE_LIMIT_LAST_CLEANUP = now
    attempts = RATE_LIMITS[(action, address)]
    while attempts and now - attempts[0] >= RATE_LIMIT_WINDOW:
        attempts.popleft()
    if len(attempts) >= AUTH_LIMITS[action]:
        retry_after = max(1, int(RATE_LIMIT_WINDOW - (now - attempts[0])))
        response = web.json_response(
            {"message": "Terlalu banyak percobaan. Coba lagi nanti."},
            status=429,
        )
        response.headers["Retry-After"] = str(retry_after)
        return response
    attempts.append(now)
    return None


async def fetch_user_by_name(name: str) -> dict | None:
    async with web_app[DB_POOL_KEY].acquire() as connection:
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(
                "SELECT user_id, nama_pengguna, password FROM pengguna "
                "WHERE nama_pengguna = %s",
                (name,),
            )
            return await cursor.fetchone()


async def fetch_password_hash(user_id: str) -> str | None:
    async with web_app[DB_POOL_KEY].acquire() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT password FROM pengguna WHERE user_id = %s",
                (user_id,),
            )
            row = await cursor.fetchone()
            return row[0] if row else None


async def register_user(request: web.Request) -> web.Response:
    limited = rate_limit_response(request, "register")
    if limited:
        return limited
    data = await parse_json_object(request)
    if data is None:
        return web.json_response({"message": "Data pendaftaran tidak valid."}, status=400)
    name = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    password_bytes = password.encode("utf-8")
    if not VALID_USERNAME.fullmatch(name) or not 8 <= len(password_bytes) <= 72:
        return web.json_response(
            {"message": "Username 3-100 karakter (huruf, angka, _, ., -) dan password 8-72 karakter."},
            status=400,
        )
    if await fetch_user_by_name(name):
        return web.json_response({"message": "Username sudah digunakan."}, status=409)
    user_id = str(uuid.uuid4())
    password_hash = bcrypt.hashpw(password_bytes, bcrypt.gensalt()).decode()
    try:
        async with web_app[DB_POOL_KEY].acquire() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    "INSERT INTO pengguna (user_id, nama_pengguna, password) VALUES (%s, %s, %s)",
                    (user_id, name, password_hash),
                )
    except aiomysql.IntegrityError:
        return web.json_response({"message": "Username sudah digunakan."}, status=409)
    response = web.json_response({"user_id": user_id, "username": name}, status=201)
    await set_session(response, request, {"user_id": user_id, "username": name})
    return response


async def login_user(request: web.Request) -> web.Response:
    limited = rate_limit_response(request, "login")
    if limited:
        return limited
    data = await parse_json_object(request)
    if data is None:
        return web.json_response({"message": "Data login tidak valid."}, status=400)
    name = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    password_bytes = password.encode("utf-8")
    user = await fetch_user_by_name(name)
    if (
        not user
        or not 8 <= len(password_bytes) <= 72
        or not bcrypt.checkpw(password_bytes, user["password"].encode())
    ):
        return web.json_response({"message": "Username atau password salah."}, status=401)
    response = web.json_response(
        {"user_id": user["user_id"], "username": user["nama_pengguna"]}
    )
    await set_session(
        response,
        request,
        {"user_id": user["user_id"], "username": user["nama_pengguna"]},
    )
    return response


async def logout_user(request: web.Request) -> web.Response:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        token_hash = token_digest(token)
        async with web_app[DB_POOL_KEY].acquire() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    "DELETE FROM app_session WHERE token_hash = %s",
                    (token_hash,),
                )
        connected_sockets = list(
            socket_server.manager.rooms.get("/", {}).get("", set())
        )
        for socket_id in connected_sockets:
            try:
                socket_data = await socket_server.get_session(socket_id)
            except KeyError:
                continue
            if socket_data.get("session_token_hash") == token_hash:
                await socket_server.disconnect(socket_id)
    response = web.json_response({"status": "ok"})
    response.del_cookie(SESSION_COOKIE, path="/")
    return response


async def current_user(request: web.Request) -> web.Response:
    session = await session_from_request(request)
    if not session:
        return web.json_response({"authenticated": False})
    return web.json_response(
        {"authenticated": True, "user_id": session["user_id"], "username": session["username"]}
    )


async def verify_account_password(request: web.Request) -> web.Response:
    limited = rate_limit_response(request, "verify_password")
    if limited:
        return limited
    session = await session_from_request(request)
    if not session:
        return web.json_response({"message": "Silakan masuk kembali."}, status=401)

    data = await parse_json_object(request)
    if data is None:
        return web.json_response({"message": "Data verifikasi tidak valid."}, status=400)
    password = data.get("password")
    password_hash = await fetch_password_hash(session["user_id"])
    password_bytes = password.encode() if isinstance(password, str) else b""
    if (
        not 8 <= len(password_bytes) <= 72
        or not password_hash
        or not bcrypt.checkpw(password_bytes, password_hash.encode())
    ):
        return web.json_response({"message": "Password akun salah."}, status=401)
    return web.json_response({"verified": True})


ROOM_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
ROOM_ID_ATTEMPTS = 10


def random_room_id() -> str:
    """Buat Room ID acak berformat XXXX-XXXX."""
    part = lambda: "".join(secrets.choice(ROOM_ALPHABET) for _ in range(4))
    return f"{part()}-{part()}"


async def create_room(request: web.Request) -> web.Response:
    """Buat Room ID baru yang dijamin belum ada di tabel `room`.

    ID langsung disimpan dengan INSERT. Jika ternyata sudah ada (duplicate
    key), dibuat ID lain. Cara ini aman walaupun dua orang menekan tombol
    bersamaan, karena pengecekan dan penyimpanan terjadi dalam satu query.
    """
    if not await session_from_request(request):
        return web.json_response({"message": "Silakan login terlebih dahulu."}, status=401)

    async with web_app[DB_POOL_KEY].acquire() as connection:
        async with connection.cursor() as cursor:
            for _ in range(ROOM_ID_ATTEMPTS):
                room_id = random_room_id()
                await cursor.execute(
                    "INSERT IGNORE INTO room (room_id) VALUES (%s)",
                    (room_id,),
                )
                if cursor.rowcount == 1:
                    return web.json_response({"roomId": room_id}, status=201)

    return web.json_response(
        {"message": "Gagal membuat Room ID unik, coba lagi."},
        status=503,
    )


web_app.router.add_post("/api/rooms", create_room)
web_app.router.add_post("/api/register", register_user)
web_app.router.add_post("/api/login", login_user)
web_app.router.add_post("/api/logout", logout_user)
web_app.router.add_get("/api/me", current_user)
web_app.router.add_post("/api/verify-password", verify_account_password)


async def ice_configuration(request: web.Request) -> web.Response:
    if not await session_from_request(request):
        return web.json_response({"message": "Silakan login terlebih dahulu."}, status=401)
    turn_settings = [bool(TURN_URLS), bool(TURN_USERNAME), bool(TURN_CREDENTIAL)]
    if any(turn_settings) and not all(turn_settings):
        raise web.HTTPServiceUnavailable(
            text="Konfigurasi TURN harus mencakup URL, username, dan credential."
        )
    ice_servers = [{"urls": ["stun:stun.l.google.com:19302"]}]
    if TURN_URLS:
        ice_servers.append(
            {
                "urls": TURN_URLS,
                "username": TURN_USERNAME,
                "credential": TURN_CREDENTIAL,
            }
        )
    return web.json_response({"iceServers": ice_servers})


web_app.router.add_get("/api/ice-config", ice_configuration)

FRAME_SIZE = 11  # START + DATA 8 bit + PARITY + END


def bytes_to_frame_bits(data_bytes: list[int]) -> str:
    """Ubah byte menjadi frame bit, sama seperti createSignalFrame di app.js."""
    frames = []
    for value in data_bytes:
        data_bits = f"{value:08b}"
        parity = str(data_bits.count("1") % 2)
        end = "0" if data_bits[-1] == "1" else "1"
        frames.append(f"1{data_bits}{parity}{end}")
    return "".join(frames)


def frame_bits_to_bytes(bits: str) -> list[int] | None:
    """Validasi frame bit lalu kembalikan byte DATA, atau None jika tidak valid."""
    if not bits or len(bits) % FRAME_SIZE or not re.fullmatch(r"[01]+", bits):
        return None
    data_bytes = []
    for index in range(0, len(bits), FRAME_SIZE):
        byte_frame = bits[index:index + FRAME_SIZE]
        data_bits = byte_frame[1:9]
        if (
            byte_frame[0] != "1"
            or byte_frame[-1] == data_bits[-1]
            or (data_bits.count("1") + int(byte_frame[-2])) % 2
        ):
            return None
        data_bytes.append(int(data_bits, 2))
    return data_bytes


def decode_stored_message(value: str) -> list[int] | None:
    # Legacy rows store plain frame bits; new rows use encrypted BLOB records.
    data_bytes = frame_bits_to_bytes(value)
    if data_bytes is not None:
        return data_bytes

    # Format lama: level Differential Manchester (awalan dm1:/dm2:/dm3:).
    frame_version = value[:4] if value.startswith(("dm2:", "dm3:")) else ""
    levels = value[4:] if frame_version or value.startswith("dm1:") else value
    if not levels or len(levels) % 2 or not re.fullmatch(r"(?:01|10)+", levels):
        return None

    previous = "0"
    frame = []
    for index in range(0, len(levels), 2):
        frame.append("1" if levels[index] == previous else "0")
        previous = levels[index + 1]
    bits = "".join(frame)

    if frame_version:
        if len(bits) % 11:
            return None
        data_bits = "".join(bits[i + 1:i + 9] for i in range(0, len(bits), 11))
    else:
        data_bits = bits[1:-2]
    if not data_bits or len(data_bits) % 8:
        return None
    return [int(data_bits[i:i + 8], 2) for i in range(0, len(data_bits), 8)]


def encode_encrypted_record(
    frame_count: int,
    iv: bytes,
    ciphertext: bytes,
) -> bytes | None:
    if (
        isinstance(frame_count, bool)
        or not isinstance(frame_count, int)
        or not 1 <= frame_count <= MAX_MESSAGE_CHARS
        or len(iv) != AES_GCM_IV_BYTES
        or len(ciphertext) != (frame_count * 11 + 7) // 8 + 16
    ):
        return None
    record = (
        STORAGE_VERSION
        + frame_count.to_bytes(4, "big")
        + iv
        + ciphertext
    )
    return record if len(record) <= 65535 else None


def decode_encrypted_record(
    record: bytes,
) -> tuple[int, bytes, bytes] | None:
    header_size = 1 + 4 + AES_GCM_IV_BYTES
    if (
        not isinstance(record, bytes)
        or not record.startswith(STORAGE_VERSION)
        or len(record) < header_size + 16
    ):
        return None
    frame_count = int.from_bytes(record[1:5], "big")
    iv = record[5:header_size]
    ciphertext = record[header_size:]
    if (
        not 1 <= frame_count <= MAX_MESSAGE_CHARS
        or len(iv) != AES_GCM_IV_BYTES
        or len(ciphertext) != (frame_count * 11 + 7) // 8 + 16
    ):
        return None
    return frame_count, iv, ciphertext


async def load_room_history(room_id: str, user_id: str) -> list[dict]:
    """Ambil riwayat room yang hanya melibatkan pengguna ini.

    Pesan hanya dikembalikan jika pengguna adalah pengirim atau penerimanya,
    sehingga orang yang baru masuk room tidak bisa membaca percakapan lama
    milik pengguna lain.
    """
    async with web_app[DB_POOL_KEY].acquire() as connection:
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(
                "SELECT c.id_chat, c.user_id, c.pesan, "
                "UNIX_TIMESTAMP(c.waktu_kirim) * 1000 AS timestamp, "
                "p.nama_pengguna AS sender "
                "FROM chat c JOIN pengguna p ON p.user_id = c.user_id "
                "WHERE c.room_id = %s AND (c.user_id = %s OR c.penerima_id = %s) "
                "ORDER BY c.id_chat DESC LIMIT 100",
                (room_id, user_id, user_id),
            )
            rows = await cursor.fetchall()

    history = []
    for row in reversed(rows):
        stored = row["pesan"]
        encrypted_parts = decode_encrypted_record(stored) if isinstance(stored, bytes) else None
        if isinstance(stored, bytes) and stored.startswith(STORAGE_VERSION):
            if not encrypted_parts:
                continue
            frame_count, iv, ciphertext = encrypted_parts
            history.append(
                {
                    "sender": row["sender"],
                    "iv": base64.urlsafe_b64encode(
                        iv
                    ).decode("ascii").rstrip("="),
                    "cipher": base64.urlsafe_b64encode(
                        ciphertext
                    ).decode("ascii").rstrip("="),
                    "frameCount": frame_count,
                    "timestamp": int(row["timestamp"]),
                    "outgoing": row["user_id"] == user_id,
                }
            )
            continue

        legacy_value = (
            stored.decode("ascii", errors="ignore")
            if isinstance(stored, bytes)
            else stored
        )
        data_bytes = decode_stored_message(legacy_value)
        if data_bytes is not None:
            history.append(
                {
                    "sender": row["sender"],
                    "bytes": data_bytes,
                    "timestamp": int(row["timestamp"]),
                    "outgoing": row["user_id"] == user_id,
                    "legacy": True,
                }
            )
    return history

async def get_user_data(socket_id: str) -> dict:
    """Ambil username dan room milik sebuah koneksi."""
    return await socket_server.get_session(socket_id)


async def leave_room(socket_id: str) -> None:
    """Keluarkan pengguna dari room dan beri tahu lawan bicaranya."""
    try:
        user_data = await get_user_data(socket_id)
    except KeyError:
        # Session mungkin sudah dibuang oleh Socket.IO saat disconnect.
        return

    room_id = user_data.get("room_id")

    if not room_id:
        return

    await socket_server.emit(
        "peer-left",
        {
            "socketId": socket_id,
            "username": user_data.get("username", "Anonymous"),
        },
        room=room_id,
        skip_sid=socket_id,
    )
    await socket_server.leave_room(socket_id, room_id)
    # Saat disconnect, session tidak perlu disimpan kembali.
    if socket_id in socket_server.manager.rooms.get("/", {}).get("", set()):
        await socket_server.save_session(
            socket_id,
            {
                "room_id": None,
                "user_id": user_data.get("user_id"),
                "username": user_data.get("username", "Anonymous"),
                "session_token_hash": user_data.get("session_token_hash"),
            },
        )


# ---------------------------------------------------------------------------
# Koneksi dan room
# ---------------------------------------------------------------------------

@socket_server.event
async def connect(socket_id: str, environ: dict) -> bool:
    """Dipanggil saat browser tersambung."""
    cookies = SimpleCookie()
    cookies.load(environ.get("HTTP_COOKIE", ""))
    token = cookies.get(SESSION_COOKIE)
    session_token = token.value if token else None
    session = await session_from_token(session_token)
    if not session or not session_token:
        return False
    await socket_server.save_session(
        socket_id,
        {
            "room_id": None,
            "user_id": session["user_id"],
            "username": session["username"],
            "session_token_hash": token_digest(session_token),
        },
    )
    print(f"Terhubung: {socket_id}")
    return True


@socket_server.event
async def disconnect(socket_id: str) -> None:
    """Dipanggil saat browser menutup koneksi."""
    try:
        await leave_room(socket_id)
    except Exception as error:
        # Cleanup tidak boleh menghentikan log disconnect.
        print(f"Gagal membersihkan room {socket_id}: {error}", flush=True)
    finally:
        print(f"Terputus: {socket_id}", flush=True)


@socket_server.on("join-room")
async def join_room(socket_id: str, data: dict | None = None) -> None:
    """Masukkan pengguna ke room jika ID valid dan room belum penuh."""
    data = data if isinstance(data, dict) else {}
    room_id = str(data.get("roomId", "")).strip().upper()
    user_data = await get_user_data(socket_id)
    username = user_data["username"]

    if not VALID_ROOM_ID.fullmatch(room_id):
        await socket_server.emit(
            "join-error",
            {"message": "Room ID harus 4-32 karakter A-Z, 0-9, atau -."},
            to=socket_id,
        )
        return

    existing_users = users_in_room(room_id)
    old_room_id = user_data.get("room_id")
    if old_room_id == room_id:
        existing_users.discard(socket_id)
    elif len(existing_users) >= MAX_USERS_IN_ROOM:
        await socket_server.emit("room-full", {"roomId": room_id}, to=socket_id)
        return
    elif old_room_id:
        await leave_room(socket_id)

    if len(existing_users) >= MAX_USERS_IN_ROOM:
        await socket_server.emit("room-full", {"roomId": room_id}, to=socket_id)
        return

    peers = []
    for peer_id in existing_users:
        peer_data = await get_user_data(peer_id)
        peers.append(
            {
                "socketId": peer_id,
                "username": peer_data.get("username", "Anonymous"),
            }
        )

    async with web_app[DB_POOL_KEY].acquire() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "INSERT IGNORE INTO room (room_id) VALUES (%s)",
                (room_id,),
            )

    await socket_server.enter_room(socket_id, room_id)
    await socket_server.save_session(
        socket_id,
        {
            "room_id": room_id,
            "user_id": user_data["user_id"],
            "username": username,
            "session_token_hash": user_data["session_token_hash"],
        },
    )

    # Kirim riwayat chat room dari database ke pengguna yang baru masuk.
    history_started = time.perf_counter()
    history = await load_room_history(room_id, user_data["user_id"])
    history_load_ms = round((time.perf_counter() - history_started) * 1000, 2)
    await socket_server.emit(
        "room-joined",
        {
            "roomId": room_id,
            "peers": peers,
            "history": history,
            "historyLoadMs": history_load_ms,
        },
        to=socket_id,
    )

    await socket_server.emit(
        "peer-joined",
        {"socketId": socket_id, "username": username},
        room=room_id,
        skip_sid=socket_id,
    )


@socket_server.on("leave-room")
async def handle_leave_room(socket_id: str) -> None:
    """Dipanggil saat pengguna meninggalkan halaman room."""
    await leave_room(socket_id)


# ---------------------------------------------------------------------------
# Pengiriman data signaling
# ---------------------------------------------------------------------------

async def forward_to_peer(
    socket_id: str,
    data: dict | None,
    event_name: str,
) -> None:
    """Teruskan data hanya ke peer yang satu room."""
    data = data if isinstance(data, dict) else {}
    target_id = data.get("to")
    sender_data = await get_user_data(socket_id)
    room_id = sender_data.get("room_id")

    if not target_id or not room_id:
        return
    if target_id not in users_in_room(room_id):
        return

    target_data = await get_user_data(target_id)
    if target_data.get("room_id") != room_id:
        return

    message = {key: value for key, value in data.items() if key != "to"}
    message["from"] = socket_id
    message["username"] = sender_data.get("username", "Anonymous")
    await socket_server.emit(event_name, message, to=target_id)


@socket_server.on("offer")
async def forward_offer(socket_id: str, data: dict | None = None) -> None:
    await forward_to_peer(socket_id, data, "offer")


@socket_server.on("answer")
async def forward_answer(socket_id: str, data: dict | None = None) -> None:
    await forward_to_peer(socket_id, data, "answer")


@socket_server.on("ice-candidate")
async def forward_ice_candidate(
    socket_id: str,
    data: dict | None = None,
) -> None:
    await forward_to_peer(socket_id, data, "ice-candidate")


@socket_server.on("save-chat")
async def save_chat(socket_id: str, data: dict | None = None) -> dict:
    data = data if isinstance(data, dict) else {}
    user_data = await get_user_data(socket_id)
    room_id = user_data.get("room_id")
    frame_count = data.get("frameCount")
    iv_text = data.get("iv")
    cipher_text = data.get("cipher")
    if (
        not room_id
        or isinstance(frame_count, bool)
        or not isinstance(frame_count, int)
        or not 1 <= frame_count <= MAX_MESSAGE_CHARS
        or not isinstance(iv_text, str)
        or not isinstance(cipher_text, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]+", iv_text)
        or not re.fullmatch(r"[A-Za-z0-9_-]+", cipher_text)
        or len(iv_text) != 16
        or len(cipher_text) != (((frame_count * 11 + 7) // 8 + 16) * 4 + 2) // 3
    ):
        return {"saved": False}
    try:
        iv = base64.urlsafe_b64decode(iv_text + "=" * (-len(iv_text) % 4))
        ciphertext = base64.urlsafe_b64decode(
            cipher_text + "=" * (-len(cipher_text) % 4)
        )
    except (ValueError, binascii.Error):
        return {"saved": False}
    stored_message = encode_encrypted_record(frame_count, iv, ciphertext)
    if stored_message is None:
        return {"saved": False}

    # Penerima ditentukan server dari peer yang sedang ada di room yang sama,
    # bukan dari data yang dikirim browser.
    receiver_id = None
    for peer_id in users_in_room(room_id) - {socket_id}:
        try:
            peer_data = await get_user_data(peer_id)
        except KeyError:
            continue
        if peer_data.get("room_id") == room_id:
            receiver_id = peer_data.get("user_id")
            break

    async with web_app[DB_POOL_KEY].acquire() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "INSERT INTO chat (room_id, user_id, penerima_id, pesan) "
                "VALUES (%s, %s, %s, %s)",
                (room_id, user_data["user_id"], receiver_id, stored_message),
            )
    return {"saved": True}


if __name__ == "__main__":
    print(f"Server berjalan di http://localhost:{PORT}")
    web.run_app(web_app, host="0.0.0.0", port=PORT)