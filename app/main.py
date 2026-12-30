import os
import json
import time
import uuid
import hashlib
import hmac
import urllib.parse
import asyncio
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Optional

import asyncpg
import chess
import chess.engine

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / ".env")

BASE = Path(__file__).resolve().parent
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
STOCKFISH_PATH = os.getenv("STOCKFISH_PATH", "stockfish")

pool = None
connections = {}
ws_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool

    if not DATABASE_URL:
        raise RuntimeError("В настройках отсутствует DATABASE_URL")

    pool = await asyncpg.create_pool(
        DATABASE_URL,
        min_size=1,
        max_size=5,
        timeout=20,
        command_timeout=30,
    )

    async with pool.acquire() as conn:
        await conn.fetchval("SELECT 1")

    print("Neon PostgreSQL подключён.")

    bot_task = None

    if os.getenv("RUN_TELEGRAM_BOT", "0") == "1":
        if not BOT_TOKEN:
            raise RuntimeError("Для облачного бота не задан BOT_TOKEN")

        from bot import main as bot_main
        bot_task = asyncio.create_task(bot_main(), name="telegram-polling")
        print("Telegram-бот запущен.")

    try:
        yield
    finally:
        if bot_task:
            bot_task.cancel()
            try:
                await bot_task
            except asyncio.CancelledError:
                pass

        if pool:
            await pool.close()
            pool = None
            print("Соединение с Neon закрыто.")

app = FastAPI(title="ChessBest", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


def validate_telegram_init_data(raw: str) -> Optional[dict]:
    if not BOT_TOKEN:
        return None

    try:
        pairs = dict(urllib.parse.parse_qsl(raw, keep_blank_values=True))
        received = pairs.pop("hash")

        check = "\n".join(
            f"{k}={v}" for k, v in sorted(pairs.items())
        )

        secret = hmac.new(
            b"WebAppData",
            BOT_TOKEN.encode(),
            hashlib.sha256,
        ).digest()

        expected = hmac.new(
            secret,
            check.encode(),
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(expected, received):
            return None

        auth_date = int(pairs.get("auth_date", "0"))

        if abs(time.time() - auth_date) > 86400:
            return None

        return json.loads(pairs.get("user", "{}"))

    except Exception:
        return None


async def identify(init_data: str):
    user = validate_telegram_init_data(init_data)

    if user is None and BOT_TOKEN:
        raise HTTPException(401, "Ошибка авторизации Telegram")

    return user or {
        "id": 0,
        "first_name": "Гость",
        "username": None,
        "last_name": None,
    }


async def save_user(conn, user):
    await conn.execute(
        """
        INSERT INTO chess_users
            (telegram_id, username, first_name, last_name)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (telegram_id) DO UPDATE SET
            username = EXCLUDED.username,
            first_name = EXCLUDED.first_name,
            last_name = EXCLUDED.last_name,
            updated_at = now()
        """,
        int(user["id"]),
        user.get("username"),
        user.get("first_name") or "",
        user.get("last_name"),
    )


class AuthBody(BaseModel):
    initData: str = ""


class MoveBody(BaseModel):
    uci: str
    initData: str = ""


class CreateBody(BaseModel):
    initData: str = ""


def api_status(status):
    return "playing" if status == "active" else status


def api_result(result):
    return {
        "white_win": "1-0",
        "black_win": "0-1",
        "draw": "1/2-1/2",
        "abandoned": "abandoned",
    }.get(result, result)


def db_result(result):
    return {
        "1-0": "white_win",
        "0-1": "black_win",
        "1/2-1/2": "draw",
        "*": None,
    }.get(result, "draw")


async def room_view(conn, rid, uid):
    game_row = await conn.fetchrow(
        "SELECT * FROM chess_games WHERE id = $1",
        rid.upper(),
    )

    if not game_row:
        raise HTTPException(404, "Комната не найдена")

    players = await conn.fetch(
        """
        SELECT telegram_id, color
        FROM chess_game_players
        WHERE game_id = $1
        ORDER BY joined_at
        """,
        rid.upper(),
    )

    moves = await conn.fetch(
        """
        SELECT uci
        FROM chess_moves
        WHERE game_id = $1
        ORDER BY ply
        """,
        rid.upper(),
    )

    colors = {str(p["telegram_id"]): p["color"] for p in players}

    return {
        "id": game_row["id"],
        "fen": game_row["current_fen"],
        "turn": game_row["current_turn"],
        "status": api_status(game_row["status"]),
        "players": [p["telegram_id"] for p in players],
        "yourColor": colors.get(str(uid)),
        "moves": [m["uci"] for m in moves],
        "result": api_result(game_row["result"]),
    }


async def new_room(conn, host):
    rid = uuid.uuid4().hex[:8].upper()
    board = chess.Board()

    await conn.execute(
        """
        INSERT INTO chess_games
            (id, host_telegram_id, status, current_fen, current_turn)
        VALUES ($1, $2, 'waiting', $3, 'white')
        """,
        rid,
        int(host["id"]),
        board.fen(),
    )

    await conn.execute(
        """
        INSERT INTO chess_game_players (game_id, telegram_id, color)
        VALUES ($1, $2, 'white')
        """,
        rid,
        int(host["id"]),
    )

    return rid


@app.get("/")
async def index():
    return FileResponse(BASE / "static" / "index.html")


@app.post("/api/auth")
async def auth(body: AuthBody):
    user = await identify(body.initData)

    async with pool.acquire() as conn:
        await save_user(conn, user)

    return {"ok": True, "user": user}


@app.post("/api/rooms")
async def create_room(body: CreateBody):
    user = await identify(body.initData)

    async with pool.acquire() as conn:
        async with conn.transaction():
            await save_user(conn, user)
            rid = await new_room(conn, user)
            return await room_view(conn, rid, user["id"])


@app.post("/api/rooms/{rid}/join")
async def join_room(rid: str, body: CreateBody):
    user = await identify(body.initData)
    rid = rid.upper()

    async with pool.acquire() as conn:
        async with conn.transaction():
            await save_user(conn, user)

            game_row = await conn.fetchrow(
                "SELECT * FROM chess_games WHERE id=$1 FOR UPDATE",
                rid,
            )

            if not game_row:
                raise HTTPException(404, "Комната не найдена")

            existing = await conn.fetchrow(
                """
                SELECT color FROM chess_game_players
                WHERE game_id=$1 AND telegram_id=$2
                """,
                rid,
                int(user["id"]),
            )

            if not existing:
                count = await conn.fetchval(
                    "SELECT count(*) FROM chess_game_players WHERE game_id=$1",
                    rid,
                )

                if count >= 2 or game_row["status"] != "waiting":
                    raise HTTPException(409, "Комната уже заполнена")

                await conn.execute(
                    """
                    INSERT INTO chess_game_players
                        (game_id, telegram_id, color)
                    VALUES ($1, $2, 'black')
                    """,
                    rid,
                    int(user["id"]),
                )

                await conn.execute(
                    """
                    UPDATE chess_games
                    SET status='active', started_at=now(), updated_at=now()
                    WHERE id=$1
                    """,
                    rid,
                )

            return await room_view(conn, rid, user["id"])


@app.post("/api/matchmake")
async def matchmaking(body: CreateBody):
    user = await identify(body.initData)
    uid = int(user["id"])

    async with pool.acquire() as conn:
        async with conn.transaction():
            await save_user(conn, user)

            opponent = await conn.fetchrow(
                """
                SELECT telegram_id
                FROM chess_matchmaking_queue
                WHERE telegram_id <> $1
                  AND time_control_seconds=600
                  AND increment_seconds=0
                ORDER BY queued_at
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """,
                uid,
            )

            if opponent:
                opponent_id = opponent["telegram_id"]

                waiting_game = await conn.fetchrow(
                    """
                    SELECT id FROM chess_games
                    WHERE host_telegram_id=$1 AND status='waiting'
                    ORDER BY created_at DESC
                    LIMIT 1
                    FOR UPDATE
                    """,
                    opponent_id,
                )

                if waiting_game:
                    rid = waiting_game["id"]

                    await conn.execute(
                        """
                        INSERT INTO chess_game_players
                            (game_id, telegram_id, color)
                        VALUES ($1, $2, 'black')
                        """,
                        rid,
                        uid,
                    )

                    await conn.execute(
                        """
                        UPDATE chess_games
                        SET status='active', started_at=now(), updated_at=now()
                        WHERE id=$1
                        """,
                        rid,
                    )

                    await conn.execute(
                        "DELETE FROM chess_matchmaking_queue WHERE telegram_id=$1",
                        opponent_id,
                    )

                    await conn.execute(
                        "DELETE FROM chess_matchmaking_queue WHERE telegram_id=$1",
                        uid,
                    )

                    return await room_view(conn, rid, uid)

                await conn.execute(
                    "DELETE FROM chess_matchmaking_queue WHERE telegram_id=$1",
                    opponent_id,
                )

            own_game = await conn.fetchrow(
                """
                SELECT id FROM chess_games
                WHERE host_telegram_id=$1 AND status='waiting'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                uid,
            )

            if own_game:
                rid = own_game["id"]
            else:
                rid = await new_room(conn, user)

            await conn.execute(
                """
                INSERT INTO chess_matchmaking_queue
                    (telegram_id, time_control_seconds, increment_seconds, rating)
                VALUES ($1, 600, 0, COALESCE(
                    (SELECT rating FROM chess_users WHERE telegram_id=$1), 1200
                ))
                ON CONFLICT (telegram_id) DO UPDATE SET
                    queued_at=now()
                """,
                uid,
            )

            result = await room_view(conn, rid, uid)
            result["queued"] = True
            return result


@app.get("/api/rooms/{rid}")
async def get_room(rid: str, initData: str = ""):
    user = await identify(initData)

    async with pool.acquire() as conn:
        return await room_view(conn, rid, user["id"])


@app.post("/api/rooms/{rid}/move")
async def make_move(rid: str, body: MoveBody):
    user = await identify(body.initData)
    rid = rid.upper()
    uid = int(user["id"])

    async with pool.acquire() as conn:
        async with conn.transaction():
            game_row = await conn.fetchrow(
                "SELECT * FROM chess_games WHERE id=$1 FOR UPDATE",
                rid,
            )

            if not game_row:
                raise HTTPException(404, "Комната не найдена")

            if game_row["status"] != "active":
                raise HTTPException(409, "Партия не активна")

            player = await conn.fetchrow(
                """
                SELECT color FROM chess_game_players
                WHERE game_id=$1 AND telegram_id=$2
                """,
                rid,
                uid,
            )

            if not player:
                raise HTTPException(403, "Вы не участник этой партии")

            color = player["color"]
            board = chess.Board(game_row["current_fen"])

            if (board.turn == chess.WHITE) != (color == "white"):
                raise HTTPException(409, "Сейчас ход соперника")

            try:
                move = chess.Move.from_uci(body.uci)
            except ValueError:
                raise HTTPException(400, "Некорректный ход")

            if move not in board.legal_moves:
                raise HTTPException(400, "Недопустимый ход")

            fen_before = board.fen()
            san = board.san(move)
            board.push(move)
            fen_after = board.fen()

            finished = board.is_game_over(claim_draw=True)
            result = db_result(board.result(claim_draw=True)) if finished else None
            status = "finished" if finished else "active"

            await conn.execute(
                """
                UPDATE chess_games
                SET current_fen=$2,
                    current_turn=$3,
                    move_count=move_count+1,
                    status=$4,
                    result=$5,
                    finished_at=CASE WHEN $4='finished' THEN now() ELSE NULL END,
                    updated_at=now()
                WHERE id=$1
                """,
                rid,
                fen_after,
                "white" if board.turn == chess.WHITE else "black",
                status,
                result,
            )

            ply = await conn.fetchval(
                "SELECT move_count FROM chess_games WHERE id=$1",
                rid,
            )

            await conn.execute(
                """
                INSERT INTO chess_moves
                    (game_id, ply, telegram_id, color, uci, san, fen_before, fen_after)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                """,
                rid,
                ply,
                uid,
                color,
                move.uci(),
                san,
                fen_before,
                fen_after,
            )

            return await room_view(conn, rid, uid)


@app.post("/api/rooms/{rid}/resign")
async def resign(rid: str, body: CreateBody):
    user = await identify(body.initData)
    rid = rid.upper()
    uid = int(user["id"])

    async with pool.acquire() as conn:
        async with conn.transaction():
            game_row = await conn.fetchrow(
                "SELECT * FROM chess_games WHERE id=$1 FOR UPDATE",
                rid,
            )

            if not game_row:
                raise HTTPException(404, "Комната не найдена")

            player = await conn.fetchrow(
                """
                SELECT color FROM chess_game_players
                WHERE game_id=$1 AND telegram_id=$2
                """,
                rid,
                uid,
            )

            if not player:
                raise HTTPException(403, "Вы не участник партии")

            if game_row["status"] == "finished":
                return await room_view(conn, rid, uid)

            result = "black_win" if player["color"] == "white" else "white_win"

            await conn.execute(
                """
                UPDATE chess_games
                SET status='finished',
                    result=$2,
                    finished_at=now(),
                    updated_at=now()
                WHERE id=$1
                """,
                rid,
                result,
            )

            return await room_view(conn, rid, uid)


@app.post("/api/engine/move")
async def engine_move(body: MoveBody):
    await identify(body.initData)

    try:
        board = chess.Board()
        board.set_fen(body.uci)
    except ValueError:
        raise HTTPException(400, "Некорректная позиция")

    if board.is_game_over():
        raise HTTPException(409, "Партия завершена")

    try:
        engine = chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH)
        try:
            result = engine.play(board, chess.engine.Limit(time=0.35))
            return {"uci": result.move.uci(), "fen": board.fen()}
        finally:
            engine.quit()

    except (FileNotFoundError, OSError, chess.engine.EngineError):
        move = next(iter(board.legal_moves), None)

        if move is None:
            raise HTTPException(409, "Нет допустимых ходов")

        return {
            "uci": move.uci(),
            "fen": board.fen(),
            "engine": "fallback",
        }


@app.websocket("/ws/{rid}")
async def websocket_room(ws: WebSocket, rid: str):
    await ws.accept()
    rid = rid.upper()

    async with ws_lock:
        connections.setdefault(rid, set()).add(ws)

    try:
        while True:
            await ws.receive_text()

            async with pool.acquire() as conn:
                try:
                    state = await room_view(conn, rid, -1)
                except HTTPException:
                    continue

            payload = json.dumps({"type": "state", "state": state})

            async with ws_lock:
                peers = list(connections.get(rid, set()))

            for peer in peers:
                if peer is not ws:
                    try:
                        await peer.send_text(payload)
                    except Exception:
                        async with ws_lock:
                            connections.get(rid, set()).discard(peer)

    except WebSocketDisconnect:
        async with ws_lock:
            connections.get(rid, set()).discard(ws)
