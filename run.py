import os
import re
import sys
import time
import queue
import asyncio
import threading
import subprocess
import urllib.request

from pathlib import Path
from dotenv import load_dotenv, set_key

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)

load_dotenv(ROOT / ".env")

if not os.getenv("BOT_TOKEN"):
    sys.exit("ОШИБКА: BOT_TOKEN не найден в .env")

if not os.getenv("SECRET_KEY"):
    sys.exit("ОШИБКА: SECRET_KEY не найден в .env")

PORT = 8001
tunnel = None
server = None
server_thread = None

def stop_all():
    global tunnel, server

    print("\nОстанавливаю Chess Arena...")

    if server:
        server.should_exit = True

    if tunnel and tunnel.poll() is None:
        tunnel.terminate()
        try:
            tunnel.wait(timeout=5)
        except subprocess.TimeoutExpired:
            tunnel.kill()

    if server_thread and server_thread.is_alive():
        server_thread.join(timeout=5)

    print("Chess Arena остановлена.")

try:
    # 1. Запуск FastAPI
    print("1/3 Запускаю шахматный сервер...")

    import uvicorn
    from app.main import app

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=PORT,
        log_level="info"
    )
    server = uvicorn.Server(config)

    def start_server():
        server.run()

    server_thread = threading.Thread(
        target=start_server,
        daemon=True
    )
    server_thread.start()

    ready = False

    for _ in range(30):
        if not server_thread.is_alive():
            break

        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{PORT}/",
                timeout=2
            ).close()
            ready = True
            break
        except Exception:
            time.sleep(1)

    if not ready:
        raise RuntimeError("FastAPI не запустился на порту 8001")

    print("Локальный сервер работает.")

    # 2. Запуск LocalTunnel через Node.js API
    print("\n2/3 Создаю HTTPS-туннель LocalTunnel...")

    js_code = r"""
const lt = require("localtunnel");

(async () => {
    try {
        const tunnel = await lt({ port: 8001 });
        console.log("TUNNEL_URL=" + tunnel.url);

        tunnel.on("error", err => {
            console.error("TUNNEL_ERROR:", err.message);
        });

        tunnel.on("close", () => {
            console.error("TUNNEL_CLOSED");
            process.exit(1);
        });
    } catch (err) {
        console.error("TUNNEL_FAILED:", err.message);
        process.exit(1);
    }
})();
"""

    tunnel = subprocess.Popen(
        ["node", "-e", js_code],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1
    )

    output_queue = queue.Queue()

    def read_tunnel():
        for line in tunnel.stdout:
            print("[LocalTunnel]", line.rstrip())
            output_queue.put(line)

    threading.Thread(
        target=read_tunnel,
        daemon=True
    ).start()

    web_url = None
    deadline = time.time() + 90

    while time.time() < deadline:
        if tunnel.poll() is not None:
            raise RuntimeError("LocalTunnel завершился с ошибкой")

        try:
            line = output_queue.get(timeout=1)
        except queue.Empty:
            continue

        match = re.search(
            r"TUNNEL_URL=(https://[a-zA-Z0-9.-]+\.loca\.lt)",
            line
        )

        if match:
            web_url = match.group(1)
            break

    if not web_url:
        raise RuntimeError("LocalTunnel не выдал HTTPS-адрес за 90 секунд")

    os.environ["WEBAPP_URL"] = web_url
    set_key(str(ROOT / ".env"), "WEBAPP_URL", web_url)

    print("\nHTTPS-АДРЕС:", web_url)
    print("Адрес сохранён в .env")

    # 3. Запуск Telegram-бота
    print("\n3/3 Запускаю Telegram-бота...")

    from bot import main as bot_main

    print("\n===================================")
    print(" CHESS ARENA ЗАПУЩЕНА")
    print("===================================")
    print("Mini App:", web_url)
    print("Бот готов принимать /start")
    print("Для остановки нажми Ctrl+C.")
    print("===================================\n")

    asyncio.run(bot_main())

except KeyboardInterrupt:
    print("\nПолучена команда остановки.")

except Exception as error:
    print("\nОШИБКА ЗАПУСКА:", repr(error))

finally:
    stop_all()
